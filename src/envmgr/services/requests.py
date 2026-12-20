"""RequestTracker：要求の送信・再送・期限（詳細設計 第6章、共通仕様 第4章）。

- すべての操作（手動・保持・承認）はここを通り、gw-01 への request になる。cmd は出さない
- 時刻の判定は domain/requests.py の next_action。ここは送ることと、結果を記録することだけをする
- 再送は同じ request_id・同じ payload で、エンベロープは MqttLink が毎回新しく作る
- request/ack は Ingestor から DbWriter を経ずに届く（on_request_ack）
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Protocol

import aiomqtt
from iotspec.clock import Clock
from iotspec.constants import DEVICE_GW_01, KIND_REQUEST, SCHEMA_NAMES
from iotspec.envelope import Envelope
from iotspec.ids import new_boot_id, new_ulid, schedule_request_id
from iotspec.schema import validate

from envmgr.adapters.mqtt.link import NotConnectedError
from envmgr.constants import DEVICE_ID
from envmgr.domain.requests import (
    GATEWAY_TIMEOUT,
    TERMINAL,
    Fail,
    FailureDetail,
    Origin,
    Progress,
    RequestStatus,
    Send,
    Wait,
    next_action,
)
from envmgr.services.ports import OperationStore
from envmgr.services.records import RequestRecord
from envmgr.services.registry import DeviceRegistry
from envmgr.services.tasks import wait_all
from envmgr.services.ticker import Ticker

__all__ = [
    "Command",
    "NotAcceptingError",
    "RequestInvalidError",
    "RequestLink",
    "RequestTracker",
    "ScheduleRef",
]

logger = logging.getLogger(__name__)

_PAYLOAD_POINTER = "/payload"


class RequestLink(Protocol):
    """送信に使う MqttLink の口。"""

    @property
    def ready(self) -> bool:
        """つながっていて、request/ack を購読し終えているか。"""
        ...

    async def publish(self, kind: str, payload: Mapping[str, Any]) -> Envelope: ...


class NotAcceptingError(RuntimeError):
    """停止中で、新しい要求を受け付けない。"""


class RequestInvalidError(ValueError):
    """payload が request の Schema に適合しない。errors は (JSON Pointer, 理由)。"""

    def __init__(self, errors: list[tuple[str, str]]) -> None:
        super().__init__("; ".join(f"{pointer}: {reason}" for pointer, reason in errors))
        self.errors = errors


@dataclass(frozen=True)
class Command:
    """作品03に求める操作。"""

    target: str
    op: str
    args: dict[str, Any] | None = None
    lease_s: int | None = None


@dataclass(frozen=True)
class ScheduleRef:
    """スケジュールの予定1回。planned_at は計算で決めた予定時刻（現在時刻から作らない）。"""

    id: int
    planned_at: datetime

    @property
    def request_id(self) -> str:
        return schedule_request_id(self.id, self.planned_at)


@dataclass
class _Entry:
    record: RequestRecord
    sending: bool = False
    resend: bool = True

    @property
    def progress(self) -> Progress:
        return replace(self.record.progress, resend=self.resend)


class RequestTracker:
    def __init__(
        self, store: OperationStore, link: RequestLink, registry: DeviceRegistry, clock: Clock
    ) -> None:
        self._store = store
        self._link = link
        self._registry = registry
        self._clock = clock
        self._active: dict[str, _Entry] = {}
        """終端になっていない要求。"""
        self._listeners: list[Callable[[RequestRecord], None]] = []
        self._accepting = True
        self._sends: set[asyncio.Task[None]] = set()
        self._saves: set[asyncio.Task[None]] = set()
        self._ticker = Ticker("request-tracker", clock, self.tick)

    def add_listener(self, listener: Callable[[RequestRecord], None]) -> None:
        """要求が終端になったら呼ぶ関数を足す（HoldManager・ScheduleLoop）。"""
        self._listeners.append(listener)

    @property
    def accepting(self) -> bool:
        return self._accepting

    # ------------------------------------------------------------ 登録

    def validate(self, command: Command) -> None:
        """request の Schema で検査する。適合しなければ RequestInvalidError。"""
        self._check(self._record(command, "manual", "", None, None))

    def _record(
        self,
        command: Command,
        origin: Origin,
        created_by: str,
        hold_id: int | None,
        schedule: ScheduleRef | None,
    ) -> RequestRecord:
        return RequestRecord(
            request_id=new_ulid(self._clock) if schedule is None else schedule.request_id,
            origin=origin,
            kind="manual" if schedule is None else "schedule",
            target=command.target,
            op=command.op,
            args=command.args,
            lease_s=command.lease_s,
            created_at=self._clock.now(),
            created_by=created_by,
            hold_id=hold_id,
            schedule_id=None if schedule is None else schedule.id,
            planned_at=None if schedule is None else schedule.planned_at,
        )

    def _check(self, record: RequestRecord) -> None:
        # 検査のためだけのエンベロープ。seq は進めない
        envelope = Envelope(
            schema=SCHEMA_NAMES[KIND_REQUEST],
            msg_id=record.request_id,
            device_id=DEVICE_ID,
            seq=0,
            boot_id=new_boot_id(),
            ts=record.created_at,
            ts_source="device",
            payload=record.payload(),
        )
        errors = []
        for error in validate(envelope.to_dict()):
            pointer, _, reason = error.partition(": ")
            errors.append((pointer.removeprefix(_PAYLOAD_POINTER) or "/", reason))
        if errors:
            raise RequestInvalidError(errors)

    async def submit(
        self,
        command: Command,
        *,
        origin: Origin,
        created_by: str,
        hold_id: int | None = None,
        schedule: ScheduleRef | None = None,
    ) -> RequestRecord:
        """登録する。送信は常駐タスクが行う。送れないと分かっていれば、送らずに failed にする。"""
        if not self._accepting:
            raise NotAcceptingError("停止中")
        record = self._record(command, origin, created_by, hold_id, schedule)
        self._check(record)
        refusal = self._refusal()
        if refusal is not None:
            record = self._failed(record, refusal, record.created_at)
        await self._store.add_request(record)
        if record.status in TERMINAL:
            self._announce(record)
        else:
            self._active[record.request_id] = _Entry(record)
            self._ticker.wake()
        return record

    def stop_resending(self, *, hold_id: int | None = None, schedule_id: int | None = None) -> None:
        """終わった保持（OQ-13）・window（OQ-20）の set_actuator を再送しない。結果は期限まで待つ。

        release や新しい操作のあとに古い出力の再送が届くと、作品03が新しい指令として実行しうる。
        """
        ended = (hold_id, schedule_id)
        for entry in self._active.values():
            r = entry.record
            if (r.hold_id, r.schedule_id) == ended and r.op == "set_actuator":
                entry.resend = False

    def _refusal(self) -> FailureDetail | None:
        """送らずに失敗とする理由（第6章）。gw-01 が不明（state 未受信）なら送る。"""
        if not self._link.ready:
            return "mqtt_disconnected"
        if self._registry.status(DEVICE_GW_01) == "offline":
            return "gateway_offline"
        return None

    @staticmethod
    def _failed(record: RequestRecord, detail: FailureDetail, at: datetime) -> RequestRecord:
        return replace(
            record, status="failed", reason=GATEWAY_TIMEOUT, detail=detail, finished_at=at
        )

    # ------------------------------------------------------------ 送信と期限

    async def tick(self, now: datetime) -> datetime | None:
        """時刻 now にすべき送信と期限切れを処理し、次に見るべき時刻を返す。"""
        wakes: list[datetime] = []
        for entry in list(self._active.values()):
            action = next_action(entry.progress, now)
            if isinstance(action, Send):
                if entry.sending:  # 前の送信が終わったら起こされる
                    continue
                refusal = self._refusal() if entry.record.attempts == 0 else None
                if refusal is not None:
                    self._finish(entry, self._failed(entry.record, refusal, now))
                    continue
                self._launch(entry, now)
                action = next_action(entry.progress, now)
            if isinstance(action, Fail):
                self._finish(entry, self._failed(entry.record, action.detail, now))
            elif isinstance(action, Wait):
                wakes.append(action.until)
        return min(wakes, default=None)

    def _launch(self, entry: _Entry, now: datetime) -> None:
        r = entry.record
        entry.record = replace(
            r, attempts=r.attempts + 1, first_sent_at=r.first_sent_at or now, last_sent_at=now
        )
        entry.sending = True
        # ブローカーの確認を待つ間もほかの要求を進められるよう、1件ずつ別のタスクで送る
        self._spawn(self._sends, self._send(entry))

    async def _send(self, entry: _Entry) -> None:
        first = entry.record.attempts == 1
        try:
            envelope = await self._link.publish(KIND_REQUEST, entry.record.payload())
        except (NotConnectedError, aiomqtt.MqttError) as exc:
            # 送った回数には数える。つながれば次の再送で届く
            logger.warning("request を送れない: %s %s", entry.record.request_id, exc)
        else:
            # 送信の上限で待たされた分を除くため、組み立てた時刻を送信の時刻にする
            entry.record = replace(
                entry.record,
                last_sent_at=envelope.ts,
                first_sent_at=envelope.ts if first else entry.record.first_sent_at,
            )
        finally:
            entry.sending = False
        self._save(entry.record)
        self._ticker.wake()

    # ------------------------------------------------------------ 応答

    def on_request_ack(self, envelope: Envelope, received_at: datetime) -> None:
        payload = envelope.payload
        request_id, status = str(payload["request_id"]), payload["status"]
        entry = self._active.get(request_id)
        if entry is None:
            if status in TERMINAL:
                self._spawn(self._saves, self._store.note_late_result(request_id, status))
            return
        cmd_id = payload.get("cmd_id") or entry.record.cmd_id
        if status in TERMINAL:
            self._finish(
                entry,
                replace(
                    entry.record,
                    status=status,
                    reason=payload.get("reason"),
                    cmd_id=cmd_id,
                    finished_at=received_at,
                    limited=payload.get("limited"),
                    applied=payload.get("applied"),
                ),
            )
        elif entry.record.status == "pending":
            accepted: RequestStatus = "accepted"
            entry.record = replace(
                entry.record, status=accepted, cmd_id=cmd_id, accepted_at=received_at
            )
            self._save(entry.record)
            self._ticker.wake()

    def _finish(self, entry: _Entry, record: RequestRecord) -> None:
        entry.record = record
        del self._active[record.request_id]
        self._save(record)
        self._announce(record)

    def _announce(self, record: RequestRecord) -> None:
        logger.info(
            "要求が終わった: %s %s/%s status=%s reason=%s detail=%s",
            record.request_id,
            record.target,
            record.op,
            record.status,
            record.reason,
            record.detail,
        )
        for listener in self._listeners:
            listener(record)

    # ------------------------------------------------------------ 書き込みと常駐

    def _save(self, record: RequestRecord) -> None:
        self._spawn(self._saves, self._store.save_request(record))

    def _spawn(self, tasks: set[asyncio.Task[None]], work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        tasks.add(task)
        task.add_done_callback(lambda t: _reap(tasks, t))

    async def settle(self) -> None:
        """始めた送信と書き込みが終わるまで待つ。"""
        await wait_all(self._sends, self._saves)

    async def restore(self, now: datetime) -> None:
        """前回の起動で終わらなかった要求を failed（restarted）にする。起動時に一度だけ呼ぶ。"""
        count = await self._store.fail_unfinished_requests(now)
        if count:
            logger.warning("前回の起動で終わらなかった要求 %d 件を failed にした", count)

    def start(self) -> None:
        self._ticker.start()

    def close(self) -> None:
        """新しい要求の受付を止める（第3章「停止の順序」1）。"""
        self._accepting = False

    async def stop(self) -> None:
        """止める。終わっていない要求はそのまま残し、次の起動で failed にする。"""
        self.close()
        await self._ticker.stop()
        for task in self._sends:
            task.cancel()
        await self.settle()


def _reap(tasks: set[asyncio.Task[None]], task: asyncio.Task[None]) -> None:
    tasks.discard(task)
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.error("要求の処理に失敗した", exc_info=exc)
