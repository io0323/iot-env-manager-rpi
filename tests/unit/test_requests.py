"""要求の規則（domain/requests.py）と RequestTracker（詳細設計 第6章、共通仕様 第4章）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import aiomqtt
import pytest
from iotspec.clock import VirtualClock
from iotspec.profile import PROFILE_DIR
from iotspec.schema import validate
from ulid import ULID

from envmgr.adapters.profiles import ProfileStore
from envmgr.domain.requests import Fail, Progress, Send, Wait, next_action
from envmgr.services.ingestor import Ingestor
from envmgr.services.registry import DeviceRegistry
from envmgr.services.requests import (
    Command,
    NotAcceptingError,
    RequestInvalidError,
    RequestTracker,
)
from tests.helpers import (
    T0,
    FakeLink,
    build,
    builder,
    encode,
    state_payload,
    topic,
    virtual_clock,
    wait_until,
)
from tests.memory import MemoryRepository
from tests.records import at

CMD_ID = "01JD3R0A000000000000000000"
FAN = Command("mcu-cpp-01", "set_actuator", {"id": "fan_main", "level": 300}, 20)


# ---------------------------------------------------------------- next_action


def test_unanswered_request_is_resent_at_5_10_15_and_fails_at_20() -> None:
    state, sent = Progress("pending"), list[float]()
    for tenth in range(250):
        now = at(tenth / 10)
        action = next_action(state, now)
        if isinstance(action, Send):
            sent.append(tenth / 10)
            state = Progress("pending", state.attempts + 1, state.first_sent_at or now, now)
        elif isinstance(action, Fail):
            assert (tenth / 10, action.detail) == (20.0, "no_response")
            break
    assert sent == [0, 5, 10, 15]


@pytest.mark.parametrize(
    ("state", "seconds", "expected"),
    [
        (Progress("pending"), 0, Send()),
        (Progress("pending", 1, at(0), at(0)), 4.999, Wait(at(5))),
        (Progress("pending", 1, at(0), at(0)), 5, Send()),
        # 再送が遅れても、次の再送まで5秒は待つ
        (Progress("pending", 2, at(0), at(7)), 10, Wait(at(12))),
        (Progress("pending", 4, at(0), at(15)), 19.999, Wait(at(20))),
        (Progress("pending", 3, at(0), at(17)), 18, Wait(at(20))),
        (Progress("pending", 2, at(0), at(7)), 20, Fail("no_response")),
        # 受理のあとは再送せず、受理から60秒で期限
        (Progress("accepted", 1, at(0), at(0), at(3)), 30, Wait(at(63))),
        (Progress("accepted", 1, at(0), at(0), at(3)), 63, Fail("no_result")),
        (Progress("done"), 999, None),
        (Progress("failed"), 999, None),
        (Progress("rejected"), 999, None),
    ],
)
def test_next_action(state: Progress, seconds: float, expected: object) -> None:
    assert next_action(state, at(seconds)) == expected


# ---------------------------------------------------------------- RequestTracker


class Rig:
    """偽物の MqttLink とインメモリの保存で動かす RequestTracker。gw-01 の応答は Ingestor から。"""

    def __init__(self) -> None:
        self.clock: VirtualClock = virtual_clock()
        self.link = FakeLink(clock=self.clock)
        self.store = MemoryRepository()
        self.registry = DeviceRegistry(ProfileStore(PROFILE_DIR))
        self.tracker = RequestTracker(self.store, self.link, self.registry, self.clock)
        self.ingestor = Ingestor("home", self.registry, self.tracker)
        self.gateway = builder("gw-01", self.clock)
        self._builders = {"gw-01": self.gateway}
        self.next: datetime | None = None

    async def run_for(self, seconds: float, step: float = 0.5) -> None:
        for _ in range(round(seconds / step)):
            self.clock.advance(step)
            await self.tick()

    async def tick(self) -> None:
        self.next = await self.tracker.tick(self.clock.now())
        await self.tracker.settle()

    async def submit(self, command: Command = FAN) -> str:
        record = await self.tracker.submit(command, origin="manual", created_by="user:io")
        await self.tick()
        return record.request_id

    async def receive(self, device: str, kind: str, payload: dict[str, Any]) -> None:
        b = self._builders.setdefault(device, builder(device, self.clock))
        where = topic("app-01" if kind == "request/ack" else device, kind)
        result = self.ingestor.handle(where, encode(build(b, kind, payload)), self.clock.now())
        assert result.accepted, result
        await self.tracker.settle()

    async def ack(
        self, request_id: str, status: str, reason: str | None = None, **limits: Any
    ) -> None:
        payload = {"request_id": request_id, "status": status, "reason": reason, **limits}
        if status in ("accepted", "done"):
            payload["cmd_id"] = CMD_ID
        await self.receive("gw-01", "request/ack", payload)

    def row(self, request_id: str) -> Any:
        return self.store.requests_by_id[request_id]


@pytest.fixture
def rig() -> Rig:
    return Rig()


def test_without_resending_only_the_deadline_is_left() -> None:
    """OQ-13：再送をやめても、20秒の期限は変わらない。最初の送信は行う。"""
    sent = Progress("pending", 1, T0, T0, resend=False)
    assert next_action(sent, at(5)) == Wait(at(20))
    assert next_action(sent, at(20)) == Fail("no_response")
    assert next_action(Progress("pending", resend=False), T0) == Send()


async def test_accepted_then_done(rig: Rig) -> None:
    request_id = await rig.submit()
    ULID.from_str(request_id)
    expected = {
        "request_id": request_id,
        "kind": "manual",
        "target": "mcu-cpp-01",
        "op": "set_actuator",
        "args": {"id": "fan_main", "level": 300},
        "lease_s": 20,
    }
    assert rig.link.requests() == [expected]
    assert validate(build(builder("app-01", rig.clock), "request", expected)) == []
    row = rig.row(request_id)
    assert (row.status, row.attempts, row.first_sent_at) == ("pending", 1, T0)

    await rig.run_for(1)
    await rig.ack(request_id, "accepted")
    assert (rig.row(request_id).status, rig.row(request_id).accepted_at) == ("accepted", at(1))
    await rig.run_for(30)
    assert len(rig.link.requests()) == 1  # 受理のあとは再送しない
    await rig.ack(request_id, "done")
    row = rig.row(request_id)
    assert (row.status, row.cmd_id, row.finished_at) == ("done", CMD_ID, at(31))
    await rig.run_for(60)
    assert rig.row(request_id) == row and rig.next is None


@pytest.mark.parametrize(
    "limits",
    [
        {"limited": True, "applied": {"level": 800}},
        {"limited": False, "applied": {"level": 300}},
        {},
    ],
)
async def test_limits_of_done_are_kept(rig: Rig, limits: dict[str, Any]) -> None:
    """done の limited・applied を残す。無ければ None（分からない）。失敗にはしない（#67）。"""
    request_id = await rig.submit()
    await rig.ack(request_id, "done", **limits)
    row = rig.row(request_id)
    assert row.status == "done"
    assert (row.limited, row.applied) == (limits.get("limited"), limits.get("applied"))


async def test_resend_keeps_the_id_and_payload(rig: Rig) -> None:
    sent: list[tuple[str, int]] = []
    publish = rig.link.publish

    async def spy(kind: str, payload: Any) -> Any:
        envelope = await publish(kind, payload)
        sent.append((envelope.msg_id, envelope.seq))
        return envelope

    rig.link.publish = spy  # type: ignore[method-assign]
    request_id = await rig.submit()
    times = [0.0]
    for _ in range(50):
        before = len(sent)
        await rig.run_for(0.5)
        if len(sent) > before:
            times.append((rig.clock.now() - T0).total_seconds())
    assert times == [0, 5, 10, 15]
    assert all(p == rig.link.requests()[0] for p in rig.link.requests())
    assert len({msg_id for msg_id, _ in sent}) == 4  # エンベロープは毎回新しい
    assert [seq for _, seq in sent] == [0, 1, 2, 3]
    row = rig.row(request_id)
    assert (row.status, row.reason, row.detail) == ("failed", "gateway_timeout", "no_response")
    assert (row.attempts, row.finished_at) == (4, at(20))


async def test_no_final_result_fails_60s_after_acceptance(rig: Rig) -> None:
    request_id = await rig.submit()
    await rig.run_for(6)
    await rig.ack(request_id, "accepted")
    await rig.run_for(59.5)
    assert rig.row(request_id).status == "accepted"
    await rig.run_for(0.5)
    row = rig.row(request_id)
    assert (row.status, row.reason, row.detail) == ("failed", "gateway_timeout", "no_result")


@pytest.mark.parametrize(
    ("status", "reason"), [("done", None), ("failed", "target_offline"), ("rejected", "unsafe")]
)
async def test_first_reply_can_be_final(rig: Rig, status: str, reason: str | None) -> None:
    request_id = await rig.submit()
    await rig.ack(request_id, status, reason)
    row = rig.row(request_id)
    assert (row.status, row.reason, row.detail) == (status, reason, None)
    await rig.run_for(30)
    assert len(rig.link.requests()) == 1
    # 終わったあとの重複の応答では何も変わらない
    await rig.ack(request_id, "done")
    assert rig.row(request_id) == row


async def test_late_result_is_kept_apart(rig: Rig) -> None:
    request_id = await rig.submit()
    await rig.run_for(20)
    await rig.ack(request_id, "accepted")
    assert rig.row(request_id).late_status is None  # 結果ではない
    await rig.ack(request_id, "done")
    row = rig.row(request_id)
    assert (row.status, row.late_status) == ("failed", "done")


async def test_not_sent_when_disconnected_or_gateway_offline(rig: Rig) -> None:
    rig.link.connected = False
    first = await rig.submit()
    rig.link.connected = True
    await rig.receive("gw-01", "state", state_payload("offline", mode="NORMAL"))
    second = await rig.submit()
    assert [(rig.row(i).status, rig.row(i).reason) for i in (first, second)] == [
        ("failed", "gateway_timeout")
    ] * 2
    assert [rig.row(i).detail for i in (first, second)] == ["mqtt_disconnected", "gateway_offline"]
    assert rig.link.requests() == [] and rig.row(first).attempts == 0


async def test_target_state_is_left_to_the_gateway(rig: Rig) -> None:
    """gw-01 が不明でも、対象の機器が offline・不明でも送る。"""
    await rig.submit()
    await rig.receive("mcu-cpp-01", "state", state_payload("offline"))
    await rig.submit()
    assert len(rig.link.requests()) == 2


async def test_disconnect_before_the_first_send(rig: Rig) -> None:
    record = await rig.tracker.submit(FAN, origin="manual", created_by="user:io")
    rig.link.connected = False  # 登録と送信の間に切れた
    await rig.tick()
    row = rig.row(record.request_id)
    assert (row.status, row.detail, row.attempts) == ("failed", "mqtt_disconnected", 0)


async def test_failed_send_is_retried(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """送る途中で切れたら1回に数え、つながれば次の再送で届く。"""
    with monkeypatch.context() as patch:

        async def fail(kind: str, payload: Any) -> Any:
            raise aiomqtt.MqttError("切れた")

        patch.setattr(rig.link, "publish", fail)
        request_id = await rig.submit()
    assert rig.row(request_id).attempts == 1
    await rig.run_for(5)
    assert len(rig.link.requests()) == 1
    await rig.ack(request_id, "done")
    assert rig.row(request_id).status == "done"


async def test_deadline_counts_from_the_actual_send(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """送信の上限で待たされた分は、応答を待つ時間に入れない。"""
    publish = rig.link.publish

    async def slow(kind: str, payload: Any) -> Any:
        rig.clock.advance(3)
        return await publish(kind, payload)

    monkeypatch.setattr(rig.link, "publish", slow)
    request_id = await rig.submit()
    assert (rig.row(request_id).first_sent_at, rig.next) == (at(3), at(5))
    await rig.tick()
    assert rig.next == at(8)


@pytest.mark.parametrize(
    "command",
    [
        Command("mcu-cpp-01", "set_actuator", {"id": "fan_main"}),
        Command("mcu-cpp-01", "set_actuator", {"id": "fan_main", "level": 1001}, 20),
        Command("mcu-cpp-01", "set_actuator", {"id": "fan_main", "level": 300}, 601),
        Command("mcu-cpp-01", "set_actuator"),
        Command("mcu-cpp-01", "fly"),
        Command("Bad Device", "get_status"),
        Command("gw-01", "set_mode", {}),
    ],
)
async def test_invalid_payload_is_not_stored_or_sent(rig: Rig, command: Command) -> None:
    with pytest.raises(RequestInvalidError) as caught:
        await rig.submit(command)
    assert all(pointer.startswith("/") for pointer, _ in caught.value.errors)
    assert rig.store.requests_by_id == {} and rig.link.published == []


async def test_restart_fails_what_was_left(rig: Rig) -> None:
    pending, accepted, done = [await rig.submit() for _ in range(3)]
    await rig.ack(accepted, "accepted")
    await rig.ack(done, "done")
    await rig.tracker.stop()
    with pytest.raises(NotAcceptingError):
        await rig.submit()
    assert rig.row(pending).status == "pending"  # 止めただけでは変えない

    again = RequestTracker(rig.store, rig.link, rig.registry, rig.clock)
    await again.restore(at(100))
    for request_id in (pending, accepted):
        row = rig.row(request_id)
        assert (row.status, row.reason, row.detail) == ("failed", "gateway_timeout", "restarted")
    assert rig.row(done).status == "done"
    rig.ingestor.ack_sink = again
    await rig.ack(accepted, "done")
    await again.settle()
    assert rig.row(accepted).late_status == "done"


async def test_running_tracker_wakes_up_by_itself(rig: Rig) -> None:
    rig.tracker.start()
    try:
        sent = rig.link.requests
        await rig.tracker.submit(FAN, origin="manual", created_by="user:io")
        await wait_until(lambda: len(sent()) == 1)
        rig.clock.advance(timedelta(seconds=5))
        await rig.tracker.submit(FAN, origin="manual", created_by="user:io")  # 起こす
        await wait_until(lambda: len(sent()) == 3)
    finally:
        await rig.tracker.stop()
