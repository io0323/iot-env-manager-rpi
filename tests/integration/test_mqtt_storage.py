"""MQTT 結合（`-m mqtt`）：取り込み → DbWriter → DB → 参照 API（詳細設計 第11章）。

相手役は iotspec-sim の代役（sim/scenarios/app04_demo.yaml の mcu-cpp-01 と gw-01 簡易版）。
シナリオの start は固定の日時なので、現在時刻に替えて流す（docs/open-questions.md OQ-9）。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from iotspec.profile import load_profile
from iotspec.schema import validate
from iotspec.sim.mqtt import BrokerAddress, run_over_mqtt
from iotspec.sim.scenario import load_scenario
from iotspec.sim.simulation import Simulation

from envmgr.adapters.db.store import insert_token
from envmgr.config import Settings
from envmgr.domain.access import hash_token
from envmgr.lifecycle import Container
from envmgr.web.app import create_app
from tests.helpers import reading, state_payload, wait_until, wait_until_async
from tests.integration.support import (
    CPP,
    REPO_ROOT,
    DevicePublisher,
    Observer,
    Seen,
    link_of,
    sync_point,
)
from tests.records import at, make_reading

pytestmark = pytest.mark.mqtt

TOKEN = "app04_integration"


@pytest.fixture
async def client(app: Container, settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    """起動済みの app の API（lifespan は使わず、fixture の app が起動・停止する）。"""
    now = datetime.now(UTC)
    await app.writer.submit(lambda c: insert_token(c, "it", "viewer", hash_token(TOKEN), now))
    transport = httpx.ASGITransport(app=create_app(settings, app))
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", headers=headers
    ) as http:
        yield http


async def test_simulated_devices_reach_db_and_api(
    app: Container, client: httpx.AsyncClient, broker: BrokerAddress, site: str
) -> None:
    await wait_until(lambda: link_of(app).connected)
    scenario = load_scenario(REPO_ROOT / "sim" / "scenarios" / "app04_demo.yaml")
    scenario = replace(scenario, start=datetime.now(UTC), site=site)
    kill = asyncio.Event()
    simulator = asyncio.create_task(run_over_mqtt(Simulation(scenario), broker, kill=kill))
    channels = {c.channel for c in load_profile(CPP).channels}
    try:

        def all_channels() -> bool:
            record = app.registry.get(CPP)
            assert not simulator.done(), simulator.exception()
            return record is not None and channels <= set(record.latest)

        await wait_until(all_channels, timeout=40)  # いちばん長い周期は soil の10秒

        latest: dict[str, dict[str, object]] = {}

        async def stored() -> bool:
            body = (await client.get("/api/v1/readings/latest")).json()
            latest.update({r["channel"]: r for r in body["items"] if r["device_id"] == CPP})
            return channels <= set(latest)

        await wait_until_async(stored)

        # 2秒周期の値が続けて時系列に入る
        now = datetime.now(UTC)
        params = {
            "device": CPP,
            "channel": "temp_air",
            "from": (now - timedelta(minutes=5)).isoformat(),
            "to": (now + timedelta(minutes=5)).isoformat(),
        }
        series: dict[str, object] = {}

        async def three_points() -> bool:
            body = (await client.get("/api/v1/readings", params=params)).json()
            series.update(body)
            return len(body["points"]) >= 3

        await wait_until_async(three_points, timeout=20)
    finally:
        kill.set()
        await simulator

    profile = {c.channel: c.unit for c in load_profile(CPP).channels}
    assert {c: latest[c]["unit"] for c in channels} == profile

    assert series["resolution"] == "raw"
    points = series["points"]
    assert isinstance(points, list)
    assert all(p["quality"] == "good" and p["orig_ts"] is None for p in points)

    devices = (await client.get("/api/v1/devices")).json()["items"]
    assert {CPP, "gw-01"} <= {d["device_id"] for d in devices}
    assert app.ingestor.counts["clock_skew"] == 0


async def test_skewed_telemetry_is_recorded_but_not_published(
    app: Container,
    observer: Observer,
    client: httpx.AsyncClient,
    broker: BrokerAddress,
    site: str,
) -> None:
    """ts を10分ずらした telemetry：件数と記録に残し、MQTT に CLOCK_SKEW を出さない（#65）。"""
    await wait_until(lambda: len(observer.boots()) == 1 and link_of(app).connected)
    publisher = DevicePublisher(broker, site)
    await publisher.send("state", state_payload("online"))
    skewed = datetime.now(UTC) - timedelta(minutes=10)
    for value in (21.5, 21.6):
        await publisher.send("telemetry", {"readings": [reading("temp_air", value)]}, ts=skewed)
    await wait_until(lambda: app.ingestor.counts["clock_skew"] == 2)
    await sync_point(publisher, observer, app)
    await wait_until(lambda: app.writer.pending == 0)

    codes = [s.payload["code"] for s in observer.seen if s.kind == "event"]
    assert codes == ["BOOT"]

    found: dict[str, object] = {}

    async def recorded() -> bool:
        items = (await client.get("/api/v1/devices")).json()["items"]
        found.update(next((d for d in items if d["device_id"] == CPP), {}))
        return found.get("last_clock_skew") is not None

    await wait_until_async(recorded)
    skew = found["last_clock_skew"]
    assert isinstance(skew, dict)
    assert skew["kind"] == "telemetry"
    assert -660_000 < skew["skew_ms"] <= -600_000

    health = (await client.get("/health")).json()
    assert health["counts"]["clock_skew"] == 2
    assert list(health["clock_skew"]) == [CPP]  # 1時間に1行。件数は2
    assert health["db"]["ok"] is True


async def test_data_dropped_is_published(app: Container, observer: Observer) -> None:
    """書き込み待ちがあふれたら、app-01 の event DATA_DROPPED が1件出る（OQ-6）。"""
    await wait_until(lambda: len(observer.boots()) == 1 and link_of(app).connected)
    await app.maintenance.report_dropped(datetime.now(UTC))  # 捨てていない：出さない
    app.writer._capacity = 5
    app.writer.put([make_reading(at(i)) for i in range(12)])
    await app.maintenance.report_dropped(datetime.now(UTC))
    await app.maintenance.report_dropped(datetime.now(UTC))

    def dropped() -> list[Seen]:
        return [s for s in observer.from_app() if s.payload.get("code") == "DATA_DROPPED"]

    await wait_until(lambda: len(dropped()) >= 1)
    (seen,) = dropped()
    assert seen.kind == "event"
    assert seen.payload == {
        "code": "DATA_DROPPED",
        "severity": "warning",
        "detail": {"source": "db_writer", "count": 7},
    }
    assert seen.message["seq"] == observer.boots()[0].message["seq"] + 1
    assert validate(seen.message) == []


async def test_remaining_drops_are_published_before_offline(
    app: Container, observer: Observer
) -> None:
    """60秒ごとの通知を待たずに止めても、DATA_DROPPED が state(offline) の前に1件出る。"""
    await wait_until(lambda: len(observer.boots()) == 1 and link_of(app).connected)
    app.writer._capacity = 5
    app.writer.put([make_reading(at(i)) for i in range(8)])
    await app.stop()
    await wait_until(lambda: len(observer.states("offline")) >= 1)
    own = [s.payload.get("code") or s.payload.get("status") for s in observer.from_app()]
    assert own == ["online", "BOOT", "DATA_DROPPED", "offline"]
