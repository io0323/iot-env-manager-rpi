"""service と DB のあいだの Protocol。単体テストではインメモリ実装に替える（詳細設計 第2章）。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.domain.access import Identity, Role
from envmgr.domain.holds import EndReason, HoldStatus
from envmgr.domain.notify_rules import Channel
from envmgr.domain.outages import Outage
from envmgr.domain.reports import ReportKind
from envmgr.domain.requests import RequestStatus
from envmgr.domain.schedules import Action, Definition, RunDetail, RunResult
from envmgr.domain.stats import Resolution, Summary
from envmgr.domain.thresholds import Exceeded, ExceedResolution, Threshold
from envmgr.services.records import (
    ActuatorRecord,
    BucketPoint,
    ClockSkewRecord,
    DbStatus,
    DeviceRecord,
    DroppedTotal,
    EventRecord,
    HoldRecord,
    NotificationRecord,
    RawPoint,
    ReadingRecord,
    Record,
    ReportRecord,
    RequestRecord,
    ScheduleRecord,
    ScheduleRunRecord,
    TokenRecord,
    UserRecord,
)

__all__ = [
    "BatchStore",
    "DbOp",
    "NotificationStore",
    "OperationStore",
    "RecordSink",
    "ReportStore",
    "Repository",
    "ScheduleStore",
    "SendError",
    "Sender",
    "TokenStore",
]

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

    async def exceeded(
        self,
        device_id: str,
        channel: str,
        start: datetime,
        end: datetime,
        resolution: ExceedResolution,
        threshold: Threshold,
    ) -> Exceeded:
        """区間の平均がしきい値を超えた分数。値のない（fault だけの）区間は数えない。"""
        ...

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

    async def dropped_totals(
        self, start: datetime, end: datetime, device_id: str | None = None
    ) -> list[DroppedTotal]:
        """DATA_DROPPED の count を発行元・source ごとに足す（発行元、source の順）。"""
        ...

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

    async def schedules(self) -> list[ScheduleRecord]:
        """id の順。"""
        ...

    async def schedule(self, schedule_id: int) -> ScheduleRecord | None: ...

    async def schedule_runs(
        self, schedule_id: int, *, before: tuple[datetime, int] | None = None, limit: int
    ) -> list[ScheduleRunRecord]:
        """新しい順（planned_at、id の降順）。"""
        ...

    async def open_schedule_runs(self) -> list[ScheduleRunRecord]:
        """終わっていない window の実行。"""
        ...

    async def last_covered(self) -> dict[int, datetime]:
        """スケジュールごとの、記録のある回がいつまでを占めたか。この時刻までに始まる予定は見ない。

        pulse と見送った予定は予定時刻、window は終えた時刻（終わりの予定時刻まで）。
        """
        ...

    async def notifications(
        self, *, before: tuple[datetime, int] | None = None, limit: int
    ) -> list[NotificationRecord]:
        """新しい順（created_at、id の降順）。"""
        ...

    async def last_notifications(self) -> list[NotificationRecord]:
        """dedupe_key・送り先ごとの、最後の異常の通知と最後の復旧の通知。"""
        ...

    async def pending_notifications(self) -> list[NotificationRecord]: ...

    async def reports(
        self, *, before: tuple[datetime, int] | None = None, limit: int
    ) -> list[ReportRecord]:
        """新しい順（period_end、id の降順）。"""
        ...

    async def report(self, report_id: int) -> ReportRecord | None: ...

    async def reports_created_before(self, limit: datetime) -> list[ReportRecord]: ...

    async def tokens(self) -> list[TokenRecord]:
        """発行した順。"""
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


class SendError(RuntimeError):
    """通知を送れなかった。文言には秘密（Webhook の URL など）を入れない。"""


class Sender(Protocol):
    """通知の送り先1つ。送れなければ例外を送出する。"""

    @property
    def channel(self) -> Channel: ...

    async def send(self, title: str, body: str) -> None: ...


class NotificationStore(Protocol):
    """通知の書き込み（DbWriter.submit を通す）。"""

    async def add_notifications(self, records: Sequence[NotificationRecord]) -> list[int]:
        """1トランザクションで足し、id を同じ順で返す。"""
        ...

    async def save_notification(self, record: NotificationRecord) -> None:
        """status・attempts・sent_at を書き換える。"""
        ...


class ReportStore(Protocol):
    async def save_report(
        self,
        *,
        kind: ReportKind,
        period_start: datetime,
        period_end: datetime,
        path: str,
        created_at: datetime,
    ) -> ReportRecord:
        """同じ種類・期間の行があれば置き換える（id は変えない）。"""
        ...


class TokenStore(Protocol):
    async def add_token(self, name: str, role: Role, token_hash: str, at: datetime) -> None: ...

    async def delete_token(self, token_id: int) -> None: ...


class ScheduleStore(Protocol):
    """スケジュールの書き込み。実装は DbWriter.submit を通し、呼んだ順に書く。"""

    async def add_schedule(self, definition: Definition, at: datetime) -> ScheduleRecord: ...

    async def save_schedule(self, record: ScheduleRecord) -> None: ...

    async def delete_schedule(self, schedule_id: int) -> None:
        """定義だけを消す。実行の履歴は保持期間まで残す。"""
        ...

    async def add_run(
        self,
        *,
        schedule_id: int,
        planned_at: datetime,
        action: Action,
        result: RunResult,
        request_id: str | None = None,
        detail: RunDetail | None = None,
        ends_at: datetime | None = None,
    ) -> ScheduleRunRecord | None:
        """予定1回の行を作る。(schedule_id, planned_at) の行がもうあれば None（実行済み）。"""
        ...

    async def set_run_result(
        self, run_id: int, result: RunResult, detail: RunDetail | None
    ) -> None: ...

    async def skip_run(self, run_id: int, detail: RunDetail, at: datetime) -> None:
        """見送る：request_id を消し、終わったことにする。"""
        ...

    async def end_run(self, run_id: int, at: datetime) -> None: ...

    async def add_renewal(self, run_id: int, planned_at: datetime, request_id: str) -> bool:
        """送り直しの行を作る。もうあれば偽。"""
        ...

    async def set_renewal_result(
        self, run_id: int, planned_at: datetime, result: RunResult
    ) -> None: ...

    async def fail_unfinished_runs(self) -> None:
        """前回の起動で結果を待っていた実行と送り直しを failed（restarted）にする。"""
        ...
