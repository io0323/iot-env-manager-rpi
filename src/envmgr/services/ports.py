"""service と DB のあいだの Protocol。単体テストではインメモリ実装に替える（詳細設計 第2章）。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.domain.access import Role
from envmgr.domain.outages import Outage
from envmgr.domain.stats import Resolution, Summary
from envmgr.services.records import (
    ActuatorRecord,
    BucketPoint,
    ClockSkewRecord,
    DbStatus,
    DeviceRecord,
    EventRecord,
    RawPoint,
    ReadingRecord,
    Record,
)

__all__ = ["BatchStore", "DbOp", "RecordSink", "Repository"]

type DbOp[T] = Callable[[AsyncConnection], Awaitable[T]]
"""DbWriter.submit に渡す書き込み。1つのトランザクションの中で呼ばれる。"""


class RecordSink(Protocol):
    """Ingestor が記録を渡す先（DbWriter）。待たずに積む。"""

    def put(self, records: Sequence[Record]) -> None: ...


class BatchStore(Protocol):
    """DbWriter が使う書き込みの口。"""

    async def write_batch(self, records: Sequence[Record]) -> int:
        """1トランザクションで書く。主キーが重なって捨てた計測値の件数を返す。"""
        ...

    async def transaction[T](self, op: DbOp[T]) -> T: ...


class Repository(Protocol):
    """参照。期間はすべて [start, end)。"""

    async def status(self) -> DbStatus: ...

    async def devices(self) -> list[DeviceRecord]: ...

    async def latest_readings(self) -> list[ReadingRecord]: ...

    async def latest_actuators(self) -> list[ActuatorRecord]: ...

    async def raw_points(
        self, device_id: str, channel: str, start: datetime, end: datetime
    ) -> list[RawPoint]: ...

    async def bucket_points(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> list[BucketPoint]: ...

    async def summarize(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> Summary: ...

    async def events(
        self,
        *,
        device_id: str | None = None,
        severity: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        before: tuple[datetime, str] | None = None,
        limit: int,
    ) -> list[EventRecord]:
        """新しい順（ts、msg_id の降順）。before は前のページの最後の (ts, msg_id)。"""
        ...

    async def last_clock_skews(self) -> list[ClockSkewRecord]:
        """機器ごとの最後の記録（device_id の順）。"""
        ...

    async def upstream_outages(
        self, start: datetime, end: datetime, device_id: str | None = None
    ) -> list[Outage]: ...

    async def token_role(self, token_hash: str) -> Role | None: ...
