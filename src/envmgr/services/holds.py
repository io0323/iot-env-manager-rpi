"""HoldManager：保持の送り直しと終了（詳細設計 第6章「保持」、D1）。

リースの更新は lease_s/3 ごとに **新しい request_id** の request を送る。前の更新の応答は待たない。
保持はこのプロセスが動いている間だけ続き、止まればリースの期限で機器が自律制御に戻る。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from iotspec.clock import Clock
from iotspec.constants import LEASE_RENEW_DIVISOR

from envmgr.constants import HOLD_LEASE_S
from envmgr.domain.holds import EndReason, due_renewal, next_wake, until_error
from envmgr.services.ports import OperationStore
from envmgr.services.records import HoldRecord, RequestRecord
from envmgr.services.requests import Command, NotAcceptingError, RequestTracker
from envmgr.services.tasks import wait_all
from envmgr.services.ticker import Ticker

__all__ = ["HoldActiveError", "HoldManager", "HoldUntilError"]

logger = logging.getLogger(__name__)


class HoldUntilError(ValueError):
    """保持の終わりの時刻が正しくない。"""


class HoldActiveError(RuntimeError):
    """保持中の出力への手動の操作（OQ-14）。先に保持を解除する。"""

    def __init__(self, hold: HoldRecord) -> None:
        super().__init__(f"保持中（hold {hold.id}）")
        self.hold = hold


@dataclass
class _Active:
    hold: HoldRecord
    renewals: int = 0
    """最後に送った更新の番号（最初の request は 0）。"""
    done: RequestRecord | None = None
    """done になった request のうち、最後に作ったもの。"""


def _ignore(hold: HoldRecord) -> None:
    """異常終了の通知の既定（何もしない）。"""


class HoldManager:
    def __init__(
        self,
        store: OperationStore,
        tracker: RequestTracker,
        clock: Clock,
        *,
        lease_s: int = HOLD_LEASE_S,
        interval_s: float = HOLD_LEASE_S / LEASE_RENEW_DIVISOR,
        on_abnormal_end: Callable[[HoldRecord], None] = _ignore,
    ) -> None:
        self._store = store
        self._tracker = tracker
        self._clock = clock
        self._lease_s = lease_s
        self._interval = timedelta(seconds=interval_s)
        self._on_abnormal_end = on_abnormal_end
        """更新が rejected・failed で終わったときに呼ぶ（Notifier）。"""
        self._active: dict[int, _Active] = {}
        self._lock = asyncio.Lock()
        """開始・解除・更新を1つずつ行う（解除の release より後に更新を送らないため）。"""
        self._saves: set[asyncio.Task[None]] = set()
        self._ticker = Ticker("hold-manager", clock, self.tick)
        tracker.add_listener(self._on_request_finished)

    # ------------------------------------------------------------ 参照

    def active(self, hold_id: int) -> HoldRecord | None:
        entry = self._active.get(hold_id)
        return None if entry is None else entry.hold

    def active_for(self, target: str, actuator_id: str) -> HoldRecord | None:
        """その出力で続いている保持。"""
        for entry in self._active.values():
            if (entry.hold.target, entry.hold.actuator_id) == (target, actuator_id):
                return entry.hold
        return None

    def limited(self, hold_id: int) -> RequestRecord | None:
        """最後に done になった request が安全制約で丸められていれば、それ（v0.2.9 #67）。"""
        entry = self._active.get(hold_id)
        done = None if entry is None else entry.done
        return done if done is not None and done.limited else None

    # ------------------------------------------------------------ 操作

    @staticmethod
    def _set_command(target: str, actuator_id: str, level: int, lease_s: int) -> Command:
        return Command(target, "set_actuator", {"id": actuator_id, "level": level}, lease_s)

    async def start_hold(
        self, *, target: str, actuator_id: str, level: int, until: datetime, created_by: str
    ) -> tuple[HoldRecord, RequestRecord]:
        """保持を始め、最初の request を送る。送れなかったら、保持は failed で終わっている。

        同じ出力の古い保持は superseded で終える（release は送らない）。
        """
        async with self._lock:
            if not self._tracker.accepting:
                raise NotAcceptingError("停止中")
            now = self._clock.now()
            error = until_error(until, now)
            if error is not None:
                raise HoldUntilError(error)
            command = self._set_command(target, actuator_id, level, self._lease_s)
            self._tracker.validate(command)
            previous = self.active_for(target, actuator_id)
            hold = await self._store.add_hold(
                target=target,
                actuator_id=actuator_id,
                level=level,
                lease_s=self._lease_s,
                started_at=now,
                until=until,
                created_by=created_by,
            )
            if previous is not None:
                self._end(previous.id, "superseded", now)
            self._active[hold.id] = _Active(hold)
            logger.info("保持を開始: id=%d %s/%s level=%d", hold.id, target, actuator_id, level)
            try:
                request = await self._send(hold)
            except Exception:
                self._end(hold.id, "failed", now)
                raise
            self._ticker.wake()
            if hold.id not in self._active:
                hold = replace(hold, status="ended", end_reason="failed", ended_at=now)
        return hold, request

    async def release(self, hold_id: int, created_by: str) -> RequestRecord | None:
        """解除する：更新を止めて release の request を送る。続いている保持でなければ None。"""
        async with self._lock:
            if not self._tracker.accepting:
                raise NotAcceptingError("停止中")
            hold = self.active(hold_id)
            if hold is None:
                return None
            self._end(hold_id, "released", self._clock.now())
            return await self._tracker.submit(
                Command(hold.target, "release", {"id": hold.actuator_id}),
                origin="hold",
                created_by=created_by,
                hold_id=hold_id,
            )

    async def submit_manual(self, command: Command, created_by: str) -> RequestRecord:
        """手動の要求を登録する。保持中の出力への set_actuator・release は断る（OQ-14）。

        保持の開始と同時に来ても見落とさないよう、開始・解除と同じロックの中で確かめる。
        """
        async with self._lock:
            if not self._tracker.accepting:
                raise NotAcceptingError("停止中")
            if command.op in ("set_actuator", "release"):
                self._tracker.validate(command)
                hold = self.active_for(command.target, str((command.args or {}).get("id")))
                if hold is not None:
                    raise HoldActiveError(hold)
            return await self._tracker.submit(command, origin="manual", created_by=created_by)

    async def _send(self, hold: HoldRecord) -> RequestRecord:
        return await self._tracker.submit(
            self._set_command(hold.target, hold.actuator_id, hold.level, hold.lease_s),
            origin="hold",
            created_by=hold.created_by,
            hold_id=hold.id,
        )

    # ------------------------------------------------------------ 更新と終了

    async def tick(self, now: datetime) -> datetime | None:
        """時刻 now に終わる保持を終え、更新を送り、次に見るべき時刻を返す。"""
        async with self._lock:
            for hold_id, entry in list(self._active.items()):
                hold = entry.hold
                if now >= hold.until:
                    self._end(hold_id, "expired", now)
                    continue
                k = due_renewal(hold.started_at, self._interval, entry.renewals, hold.until, now)
                if k is not None and hold_id in self._active:
                    entry.renewals = k
                    await self._send(hold)
            return min(
                (
                    next_wake(e.hold.started_at, self._interval, e.renewals, e.hold.until)
                    for e in self._active.values()
                ),
                default=None,
            )

    def _on_request_finished(self, record: RequestRecord) -> None:
        """保持の request が rejected・failed で終わったら、その保持を終える。"""
        if record.hold_id is None or record.op != "set_actuator":
            return
        entry = self._active.get(record.hold_id)
        if entry is None:
            return
        if record.status == "done":
            if entry.done is None or record.created_at >= entry.done.created_at:
                entry.done = record
        else:
            reason: EndReason = "rejected" if record.status == "rejected" else "failed"
            self._end(record.hold_id, reason, self._clock.now())

    def _end(self, hold_id: int, reason: EndReason, at: datetime) -> None:
        hold = replace(
            self._active.pop(hold_id).hold, status="ended", end_reason=reason, ended_at=at
        )
        self._tracker.stop_resending(hold_id=hold_id)
        self._spawn(self._store.end_hold(hold_id, reason, at))
        logger.info("保持が終わった: id=%d reason=%s", hold_id, reason)
        if reason in ("rejected", "failed"):
            self._on_abnormal_end(hold)

    # ------------------------------------------------------------ 常駐

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._saves.add(task)
        task.add_done_callback(self._reap)

    def _reap(self, task: asyncio.Task[None]) -> None:
        self._saves.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.error("保持の終わりを記録できない", exc_info=exc)

    async def settle(self) -> None:
        """始めた書き込みが終わるまで待つ。"""
        await wait_all(self._saves)

    async def restore(self, now: datetime) -> None:
        """前回の起動で続いていた保持を ended（restarted）にする。再開はしない（D1）。"""
        count = await self._store.end_active_holds(now)
        if count:
            logger.warning("前回の起動で続いていた保持 %d 件を終わりにした", count)

    def start(self) -> None:
        self._ticker.start()

    async def stop(self) -> None:
        """更新を止める。release は送らない（リースの期限で戻る。第3章「停止の順序」2）。"""
        await self._ticker.stop()
        await self.settle()
