"""Notifier：通知の条件・抑制・復旧・再送（詳細設計 第9章「通知」、FR-08、D4）。"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from envmgr.domain.notify_rules import (
    PROBLEM_OF,
    Channel,
    event_target,
    is_suppressed,
    retry_at,
)
from envmgr.services.holds import HoldManager
from envmgr.services.notifier import Notifier
from envmgr.services.ports import SendError
from envmgr.services.records import NotificationRecord, ReportRecord
from envmgr.services.requests import Command
from envmgr.services.writer import DbWriter
from tests.helpers import T0, FakeSender, state_payload
from tests.records import at, make_event, make_reading
from tests.unit.test_requests import Rig

JST = ZoneInfo("Asia/Tokyo")
MINUTE = 60
CPP, GW, C01 = "mcu-cpp-01", "gw-01", "mcu-c-01"
FAULT_AND_RECOVERY = ["[warning] mcu-cpp-01 SENSOR_FAULT", "[復旧] mcu-cpp-01 SENSOR_RECOVERED"]


class NotifyRig(Rig):
    """Ingestor・RequestTracker・HoldManager につないだ Notifier。時刻は VirtualClock で進める。"""

    def __init__(self, *channels: Channel) -> None:
        super().__init__()
        self.senders = {c: FakeSender(c) for c in channels or ("discord",)}
        self.notifier = self.new_notifier()
        self.holds = HoldManager(
            self.store,
            self.tracker,
            self.clock,
            on_abnormal_end=lambda hold: self.notifier.on_hold_ended(hold),
        )
        self.tracker.add_listener(lambda record: self.notifier.on_request_finished(record))
        self.ingestor.on_event = lambda event: self.notifier.on_event(event)

    def new_notifier(self) -> Notifier:
        senders = list(self.senders.values())
        return Notifier(self.store, self.store, self.registry, self.clock, JST, senders)

    async def tick(self) -> None:
        await self.holds.tick(self.clock.now())
        await super().tick()
        for _ in range(3):  # 作る → 記録して送る → 元の通知を待っていた復旧を送る
            await self.notifier.tick(self.clock.now())
            await self.notifier.settle()
        await self.holds.settle()

    async def after(self, seconds: float) -> None:
        """一度に進めて、1回だけ見る。"""
        self.clock.advance(seconds)
        await self.tick()

    async def restart(self, down_s: float = 0) -> None:
        await self.notifier.stop()
        self.clock.advance(down_s)
        self.notifier = self.new_notifier()
        await self.notifier.restore(self.clock.now())
        await self.tick()

    async def online(self, *devices: str) -> None:
        for device in devices:
            bridged = "gw-01" if device == C01 else None
            await self.receive(device, "state", state_payload(bridged_by=bridged))
        await self.tick()

    async def offline(self, device: str) -> None:
        await self.receive(device, "state", state_payload("offline"))
        await self.tick()

    async def event(
        self, code: str, severity: str = "warning", device: str = CPP, **payload: Any
    ) -> None:
        await self.receive(device, "event", {"code": code, "severity": severity, **payload})
        await self.tick()

    def titles(self, channel: Channel = "discord") -> list[str]:
        return self.senders[channel].titles

    def rows(self) -> list[NotificationRecord]:
        return list(self.store.notifications_by_id.values())

    def states(self) -> list[tuple[str, str, int]]:
        return [(r.kind, r.status, r.attempts) for r in self.rows()]


@pytest.fixture
async def rig() -> NotifyRig:
    rig = NotifyRig()
    await rig.online(GW, CPP, C01)
    return rig


# ---------------------------------------------------------------- 規則


def test_rules() -> None:
    assert is_suppressed(T0, at(30 * MINUTE - 0.001))
    assert not is_suppressed(T0, at(30 * MINUTE))
    assert not is_suppressed(T0, at(-31 * MINUTE))  # 時計が戻っても、止まったままにならない
    assert [retry_at(n, T0) for n in (1, 2, 3, 4)] == [at(10), at(60), at(300), None]


# ---------------------------------------------------------------- event


async def test_event_and_its_recovery(rig: NotifyRig) -> None:
    detail = {"threshold": 30}
    await rig.event("THRESHOLD_EXCEEDED", channel="temp_air", value=31.5, detail=detail)
    assert rig.senders["discord"].sent == [
        (
            "[warning] mcu-cpp-01 THRESHOLD_EXCEEDED",
            '時刻：2026-12-12 12:00:00\nチャネル：temp_air = 31.5\ndetail：{"threshold": 30}',
        )
    ]
    await rig.after(60)
    await rig.event("THRESHOLD_CLEARED", "info", channel="temp_air")
    assert rig.titles()[1:] == ["[復旧] mcu-cpp-01 THRESHOLD_CLEARED"]
    alert, recovery = rig.rows()
    key = "event:mcu-cpp-01:THRESHOLD_EXCEEDED:temp_air"
    assert (alert.dedupe_key, alert.kind, alert.status) == (key, "alert", "sent")
    assert (recovery.dedupe_key, recovery.kind, recovery.sent_at) == (key, "recovery", at(60))
    await rig.event("THRESHOLD_CLEARED", "info", channel="temp_air")  # 復旧は1回だけ
    assert len(rig.rows()) == 2


def test_event_target() -> None:
    """OQ-22 (2)：対象はチャネル（event の channel、無ければ detail の channel）か、対象の機器。"""
    assert event_target("THRESHOLD_EXCEEDED", "soil") == "soil"
    assert event_target("HOST_RESOURCE_HIGH", None, {"channel": "cpu_temp"}) == "cpu_temp"
    assert event_target("DEVICE_OFFLINE", None, {"device_id": C01}) == C01
    assert event_target("CLOCK_SKEW", None, {"device_id": C01, "ts": "x"}) == C01
    assert event_target("DEVICE_OFFLINE", "soil") is None  # 機器の event はチャネルを見ない
    assert event_target("RULE_FIRED", None, {"rule_id": "r1"}) is None
    assert event_target("SENSOR_FAULT", "", {"channel": 3}) is None  # 文字列でないものは使わない


async def test_each_channel_is_a_separate_notification(rig: NotifyRig) -> None:
    """temp_air と soil のしきい値超過は別の通知で、復旧もそれぞれに対応する。"""
    await rig.event("THRESHOLD_EXCEEDED", channel="temp_air")
    await rig.event("THRESHOLD_EXCEEDED", channel="soil")
    await rig.event("THRESHOLD_CLEARED", "info", channel="soil")
    assert [(r.kind, r.dedupe_key) for r in rig.rows()] == [
        ("alert", "event:mcu-cpp-01:THRESHOLD_EXCEEDED:temp_air"),
        ("alert", "event:mcu-cpp-01:THRESHOLD_EXCEEDED:soil"),
        ("recovery", "event:mcu-cpp-01:THRESHOLD_EXCEEDED:soil"),
    ]


async def test_each_device_offline_from_the_gateway_is_separate(rig: NotifyRig) -> None:
    """gw-01 が出す別々の機器の DEVICE_OFFLINE は別の通知（対象は detail.device_id）。"""
    for device in (C01, "mcu-c-02"):
        await rig.event("DEVICE_OFFLINE", device=GW, detail={"device_id": device})
    await rig.event("DEVICE_ONLINE", "info", device=GW, detail={"device_id": "mcu-c-02"})
    assert [(r.kind, r.dedupe_key) for r in rig.rows()] == [
        ("alert", "event:gw-01:DEVICE_OFFLINE:mcu-c-01"),
        ("alert", "event:gw-01:DEVICE_OFFLINE:mcu-c-02"),
        ("recovery", "event:gw-01:DEVICE_OFFLINE:mcu-c-02"),
    ]


async def test_clock_skew_is_separate_for_each_device(rig: NotifyRig) -> None:
    """CLOCK_SKEW は対象の機器ごとに知らせ、同じ機器の繰り返しは30分抑制する（v0.2.9 #66）。"""
    for device, ts in (
        (C01, "2026-12-12T02:50:00.000Z"),
        ("mcu-c-02", "2026-12-12T05:00:00.500Z"),
        (C01, "2026-12-12T02:50:10.000Z"),
    ):
        await rig.event("CLOCK_SKEW", device=GW, detail={"device_id": device, "ts": ts})
    assert [(r.dedupe_key, r.body.split("\n", 1)[1]) for r in rig.rows()] == [
        (
            "event:gw-01:CLOCK_SKEW:mcu-c-01",
            "ずれた機器：mcu-c-01\n元の時刻：2026-12-12 11:50:00（受信時刻より10分0秒前）",
        ),
        (
            "event:gw-01:CLOCK_SKEW:mcu-c-02",
            "ずれた機器：mcu-c-02\n元の時刻：2026-12-12 14:00:00（受信時刻より2時間0分後）",
        ),
    ]


async def test_recurrence_is_notified_when_the_suppression_ends(rig: NotifyRig) -> None:
    """OQ-22 (1)：復旧のあと30分以内に再発し、抑制が明けても続いていれば、もう一度知らせる。"""
    await rig.event("THRESHOLD_EXCEEDED", channel="soil")
    await rig.after(5 * MINUTE)
    await rig.event("THRESHOLD_CLEARED", "info", channel="soil")
    await rig.after(5 * MINUTE)
    await rig.event("THRESHOLD_EXCEEDED", "critical", channel="soil")  # 抑制される
    await rig.after(20 * MINUTE - 1)
    assert [r.kind for r in rig.rows()] == ["alert", "recovery"]
    await rig.after(1)  # 最初の通知から30分
    assert [r.kind for r in rig.rows()] == ["alert", "recovery", "alert"]
    assert rig.titles()[-1] == "[critical] mcu-cpp-01 THRESHOLD_EXCEEDED"
    assert rig.rows()[-1].created_at == at(30 * MINUTE)
    await rig.event("THRESHOLD_CLEARED", "info", channel="soil")  # その復旧も知らせる
    assert [r.kind for r in rig.rows()][-1] == "recovery"


async def test_recurrence_that_recovered_while_suppressed_is_not_notified(rig: NotifyRig) -> None:
    await rig.event("THRESHOLD_EXCEEDED", channel="soil")
    await rig.event("THRESHOLD_CLEARED", "info", channel="soil")  # 復旧を送っても抑制は解かない
    await rig.after(MINUTE)
    await rig.event("THRESHOLD_EXCEEDED", channel="soil")
    await rig.after(MINUTE)
    await rig.event("THRESHOLD_CLEARED", "info", channel="soil")
    await rig.after(60 * MINUTE)
    assert [r.kind for r in rig.rows()] == ["alert", "recovery"]


async def test_repeats_of_a_notified_problem_are_not_notified_again(rig: NotifyRig) -> None:
    """復旧していない（知らせ済みの異常が続いている）間の繰り返しは、明けても知らせない。"""
    await rig.event("THRESHOLD_EXCEEDED", channel="soil")
    await rig.after(10 * MINUTE)
    await rig.event("THRESHOLD_EXCEEDED", channel="soil")
    await rig.after(60 * MINUTE)
    assert len(rig.rows()) == 1


@pytest.mark.parametrize(("recovered", "problem"), sorted(PROBLEM_OF.items()))
async def test_every_pair(rig: NotifyRig, recovered: str, problem: str) -> None:
    # DEVICE_OFFLINE・ONLINE は device_id、HOST_RESOURCE_HIGH・NORMAL は channel を対象にする
    detail = {"device_id": C01, "rule_id": "r1", "channel": "cpu_temp"}
    await rig.event(problem, "critical", detail=detail)
    await rig.event(recovered, "info", detail=detail)
    assert rig.titles() == [f"[critical] {CPP} {problem}", f"[復旧] {CPP} {recovered}"]


async def test_info_is_not_notified(rig: NotifyRig) -> None:
    await rig.event("BOOT", "info")
    await rig.event("THRESHOLD_CLEARED", "info")  # 元の通知がない
    assert rig.rows() == []


async def test_same_key_is_suppressed_for_30_minutes(rig: NotifyRig) -> None:
    await rig.event("THRESHOLD_EXCEEDED")
    await rig.after(10 * MINUTE)
    await rig.event("THRESHOLD_EXCEEDED")
    await rig.event("SENSOR_FAULT", "critical")  # 別のコードは別の通知
    await rig.event("THRESHOLD_EXCEEDED", device=GW)  # 別の機器も別の通知
    await rig.after(20 * MINUTE - 1)
    await rig.event("THRESHOLD_EXCEEDED")
    assert len(rig.rows()) == 3
    await rig.after(1)
    await rig.event("THRESHOLD_EXCEEDED")  # 抑制した分でなく、最後に送った時刻から30分
    assert len(rig.rows()) == 4


async def test_recovery_only_after_a_sent_alert(rig: NotifyRig) -> None:
    """抑制した異常の復旧は知らせない。"""
    for _ in range(2):  # 2回目の異常は抑制される
        await rig.event("THRESHOLD_EXCEEDED")
        await rig.event("THRESHOLD_CLEARED", "info")
        await rig.after(60)
    assert [r.kind for r in rig.rows()] == ["alert", "recovery"]


async def test_one_outage_is_one_notification(rig: NotifyRig) -> None:
    """UPSTREAM_LOST は、次の UPSTREAM_RESTORED まで何回来ても1件（共通仕様 #54）。"""
    for _ in range(3):
        await rig.event("UPSTREAM_LOST")
        await rig.after(31 * MINUTE)
    await rig.event("UPSTREAM_RESTORED", "info")
    await rig.event("UPSTREAM_LOST")  # 次の断
    assert [r.kind for r in rig.rows()] == ["alert", "recovery", "alert"]


# ---------------------------------------------------------------- 機器の offline


async def test_offline_for_five_minutes(rig: NotifyRig) -> None:
    await rig.offline(CPP)
    await rig.after(200)
    await rig.offline(CPP)  # 接続し直して同じ state を受け直しても、数え直さない
    await rig.after(99)
    assert rig.rows() == []
    await rig.after(1)
    assert rig.senders["discord"].sent == [
        ("mcu-cpp-01 が offline です", "2026-12-12 12:00:00 から続いています。")
    ]
    await rig.after(60 * MINUTE)  # 続いている間は1回だけ
    assert len(rig.rows()) == 1
    await rig.online(CPP)
    assert rig.titles()[1:] == ["[復旧] mcu-cpp-01 が online に戻りました"]
    assert {r.dedupe_key for r in rig.rows()} == {"offline:mcu-cpp-01"}


async def test_short_offline_is_not_notified(rig: NotifyRig) -> None:
    await rig.offline(CPP)
    await rig.after(299)
    await rig.online(CPP)
    await rig.after(600)
    assert rig.rows() == []


async def test_repeated_offline_is_notified_after_the_suppression(rig: NotifyRig) -> None:
    await rig.offline(CPP)
    await rig.after(5 * MINUTE)
    await rig.online(CPP)
    await rig.offline(CPP)
    await rig.after(29 * MINUTE)
    assert [r.kind for r in rig.rows()] == ["alert", "recovery"]
    await rig.after(1 * MINUTE)  # 抑制が明けても続いていれば知らせる
    assert [r.kind for r in rig.rows()] == ["alert", "recovery", "alert"]


async def test_unknown_devices_are_left_to_the_gateway(rig: NotifyRig) -> None:
    """gw-01 が落ちると mcu-c-01 は「不明」。その機器の通知は出さず、gw-01 の1件にまとめる。"""
    await rig.offline(GW)
    assert rig.registry.status(C01) == "unknown"
    await rig.event("SENSOR_FAULT", "critical", device=C01)
    await rig.after(10 * MINUTE)
    assert rig.titles() == ["gw-01 が offline です"]
    await rig.online(GW)
    assert rig.titles()[1:] == ["[復旧] gw-01 が online に戻りました"]


# ---------------------------------------------------------------- 要求・保持・DB・レポート


async def test_failed_requests(rig: NotifyRig) -> None:
    request_id = await rig.submit(Command(CPP, "set_actuator", {"id": "pump", "level": 500}, 20))
    await rig.ack(request_id, "rejected", "unsafe")
    await rig.tick()
    assert rig.rows() == []  # 拒否は通知の対象でない
    request_id = await rig.submit(Command(CPP, "set_actuator", {"id": "pump", "level": 500}, 20))
    await rig.ack(request_id, "failed", "target_offline")
    await rig.submit(Command(GW, "set_mode", {"mode": "NORMAL"}))
    await rig.run_for(21)
    assert [(r.dedupe_key, r.title, r.body) for r in rig.rows()] == [
        (
            "request:mcu-cpp-01:pump",
            "要求の実行を確認できませんでした",
            "mcu-cpp-01 pump を 50%（20秒）\n機器が offline です",
        ),
        (
            "request:gw-01:set_mode",
            "要求の実行を確認できませんでした",
            "gw-01 のモードを NORMAL\nゲートウェイ（gw-01）から応答がありません",
        ),
    ]


@pytest.mark.parametrize(
    ("status", "reason"), [("rejected", "更新が拒否された"), ("failed", "更新を確認できなかった")]
)
async def test_hold_that_ended_abnormally(rig: NotifyRig, status: str, reason: str) -> None:
    """保持の更新の失敗は、保持の1件だけにする（要求の failed と同じ dedupe_key）。"""
    until = T0 + timedelta(minutes=15)
    args: dict[str, Any] = {"target": CPP, "actuator_id": "pump", "level": 500}
    _, request = await rig.holds.start_hold(**args, until=until, created_by="user:io")
    await rig.tick()
    await rig.ack(request.request_id, status, "unsafe")
    await rig.tick()
    (row,) = rig.rows()
    assert (row.dedupe_key, row.title) == ("request:mcu-cpp-01:pump", "保持が途中で終わりました")
    assert row.body == f"mcu-cpp-01 pump を 50%\n{reason}"


async def test_released_hold_is_not_notified(rig: NotifyRig) -> None:
    until = T0 + timedelta(minutes=15)
    args: dict[str, Any] = {"target": CPP, "actuator_id": "pump", "level": 500}
    hold, request = await rig.holds.start_hold(**args, until=until, created_by="user:io")
    await rig.tick()
    await rig.ack(request.request_id, "done")
    await rig.holds.release(hold.id, "user:io")
    await rig.tick()
    assert rig.rows() == []


async def test_db_failure_is_sent_even_if_it_cannot_be_recorded(
    rig: NotifyRig, caplog: pytest.LogCaptureFixture
) -> None:
    writer = DbWriter(rig.store, rig.clock)
    writer.on_failure = rig.notifier.on_write_failed
    writer.put([make_reading(), make_reading(at(1))])
    rig.store.failures += [OSError("disk full")] * 5  # 初回と再試行3回、それに通知の記録
    rig.clock.advance(1)
    await writer.tick(rig.clock.now())
    await rig.notifier.settle()
    await rig.tick()
    assert writer.failed_batches == 1 and rig.rows() == []
    assert rig.senders["discord"].sent == [
        ("DB に書き込めません", "再試行しても書けず、2件の記録を捨てました。")
    ]
    assert "通知を記録できない" in caplog.text


async def test_report_notice(rig: NotifyRig) -> None:
    start = at(-36 * 3600 + 0)
    rig.notifier.on_report(ReportRecord(3, "daily", start, start, "x", T0))
    rig.notifier.on_report(ReportRecord(4, "weekly", start, start, "x", T0))
    await rig.tick()
    assert [(r.kind, r.dedupe_key, r.title) for r in rig.rows()] == [
        ("report", "report:daily:2026-12-11", "日次レポート 2026-12-11（金） を作りました"),
        ("report", "report:weekly:2026-12-11", "週次レポート 2026-12-11（金）の週 を作りました"),
    ]


# ---------------------------------------------------------------- 送信と再送


async def test_retries_after_10_60_and_300_seconds(
    rig: NotifyRig, caplog: pytest.LogCaptureFixture
) -> None:
    sender = rig.senders["discord"]
    sender.failures = [SendError("だめ"), RuntimeError("https://secret.example/hook"), OSError()]
    await rig.event("SENSOR_FAULT")
    waits = [(0.0, 1), (9.9, 1), (0.1, 2), (59.9, 2), (0.1, 3), (299.9, 3)]
    for wait, attempts in waits:
        await rig.after(wait)
        assert rig.states() == [("alert", "pending", attempts)]
    await rig.after(0.1)
    assert rig.states() == [("alert", "sent", 4)]
    assert len(sender.sent) == 1 and rig.rows()[0].sent_at == at(370)
    assert "だめ" in caplog.text and "RuntimeError" in caplog.text
    assert "secret.example" not in caplog.text  # 例外の文言には URL が入りうるので出さない


async def test_exhausted_retries_are_recorded_as_failed(rig: NotifyRig) -> None:
    sender = rig.senders["discord"]
    sender.failures = [SendError("だめ")] * 4
    await rig.event("SENSOR_FAULT")
    for wait in (10, 60, 300):
        await rig.after(wait)
    assert rig.states() == [("alert", "failed", 4)]
    await rig.event("SENSOR_RECOVERED", "info")  # 届かなかった異常の復旧は知らせない
    await rig.after(3600)
    assert sender.sent == [] and len(rig.rows()) == 1


async def test_recovery_waits_for_the_alert(rig: NotifyRig) -> None:
    """元の通知を再送している間の復旧は、届いたあとに送る。届かなければ送らない。"""
    sender = rig.senders["discord"]
    sender.failures = [SendError("だめ")]
    await rig.event("SENSOR_FAULT")
    await rig.event("SENSOR_RECOVERED", "info")
    assert sender.sent == []
    await rig.after(10)
    assert sender.titles == [
        "[warning] mcu-cpp-01 SENSOR_FAULT",
        "[復旧] mcu-cpp-01 SENSOR_RECOVERED",
    ]

    sender.failures = [SendError("だめ")] * 4
    await rig.event("INTERLOCK_ACTIVE")
    await rig.event("INTERLOCK_RELEASED", "info")
    for wait in (10, 60, 300):
        await rig.after(wait)
    assert rig.states()[2:] == [("alert", "failed", 4), ("recovery", "failed", 0)]
    assert len(sender.sent) == 2


async def test_each_channel_is_sent_separately() -> None:
    rig = NotifyRig("discord", "email")
    await rig.online(GW, CPP)
    rig.senders["discord"].failures = [SendError("だめ")] * 4
    await rig.event("SENSOR_FAULT")
    for wait in (10, 60, 300):
        await rig.after(wait)
    await rig.event("SENSOR_RECOVERED", "info")
    assert rig.titles("discord") == []
    assert len(rig.titles("email")) == 2  # 復旧は、異常が届いた送り先だけ
    assert [(r.channel, r.kind, r.status) for r in rig.rows()] == [
        ("discord", "alert", "failed"),
        ("email", "alert", "sent"),
        ("email", "recovery", "sent"),
    ]


async def test_without_channels_only_the_record_is_kept() -> None:
    rig = NotifyRig()
    rig.senders.clear()
    rig.notifier = rig.new_notifier()
    await rig.online(GW, CPP)
    await rig.event("SENSOR_FAULT")
    await rig.event("SENSOR_FAULT")
    await rig.event("SENSOR_RECOVERED", "info")
    assert [(r.channel, r.kind, r.status) for r in rig.rows()] == [
        ("none", "alert", "off"),
        ("none", "recovery", "off"),
    ]


async def test_test_message_is_not_suppressed() -> None:
    rig = NotifyRig("discord", "email")
    for _ in range(2):
        rig.notifier.send_test("email")
        await rig.tick()
    assert rig.titles("email") == ["テスト送信"] * 2 and rig.titles("discord") == []


# ---------------------------------------------------------------- 再起動


async def test_suppression_and_recovery_survive_a_restart(rig: NotifyRig) -> None:
    await rig.event("SENSOR_FAULT")
    await rig.event("INTERLOCK_ACTIVE")
    await rig.event("INTERLOCK_RELEASED", "info")
    await rig.offline(CPP)
    await rig.after(5 * MINUTE)
    count = len(rig.rows())
    await rig.restart(60)
    await rig.event("SENSOR_FAULT")  # 30分の抑制が続く
    await rig.event("INTERLOCK_RELEASED", "info")  # もう知らせた
    await rig.after(60 * MINUTE)  # offline は、続いていても知らせ直さない
    assert len(rig.rows()) == count
    await rig.event("SENSOR_RECOVERED", "info")
    await rig.online(CPP)
    assert [r.kind for r in rig.rows()[count:]] == ["recovery", "recovery"]


async def test_unsent_notifications_are_sent_after_a_restart(rig: NotifyRig) -> None:
    sender = rig.senders["discord"]
    sender.failures = [SendError("だめ")]
    await rig.event("SENSOR_FAULT")
    await rig.event("SENSOR_RECOVERED", "info")
    await rig.restart(1)
    assert sender.titles == [
        "[warning] mcu-cpp-01 SENSOR_FAULT",
        "[復旧] mcu-cpp-01 SENSOR_RECOVERED",
    ]
    assert rig.states() == [("alert", "sent", 2), ("recovery", "sent", 1)]

    sender.failures = [SendError("だめ")]
    await rig.event("INTERLOCK_ACTIVE")
    rig.senders.clear()
    rig.senders["email"] = FakeSender("email")  # 設定から Discord を外した
    await rig.restart(1)
    assert rig.states()[2:] == [("alert", "failed", 1)]


async def test_nothing_is_sent_after_stop(rig: NotifyRig) -> None:
    await rig.notifier.stop()
    rig.notifier.on_event(make_event(severity="critical", code="SENSOR_FAULT"))
    await rig.notifier.settle()
    assert rig.rows() == []


async def test_running_notifier_wakes_up_by_itself(rig: NotifyRig) -> None:
    import asyncio

    rig.notifier.start()
    rig.notifier.on_event(make_event(severity="critical", code="SENSOR_FAULT"))
    for _ in range(100):
        await asyncio.sleep(0)
        if rig.senders["discord"].sent:
            break
    await rig.notifier.stop()
    assert rig.states() == [("alert", "sent", 1)]


async def test_secrets_are_not_logged_at_info(caplog: pytest.LogCaptureFixture) -> None:
    rig = NotifyRig()
    await rig.online(GW, CPP)
    with caplog.at_level(logging.INFO):
        await rig.event("SENSOR_FAULT", "critical")
    assert "event:mcu-cpp-01:SENSOR_FAULT" in caplog.text
