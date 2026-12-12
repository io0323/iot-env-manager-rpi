"""API トークンの認証と権限（詳細設計 第8章「認証と権限」）。画面のログインと CSRF は P3。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from envmgr.domain.access import Role, allows, hash_token
from envmgr.lifecycle import Container
from envmgr.web.problems import ProblemError

__all__ = ["container_of", "require_role"]

_bearer = HTTPBearer(auto_error=False, description="`app04 token create` で発行した API トークン")


def container_of(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


def require_role(required: Role) -> Callable[..., Awaitable[Role]]:
    """required 以上の役割のトークンを求める依存関係。無い・知らないトークンは 401、不足は 403。"""

    async def check(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> Role:
        if credentials is None:
            raise ProblemError(401, "API トークンが要る", headers={"WWW-Authenticate": "Bearer"})
        role = await container_of(request).repository.token_role(
            hash_token(credentials.credentials)
        )
        if role is None:
            raise ProblemError(
                401,
                "API トークンが正しくない",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        if not allows(role, required):
            raise ProblemError(403, f"{required} 以上の役割が要る（このトークンは {role}）")
        return role

    return check
