"""役割と API トークン（詳細設計 第8章「認証と権限」）。DB には SHA-256 のハッシュだけを置く。"""

from __future__ import annotations

import hashlib
from typing import Final, Literal, get_args

__all__ = ["ROLES", "Role", "allows", "as_role", "hash_token"]

Role = Literal["viewer", "operator", "admin"]
ROLES: Final[tuple[Role, ...]] = get_args(Role)
"""弱い順。後ろの役割は前の役割の権限を含む。"""


def as_role(value: str) -> Role:
    if value not in ROLES:
        raise ValueError(f"知らない役割: {value!r}")
    return value


def allows(role: Role, required: Role) -> bool:
    return ROLES.index(role) >= ROLES.index(required)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
