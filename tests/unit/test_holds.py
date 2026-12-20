"""HoldManager：保持の更新の時刻・終了・解除（詳細設計 第6章「保持」、D1）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from envmgr.constants import CONTRACT_LEASE_S, HOLD_LEASE_S
from envmgr.domain.holds import due_renewal, next_wake, until_error
from envmgr.services.holds import HoldManager, HoldUntilError
from envmgr.services.records import HoldRecord
from envmgr.services.requests import NotAcceptingError, RequestInvalidError
from tests.helpers import T0
from tests.records import at
from tests.unit.test_requests import Rig

MINUTE = timedelta(minutes=1)
UNTIL = T0 + 15 * MINUTE


class HoldRig(Rig):
    def __init__(self, lease_s: int = HOLD_LEASE_S) -> None:
        super().__init__()
        self.abnormal: list[HoldRecord] = []
        self.holds = HoldManager(
            self.store,
            self.tracker,
            self.clock,
            lease_s=lease_s,
            interval_s=lease_s / 3,
            on_abnormal_end=self.abnormal.append,
        )
        self.sent: list[tuple[float, str, str]] = []
        """(開始からの秒, op, request_id)。再送は除く。"""
        self.reply: tuple[str, str | None] | None = ("done", None)
        """送ったものへの自動の応答。None なら応答しない。"""
        self.limits: dict[str, Any] = {}
        """自動の応答に付ける limited・applied。"""

    async def tick(self) -> None:
        self.hold_wake = await self.holds.tick(self.clock.now())
        await super().tick()
        known = {request_id for _, _, request_id in self.sent}
        for payload in self.link.requests():
            if payload["request_id"] in known:
                continue
            known.add(payload["request_id"])
            elapsed = (self.clock.now() - T0).total_seconds()
            self.sent.append((elapsed, payload["op"], payload["request_id"]))
            if self.reply is not None:
                await self.ack(payload["request_id"], *self.reply, **self.limits)
        await self.holds.settle()

    async def start(
        self, until: datetime = UNTIL, level: int = 500, actuator: str = "pump"
    ) -> HoldRecord:
        hold, _ = await self.holds.start_hold(
            target="mcu-cpp-01",
            actuator_id=actuator,
            level=level,
            until=until,
            created_by="user:io",
        )
        await self.tick()
        return hold

    def stored(self, hold: HoldRecord) -> tuple[str, str | None]:
        row = self.store.holds_by_id[hold.id]
        return row.status, row.end_reason

    def times(self, op: str = "set_actuator") -> list[float]:
        return [t for t, o, _ in self.sent if o == op]


@pytest.fixture
def rig() -> HoldRig:
    return HoldRig()


def test_rules() -> None:
    every = timedelta(seconds=20)
    assert due_renewal(at(0), every, 0, at(60), at(19.9)) is None
    assert due_renewal(at(0), every, 0, at(60), at(20)) == 1
    assert due_renewal(at(0), every, 1, at(60), at(21)) is None
    assert due_renewal(at(0), every, 0, at(600), at(59)) == 2  # 遅れた分は最新の1回だけ
    assert due_renewal(at(0), every, 2, at(60), at(60)) is None  # 終わりの時刻には送らない
    assert next_wake(at(0), every, 1, at(60)) == at(40)
    assert next_wake(at(0), every, 2, at(50)) == at(50)
    assert until_error(T0, T0) is not None and until_error(T0 - MINUTE, T0) is not None
    assert until_error(T0 + timedelta(hours=24), T0) is None
    assert until_error(T0 + timedelta(hours=24, seconds=1), T0) is not None


async def test_renews_every_20s_from_the_start_with_new_ids(rig: HoldRig) -> None:
    hold = await rig.start(at(120))
    # 0.3秒きざみ：予定の時刻ちょうどには見ないが、ずれは溜まらない
    await rig.run_for(119.7, step=0.3)
    assert rig.times() == pytest.approx([0, 20.1, 40.2, 60, 80.1, 100.2])
    ids = [request_id for _, _, request_id in rig.sent]
    assert len(set(ids)) == len(ids) == 6
    first = rig.link.requests()[0]
    assert (first["kind"], first["lease_s"]) == ("manual", 60)
    for payload in rig.link.requests():
        assert {**payload, "request_id": ""} == {**first, "request_id": ""}
    rows = rig.store.requests_by_id.values()
    assert {(r.origin, r.hold_id, r.created_by) for r in rows} == {("hold", hold.id, "user:io")}

    await rig.run_for(60, step=0.5)  # 保持時間の終わり：release は送らない
    assert rig.stored(hold) == ("ended", "expired")
    assert len(rig.sent) == 6 and rig.times("release") == []
    assert rig.holds.active(hold.id) is None and rig.abnormal == []


async def test_does_not_wait_for_the_previous_reply(rig: HoldRig) -> None:
    rig.reply = ("accepted", None)  # 受理だけで結果が来ない
    hold = await rig.start()
    await rig.run_for(59.5)
    assert rig.times() == [0, 20, 40]
    assert rig.stored(hold) == ("active", None)
    await rig.run_for(0.5)  # 最初の request が受理から60秒で failed
    assert rig.stored(hold) == ("ended", "failed")


async def test_limited_follows_the_last_done(rig: HoldRig) -> None:
    """更新の done が limited でも保持は続く。丸めが解けたら消える（v0.2.9 #67）。"""
    hold = await rig.start()
    assert rig.holds.limited(hold.id) is None  # limited が無ければ分からない
    rig.limits = {"limited": True, "applied": {"level": 200}}
    await rig.run_for(20)
    found = rig.holds.limited(hold.id)
    assert found is not None and found.applied == {"level": 200}
    assert rig.stored(hold) == ("active", None) and rig.abnormal == []
    rig.limits = {"limited": False, "applied": {"level": 500}}
    await rig.run_for(20)
    assert rig.holds.limited(hold.id) is None
    rig.limits = {"limited": True}
    await rig.run_for(20)
    assert rig.holds.limited(hold.id) is not None
    await rig.holds.release(hold.id, "user:io")
    assert rig.holds.limited(hold.id) is None


@pytest.mark.parametrize(
    ("reply", "reason"),
    [(("rejected", "lower_priority"), "rejected"), (("failed", "target_offline"), "failed")],
)
async def test_bad_renewal_ends_the_hold(
    rig: HoldRig, reply: tuple[str, str | None], reason: str
) -> None:
    hold = await rig.start()
    rig.reply = reply
    await rig.run_for(60)
    assert rig.times() == [0, 20] and rig.times("release") == []
    assert rig.stored(hold) == ("ended", reason)
    assert [(h.id, h.end_reason) for h in rig.abnormal] == [(hold.id, reason)]


async def test_release_sends_one_release(rig: HoldRig) -> None:
    hold = await rig.start()
    await rig.run_for(25)
    record = await rig.holds.release(hold.id, "user:other")
    await rig.tick()
    assert record is not None and (record.origin, record.hold_id) == ("hold", hold.id)
    assert rig.link.requests()[-1] == {
        "request_id": record.request_id,
        "kind": "manual",
        "target": "mcu-cpp-01",
        "op": "release",
        "args": {"id": "pump"},
    }
    await rig.run_for(60)
    assert (rig.times(), rig.times("release")) == ([0, 20], [25])
    assert rig.stored(hold) == ("ended", "released") and rig.abnormal == []
    assert await rig.holds.release(hold.id, "user:io") is None  # もう終わっている


async def test_new_hold_supersedes_only_the_same_output(rig: HoldRig) -> None:
    old = await rig.start(level=100)
    other = await rig.start(actuator="fan_main")
    await rig.run_for(10)
    new = await rig.start(level=900)
    assert rig.stored(old) == ("ended", "superseded")
    assert rig.stored(new) == rig.stored(other) == ("active", None)
    assert rig.holds.active_for("mcu-cpp-01", "pump") == new
    await rig.run_for(25)
    pump = [p["args"]["level"] for p in rig.link.requests() if p["args"]["id"] == "pump"]
    assert pump == [100, 900, 900]  # 古い保持は20秒の更新を送らない
    assert rig.times("release") == [] and rig.abnormal == []


async def test_restart_does_not_resume(rig: HoldRig) -> None:
    hold = await rig.start()
    await rig.holds.stop()
    await rig.tracker.stop()
    assert rig.times("release") == [] and rig.stored(hold) == ("active", None)
    with pytest.raises(NotAcceptingError):
        await rig.start()
    again = HoldManager(rig.store, rig.tracker, rig.clock)
    await again.restore(at(30))
    assert rig.stored(hold) == ("ended", "restarted")
    assert again.active_for("mcu-cpp-01", "pump") is None
    assert await again.tick(at(60)) is None


async def test_cannot_send_at_the_start(rig: HoldRig) -> None:
    rig.link.connected = False
    hold = await rig.start()
    assert (hold.status, hold.end_reason) == ("ended", "failed")
    assert rig.stored(hold) == ("ended", "failed")
    assert len(rig.abnormal) == 1


async def test_bad_input_changes_nothing(rig: HoldRig) -> None:
    hold = await rig.start()
    with pytest.raises(RequestInvalidError):
        await rig.start(level=1001)
    with pytest.raises(HoldUntilError):
        await rig.start(until=T0)
    assert len(rig.store.holds_by_id) == 1 and rig.stored(hold) == ("active", None)


async def test_contract_lease() -> None:
    """契約シナリオの値：lease_s 9、3秒ごと、15秒間。"""
    rig = HoldRig(CONTRACT_LEASE_S)
    await rig.start(at(15))
    await rig.run_for(30)
    assert rig.times() == [0, 3, 6, 9, 12]
    assert {p["lease_s"] for p in rig.link.requests()} == {9}


@pytest.mark.parametrize("reason", ["released", "superseded", "expired"])
async def test_ended_hold_is_not_resent(rig: HoldRig, reason: str) -> None:
    """OQ-13：保持が終わったら、応答待ちの更新は再送せず、結果だけを期限まで待つ。"""
    rig.reply = None
    hold = await rig.start(until=at(4), level=100)
    await rig.run_for(2)
    if reason == "released":
        await rig.holds.release(hold.id, "user:io")
    elif reason == "superseded":
        await rig.start(level=900)
    await rig.run_for(17.5)
    assert rig.stored(hold) == ("ended", reason)
    first = rig.sent[0][2]
    sends = [p["request_id"] for p in rig.link.requests()]
    assert sends.count(first) == 1
    if reason != "expired":  # 解除の release や新しい保持の request は、いつもどおり再送する
        assert sends.count(rig.sent[1][2]) == 4
    assert rig.row(first).status == "pending"
    await rig.run_for(0.5)
    assert (rig.row(first).status, rig.row(first).detail) == ("failed", "no_response")


async def test_result_after_the_hold_ended_is_still_recorded(rig: HoldRig) -> None:
    rig.reply = None
    hold = await rig.start(until=at(4))
    await rig.run_for(6)
    request_id = rig.sent[0][2]
    await rig.ack(request_id, "accepted")
    await rig.run_for(59.5)
    assert rig.row(request_id).status == "accepted"  # 受理から60秒は変わらない
    await rig.ack(request_id, "done")
    assert rig.row(request_id).status == "done"
    assert rig.stored(hold) == ("ended", "expired")


async def test_other_holds_keep_resending(rig: HoldRig) -> None:
    rig.reply = None
    ended = await rig.start()
    await rig.start(actuator="fan_main")
    await rig.holds.release(ended.id, "user:io")
    await rig.run_for(15)
    fan = [p for p in rig.link.requests() if p["args"]["id"] == "fan_main"]
    assert len(fan) == 4
