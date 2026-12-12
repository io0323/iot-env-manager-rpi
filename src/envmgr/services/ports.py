"""service と DB のあいだの Protocol。単体テストではインメモリ実装に替える（詳細設計 第2章）。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.domain.access import Identity
from envmgr.domain.holds import EndReason, HoldStatus
from envmgr.domain.outages import Outage
from envmgr.domain.requests import RequestStatus
from envmgr.domain.stats import Resolution, Summary
from envmgr.services.records import (
    ActuatorRecord,
    BucketPoint,
    ClockSkewRecord,
    DbStatus,
    DeviceRecord,
    EventRecord,
    HoldRecord,
    RawPoint,
    ReadingRecord,
    Record,
    RequestRecord,
    UserRecord,
)

__all__ = ["BatchStore", "DbOp", "OperationStore", "RecordSink", "Repository"]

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
        exclude_codes: Sequence[str] = (),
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

    async def request(self, request_id: str) -> RequestRecord | None: ...

    async def requests(
        self, *, before: tuple[datetime, str] | None = None, limit: int
    ) -> list[RequestRecord]:
        """新しい順（created_at、request_id の降順）。"""
        ...

    async def hold(self, hold_id: int) -> HoldRecord | None: ...

    async def holds(
        self,
        *,
        status: HoldStatus | None = None,
        before: tuple[datetime, int] | None = None,
        limit: int,
    ) -> list[HoldRecord]:
        """新しい順（started_at、id の降順）。"""
        ...

    async def token(self, token_hash: str) -> Identity | None: ...

    async def user(self, name: str) -> UserRecord | None: ...


class OperationStore(Protocol):
    """要求・保持の書き込み。実装は DbWriter.submit を通し、呼んだ順に書く。"""

    async def add_request(self, record: RequestRecord) -> None: ...

    async def save_request(self, record: RequestRecord) -> None:
        """送信と結果の列を書く（late_status は note_late_result だけが書く）。"""
        ...

    async def note_late_result(self, request_id: str, status: RequestStatus) -> None:
        """作品04が自分で failed にした要求なら late_status に残す。ほかの要求は変えない。"""
        ...

    async def fail_unfinished_requests(self, now: datetime) -> int:
        """前回の起動で pending・accepted のまま残った要求を failed（restarted）にする。"""
        ...

    async def add_hold(
        self,
        *,
        target: str,
        actuator_id: str,
        level: int,
        lease_s: int,
        started_at: datetime,
        until: datetime,
        created_by: str,
    ) -> HoldRecord: ...

    async def end_hold(self, hold_id: int, reason: EndReason, at: datetime) -> None: ...

    async def end_active_holds(self, at: datetime) -> int:
        """前回の起動で active のまま残った保持を ended（restarted）にする。"""
        ...
