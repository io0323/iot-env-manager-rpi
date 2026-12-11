"""時刻の変換（DB は UTC の Unix ミリ秒の整数、アプリは UTC の aware datetime）。

変換はこのモジュールだけで行う（詳細設計 第5章）。浮動小数を経由せず、ミリ秒未満は切り捨てる。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import overload

from iotspec.clock import ensure_utc

__all__ = ["from_ms", "to_ms"]

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MS = timedelta(milliseconds=1)


@overload
def to_ms(value: datetime) -> int: ...
@overload
def to_ms(value: None) -> None: ...
def to_ms(value: datetime | None) -> int | None:
    return None if value is None else (ensure_utc(value) - _EPOCH) // _MS


@overload
def from_ms(value: int) -> datetime: ...
@overload
def from_ms(value: None) -> None: ...
def from_ms(value: int | None) -> datetime | None:
    return None if value is None else _EPOCH + value * _MS
