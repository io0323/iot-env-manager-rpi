"""MQTT 結合（`-m mqtt`）：要求と保持（詳細設計 第6章・第11章）。

相手役は iotspec-sim の gw-01 簡易版。結果は request_rules で決める。
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest
from iotspec.clock import format_ts, parse_ts
from iotspec.ids import schedule_request_id
from iotspec.profile import load_profile
from iotspec.schema import validate
from iotspec.sim.mqtt import BrokerAddress, run_over_mqtt
from iotspec.sim.scenario import load_scenario
from iotspec.sim.simulation import Simulation

from envmgr.config import Settings
from envmgr.constants import CONTRACT_LEASE_S
from envmgr.domain.schedules import DAYS, Action, Definition, Trigger
from envmgr.lifecycle import Container, build_container
from envmgr.services.requests import Command
from tests.helpers import wait_until, wait_until_async
from tests.integration.support import CPP, Observer, Seen, link_of

pytestmark = pytest.mark.mqtt

SCENARIO = """\
name: app04_requests
start: "2026-12-12T00:00:00.000Z"
speed: 1
duration_s: 600
seed: 1
devices:
  - device_id: gw-01
    type: gw_01_lite
    request_rules:
      - {op: set_actuator, actuator: buzzer, result: rejected, reason: unsafe}
      - {op: set_actuator, result: done, done_after_s: 1}
"""

SIGNALS = ", ".join(
    f"{c.channel}: {{kind: constant, value: 20}}" for c in load_profile(CPP).channels
)
WITH_DEVICE = f"""\
{SCENARIO.partition("    request_rules:")[0]}\
    request_rules:
      - {{op: set_actuator, result: cmd, target: mcu-cpp-01}}
  - device_id: mcu-cpp-01
    type: mcu_cpp_01
    signals: {{{SIGNALS}}}
"""
"""指令を mcu-cpp-01 の代役に送り、その cmd/ack の limited・applied を request/ack に写す。"""


@asynccontextmanager
async def gateway(
    broker: BrokerAddress, site: str, tmp_path: Path, text: str = SCENARIO
) -> AsyncIterator[None]:
    path = tmp_path / "requests.yaml"
    path.write_text(text, encoding="utf-8")
    scenario = replace(load_scenario(path, start=datetime.now(UTC)), site=site)
    kill = asyncio.Event()
    task = asyncio.create_task(run_over_mqtt(Simulation(scenario), broker, kill=kill))
    try:
        yield
    finally:
        kill.set()
        await task


@pytest.fixture
async def app(settings: Settings, observer: Observer) -> AsyncIterator[Container]:
    """保持のリースだけを契約シナリオと同じ9秒にして、待ち時間を短くする。"""
    container = build_container(
        settings, os_boot_id=lambda: "os-boot-1", hold_lease_s=CONTRACT_LEASE_S
    )
    await container.start()
    try:
        yield container
    finally:
        await container.stop()


def requests(observer: Observer) -> list[Seen]:
    return [s for s in observer.from_app() if s.kind == "request"]


def acks(observer: Observer, request_id: object) -> Iterator[str]:
    for s in observer.seen:
        if s.kind == "request/ack" and s.payload.get("request_id") == request_id:
            yield str(s.payload["status"])


async def gateway_ready(app: Container) -> None:
    await wait_until(lambda: link_of(app).ready)
    await wait_until(lambda: app.registry.status("gw-01") == "online")


async def test_request_is_accepted_then_done(
    app: Container, observer: Observer, broker: BrokerAddress, site: str, tmp_path: Path
) -> None:
    async with gateway(broker, site, tmp_path):
        await gateway_ready(app)
        for actuator, expected in (("fan_main", "done"), ("buzzer", "rejected")):
            sent = await app.tracker.submit(
                Command(CPP, "set_actuator", {"id": actuator, "level": 300}, 20),
                origin="manual",
                created_by="user:it",
            )
            request_id = sent.request_id

            async def finished(request_id: str = request_id, expected: str = expected) -> bool:
                row = await app.repository.request(request_id)
                return row is not None and row.status == expected

            await wait_until_async(finished)
            row = await app.repository.request(request_id)
            assert row is not None and row.attempts == 1 and row.finished_at is not None
            if expected == "done":
                assert row.accepted_at is not None and row.accepted_at < row.finished_at
                assert list(acks(observer, request_id)) == ["accepted", "done"]
            else:
                assert row.reason == "unsafe"
    assert len(requests(observer)) == 2
    assert all(validate(s.message) == [] for s in requests(observer))
    assert not any(s.kind == "cmd" for s in observer.from_app())


@pytest.mark.parametrize(("lease_s", "limited"), [(60, True), (20, False)])
async def test_limited_comes_back_from_the_device(
    app: Container, broker: BrokerAddress, site: str, tmp_path: Path, lease_s: int, limited: bool
) -> None:
    """pump は連続30秒まで。60秒のリースは limited の done になり、失敗にはならない（#67）。"""
    async with gateway(broker, site, tmp_path, WITH_DEVICE):
        await gateway_ready(app)
        await wait_until(lambda: app.registry.status(CPP) == "online")
        sent = await app.tracker.submit(
            Command(CPP, "set_actuator", {"id": "pump", "level": 800}, lease_s),
            origin="manual",
            created_by="user:it",
        )

        async def finished() -> bool:
            row = await app.repository.request(sent.request_id)
            return row is not None and row.finished_at is not None

        await wait_until_async(finished)
        row = await app.repository.request(sent.request_id)
        assert row is not None and row.status == "done"
        assert (row.limited, row.applied) == (limited, {"level": 800})


async def test_hold_renews_with_new_request_ids(
    app: Container, observer: Observer, broker: BrokerAddress, site: str, tmp_path: Path
) -> None:
    async with gateway(broker, site, tmp_path):
        await gateway_ready(app)
        hold, first = await app.holds.start_hold(
            target=CPP,
            actuator_id="pump",
            level=1000,
            until=app.clock.now() + timedelta(minutes=10),
            created_by="user:it",
        )
        await wait_until(lambda: len(requests(observer)) >= 4, timeout=20)
        release = await app.holds.release(hold.id, "user:it")
        assert release is not None
        await wait_until(lambda: requests(observer)[-1].payload["op"] == "release")

    *sets, last = requests(observer)
    assert sets[0].payload["request_id"] == first.request_id
    assert len({s.payload["request_id"] for s in (*sets, last)}) == len(sets) + 1
    for s in sets:
        assert (s.payload["op"], s.payload["lease_s"]) == ("set_actuator", CONTRACT_LEASE_S)
    times = [parse_ts(str(s.message["ts"])) for s in sets]
    gaps = [(b - a).total_seconds() for a, b in itertools.pairwise(times)]
    assert gaps == pytest.approx([CONTRACT_LEASE_S / 3] * len(gaps), abs=0.5)
    assert last.payload["args"] == {"id": "pump"}


async def test_schedule_pulse_is_done(
    app: Container, observer: Observer, broker: BrokerAddress, site: str, tmp_path: Path
) -> None:
    """pulse の発火：request_id は (schedule_id, planned_at) から決まり、done が履歴に残る。"""
    async with gateway(broker, site, tmp_path):
        await gateway_ready(app)
        trigger = Trigger(DAYS, time(0))
        action = Action(CPP, "pump", 1000, 20)
        record = await app.schedules.create(Definition("給水", True, "pulse", trigger, action))
        now = app.clock.now()
        planned_at = now.replace(microsecond=now.microsecond // 1000 * 1000)
        fired = await asyncio.gather(*(app.schedules.fire(record.id, planned_at) for _ in range(2)))
        assert sum(run is not None for run in fired) == 1

        async def done() -> bool:
            (run,) = await app.repository.schedule_runs(record.id, limit=10)
            return run.result == "done"

        await wait_until_async(done)
    (sent,) = requests(observer)
    assert validate(sent.message) == []
    assert sent.payload == {
        "request_id": schedule_request_id(record.id, planned_at),
        "kind": "schedule",
        "target": CPP,
        "op": "set_actuator",
        "args": {"id": "pump", "level": 1000},
        "lease_s": 20,
        "schedule": {"id": record.id, "planned_at": format_ts(planned_at)},
    }
    assert list(acks(observer, sent.payload["request_id"])) == ["accepted", "done"]
