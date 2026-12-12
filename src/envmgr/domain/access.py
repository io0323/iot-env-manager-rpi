"""役割と API トークン（詳細設計 第8章「認証と権限」）。DB には SHA-256 のハッシュだけを置く。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Final, Literal, get_args

__all__ = ["ROLES", "Identity", "Role", "allows", "as_role", "hash_token"]

Role = Literal["viewer", "operator", "admin"]
ROLES: Final[tuple[Role, ...]] = get_args(Role)
"""弱い順。後ろの役割は前の役割の権限を含む。"""


@dataclass(frozen=True)
class Identity:
    """認証できた相手：API トークンか、ログインしたユーザー。"""

    kind: Literal["token", "user"]
    name: str
    role: Role

    @property
    def label(self) -> str:
        """要求・保持の created_by に残す文字列。"""
        return f"{self.kind}:{self.name}"


def as_role(value: str) -> Role:
    if value not in ROLES:
        raise ValueError(f"知らない役割: {value!r}")
    return value


def allows(role: Role, required: Role) -> bool:
    return ROLES.index(role) >= ROLES.index(required)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
