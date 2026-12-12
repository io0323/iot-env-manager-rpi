"""認証と権限、CSRF（詳細設計 第8章「認証と権限」）。

- API：`Authorization: Bearer` のトークンか、画面のセッション。画面：セッションだけ
- セッションでの変更系は `X-CSRF-Token` とセッションのトークンの一致を検査する。Bearer は対象外
"""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Final

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from envmgr.constants import CSRF_HEADER, SESSION_COOKIE_NAME
from envmgr.domain.access import Identity, Role, allows, hash_token
from envmgr.lifecycle import Container
from envmgr.web.problems import ProblemError
from envmgr.web.session import Session, SessionCodec

__all__ = [
    "LoginRequiredError",
    "PageUser",
    "container_of",
    "require_page_role",
    "require_role",
    "session_codec_of",
]

_bearer = HTTPBearer(auto_error=False, description="`app04 token create` で発行した API トークン")
_SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})


class LoginRequiredError(Exception):
    """画面を開くのにログインが要る。"""


@dataclass(frozen=True)
class PageUser:
    identity: Identity
    csrf: str


def container_of(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


def session_codec_of(request: Request) -> SessionCodec:
    codec: SessionCodec = request.app.state.session_codec
    return codec


async def _from_session(request: Request) -> tuple[Identity, Session] | None:
    session = session_codec_of(request).read(request.cookies.get(SESSION_COOKIE_NAME))
    if session is None:
        return None
    identity = await container_of(request).accounts.identity(session.user)
    return None if identity is None else (identity, session)


def _check_csrf(request: Request, session: Session) -> None:
    if request.method in _SAFE_METHODS:
        return
    sent = request.headers.get(CSRF_HEADER, "")
    if not secrets.compare_digest(sent.encode(), session.csrf.encode()):
        raise ProblemError(403, f"{CSRF_HEADER} がないか、セッションと一致しない")


def _check_role(identity: Identity, required: Role) -> None:
    if not allows(identity.role, required):
        raise ProblemError(403, f"{required} 以上の役割が要る（いまの役割は {identity.role}）")


def require_role(required: Role) -> Callable[..., Awaitable[Identity]]:
    """API 用。required 以上の役割を求める。認証できなければ 401、役割の不足は 403。"""

    async def check(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> Identity:
        if credentials is not None:
            identity = await container_of(request).repository.token(
                hash_token(credentials.credentials)
            )
            if identity is None:
                raise ProblemError(
                    401,
                    "API トークンが正しくない",
                    headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
                )
        else:
            found = await _from_session(request)
            if found is None:
                raise ProblemError(
                    401,
                    "API トークンかログインが要る",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            identity, session = found
            _check_csrf(request, session)
        _check_role(identity, required)
        return identity

    return check


def require_page_role(required: Role) -> Callable[..., Awaitable[PageUser]]:
    """画面用。セッションがなければ LoginRequiredError（ログインの画面へ送る）。"""

    async def check(request: Request) -> PageUser:
        found = await _from_session(request)
        if found is None:
            raise LoginRequiredError
        identity, session = found
        _check_csrf(request, session)
        _check_role(identity, required)
        return PageUser(identity, session.csrf)

    return check
