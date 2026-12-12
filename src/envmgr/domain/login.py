"""ログインの試行の制限（詳細設計 第8章）：同じユーザー名で5回続けて失敗したら15分拒否する。"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta

from envmgr.constants import LOGIN_LOCK_S, LOGIN_MAX_FAILURES, LOGIN_TRACKED_NAMES_MAX

__all__ = ["LoginThrottle"]


@dataclass
class _Failures:
    count: int = 0
    locked_until: datetime | None = None


class LoginThrottle:
    """メモリ上で数える（再起動で消える）。ユーザーがいるかどうかは区別しない。"""

    def __init__(self, capacity: int = LOGIN_TRACKED_NAMES_MAX) -> None:
        self._capacity = capacity
        self._names: OrderedDict[str, _Failures] = OrderedDict()

    def locked_for(self, name: str, now: datetime) -> timedelta | None:
        """拒否しているなら、解けるまでの時間。"""
        entry = self._names.get(name)
        if entry is None or entry.locked_until is None:
            return None
        if now >= entry.locked_until:
            del self._names[name]
            return None
        return entry.locked_until - now

    def begin(self, name: str, now: datetime) -> None:
        """照合の前に1回の失敗として数える（同時に送られた試行も数えるため）。成功なら success。"""
        entry = self._names.setdefault(name, _Failures())
        self._names.move_to_end(name)
        entry.count += 1
        if entry.count >= LOGIN_MAX_FAILURES:
            entry.locked_until = now + timedelta(seconds=LOGIN_LOCK_S)
        while len(self._names) > self._capacity:
            self._names.popitem(last=False)

    def success(self, name: str) -> None:
        self._names.pop(name, None)
