"""MQTT 結合：受けた event の通知と復旧、受けた値の1分集約（FR-08・FR-02、詳細設計 第5章・第9章）。

送り先は設定しない（通知は記録だけ。status off）。相手役は mcu-cpp-01 の名義の DevicePublisher。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from iotspec.sim.mqtt import BrokerAddress

from envmgr.lifecycle import Container
from envmgr.services.records import NotificationRecord
from tests.helpers import reading, state_payload, wait_until, wait_until_async
from tests.integration.support import CPP, DevicePublisher, link_of

pytestmark = pytest.mark.mqtt

KEY = "event:mcu-cpp-01:THRESHOLD_EXCEEDED:soil"


async def test_event_from_the_broker_is_notified_and_recovered(
    app: Container, broker: BrokerAddress, site: str
) -> None:
    await wait_until(lambda: link_of(app).connected)
    publisher = DevicePublisher(broker, site)
    await publisher.send("state", state_payload("online"))
    await wait_until(lambda: app.registry.status(CPP) == "online")
    exceeded = {"code": "THRESHOLD_EXCEEDED", "severity": "warning", "channel": "soil"}
    await publisher.send("event", {**exceeded, "value": 21.0})
    rows: list[NotificationRecord] = []

    async def kinds(*expected: str) -> bool:
        rows[:] = reversed(await app.repository.notifications(limit=10))
        return tuple(r.kind for r in rows) == expected

    await wait_until_async(lambda: kinds("alert"))
    await publisher.send("event", {**exceeded, "code": "THRESHOLD_CLEARED", "severity": "info"})
    await wait_until_async(lambda: kinds("alert", "recovery"))
    assert [(r.dedupe_key, r.channel, r.status) for r in rows] == [(KEY, "none", "off")] * 2
    assert rows[0].title == "[warning] mcu-cpp-01 THRESHOLD_EXCEEDED"


async def test_received_values_are_aggregated_per_minute(
    app: Container, broker: BrokerAddress, site: str
) -> None:
    """受けた値が readings_raw に入り、1分集約（定期処理と同じ処理）で平均・最小・最大・件数に
    なる。"""
    await wait_until(lambda: link_of(app).connected)
    publisher = DevicePublisher(broker, site)
    minute = datetime.now(UTC).replace(second=0, microsecond=0)
    for second, value in ((1, 20.0), (3, 22.0), (5, 27.0)):
        ts = minute + timedelta(seconds=second)
        await publisher.send("telemetry", {"readings": [reading("temp_air", value)]}, ts=ts)

    async def stored() -> bool:
        found = await app.repository.raw_points(CPP, "temp_air", minute, minute + timedelta(1))
        return len(found) == 3

    await wait_until_async(stored)
    await app.maintenance.aggregate_minutes(minute + timedelta(minutes=1))
    (bucket,) = await app.repository.bucket_points(
        CPP, "temp_air", minute, minute + timedelta(minutes=1), "1m"
    )
    assert (bucket.count, bucket.min, bucket.max) == (3, 20.0, 27.0)
    assert bucket.sum / bucket.count == pytest.approx(23.0)
