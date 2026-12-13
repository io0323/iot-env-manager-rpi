"""画面のユーザーと API トークン（詳細設計 第8章「認証と権限」）。

パスワードは Argon2id、トークンは SHA-256 のハッシュだけを保存する。
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from iotspec.clock import Clock

from envmgr.constants import API_TOKEN_BYTES, API_TOKEN_PREFIX
from envmgr.domain.access import Identity, Role, hash_token
from envmgr.domain.login import LoginThrottle
from envmgr.services.ports import Repository, TokenStore

__all__ = ["Accounts", "LoginLockedError", "hash_password", "new_token"]

logger = logging.getLogger(__name__)

_hasher = PasswordHasher()  # 既定は Argon2id


class LoginLockedError(RuntimeError):
    """失敗が続いたので拒否している。"""

    def __init__(self, remaining: timedelta) -> None:
        super().__init__("ログインを拒否している")
        self.remaining = remaining


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def new_token() -> str:
    return API_TOKEN_PREFIX + secrets.token_urlsafe(API_TOKEN_BYTES)


def _verify(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


class Accounts:
    def __init__(self, repository: Repository, store: TokenStore, clock: Clock) -> None:
        self._repository = repository
        self._store = store
        self._clock = clock
        self._throttle = LoginThrottle()
        self._dummy_hash: str | None = None

    async def login(self, name: str, password: str) -> Identity | None:
        """名前とパスワードが合えば Identity。拒否しているユーザー名なら LoginLockedError。"""
        now = self._clock.now()
        remaining = self._throttle.locked_for(name, now)
        if remaining is not None:
            raise LoginLockedError(remaining)
        self._throttle.begin(name, now)
        user = await self._repository.user(name)
        if user is not None:
            password_hash = user.password_hash
        else:  # いないユーザーでも同じだけ計算し、応答の時間で区別できないようにする
            if self._dummy_hash is None:
                self._dummy_hash = await asyncio.to_thread(hash_password, "")
            password_hash = self._dummy_hash
        matched = await asyncio.to_thread(_verify, password_hash, password)
        if user is None or not matched:
            return None
        self._throttle.success(name)
        return Identity("user", user.name, user.role)

    async def identity(self, name: str) -> Identity | None:
        """いまの役割を DB から読む（ログインのあとで消えたユーザーは None）。"""
        user = await self._repository.user(name)
        return None if user is None else Identity("user", user.name, user.role)

    async def issue_token(self, name: str, role: Role, by: Identity) -> str:
        """API トークンを発行し、平文を返す（あとからは取り出せない）。"""
        token = new_token()
        await self._store.add_token(name, role, hash_token(token), self._clock.now())
        logger.info("API トークンを発行した: %s（%s）、%s による", name, role, by.label)
        return token

    async def revoke_token(self, token_id: int, by: Identity) -> None:
        await self._store.delete_token(token_id)
        logger.info("API トークンを失効させた: id=%d、%s による", token_id, by.label)
