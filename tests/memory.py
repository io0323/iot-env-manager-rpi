"""インメモリの repository（単体テスト用）。

Repository・BatchStore・OperationStore・ScheduleStore を満たす。
SQLite の実装と同じ振る舞いをすることは tests/db/test_repository.py で両方に同じテストを掛けて
確かめる。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import cast

from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.constants import DATA_DROPPED
from envmgr.domain.access import Identity, Role
from envmgr.domain.holds import EndReason, HoldStatus
from envmgr.domain.outages import UPSTREAM_LOST, UPSTREAM_RESTORED, Outage, group_outages
from envmgr.domain.reports import ReportKind
from envmgr.domain.requests import GATEWAY_TIMEOUT, RequestStatus
from envmgr.domain.schedules import Action, Definition, RunDetail, RunResult
from envmgr.domain.stats import Resolution, Summary
from envmgr.domain.thresholds import BUCKET_MINUTES, Exceeded, ExceedResolution, Threshold
from envmgr.services.ports import DbOp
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


class MemoryRepository:
    def __init__(self) -> None:
        self.readings: dict[tuple[str, str, datetime], ReadingRecord] = {}
        self.latest: dict[tuple[str, str], ReadingRecord] = {}
        self.actuators: dict[tuple[str, str], ActuatorRecord] = {}
        self.device_rows: dict[str, DeviceRecord] = {}
        self.event_rows: dict[str, EventRecord] = {}
        self.skews: list[ClockSkewRecord] = []
        self.buckets: dict[tuple[Resolution, str, str, datetime], Summary] = {}
        self.identities: dict[str, Identity] = {}
        self.users: dict[str, UserRecord] = {}
        self.requests_by_id: dict[str, RequestRecord] = {}
        self.holds_by_id: dict[int, HoldRecord] = {}
        self.schedules_by_id: dict[int, ScheduleRecord] = {}
        self.last_schedule_id = 0
        self.runs_by_id: dict[int, ScheduleRunRecord] = {}
        self.renewals: dict[tuple[int, datetime], tuple[str, RunResult]] = {}
        """(run_id, planned_at) → (request_id, result)。"""
        self.notifications_by_id: dict[int, NotificationRecord] = {}
        self.reports_by_id: dict[int, ReportRecord] = {}
        self.token_rows: dict[int, tuple[TokenRecord, str]] = {}
        self.batches: list[list[Record]] = []
        """write_batch に成功した呼び出しの中身。"""
        self.failures: list[Exception] = []
        """次の呼び出しから順に送出する例外。"""

    # ------------------------------------------------------------ BatchStore

    def _fail_if_told(self) -> None:
        if self.failures:
            raise self.failures.pop(0)

    async def transaction[T](self, op: DbOp[T]) -> T:
        self._fail_if_told()
        return await op(cast(AsyncConnection, None))

    async def write_batch(self, records: Sequence[Record]) -> int:
        self._fail_if_told()
        self.batches.append(list(records))
        duplicates = 0
        for r in records:
            if isinstance(r, ReadingRecord):
                key = (r.device_id, r.channel, r.ts)
                if key in self.readings:
                    duplicates += 1
                else:
                    self.readings[key] = replace(r, late=False)
                if not r.late:
                    self.latest[r.device_id, r.channel] = replace(r, orig_ts=None)
            elif isinstance(r, ActuatorRecord):
                self.actuators[r.device_id, r.actuator_id] = r
            elif isinstance(r, EventRecord):
                self.event_rows.setdefault(r.msg_id, r)
            elif isinstance(r, DeviceRecord):
                self.device_rows[r.device_id] = r
            else:
                self.skews.append(r)
        for r in records:
            if isinstance(r, ReadingRecord | ActuatorRecord | EventRecord):
                row = self.device_rows.setdefault(r.device_id, DeviceRecord(r.device_id))
                seen = max(r.received_at, row.last_seen_at or r.received_at)
                self.device_rows[r.device_id] = replace(row, last_seen_at=seen)
        return duplicates

    # ------------------------------------------------------------ Repository

    async def status(self) -> DbStatus:
        return DbStatus(ok=True, revision="memory")

    async def devices(self) -> list[DeviceRecord]:
        return [self.device_rows[k] for k in sorted(self.device_rows)]

    async def latest_readings(self) -> list[ReadingRecord]:
        return [self.latest[k] for k in sorted(self.latest)]

    async def latest_actuators(self) -> list[ActuatorRecord]:
        return [self.actuators[k] for k in sorted(self.actuators)]

    def _raw(
        self, device_id: str, channel: str, start: datetime, end: datetime
    ) -> list[ReadingRecord]:
        return [
            r
            for (d, c, ts), r in sorted(self.readings.items())
            if (d, c) == (device_id, channel) and start <= ts < end
        ]

    def _buckets(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> list[tuple[datetime, Summary]]:
        return [
            (ts, s)
            for (r, d, c, ts), s in sorted(self.buckets.items())
            if (r, d, c) == (resolution, device_id, channel) and start <= ts < end
        ]

    async def raw_points(
        self, device_id: str, channel: str, start: datetime, end: datetime
    ) -> list[RawPoint]:
        return [
            RawPoint(r.ts, r.value, r.quality, r.orig_ts)
            for r in self._raw(device_id, channel, start, end)
        ]

    async def bucket_points(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> list[BucketPoint]:
        return [
            BucketPoint(ts, s.count, s.sum, s.min, s.max, s.fault_count)
            for ts, s in self._buckets(device_id, channel, start, end, resolution)
        ]

    async def summarize(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> Summary:
        if resolution == "raw":
            rows = self._raw(device_id, channel, start, end)
            parts = [
                Summary(fault_count=1)
                if r.quality == "fault"
                else Summary(1, r.value, r.value**2, r.value, r.value)
                for r in rows
            ]
        else:
            parts = [s for _, s in self._buckets(device_id, channel, start, end, resolution)]
        return Summary(
            count=sum(p.count for p in parts),
            sum=sum(p.sum for p in parts),
            sumsq=sum(p.sumsq for p in parts),
            min=min((p.min for p in parts if p.min is not None), default=None),
            max=max((p.max for p in parts if p.max is not None), default=None),
            fault_count=sum(p.fault_count for p in parts),
        )

    async def exceeded(
        self,
        device_id: str,
        channel: str,
        start: datetime,
        end: datetime,
        resolution: ExceedResolution,
        threshold: Threshold,
    ) -> Exceeded:
        rows = self._buckets(device_id, channel, start, end, resolution)
        means = [s.mean for _, s in rows if s.mean is not None]
        high, low, minutes = threshold.high, threshold.low, BUCKET_MINUTES[resolution]
        return Exceeded(
            None if high is None else minutes * sum(m > high for m in means),
            None if low is None else minutes * sum(m < low for m in means),
        )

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
        rows = sorted(self.event_rows.values(), key=lambda e: (e.ts, e.msg_id), reverse=True)
        return [
            e
            for e in rows
            if (device_id is None or e.device_id == device_id)
            and (severity is None or e.severity == severity)
            and (start is None or e.ts >= start)
            and (end is None or e.ts < end)
            and e.code not in exclude_codes
            and (before is None or (e.ts, e.msg_id) < before)
        ][:limit]

    async def last_clock_skews(self) -> list[ClockSkewRecord]:
        last = {s.device_id: s for s in self.skews}
        return [last[k] for k in sorted(last)]

    async def upstream_outages(
        self, start: datetime, end: datetime, device_id: str | None = None
    ) -> list[Outage]:
        rows = sorted(self.event_rows.values(), key=lambda e: (e.ts, e.received_at, e.seq))
        return group_outages(
            (e.device_id, e.code, e.ts)
            for e in rows
            if e.code in (UPSTREAM_LOST, UPSTREAM_RESTORED)
            and start <= e.ts < end
            and device_id in (None, e.device_id)
        )

    async def dropped_totals(
        self, start: datetime, end: datetime, device_id: str | None = None
    ) -> list[DroppedTotal]:
        totals: dict[tuple[str, str], DroppedTotal] = {}
        for e in self.event_rows.values():
            source, count = (e.detail or {}).get("source"), (e.detail or {}).get("count")
            if e.code != DATA_DROPPED or not start <= e.ts < end:
                continue
            if device_id not in (None, e.device_id):
                continue
            if not isinstance(source, str) or not isinstance(count, int):
                continue
            key = (e.device_id, source)
            old = totals.get(key, DroppedTotal(*key, 0, e.ts))
            totals[key] = DroppedTotal(*key, old.count + count, max(old.last_at, e.ts))
        return [totals[key] for key in sorted(totals)]

    async def request(self, request_id: str) -> RequestRecord | None:
        return self.requests_by_id.get(request_id)

    async def requests(
        self, *, before: tuple[datetime, str] | None = None, limit: int
    ) -> list[RequestRecord]:
        rows = sorted(
            self.requests_by_id.values(), key=lambda r: (r.created_at, r.request_id), reverse=True
        )
        return [r for r in rows if before is None or (r.created_at, r.request_id) < before][:limit]

    async def hold(self, hold_id: int) -> HoldRecord | None:
        return self.holds_by_id.get(hold_id)

    async def holds(
        self,
        *,
        status: HoldStatus | None = None,
        before: tuple[datetime, int] | None = None,
        limit: int,
    ) -> list[HoldRecord]:
        rows = sorted(self.holds_by_id.values(), key=lambda h: (h.started_at, h.id), reverse=True)
        return [
            h
            for h in rows
            if status in (None, h.status) and (before is None or (h.started_at, h.id) < before)
        ][:limit]

    async def schedules(self) -> list[ScheduleRecord]:
        return [self.schedules_by_id[k] for k in sorted(self.schedules_by_id)]

    async def schedule(self, schedule_id: int) -> ScheduleRecord | None:
        return self.schedules_by_id.get(schedule_id)

    async def schedule_runs(
        self, schedule_id: int, *, before: tuple[datetime, int] | None = None, limit: int
    ) -> list[ScheduleRunRecord]:
        def counted(run: ScheduleRunRecord) -> ScheduleRunRecord:
            results = [r for (run_id, _), (_, r) in self.renewals.items() if run_id == run.id]
            failed = sum(r in ("failed", "rejected") for r in results)
            return replace(run, renewals=len(results), renewals_failed=failed)

        rows = sorted(self.runs_by_id.values(), key=lambda r: (r.planned_at, r.id), reverse=True)
        return [
            counted(r)
            for r in rows
            if r.schedule_id == schedule_id and (before is None or (r.planned_at, r.id) < before)
        ][:limit]

    async def open_schedule_runs(self) -> list[ScheduleRunRecord]:
        rows = [r for r in self.runs_by_id.values() if r.ends_at and r.ended_at is None]
        return sorted(rows, key=lambda r: (r.planned_at, r.id))

    async def last_covered(self) -> dict[int, datetime]:
        def covered(r: ScheduleRunRecord) -> datetime:
            if r.ends_at is None:
                return r.planned_at
            return min(r.ends_at, r.ended_at or r.ends_at)

        rows = sorted(self.runs_by_id.values(), key=covered)
        return {r.schedule_id: covered(r) for r in rows}

    async def notifications(
        self, *, before: tuple[datetime, int] | None = None, limit: int
    ) -> list[NotificationRecord]:
        rows = [((r.created_at, r.id or 0), r) for r in self.notifications_by_id.values()]
        rows.sort(key=lambda row: row[0], reverse=True)
        return [r for key, r in rows if before is None or key < before][:limit]

    async def last_notifications(self) -> list[NotificationRecord]:
        last = {
            (r.dedupe_key, r.channel, r.kind): r
            for r in self.notifications_by_id.values()
            if r.kind in ("alert", "recovery")
        }
        return sorted(last.values(), key=lambda r: r.id or 0)

    async def pending_notifications(self) -> list[NotificationRecord]:
        return [r for r in self.notifications_by_id.values() if r.status == "pending"]

    async def reports(
        self, *, before: tuple[datetime, int] | None = None, limit: int
    ) -> list[ReportRecord]:
        rows = sorted(self.reports_by_id.values(), key=lambda r: (r.period_end, r.id), reverse=True)
        return [r for r in rows if before is None or (r.period_end, r.id) < before][:limit]

    async def report(self, report_id: int) -> ReportRecord | None:
        return self.reports_by_id.get(report_id)

    async def reports_created_before(self, limit: datetime) -> list[ReportRecord]:
        return [r for r in self.reports_by_id.values() if r.created_at < limit]

    async def tokens(self) -> list[TokenRecord]:
        return [record for record, _ in self.token_rows.values()]

    async def token(self, token_hash: str) -> Identity | None:
        return self.identities.get(token_hash)

    async def user(self, name: str) -> UserRecord | None:
        return self.users.get(name)

    # ------------------------------------------------------------ OperationStore

    async def add_request(self, record: RequestRecord) -> None:
        self._fail_if_told()
        assert record.request_id not in self.requests_by_id
        self.requests_by_id[record.request_id] = record

    async def save_request(self, record: RequestRecord) -> None:
        late = self.requests_by_id[record.request_id].late_status
        self.requests_by_id[record.request_id] = replace(record, late_status=late)

    async def note_late_result(self, request_id: str, status: RequestStatus) -> None:
        row = self.requests_by_id.get(request_id)
        if row is not None and row.status == "failed" and row.detail is not None:
            self.requests_by_id[request_id] = replace(row, late_status=status)

    async def fail_unfinished_requests(self, now: datetime) -> int:
        rows = [r for r in self.requests_by_id.values() if r.status in ("pending", "accepted")]
        for r in rows:
            self.requests_by_id[r.request_id] = replace(
                r, status="failed", reason=GATEWAY_TIMEOUT, detail="restarted", finished_at=now
            )
        return len(rows)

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
    ) -> HoldRecord:
        hold_id = len(self.holds_by_id) + 1
        hold = HoldRecord(
            hold_id, target, actuator_id, level, lease_s, started_at, until, created_by
        )
        self.holds_by_id[hold_id] = hold
        return hold

    async def end_hold(self, hold_id: int, reason: EndReason, at: datetime) -> None:
        hold = self.holds_by_id[hold_id]
        if hold.status == "active":
            self.holds_by_id[hold_id] = replace(
                hold, status="ended", end_reason=reason, ended_at=at
            )

    async def end_active_holds(self, at: datetime) -> int:
        active = [h.id for h in self.holds_by_id.values() if h.status == "active"]
        for hold_id in active:
            await self.end_hold(hold_id, "restarted", at)
        return len(active)

    # ------------------------------------------------------------ ScheduleStore

    async def add_schedule(self, definition: Definition, at: datetime) -> ScheduleRecord:
        self._fail_if_told()
        self.last_schedule_id += 1  # 消した ID は使い回さない
        record = ScheduleRecord(self.last_schedule_id, definition, at)
        self.schedules_by_id[record.id] = record
        return record

    async def save_schedule(self, record: ScheduleRecord) -> None:
        self.schedules_by_id[record.id] = record

    async def delete_schedule(self, schedule_id: int) -> None:
        del self.schedules_by_id[schedule_id]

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
        self._fail_if_told()
        keys = {(r.schedule_id, r.planned_at) for r in self.runs_by_id.values()}
        if (schedule_id, planned_at) in keys:
            return None
        run = ScheduleRunRecord(
            len(self.runs_by_id) + 1,
            schedule_id,
            planned_at,
            action,
            result,
            request_id,
            detail,
            ends_at,
        )
        self.runs_by_id[run.id] = run
        return run

    async def set_run_result(
        self, run_id: int, result: RunResult, detail: RunDetail | None
    ) -> None:
        self.runs_by_id[run_id] = replace(self.runs_by_id[run_id], result=result, detail=detail)

    async def skip_run(self, run_id: int, detail: RunDetail, at: datetime) -> None:
        self.runs_by_id[run_id] = replace(
            self.runs_by_id[run_id], result="skipped", detail=detail, request_id=None, ended_at=at
        )

    async def end_run(self, run_id: int, at: datetime) -> None:
        self.runs_by_id[run_id] = replace(self.runs_by_id[run_id], ended_at=at)

    async def add_renewal(self, run_id: int, planned_at: datetime, request_id: str) -> bool:
        if (run_id, planned_at) in self.renewals:
            return False
        self.renewals[run_id, planned_at] = (request_id, "sent")
        return True

    async def set_renewal_result(
        self, run_id: int, planned_at: datetime, result: RunResult
    ) -> None:
        request_id, _ = self.renewals[run_id, planned_at]
        self.renewals[run_id, planned_at] = (request_id, result)

    async def fail_unfinished_runs(self) -> None:
        for run in list(self.runs_by_id.values()):
            if run.result == "sent":
                await self.set_run_result(run.id, "failed", "restarted")
        for key, (request_id, result) in list(self.renewals.items()):
            if result == "sent":
                self.renewals[key] = (request_id, "failed")

    # ------------------------------------------------------------ 通知・レポート・トークン

    async def add_notifications(self, records: Sequence[NotificationRecord]) -> list[int]:
        self._fail_if_told()
        ids = []
        for r in records:
            id_ = len(self.notifications_by_id) + 1
            self.notifications_by_id[id_] = replace(r, id=id_)
            ids.append(id_)
        return ids

    async def save_notification(self, record: NotificationRecord) -> None:
        self._fail_if_told()
        assert record.id in self.notifications_by_id
        self.notifications_by_id[record.id] = record

    async def save_report(
        self,
        *,
        kind: ReportKind,
        period_start: datetime,
        period_end: datetime,
        path: str,
        created_at: datetime,
    ) -> ReportRecord:
        key = (kind, period_start)
        same = [r.id for r in self.reports_by_id.values() if (r.kind, r.period_start) == key]
        id_ = same[0] if same else len(self.reports_by_id) + 1
        record = ReportRecord(id_, kind, period_start, period_end, path, created_at)
        self.reports_by_id[id_] = record
        return record

    async def add_token(self, name: str, role: Role, token_hash: str, at: datetime) -> None:
        id_ = max(self.token_rows, default=0) + 1
        self.token_rows[id_] = (TokenRecord(id_, name, role, at), token_hash)
        self.identities[token_hash] = Identity("token", name, role)

    async def delete_token(self, token_id: int) -> None:
        row = self.token_rows.pop(token_id, None)
        if row is not None:
            del self.identities[row[1]]
