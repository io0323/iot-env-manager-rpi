"""ScheduleLoop：発火・送り直し・二重実行防止・再起動（詳細設計 第7章）。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from iotspec.clock import format_ts
from iotspec.ids import schedule_request_id
from iotspec.schema import validate

from envmgr.domain.schedules import (
    Action,
    Condition,
    Trigger,
    current_window,
    is_missed,
    next_grid,
    next_occurrence,
)
from envmgr.services.records import ScheduleRunRecord
from envmgr.services.requests import Command, NotAcceptingError, RequestInvalidError, ScheduleRef
from envmgr.services.schedules import ScheduleLoop
from tests.helpers import T0, build, builder, encode, reading, state_payload, topic
from tests.records import CPP, WET, at, pulse, window
from tests.unit.test_requests import Rig

JST = ZoneInfo("Asia/Tokyo")


def jst(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=JST)


# ---------------------------------------------------------------- 時刻の規則


def test_day_boundaries_are_in_jst() -> None:
    """曜日と日付の区切りは Asia/Tokyo。UTC では前の日になる時刻でもずれない。"""
    monday = Trigger(("mon",), jst("2026-12-14T00:00").time())
    found = next_occurrence(monday, T0, JST)
    assert found.start == jst("2026-12-14T00:00")
    assert format_ts(found.start) == "2026-12-13T15:00:00.000Z"
    assert next_occurrence(monday, found.start, JST).start == jst("2026-12-21T00:00")
    just_before = found.start - timedelta(milliseconds=1)
    assert next_occurrence(monday, just_before, JST).start == found.start

    night = Trigger(("sun",), jst("2026-12-13T22:00").time(), jst("2026-12-13T23:59").time())
    occurrence = next_occurrence(night, T0, JST)
    assert (occurrence.start, occurrence.end) == (jst("2026-12-13T22:00"), jst("2026-12-13T23:59"))
    assert current_window(night, jst("2026-12-13T22:00"), JST) == occurrence
    assert current_window(night, jst("2026-12-13T23:59"), JST) is None  # 終わりは含まない
    assert current_window(night, jst("2026-12-13T21:59:59"), JST) is None
    assert current_window(night, jst("2026-12-14T22:30"), JST) is None  # 曜日が違う
    assert current_window(monday, found.start, JST) is None  # pulse


def test_occurrences_and_grid() -> None:
    weekdays = Trigger(("mon", "fri"), jst("2026-12-14T07:00").time())
    found = [T0]
    for _ in range(3):
        found.append(next_occurrence(weekdays, found[-1], JST).start)
    assert [start.astimezone(JST).day for start in found[1:]] == [14, 18, 21]
    assert [next_grid(T0, at(s)) for s in (0.1, 20, 20.1, 59)] == [1, 1, 2, 3]
    assert not is_missed(T0, at(60)) and is_missed(T0, at(60.001))


def test_json_round_trip() -> None:
    for definition in (pulse(), window()):
        assert Trigger.from_json(definition.trigger.to_json()) == definition.trigger
        assert Action.from_json(definition.action.to_json()) == definition.action
    assert pulse().trigger.to_json()["at"] == "12:01"
    assert window().trigger.to_json()["end"] == "12:03"


# ---------------------------------------------------------------- ScheduleLoop


class ScheduleRig(Rig):
    def __init__(self) -> None:
        super().__init__()
        self.reply: tuple[str, str | None] | None = ("done", None)
        """送ったものへの自動の応答。None なら応答しない。"""
        self.device = builder(CPP, self.clock)
        self.loop = self.new_loop()

    def new_loop(self) -> ScheduleLoop:
        return ScheduleLoop(self.store, self.store, self.tracker, self.registry, self.clock, JST)

    async def tick(self) -> None:
        self.wake = await self.loop.tick(self.clock.now())
        await super().tick()
        if self.reply is not None:
            for payload in self.link.requests():
                if self.row(payload["request_id"]).status == "pending":
                    await self.ack(payload["request_id"], *self.reply)
        await self.loop.settle()

    async def restart(self, down_s: float) -> None:
        """down_s 秒止めてから起動し直す。"""
        await self.loop.stop()
        self.clock.advance(down_s)
        self.loop = self.new_loop()
        await self.tracker.restore(self.clock.now())
        await self.loop.restore(self.clock.now())
        await self.tick()

    def sent(self) -> list[tuple[float, str]]:
        """送った request の（T0 からの planned_at の秒, op）。再送は除く。"""
        found: dict[str, tuple[float, str]] = {}
        for p in self.link.requests():
            planned = datetime.fromisoformat(p["schedule"]["planned_at"])
            found[p["request_id"]] = ((planned - T0).total_seconds(), p["op"])
        return list(found.values())

    def runs(self) -> list[ScheduleRunRecord]:
        return list(self.store.runs_by_id.values())

    def results(self) -> list[tuple[str, str | None]]:
        return [(r.result, r.detail) for r in self.runs()]

    async def receive(self, device: str, kind: str, payload: dict[str, Any]) -> None:
        if device != CPP:
            return await super().receive(device, kind, payload)
        message = encode(build(self.device, kind, payload))
        assert self.ingestor.handle(topic(device, kind), message, self.clock.now()).accepted
        await self.tracker.settle()

    async def soil(self, value: float, quality: str = "good") -> None:
        channels = [{"channel": "soil", "unit": "pct", "period_ms": 10000}]
        await self.receive(CPP, "state", state_payload(channels=channels))
        row = reading("soil", value, unit="pct", quality=quality)
        await self.receive(CPP, "telemetry", {"readings": [row]})


@pytest.fixture
def rig() -> ScheduleRig:
    return ScheduleRig()


async def test_pulse_fires_at_the_planned_time(rig: ScheduleRig) -> None:
    record = await rig.loop.create(pulse())
    assert rig.loop.next_at(record.id) == at(60)
    await rig.tick()
    assert rig.wake == at(60)
    await rig.run_for(59.5)
    assert rig.link.requests() == []
    rig.clock.advance(0.7)  # 少し遅れて拾っても、planned_at は予定時刻ちょうど
    await rig.tick()
    (payload,) = rig.link.requests()
    assert payload == {
        "request_id": schedule_request_id(record.id, at(60)),
        "kind": "schedule",
        "target": CPP,
        "op": "set_actuator",
        "args": {"id": "pump", "level": 1000},
        "lease_s": 20,
        "schedule": {"id": record.id, "planned_at": "2026-12-12T03:01:00.000Z"},
    }
    assert validate(build(builder("app-01", rig.clock), "request", payload)) == []
    (run,) = rig.runs()
    assert (run.planned_at, run.result, run.request_id) == (at(60), "done", payload["request_id"])
    row = rig.row(payload["request_id"])
    assert (row.origin, row.schedule_id, row.planned_at) == ("schedule", record.id, at(60))
    assert rig.loop.next_at(record.id) == at(60) + timedelta(days=1)


async def test_same_occurrence_fired_twice_sends_once(rig: ScheduleRig) -> None:
    """同じ予定を並行で2回発火させても request は1回（第7章）。"""
    record = await rig.loop.create(pulse())
    other = rig.new_loop()
    await other.restore(rig.clock.now())
    rig.clock.advance(60)
    fired = await asyncio.gather(
        rig.loop.fire(record.id, at(60)),
        other.fire(record.id, at(60)),
        rig.loop.fire(record.id, at(60)),
    )
    assert sum(run is not None for run in fired) == 1
    await rig.tick()
    await other.tick(rig.clock.now())
    await rig.tick()
    assert rig.sent() == [(60, "set_actuator")]
    assert len(rig.runs()) == len(rig.store.requests_by_id) == 1


@pytest.mark.parametrize(
    ("down_s", "sent", "result"),
    [(120, [(60, "set_actuator")], ("done", None)), (120.5, [], ("skipped", "missed"))],
)
async def test_pulse_missed_while_stopped(
    rig: ScheduleRig, down_s: float, sent: list[Any], result: tuple[str, str | None]
) -> None:
    """予定から60秒以内に拾えば実行し、過ぎていたら missed だけを残す（第7章）。"""
    await rig.loop.create(pulse())
    await rig.restart(down_s)
    assert rig.sent() == sent
    assert rig.results() == [result]


async def test_missed_pulses_are_not_run_together(rig: ScheduleRig) -> None:
    record = await rig.loop.create(pulse())
    await rig.restart(3 * 24 * 3600 + 90)  # 4回目は30秒前
    assert rig.results() == [("skipped", "missed")] * 3 + [("done", None)]
    days = [(r.planned_at - T0).total_seconds() for r in rig.runs()]
    assert days == [60 + 86400 * d for d in range(4)]
    assert len(rig.link.requests()) == 1
    await rig.restart(0)  # もう一度起動しても、記録済みの予定は変わらない
    assert len(rig.runs()) == 4 and len(rig.link.requests()) == 1
    assert rig.loop.next_at(record.id) == at(60 + 86400 * 4)


async def test_window_renews_on_the_grid_and_releases_at_the_end(rig: ScheduleRig) -> None:
    record = await rig.loop.create(window())
    await rig.run_for(59.8, step=0.7)
    await rig.run_for(150, step=0.3)  # 予定の時刻ちょうどには見ないが、ずれは溜まらない
    grid = [60 + 20 * k for k in range(6)]
    assert rig.sent() == [*((s, "set_actuator") for s in grid), (180, "release")]
    for payload in rig.link.requests():
        planned = datetime.fromisoformat(payload["schedule"]["planned_at"])
        assert payload["request_id"] == schedule_request_id(record.id, planned)
        assert payload.get("lease_s") == (None if payload["op"] == "release" else 60)
    assert rig.link.requests()[-1]["args"] == {"id": "led_grow"}
    (run,) = await rig.store.schedule_runs(record.id, limit=10)
    assert (run.result, run.renewals, run.renewals_failed) == ("done", 5, 0)
    assert (run.ends_at, run.ended_at is not None) == (at(180), True)
    assert rig.loop.running_until(record.id) is None
    assert rig.loop.next_at(record.id) == at(60 + 86400)


async def test_window_goes_on_after_rejected_and_failed(rig: ScheduleRig) -> None:
    record = await rig.loop.create(window())
    rig.reply = ("rejected", "lower_priority")
    await rig.run_for(85)
    rig.reply = ("failed", "target_offline")
    await rig.run_for(20)
    rig.reply = ("done", None)
    await rig.run_for(80)
    assert [s for s, _ in rig.sent()] == [60, 80, 100, 120, 140, 160, 180]
    (run,) = await rig.store.schedule_runs(record.id, limit=10)
    assert (run.result, run.detail) == ("rejected", "lower_priority")
    assert (run.renewals, run.renewals_failed) == (5, 2)
    results = [result for _, result in rig.store.renewals.values()]
    assert results == ["rejected", "failed", "done", "done", "done"]


async def test_window_goes_on_while_disconnected(rig: ScheduleRig) -> None:
    record = await rig.loop.create(window())
    rig.link.connected = False
    await rig.run_for(85)
    rig.link.connected = True
    await rig.run_for(20)
    assert rig.sent() == [(100, "set_actuator")]
    (run,) = await rig.store.schedule_runs(record.id, limit=10)
    assert (run.result, run.detail) == ("failed", "mqtt_disconnected")
    assert (run.renewals, run.renewals_failed) == (2, 1)


async def test_window_continues_after_a_restart(rig: ScheduleRig) -> None:
    """再起動しても request_id は同じ。次の送り直しの時刻から続ける（第7章）。"""
    without = ScheduleRig()
    for r in (rig, without):
        await r.loop.create(window())
        await r.run_for(85)
    await rig.restart(20)  # 85 → 105秒：100秒の分は送らない
    await without.run_for(20)
    for r in (rig, without):
        await r.run_for(80)
    assert [s for s, _ in rig.sent()] == [60, 80, 120, 140, 160, 180]
    ids = [p["request_id"] for p in rig.link.requests()]
    expected = [p["request_id"] for p in without.link.requests()]
    assert ids == [i for i in expected if i != schedule_request_id(1, at(100))]
    assert rig.results() == [("done", None)]


async def test_restart_exactly_on_the_grid_sends_that_renewal_once(rig: ScheduleRig) -> None:
    await rig.loop.create(window())
    await rig.run_for(70)
    await rig.restart(10)
    assert [s for s, _ in rig.sent()] == [60, 80]
    await rig.restart(0)  # 同じ時刻にもう一度起動しても、送り直しの行があるので送らない
    assert [s for s, _ in rig.sent()] == [60, 80]


async def test_window_without_a_run_is_resumed(rig: ScheduleRig) -> None:
    record = await rig.loop.create(window())
    await rig.restart(85)
    assert rig.results() == [("resumed", None)]
    await rig.run_for(100)
    assert [s for s, _ in rig.sent()] == [100, 120, 140, 160, 180]
    (run,) = await rig.store.schedule_runs(record.id, limit=10)
    assert (run.planned_at, run.result, run.request_id) == (at(60), "resumed", None)
    assert run.renewals == 4


async def test_unfinished_results_are_failed_after_a_restart(rig: ScheduleRig) -> None:
    rig.reply = None
    await rig.loop.create(window())
    await rig.run_for(70)
    await rig.restart(1)
    assert rig.results() == [("failed", "restarted")]
    await rig.run_for(10)
    assert [result for _, result in rig.store.renewals.values()] == ["sent"]
    await rig.restart(1)
    assert [result for _, result in rig.store.renewals.values()] == ["failed"]


@pytest.mark.parametrize(("down_s", "released"), [(100, True), (159, True), (160, False)])
async def test_window_that_ended_while_stopped(
    rig: ScheduleRig, down_s: float, released: bool
) -> None:
    """E を過ぎてもリースが残りうる60秒以内なら release を送る。過ぎていれば送らない。"""
    await rig.loop.create(window())
    await rig.run_for(80)
    await rig.restart(down_s)
    assert ((180, "release") in rig.sent()) is released
    assert rig.runs()[0].ended_at is not None
    await rig.restart(0)
    assert len(rig.sent()) == 2 + released


DAY = 24 * 3600


async def test_windows_missed_while_stopped_are_recorded(rig: ScheduleRig) -> None:
    """OQ-19 (2)：停止中に丸ごと過ぎた window は、直近7日の分だけ missed を残す。何も送らない。"""
    record = await rig.loop.create(window())
    await rig.restart(10 * DAY)  # 毎日 60〜180秒の区間が10回過ぎた
    assert rig.results() == [("skipped", "missed")] * 7
    days = [(r.planned_at - T0).total_seconds() for r in rig.runs()]
    assert days == [60 + DAY * d for d in range(3, 10)]
    assert all(r.request_id is None and r.ended_at is None for r in rig.runs())
    await rig.restart(0)
    assert len(rig.runs()) == 7 and rig.link.requests() == []
    assert rig.loop.next_at(record.id) == at(60 + DAY * 10)


async def test_missed_windows_before_the_current_one(rig: ScheduleRig) -> None:
    await rig.loop.create(window())
    await rig.run_for(200)  # 1回目は実行した
    await rig.restart(2 * DAY - 100)  # 2日目は過ぎ、3日目の途中（100秒）
    assert rig.results() == [("done", None), ("skipped", "missed"), ("resumed", None)]
    await rig.run_for(0.5)
    assert rig.sent()[-1] == (2 * DAY + 100, "set_actuator")


async def test_window_created_midway_waits_for_the_next_start(rig: ScheduleRig) -> None:
    """OQ-19 (1)：区間の途中で作ったら次の開始まで待つ。その間に起動し直しても同じ。"""
    rig.clock.advance(90)
    record = await rig.loop.create(window())
    for _ in range(2):
        await rig.run_for(10)
        await rig.restart(5)
    await rig.run_for(100)
    assert rig.runs() == [] and rig.link.requests() == []
    assert rig.loop.next_at(record.id) == at(60 + DAY)


async def test_edited_window_that_overlaps_the_old_run_leaves_no_record(rig: ScheduleRig) -> None:
    """OQ-17：元の回と重なる予定は、起動し直しても始めず、missed にもしない。"""
    record = await rig.loop.create(window())
    await rig.run_for(70)
    await rig.loop.update(record.id, window("12:02", "12:10"))
    await rig.run_for(130)
    await rig.restart(10)  # 新しい区間の途中
    await rig.restart(600)  # 新しい区間も過ぎた
    assert rig.results() == [("done", None)]
    assert rig.sent()[-1] == (180, "release")


# ---------------------------------------------------------------- skip_if


@pytest.mark.parametrize("definition", [pulse(skip_if=(WET,)), window(skip_if=(WET,))])
async def test_skip_if_met(rig: ScheduleRig, definition: Any) -> None:
    record = await rig.loop.create(definition)
    rig.clock.advance(55)
    await rig.soil(60)
    await rig.run_for(150)
    assert rig.link.requests() == []
    (run,) = rig.runs()
    assert (run.result, run.detail, run.request_id) == ("skipped", "skip_if", None)
    assert rig.loop.running_until(record.id) is None
    await rig.restart(0)  # 見送った window は、区間の途中で起動し直しても始めない
    assert rig.link.requests() == []


async def test_skipped_window_is_not_resumed(rig: ScheduleRig) -> None:
    await rig.loop.create(window(skip_if=(WET,)))
    rig.clock.advance(55)
    await rig.soil(60)
    await rig.run_for(10)
    await rig.restart(20)
    await rig.run_for(30)
    assert rig.link.requests() == [] and rig.results() == [("skipped", "skip_if")]


async def test_skip_if_uses_the_latest_value(rig: ScheduleRig) -> None:
    await rig.loop.create(pulse(skip_if=(WET,)))
    await rig.soil(90)
    rig.clock.advance(55)
    await rig.soil(59.9)
    await rig.run_for(6)
    assert rig.results() == [("done", None)]


@pytest.mark.parametrize("case", ["stale", "fault", "no value", "unknown device"])
async def test_skip_if_that_cannot_be_judged_is_sent(rig: ScheduleRig, case: str) -> None:
    await rig.loop.create(pulse(skip_if=(WET,)))
    rig.clock.advance(25 if case == "stale" else 55)  # 周期10秒の3倍を超える
    if case != "no value":
        await rig.soil(90, "fault" if case == "fault" else "good")
    if case == "unknown device":
        await rig.receive(CPP, "state", state_payload(bridged_by="gw-01"))
    rig.clock.advance(60 - (rig.clock.now() - T0).total_seconds())
    await rig.tick()
    assert rig.results() == [("done", None)]


OTHERS = (
    Condition(CPP, "lux", ">=", 100),  # 受信していないチャネル：判定できない
    Condition("mcu-c-01", "soil", ">=", 0),  # 知らない機器：判定できない
)


@pytest.mark.parametrize(
    ("conditions", "result"),
    [
        ((Condition(CPP, "soil", "<", 10), WET), ("skipped", "skip_if")),
        ((*OTHERS, WET), ("skipped", "skip_if")),
        ((Condition(CPP, "soil", "<", 10), Condition(CPP, "soil", ">", 90)), ("done", None)),
        ((*OTHERS, Condition(CPP, "soil", "<", 10)), ("done", None)),
        (OTHERS, ("done", None)),
    ],
)
async def test_any_one_condition_skips(
    rig: ScheduleRig, conditions: tuple[Condition, ...], result: tuple[str, str | None]
) -> None:
    """OQ-16：どれか1つが成立したら見送る。判定できない条件は成立しないものとして扱う。"""
    await rig.loop.create(pulse(skip_if=conditions))
    rig.clock.advance(55)
    await rig.soil(60)
    await rig.run_for(6)
    assert rig.results() == [result]


def test_operators() -> None:
    met = {
        op: [Condition(CPP, "soil", op, 60).holds(v) for v in (59, 60, 61)]
        for op in (">=", "<=", ">", "<")
    }
    assert met == {
        ">=": [False, True, True],
        "<=": [True, True, False],
        ">": [False, False, True],
        "<": [True, False, False],
    }


# ---------------------------------------------------------------- 編集・無効化・削除


async def test_edit_recomputes_the_next_time(rig: ScheduleRig) -> None:
    record = await rig.loop.create(pulse())
    assert await rig.loop.update(record.id, pulse("12:05")) is not None
    assert rig.loop.next_at(record.id) == at(300)
    await rig.run_for(70)
    assert rig.link.requests() == []
    await rig.loop.update(record.id, pulse("12:01"))  # 過ぎた時刻にしても、さかのぼらない
    assert rig.loop.next_at(record.id) == at(60 + 86400)
    await rig.loop.update(record.id, pulse("12:05", enabled=False))
    assert rig.loop.next_at(record.id) is None
    await rig.run_for(300)
    assert rig.link.requests() == [] and rig.runs() == []
    await rig.loop.update(record.id, pulse("12:05"))  # 無効だった間の予定は missed にしない
    await rig.restart(0)
    assert rig.runs() == []
    assert await rig.loop.update(99, pulse()) is None
    assert await rig.loop.delete(99) is False


async def test_running_window_keeps_its_content_when_edited(rig: ScheduleRig) -> None:
    """編集したら、その回の終わりまで元の内容で続ける。再起動をまたいでも同じ（第7章）。"""
    record = await rig.loop.create(window())
    await rig.run_for(70)
    edited = window("12:02", "12:10", action=Action(CPP, "fan_main", 100))
    await rig.loop.update(record.id, edited)
    assert rig.loop.next_at(record.id) == at(120 + 86400)  # 続いている回の間の予定は始めない
    await rig.run_for(15)
    await rig.restart(10)
    await rig.run_for(100)
    assert rig.sent() == [
        (60, "set_actuator"),
        (80, "set_actuator"),
        (100, "set_actuator"),
        (120, "set_actuator"),
        (140, "set_actuator"),
        (160, "set_actuator"),
        (180, "release"),
    ]
    assert {p["args"]["id"] for p in rig.link.requests()} == {"led_grow"}
    assert len(rig.runs()) == 1


@pytest.mark.parametrize("how", ["disable", "delete"])
async def test_disabling_or_deleting_stops_the_window(rig: ScheduleRig, how: str) -> None:
    record = await rig.loop.create(window())
    await rig.run_for(85)
    if how == "disable":
        await rig.loop.update(record.id, window(enabled=False))
    else:
        assert await rig.loop.delete(record.id)
    await rig.tick()
    # planned_at は現在時刻からでなく、次の送り直しの時刻（OQ-18）
    assert rig.sent() == [(60, "set_actuator"), (80, "set_actuator"), (100, "release")]
    assert rig.runs()[0].ended_at == at(85)
    await rig.restart(1)
    if how == "disable":
        await rig.loop.update(record.id, window())
        assert rig.loop.next_at(record.id) == at(60 + 86400)
        await rig.restart(1)  # 止めた回は、起動し直しても続けない
    await rig.run_for(120)
    assert len(rig.sent()) == 3


@pytest.mark.parametrize(
    ("how", "sent_at", "ended_at"), [("expire", 170, 180), ("disable", 80, 84), ("delete", 80, 84)]
)
async def test_ended_window_is_not_resent(
    rig: ScheduleRig, how: str, sent_at: float, ended_at: float
) -> None:
    """OQ-20：終わった window の応答待ちの送り直しは再送せず、結果だけを期限まで待つ。"""
    rig.reply = None
    record = await rig.loop.create(window())
    rig.clock.advance(60)
    await rig.tick()
    rig.clock.advance(sent_at - 60)
    await rig.tick()
    renewal = rig.link.requests()[-1]["request_id"]
    await rig.run_for(ended_at - sent_at)
    if how == "disable":
        await rig.loop.update(record.id, window(enabled=False))
    elif how == "delete":
        await rig.loop.delete(record.id)
    sends = [p["request_id"] for p in rig.link.requests()]
    await rig.run_for(sent_at + 19.5 - ended_at)
    after = rig.link.requests()[len(sends) :]
    assert {p["op"] for p in after} <= {"release"}
    release = next(p["request_id"] for p in rig.link.requests() if p["op"] == "release")
    assert rig.row(renewal).status == "pending"
    await rig.run_for(20)
    assert (rig.row(renewal).status, rig.row(renewal).detail) == ("failed", "no_response")
    # release はいつもどおり再送する
    assert [p["request_id"] for p in rig.link.requests()].count(release) == 4


async def test_deleted_id_is_not_reused(rig: ScheduleRig) -> None:
    first = await rig.loop.create(pulse())
    await rig.loop.delete(first.id)
    assert (await rig.loop.create(pulse())).id != first.id


async def test_bad_definition_is_refused(rig: ScheduleRig) -> None:
    for action in (Action(CPP, "pump", 1001, 20), Action("Bad Name", "pump", 1, 20)):
        with pytest.raises(RequestInvalidError):
            await rig.loop.create(pulse(action=action))
    assert rig.store.schedules_by_id == {}


# ---------------------------------------------------------------- 停止と失敗


async def test_stop_sends_no_release(rig: ScheduleRig) -> None:
    record = await rig.loop.create(window())
    await rig.run_for(65)
    rig.tracker.close()
    assert await rig.loop.tick(at(80)) is None
    for change in (
        rig.loop.create(pulse()),
        rig.loop.update(record.id, pulse()),
        rig.loop.delete(record.id),
    ):
        with pytest.raises(NotAcceptingError):
            await change
    await rig.loop.stop()
    assert rig.sent() == [(60, "set_actuator")] and rig.runs()[0].ended_at is None


async def test_one_failure_does_not_stop_the_others(rig: ScheduleRig) -> None:
    await rig.loop.create(pulse())
    await rig.loop.create(pulse())
    rig.clock.advance(60)
    rig.store.failures.append(RuntimeError("だめ"))
    with pytest.raises(ExceptionGroup):
        await rig.tick()
    await rig.tick()  # Ticker が呼び直す：失敗した予定も1回だけ実行する
    assert [(r.schedule_id, r.result) for r in rig.runs()] == [(2, "done"), (1, "done")]


async def test_failed_registration_is_recorded(
    rig: ScheduleRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.loop.create(pulse())
    rig.clock.advance(60)

    async def fail(*_: object, **__: object) -> None:
        raise RuntimeError("だめ")

    with monkeypatch.context() as patch:
        patch.setattr(rig.tracker, "submit", fail)
        with pytest.raises(ExceptionGroup):
            await rig.tick()
    await rig.tick()
    assert rig.results() == [("failed", None)] and rig.link.requests() == []


async def test_other_requests_are_ignored(rig: ScheduleRig) -> None:
    await rig.submit(Command(CPP, "release", {"id": "pump"}))
    assert rig.runs() == []
    ref = ScheduleRef(12, jst("2026-11-21T07:00"))
    assert ref.request_id == schedule_request_id(12, jst("2026-11-21T07:00"))


async def test_long_pause_resumes_the_window(rig: ScheduleRig) -> None:
    """プロセスは動いたまま長く止まった（OS のスリープなど）ときも、途中から続ける。"""
    await rig.loop.create(window())
    rig.clock.advance(105)
    await rig.tick()
    await rig.run_for(20)
    assert rig.sent() == [(120, "set_actuator")]
    assert rig.results() == [("resumed", None)]
    await rig.loop.create(replace(window("12:03", "12:04")))
    rig.clock.advance(3600)  # 区間ごと過ぎた
    await rig.tick()
    assert rig.results() == [("resumed", None), ("skipped", "missed")]
    assert len(rig.sent()) == 1


async def test_running_loop_wakes_up_by_itself(rig: ScheduleRig) -> None:
    rig.loop.start()
    rig.clock.advance(60)
    await rig.loop.create(pulse("12:02"))
    rig.clock.advance(60)
    await rig.loop.create(pulse("23:00"))  # 定義の変更で起きる
    for _ in range(100):
        await asyncio.sleep(0)
        if rig.runs():
            break
    await rig.loop.stop()
    assert [r.planned_at for r in rig.runs()] == [at(120)]
