"""画面のセッション（詳細設計 第8章）：署名付き Cookie。中身はユーザー名・CSRF・ログインの時刻。

役割は入れず、リクエストのたびに DB から読む（役割の変更やユーザーの削除がすぐ効く）。
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from iotspec.clock import Clock
from itsdangerous import BadData, URLSafeSerializer
from starlette.responses import Response

from envmgr.adapters.db.time import from_ms, to_ms
from envmgr.config import Settings
from envmgr.constants import CSRF_TOKEN_BYTES, SESSION_COOKIE_NAME, SESSION_MAX_AGE_S

__all__ = ["Session", "SessionCodec"]


@dataclass(frozen=True)
class Session:
    user: str
    csrf: str


class SessionCodec:
    def __init__(self, settings: Settings, clock: Clock) -> None:
        self._serializer = URLSafeSerializer(
            settings.session_secret.get_secret_value(),
            salt="app04-session",
            signer_kwargs={"key_derivation": "hmac", "digest_method": "sha256"},
        )
        self._secure = settings.cookie_secure
        self._clock = clock

    def issue(self, response: Response, user: str) -> None:
        """新しいセッションの Cookie を付ける。CSRF のトークンもログインのたびに作り直す。"""
        payload = {
            "user": user,
            "csrf": secrets.token_urlsafe(CSRF_TOKEN_BYTES),
            "at": to_ms(self._clock.now()),
        }
        response.set_cookie(
            SESSION_COOKIE_NAME,
            str(self._serializer.dumps(payload)),
            max_age=SESSION_MAX_AGE_S,
            path="/",
            secure=self._secure,
            httponly=True,
            samesite="lax",
        )

    def clear(self, response: Response) -> None:
        response.delete_cookie(
            SESSION_COOKIE_NAME, path="/", secure=self._secure, httponly=True, samesite="lax"
        )

    def read(self, cookie: str | None) -> Session | None:
        """署名が正しく、ログインから12時間以内なら Session。"""
        if cookie is None:
            return None
        try:
            payload: Any = self._serializer.loads(cookie)
        except BadData:
            return None
        age = self._clock.now() - from_ms(int(payload["at"]))
        if age >= timedelta(seconds=SESSION_MAX_AGE_S):
            return None
        return Session(str(payload["user"]), str(payload["csrf"]))
