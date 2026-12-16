"""Notifier：異常と復旧の通知（詳細設計 第9章「通知」、FR-08、D4）。

- 何を送るかはその場で決め（抑制・復旧の対応はメモリに持ち、起動時に notifications から読み戻す）、
  記録は DbWriter、送信は送り先ごとの Sender に任せる
- 送信の時刻の判定は tick(now)。失敗したら 10・60・300秒後に送り直し、尽きたら failed を残す
- 記録できなくても送る（DB に書けないことの通知があるため）
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo
from typing import Any, Final

from iotspec.clock import Clock

from envmgr import texts
from envmgr.constants import (
    NOTIFY_CHECK_INTERVAL_S,
    NOTIFY_OFFLINE_AFTER_S,
    NOTIFY_SUPPRESS_MIN,
)
from envmgr.domain.notify_rules import (
    NOTIFIED_SEVERITIES,
    PROBLEM_OF,
    Channel,
    Message,
    event_key,
    event_target,
    is_suppressed,
    offline_key,
    report_key,
    request_key,
    retry_at,
)
from envmgr.domain.outages import UPSTREAM_LOST
from envmgr.services.ports import NotificationStore, Repository, Sender, SendError
from envmgr.services.records import (
    EventRecord,
    HoldRecord,
    NotificationRecord,
    ReportRecord,
    RequestRecord,
)
from envmgr.services.registry import DeviceRegistry
from envmgr.services.tasks import wait_all
from envmgr.services.ticker import Ticker

__all__ = ["Notifier"]

logger = logging.getLogger(__name__)

DB_WRITE_KEY: Final = "db:write"
TEST_KEY: Final = "test"


@dataclass(eq=False)
class _Delivery:
    """通知1件の、送り先1つへの送信。"""

    record: NotificationRecord
    due: datetime
    after: _Delivery | None = None
    """復旧の通知の、元の通知。先に送り終えるのを待つ。"""
    registered: bool = False
    """記録し終えた（記録できなかったときも真にして、送信へ進む）。"""
    sending: bool = False


@dataclass
class _Alert:
    """dedupe_key ごとの、最後に送った（抑制しなかった）異常の通知。"""

    at: datetime
    deliveries: list[_Delivery]
    recovered: bool = False

    @property
    def open(self) -> bool:
        """復旧を知らせる相手がいるか。どの送り先にも届かなかったものは、送ったことにしない。"""
        return not self.recovered and any(d.record.status != "failed" for d in self.deliveries)


class Notifier:
    def __init__(
        self,
        store: NotificationStore,
        repository: Repository,
        registry: DeviceRegistry,
        clock: Clock,
        timezone: tzinfo,
        senders: Sequence[Sender] = (),
    ) -> None:
        self._store = store
        self._repository = repository
        self._registry = registry
        self._clock = clock
        self._zone = timezone
        self._senders: dict[Channel, Sender] = {s.channel: s for s in senders}
        self._alerts: dict[str, _Alert] = {}
        self._held: dict[str, tuple[str, str]] = {}
        """抑制した event の異常（dedupe_key → 題名と本文）。明けたときに続いていれば知らせる。"""
        self._waiting: list[_Delivery] = []
        """送り終えていないもの（作った順）。"""
        self._saves: set[asyncio.Task[None]] = set()
        self._sends: set[asyncio.Task[None]] = set()
        self._stopped = False
        self._ticker = Ticker("notifier", clock, self.tick)

    @property
    def channels(self) -> list[Channel]:
        """設定されている送り先。"""
        return list(self._senders)

    # ------------------------------------------------------------ 通知の条件

    def on_event(self, event: EventRecord) -> None:
        """warning 以上の event と、その復旧。"""
        target = event_target(event.code, event.channel, event.detail)
        problem = PROBLEM_OF.get(event.code)
        if problem is not None:
            title, body = texts.recovered_event(event, self._zone)
            self._recover(event_key(event.device_id, problem, target), title, body)
            return
        if event.severity not in NOTIFIED_SEVERITIES:
            return
        if self._registry.status(event.device_id) == "unknown":
            return  # gw-01 の offline の通知にまとめる
        key = event_key(event.device_id, event.code, target)
        if event.code == UPSTREAM_LOST and self._is_open(key):
            return  # 次の UPSTREAM_RESTORED までを1回の断とする（共通仕様 #54）
        self._raise(key, *texts.event_alert(event, self._zone), hold=True)

    def on_request_finished(self, record: RequestRecord) -> None:
        if record.status == "failed":
            actuator = (record.args or {}).get("id")
            key = request_key(record.target, str(actuator or record.op))
            self._raise(key, *texts.request_alert(record))

    def on_hold_ended(self, hold: HoldRecord) -> None:
        """保持が rejected・failed で終わった。"""
        self._raise(request_key(hold.target, hold.actuator_id), *texts.hold_alert(hold))

    def on_write_failed(self, records: int) -> None:
        """DbWriter が再試行しても書けず、記録を捨てた。"""
        self._raise(DB_WRITE_KEY, *texts.write_alert(records))

    def on_report(self, report: ReportRecord) -> None:
        day = report.period_start.astimezone(self._zone).date()
        title, body = texts.report_notice(report, self._zone)
        self._emit(Message("report", report_key(report.kind, f"{day}"), title, body))

    def send_test(self, channel: Channel) -> None:
        """/settings の「テスト送信」。抑制しない。"""
        title, body = texts.TEST_NOTICE
        self._emit(Message("test", TEST_KEY, title, body), [channel])

    def _check_devices(self, now: datetime) -> None:
        """offline が5分続いた機器と、online に戻った機器。不明の機器は何もしない。"""
        for device_id in self._registry.device_ids():
            device = self._registry.get(device_id)
            assert device is not None
            status, key = self._registry.status(device_id), offline_key(device_id)
            if status == "online":
                title, body = texts.online_again(device_id, now, self._zone)
                self._recover(key, title, body)
            elif status == "offline" and device.offline_since is not None:
                lasted = now - device.offline_since
                if lasted >= timedelta(seconds=NOTIFY_OFFLINE_AFTER_S) and not self._is_open(key):
                    self._raise(
                        key, *texts.offline_alert(device_id, device.offline_since, self._zone)
                    )

    # ------------------------------------------------------------ 抑制と復旧

    def _is_open(self, key: str) -> bool:
        alert = self._alerts.get(key)
        return alert is not None and alert.open

    def _raise(self, key: str, title: str, body: str, *, hold: bool = False) -> None:
        """異常を知らせる。同じ dedupe_key は30分抑制する。

        hold：抑制したとき、元の通知の復旧のあとの異常（元の通知が開いていない）なら覚えておき、
        抑制が明けたときにまだ復旧していなければ知らせる（OQ-22 (1)）。元の通知が開いている間の
        繰り返しは、知らせ済みの異常の続きなので覚えない。
        """
        now, last = self._clock.now(), self._alerts.get(key)
        if last is not None and is_suppressed(last.at, now):
            logger.debug("通知を抑制した: %s", key)
            if hold and not last.open:
                self._held[key] = (title, body)
            return
        self._held.pop(key, None)
        self._alerts[key] = _Alert(now, self._emit(Message("alert", key, title, body)))

    def _release_held(self, now: datetime) -> datetime | None:
        """抑制が明けた異常を知らせ、まだ抑制中のものの明ける時刻のうち最も早いものを返す。"""
        next_at: datetime | None = None
        for key, (title, body) in list(self._held.items()):
            last = self._alerts[key]
            if is_suppressed(last.at, now):
                due = last.at + timedelta(minutes=NOTIFY_SUPPRESS_MIN)
                if due > now:
                    next_at = due if next_at is None else min(next_at, due)
                continue
            self._raise(key, title, body)
        return next_at

    def _recover(self, key: str, title: str, body: str) -> None:
        """元の通知を送った（送っている途中も含む）送り先にだけ、復旧を知らせる。"""
        self._held.pop(key, None)  # 抑制している間に復旧した異常は知らせない
        alert = self._alerts.get(key)
        if alert is None or not alert.open:
            return
        alert.recovered = True
        originals = [d for d in alert.deliveries if d.record.status != "failed"]
        message = Message("recovery", key, title, body)
        self._emit(message, [d.record.channel for d in originals], originals)

    def _emit(
        self,
        message: Message,
        channels: Sequence[Channel] | None = None,
        after: Sequence[_Delivery] = (),
    ) -> list[_Delivery]:
        if self._stopped:
            logger.warning("停止中のため通知しない: %s", message.dedupe_key)
            return []
        now = self._clock.now()
        if channels is None:
            channels = self.channels or ["none"]
        previous = {d.record.channel: d for d in after}
        deliveries = [
            _Delivery(
                NotificationRecord(
                    id=None,
                    channel=channel,
                    dedupe_key=message.dedupe_key,
                    kind=message.kind,
                    title=message.title,
                    body=message.body,
                    created_at=now,
                    status="off" if channel == "none" else "pending",
                ),
                due=now,
                after=previous.get(channel),
            )
            for channel in channels
        ]
        logger.info("通知: %s %s（%s）", message.dedupe_key, message.title, "・".join(channels))
        self._waiting.extend(d for d in deliveries if d.record.status == "pending")
        self._spawn(self._saves, self._register(deliveries))
        return deliveries

    # ------------------------------------------------------------ 記録

    async def _register(self, deliveries: list[_Delivery]) -> None:
        try:
            ids = await self._store.add_notifications([d.record for d in deliveries])
        except Exception as exc:
            logger.error("通知を記録できない（送信は続ける）: %s", type(exc).__name__)
        else:
            for delivery, id_ in zip(deliveries, ids, strict=True):
                delivery.record = replace(delivery.record, id=id_)
        for delivery in deliveries:
            delivery.registered = True
        self._ticker.wake()

    async def _save(self, record: NotificationRecord) -> None:
        if record.id is None:
            return
        try:
            await self._store.save_notification(record)
        except Exception as exc:
            logger.error("通知の結果を記録できない: id=%d %s", record.id, type(exc).__name__)

    # ------------------------------------------------------------ 送信

    async def tick(self, now: datetime) -> datetime | None:
        """機器の状態を見て、送るべき通知を送り、次に見るべき時刻を返す。"""
        self._check_devices(now)
        next_at = now + timedelta(seconds=NOTIFY_CHECK_INTERVAL_S)
        held_at = self._release_held(now)
        if held_at is not None:
            next_at = min(next_at, held_at)
        for delivery in list(self._waiting):
            if delivery.sending or not delivery.registered:
                continue  # 終わったら起こされる
            if delivery.after is not None and delivery.after.record.status == "pending":
                continue
            if delivery.after is not None and delivery.after.record.status == "failed":
                # 元の通知が届かなかったので、復旧だけを知らせない
                await self._finish(delivery, replace(delivery.record, status="failed"))
                continue
            if delivery.due > now:
                next_at = min(next_at, delivery.due)
                continue
            delivery.sending = True
            self._spawn(self._sends, self._send(delivery))
        return next_at

    async def _send(self, delivery: _Delivery) -> None:
        record = replace(delivery.record, attempts=delivery.record.attempts + 1)
        try:
            await self._senders[record.channel].send(record.title, record.body)
        except Exception as exc:
            # 例外の文言には URL などが入りうるので、SendError のほかは種類だけを残す
            reason = str(exc) if isinstance(exc, SendError) else type(exc).__name__
            logger.warning(
                "通知を送れない（%d 回目）: %s %s: %s",
                record.attempts,
                record.channel,
                record.dedupe_key,
                reason,
            )
            due = retry_at(record.attempts, self._clock.now())
            if due is None:
                await self._finish(delivery, replace(record, status="failed"))
            else:
                delivery.due, delivery.record = due, record
                await self._save(record)
        else:
            await self._finish(delivery, replace(record, status="sent", sent_at=self._clock.now()))
        finally:
            delivery.sending = False
            self._ticker.wake()

    async def _finish(self, delivery: _Delivery, record: NotificationRecord) -> None:
        delivery.record = record
        self._waiting.remove(delivery)
        await self._save(record)

    # ------------------------------------------------------------ 常駐

    @staticmethod
    def _spawn(tasks: set[asyncio.Task[None]], work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def settle(self) -> None:
        """始めた記録と送信が終わるまで待つ。"""
        await wait_all(self._saves, self._sends)

    async def restore(self, now: datetime) -> None:
        """前回の起動の続き：30分の抑制、復旧を待つ通知、送り終えていない通知。"""
        deliveries: dict[int, _Delivery] = {}
        for record in await self._repository.last_notifications():
            assert record.id is not None
            deliveries[record.id] = _Delivery(record, due=now, registered=True)
        for record in await self._repository.pending_notifications():
            assert record.id is not None
            deliveries.setdefault(record.id, _Delivery(record, due=now, registered=True))
        ordered = [deliveries[i] for i in sorted(deliveries)]
        for delivery in ordered:
            r = delivery.record
            alert = self._alerts.get(r.dedupe_key)
            if r.kind == "alert":
                if alert is None or alert.at != r.created_at:
                    alert = self._alerts[r.dedupe_key] = _Alert(r.created_at, [])
                alert.deliveries.append(delivery)
            elif r.kind == "recovery" and alert is not None:
                alert.recovered = True
                delivery.after = next(
                    (d for d in alert.deliveries if d.record.channel == r.channel), None
                )
            if r.status != "pending":
                continue
            self._waiting.append(delivery)
            if r.channel not in self._senders:  # 設定から外された送り先
                await self._finish(delivery, replace(r, status="failed"))

    def start(self) -> None:
        self._ticker.start()

    async def stop(self) -> None:
        """止める。送り終えていないものは pending のまま残し、次の起動で送る。"""
        self._stopped = True
        await self._ticker.stop()
        for task in self._sends:
            task.cancel()
        await self.settle()
