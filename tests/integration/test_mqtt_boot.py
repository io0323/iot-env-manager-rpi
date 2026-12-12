"""MQTT 結合（`-m mqtt`、Docker の Mosquitto）：起動時の state(online) → BOOT、再接続、取り込み。

ブローカーは IOTSPEC_MQTT_URL（既定 mqtt://localhost:1883）、パスワードは IOTSPEC_MQTT_PASSWORD
（既定 iotspec-dev）。`make test-mqtt` が Mosquitto を起こしてから実行する。
観測は observer の名義で購読して行う。待ちはすべて wait_until（上限付きの条件待ち）。
テストごとに別の site を使い、ほかのテストや以前の実行の電文（retain）と混ざらないようにする。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from iotspec.sim.mqtt import BrokerAddress

from envmgr.lifecycle import Container
from envmgr.web.routers.health import health_payload
from tests.helpers import reading, state_payload, wait_until
from tests.integration.support import (
    BROKER_URL,
    CPP,
    PASSWORD,
    REPO_ROOT,
    DevicePublisher,
    Observer,
    link_of,
    sync_point,
)

pytestmark = pytest.mark.mqtt


async def test_boot_once_after_online(app: Container, observer: Observer) -> None:
    await wait_until(lambda: len(observer.boots()) >= 1)
    own = observer.from_app()
    online = observer.states("online")
    assert online, "state(online) が出ていない"
    first_online = own.index(online[0])
    boot = observer.boots()[0]
    assert first_online < own.index(boot), "BOOT が state(online) より先に来た"
    assert online[0].retain or online[0].message["payload"]["status"] == "online"
    assert boot.payload["detail"] == {
        "reset_reason": "power_on",
        "platform_reason": "no_previous_record",
    }
    assert boot.message["boot_id"] == app.boot_id == online[0].message["boot_id"]
    assert (online[0].message["seq"], boot.message["seq"]) == (0, 0)

    health = await health_payload(app)
    assert health["mqtt"]["connected"] is True
    assert len(observer.boots()) == 1


async def test_reconnect_after_broker_restart_does_not_repeat_boot(
    app: Container, observer: Observer, broker: BrokerAddress, site: str
) -> None:
    link = link_of(app)
    await wait_until(lambda: len(observer.boots()) == 1 and link.connect_count == 1)

    restart = await asyncio.create_subprocess_exec(
        "docker", "compose", "restart", "mosquitto", cwd=REPO_ROOT
    )
    assert await restart.wait() == 0

    await wait_until(lambda: link.connect_count >= 2 and link.connected, timeout=60)
    await wait_until(lambda: len(observer.states("online")) >= 2, timeout=30)
    await sync_point(DevicePublisher(broker, site), observer, app)

    assert len(observer.boots()) == 1, "再接続で BOOT を出し直した"
    # 再接続の state(online) は同じ boot_id で、seq は進む
    first, second = observer.states("online")[0], observer.states("online")[-1]
    assert second.message["boot_id"] == first.message["boot_id"]
    assert second.message["seq"] > first.message["seq"]


async def test_ingest_and_clock_skew_without_clock_skew_event(
    app: Container, observer: Observer, broker: BrokerAddress, site: str
) -> None:
    """時刻ずれの telemetry を受けても CLOCK_SKEW を発行せず、件数（/health）にだけ残す（#65）。"""
    await wait_until(lambda: len(observer.boots()) == 1 and link_of(app).connected)
    publisher = DevicePublisher(broker, site)
    channels = [{"channel": "temp_air", "unit": "degC", "period_ms": 2000}]
    await publisher.send("state", state_payload("online", channels=channels))
    skewed = datetime.now(UTC) - timedelta(minutes=10)
    for value in (21.5, 21.6):
        await publisher.send("telemetry", {"readings": [reading("temp_air", value)]}, ts=skewed)

    await wait_until(lambda: app.ingestor.counts["clock_skew"] == 2)
    await sync_point(publisher, observer, app)

    assert app.registry.status(CPP) == "online"
    events = [s for s in observer.from_app() if s.kind == "event"]
    assert [e.payload["code"] for e in events] == ["BOOT"]
    health = await health_payload(app)
    assert health["counts"]["clock_skew"] == 2
    assert health["mqtt"]["last_received_at"] is not None


@pytest.fixture
def scenario_env(site: str) -> Iterator[dict[str, str]]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("APP04_")}
    env.update({"APP04_MQTT_URL": BROKER_URL, "APP04_MQTT_PASSWORD": PASSWORD, "APP04_SITE": site})
    yield env


async def test_contract_scenario_stops_cleanly_on_sigterm(
    observer: Observer, scenario_env: dict[str, str]
) -> None:
    """`app04 --contract-scenario` は SIGTERM で state(offline) を出し、終了コード 0 で終わる。"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "envmgr.cli",
        "--contract-scenario",
        env=scenario_env,
        stderr=subprocess.PIPE,
    )
    try:
        await wait_until(lambda: len(observer.boots()) == 1, timeout=30)
        process.send_signal(signal.SIGTERM)
        _, stderr = await asyncio.wait_for(process.communicate(), 30)
    finally:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    assert process.returncode == 0, stderr.decode()
    assert "停止しました" in stderr.decode()
    await wait_until(lambda: len(observer.states("offline")) >= 1)
    offline = observer.states("offline")[-1]
    online = observer.states("online")[-1]
    # 正常停止の offline は seq を進めない（次に使う seq）
    assert offline.message["seq"] == online.message["seq"] + 1
