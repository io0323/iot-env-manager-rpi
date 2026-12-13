"""ScheduleLoop：スケジュールの発火と window の送り直し（詳細設計 第7章）。

- 次の予定時刻は CronTrigger で計算し（domain/schedules.py）、いちばん近い予定まで Ticker が待つ
- 発火は schedule_runs への挿入が先。一意制約で入らなければ、実行済みとして何もしない
- request_id は (schedule_id, planned_at) から決定的に作る。planned_at は計算した予定時刻で、
  現在時刻からは作らない。送信・再送・期限は RequestTracker
- window の送り直しは S + k×20秒。終わりの時刻 E に release を送る
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Any, cast

from iotspec.clock import Clock

from envmgr.constants import (
    MISSED_WINDOW_DAYS,
    RETENTION_SCHEDULE_RUNS_DAYS,
    SCHEDULE_LEASE_S,
)
from envmgr.domain.holds import due_renewal, next_wake
from envmgr.domain.schedules import (
    RENEW_EVERY,
    Action,
    Condition,
    Definition,
    Occurrence,
    RunResult,
    current_window,
    is_missed,
    next_grid,
    next_occurrence,
)
from envmgr.services.ports import Repository, ScheduleStore
from envmgr.services.records import RequestRecord, ScheduleRecord, ScheduleRunRecord
from envmgr.services.registry import DeviceRegistry
from envmgr.services.requests import Command, NotAcceptingError, RequestTracker, ScheduleRef
from envmgr.services.ticker import Ticker

__all__ = ["ScheduleLoop"]

logger = logging.getLogger(__name__)

_LEASE = timedelta(seconds=SCHEDULE_LEASE_S)


@dataclass
class _Entry:
    record: ScheduleRecord
    after: datetime
    """この時刻より後に始まる予定を待つ。"""


@dataclass
class _Window:
    """続いている window の実行。内容は始めたときのもので、編集しても変わらない。"""

    run_id: int
    schedule_id: int
    start: datetime
    end: datetime
    action: Action
    last: int = 0
    """最後に送った送り直しの番号 k。"""


class ScheduleLoop:
    def __init__(
        self,
        store: ScheduleStore,
        repository: Repository,
        tracker: RequestTracker,
        registry: DeviceRegistry,
        clock: Clock,
        timezone: tzinfo,
    ) -> None:
        self._store = store
        self._repository = repository
        self._tracker = tracker
        self._registry = registry
        self._clock = clock
        self._zone = timezone
        self._entries: dict[int, _Entry] = {}
        self._windows: dict[int, _Window] = {}
        """schedule_id → 続いている window。"""
        self._waiting: dict[str, tuple[int, datetime | None]] = {}
        """結果を待つ request_id → (run_id, 送り直しの planned_at。k=0 なら None)。"""
        self._lock = asyncio.Lock()
        """定義の変更と発火を1つずつ行う。"""
        self._saves: set[asyncio.Task[None]] = set()
        self._ticker = Ticker("schedule-loop", clock, self.tick)
        tracker.add_listener(self._on_request_finished)

    # ------------------------------------------------------------ 参照

    def next_at(self, schedule_id: int) -> datetime | None:
        """次の予定時刻。無効なら None。"""
        entry = self._entries.get(schedule_id)
        if entry is None or not entry.record.definition.enabled:
            return None
        return self._next(entry).start

    def running_until(self, schedule_id: int) -> datetime | None:
        """続いている window の終わりの時刻。"""
        window = self._windows.get(schedule_id)
        return None if window is None else window.end

    def _next(self, entry: _Entry) -> Occurrence:
        return next_occurrence(entry.record.definition.trigger, entry.after, self._zone)

    # ------------------------------------------------------------ 定義の変更

    def _check(self, definition: Definition) -> None:
        """送る request が Schema に適合するか。適合しなければ RequestInvalidError。"""
        if not self._tracker.accepting:
            raise NotAcceptingError("停止中")
        self._tracker.validate(_set_command(definition.action))

    async def create(self, definition: Definition) -> ScheduleRecord:
        async with self._lock:
            self._check(definition)
            now = self._clock.now()
            record = await self._store.add_schedule(definition, now)
            self._entries[record.id] = _Entry(record, now)
            self._ticker.wake()
            return record

    async def update(self, schedule_id: int, definition: Definition) -> ScheduleRecord | None:
        """置き換える。続いている window は、無効にしたら止め、編集だけなら元の内容で続ける。"""
        async with self._lock:
            self._check(definition)
            entry = self._entries.get(schedule_id)
            if entry is None:
                return None
            now = self._clock.now()
            record = ScheduleRecord(schedule_id, definition, now)
            await self._store.save_schedule(record)
            entry.record = record
            entry.after = max(entry.after, now)
            window = self._windows.get(schedule_id)
            if window is not None:
                if definition.enabled:
                    # その回が終わるまでは元の内容。同じ時刻の予定は request_id も重なる（OQ-17）
                    entry.after = max(entry.after, window.end)
                else:
                    entry.after = max(entry.after, await self._cut(window, now))
            self._ticker.wake()
            return record

    async def delete(self, schedule_id: int) -> bool:
        async with self._lock:
            if not self._tracker.accepting:
                raise NotAcceptingError("停止中")
            if schedule_id not in self._entries:
                return False
            await self._store.delete_schedule(schedule_id)
            del self._entries[schedule_id]
            window = self._windows.get(schedule_id)
            if window is not None:
                await self._cut(window, self._clock.now())
            return True

    # ------------------------------------------------------------ 発火

    async def fire(self, schedule_id: int, planned_at: datetime) -> ScheduleRunRecord | None:
        """予定1回を実行する。実行済み（同じ予定の行がある）なら None。"""
        definition = self._entries[schedule_id].record.definition
        ends_at = None
        if definition.trigger.end is not None:
            found = current_window(definition.trigger, planned_at, self._zone)
            assert found is not None
            ends_at = found.end
        ref = ScheduleRef(schedule_id, planned_at)
        run = await self._store.add_run(
            schedule_id=schedule_id,
            planned_at=planned_at,
            action=definition.action,
            result="sent",
            request_id=ref.request_id,
            ends_at=ends_at,
        )
        if run is None:
            logger.info("実行済みの予定: schedule=%d planned_at=%s", schedule_id, planned_at)
            return None
        # どれか1つで見送る。判定できない条件は成立しないものとして扱う（OQ-16）
        if any(self._is_met(c) for c in definition.skip_if):
            await self._store.skip_run(run.id, "skip_if", self._clock.now())
            logger.info("予定を見送った（skip_if）: schedule=%d %s", schedule_id, planned_at)
            return run
        if ends_at is not None:
            self._windows[schedule_id] = _Window(
                run.id, schedule_id, planned_at, ends_at, run.action
            )
        await self._send(ref, _set_command(run.action), (run.id, None))
        return run

    def _is_met(self, condition: Condition) -> bool:
        """最新値が条件に当てはまるか。stale・fault・不明なら判定できないので、当てはめない。"""
        device = self._registry.get(condition.device)
        latest = None if device is None else device.latest.get(condition.channel)
        if latest is None or latest.quality == "fault":
            return False
        if self._registry.status(condition.device) == "unknown":
            return False
        stale = self._registry.is_stale(
            condition.device, condition.channel, latest.received_at, self._clock.now()
        )
        return stale is False and condition.holds(latest.value)

    async def _send(
        self, ref: ScheduleRef, command: Command, waiting: tuple[int, datetime | None] | None
    ) -> None:
        if waiting is not None:  # 送れずにすぐ failed になることもあるので、登録の前に入れる
            self._waiting[ref.request_id] = waiting
        try:
            await self._tracker.submit(
                command, origin="schedule", created_by=f"schedule:{ref.id}", schedule=ref
            )
        except NotAcceptingError:
            # 停止と重なった。結果は次の起動で failed（restarted）になる
            logger.warning("停止中のため送らない: schedule=%d %s", ref.id, ref.planned_at)
        except Exception:
            if waiting is not None:
                self._record(ref.request_id, "failed", None)
            raise

    # ------------------------------------------------------------ window

    async def _resume(self, schedule_id: int, found: Occurrence, now: datetime) -> None:
        """区間の途中から始める。次の送り直しの時刻から送り、k=0 は送らない。"""
        assert found.end is not None
        action = self._entries[schedule_id].record.definition.action
        run = await self._store.add_run(
            schedule_id=schedule_id,
            planned_at=found.start,
            action=action,
            result="resumed",
            ends_at=found.end,
        )
        if run is not None:
            self._windows[schedule_id] = _Window(
                run.id, schedule_id, found.start, found.end, action, next_grid(found.start, now) - 1
            )

    async def _renew(self, window: _Window, now: datetime) -> None:
        """送り直しか、終わりの release。送り直しが失敗しても、次の送り直しは続ける。"""
        if now >= window.end:
            # 最後のリースが残っている間だけ release を送る。過ぎていれば、もう戻っている
            await self._finish(window, window.end, now, release=now < window.end + _LEASE)
            return
        k = due_renewal(window.start, RENEW_EVERY, window.last, window.end, now)
        if k is None:
            return
        window.last = k
        ref = ScheduleRef(window.schedule_id, window.start + k * RENEW_EVERY)
        if await self._store.add_renewal(window.run_id, ref.planned_at, ref.request_id):
            await self._send(ref, _set_command(window.action), (window.run_id, ref.planned_at))

    async def _cut(self, window: _Window, now: datetime) -> datetime:
        """無効化・削除：その場で止めて release を送る。release の planned_at を返す。

        planned_at は現在時刻から作れないので、送らなくなった次の送り直しの時刻を使う（OQ-18）。
        """
        planned_at = min(window.start + (window.last + 1) * RENEW_EVERY, window.end)
        await self._finish(window, planned_at, now, release=now < window.end + _LEASE)
        return planned_at

    async def _finish(
        self, window: _Window, planned_at: datetime, now: datetime, *, release: bool
    ) -> None:
        await self._store.end_run(window.run_id, now)
        del self._windows[window.schedule_id]
        # 応答待ちの送り直しが release のあとに届かないようにする（OQ-20）
        self._tracker.stop_resending(schedule_id=window.schedule_id)
        if release:
            command = Command(window.action.target, "release", {"id": window.action.actuator})
            await self._send(ScheduleRef(window.schedule_id, planned_at), command, None)

    # ------------------------------------------------------------ 常駐

    async def tick(self, now: datetime) -> datetime | None:
        """時刻 now にすべき発火と送り直しを行い、次に見るべき時刻を返す。"""
        async with self._lock:
            if not self._tracker.accepting:
                return None
            failures = []
            work = [self._renew(w, now) for w in self._windows.values()]
            work += [self._fire_due(i, e, now) for i, e in self._entries.items() if _enabled(e)]
            for step in work:
                try:
                    await step
                except Exception as exc:  # 1つの失敗で、ほかの予定を止めない
                    failures.append(exc)
            if failures:  # Ticker が記録し、少し待って呼び直す
                raise ExceptionGroup("スケジュールの処理に失敗した", failures)
            wakes = [self._next(e).start for e in self._entries.values() if _enabled(e)]
            wakes += [
                next_wake(w.start, RENEW_EVERY, w.last, w.end) for w in self._windows.values()
            ]
            return min(wakes, default=None)

    async def _fire_due(self, schedule_id: int, entry: _Entry, now: datetime) -> None:
        missed = await self._miss_windows(entry, now)
        while (found := self._next(entry)).start <= now:
            if found.end is None:
                if is_missed(found.start, now):
                    await self._miss(entry.record, found.start)
                    missed += 1
                else:
                    await self.fire(schedule_id, found.start)
            elif now < found.start + RENEW_EVERY:
                await self.fire(schedule_id, found.start)
            else:  # 長く止まっていた（OS のスリープなど）
                await self._resume(schedule_id, found, now)
            entry.after = found.start
        if missed:
            logger.warning("過ぎた予定 %d 件を実行しない: schedule=%d", missed, schedule_id)

    async def _miss_windows(self, entry: _Entry, now: datetime) -> int:
        """実行しないまま区間ごと過ぎた window を missed として残す。何も送らない（OQ-19）。"""
        missed = 0
        while (found := self._next(entry)).end is not None and found.end <= now:
            if now - found.start <= timedelta(days=MISSED_WINDOW_DAYS):
                await self._miss(entry.record, found.start)
                missed += 1
            entry.after = found.start
        return missed

    async def _miss(self, record: ScheduleRecord, planned_at: datetime) -> None:
        await self._store.add_run(
            schedule_id=record.id,
            planned_at=planned_at,
            action=record.definition.action,
            result="skipped",
            detail="missed",
        )

    async def restore(self, now: datetime) -> None:
        """前回の起動の続き。過ぎた pulse は最初の tick で実行するか missed にする。

        window は、続いていた実行を元の内容で続ける。区間内なのに行がなければ resumed で作る。
        """
        await self._store.fail_unfinished_runs()
        oldest = now - timedelta(days=RETENTION_SCHEDULE_RUNS_DAYS)
        covered = await self._repository.last_covered()
        for record in await self._repository.schedules():
            after = max(record.updated_at, covered.get(record.id, oldest), oldest)
            self._entries[record.id] = _Entry(record, after)
        for run in await self._repository.open_schedule_runs():
            assert run.ends_at is not None
            entry = self._entries.get(run.schedule_id)
            if entry is None or not _enabled(entry) or now >= run.ends_at + _LEASE:
                await self._store.end_run(run.id, now)
                continue
            self._windows[run.schedule_id] = _Window(
                run.id,
                run.schedule_id,
                run.planned_at,
                run.ends_at,
                run.action,
                next_grid(run.planned_at, now) - 1,
            )
        for schedule_id, entry in self._entries.items():
            if entry.record.definition.trigger.end is None or not _enabled(entry):
                continue
            if schedule_id in self._windows:  # 続きは最初の tick から
                continue
            missed = await self._miss_windows(entry, now)
            if missed:
                logger.warning("停止中に過ぎた区間 %d 件を記録: schedule=%d", missed, schedule_id)
            # 区間の途中で作った・有効にしたものは、次の開始まで待つ（OQ-19）
            found = self._next(entry)
            if found.start < now:
                await self._resume(schedule_id, found, now)
                entry.after = found.start

    def _on_request_finished(self, record: RequestRecord) -> None:
        detail = None if record.status == "done" else record.detail or record.reason
        self._record(record.request_id, cast(RunResult, record.status), detail)

    def _record(self, request_id: str, result: RunResult, detail: str | None) -> None:
        """終端になった request の結果を、その回の行（k=0 か送り直し）に残す。"""
        waiting = self._waiting.pop(request_id, None)
        if waiting is None:
            return
        run_id, renewal = waiting
        if renewal is None:
            self._spawn(self._store.set_run_result(run_id, result, detail))
        else:
            self._spawn(self._store.set_renewal_result(run_id, renewal, result))

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._saves.add(task)
        task.add_done_callback(self._reap)

    def _reap(self, task: asyncio.Task[None]) -> None:
        self._saves.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.error("スケジュールの結果を記録できない", exc_info=exc)

    async def settle(self) -> None:
        """始めた書き込みが終わるまで待つ。"""
        while self._saves:
            await asyncio.gather(*self._saves, return_exceptions=True)

    def start(self) -> None:
        self._ticker.start()

    async def stop(self) -> None:
        """止める。release は送らない（第3章「停止の順序」2）。途中の発火は終わるまで待つ。"""
        async with self._lock:
            await self._ticker.stop()
        await self.settle()


def _enabled(entry: _Entry) -> bool:
    return entry.record.definition.enabled


def _set_command(action: Action) -> Command:
    args = {"id": action.actuator, "level": action.level}
    return Command(action.target, "set_actuator", args, action.lease_s)
