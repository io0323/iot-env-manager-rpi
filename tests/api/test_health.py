"""GET /health の形（詳細設計 第4章「件数の公開」・第8章）。MQTT は偽物（FakeLink）。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx
from iotspec.clock import VirtualClock

from envmgr.adapters.db.engine import reader_engine
from envmgr.adapters.db.migrate import head_revision
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.lifecycle import Container
from envmgr.services.ingestor import COUNTER_NAMES
from tests.helpers import FakeLink, build, builder, encode, reading, topic


async def test_health_shape(anonymous: httpx.AsyncClient) -> None:
    response = await anonymous.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": "0.0.0.test",
        "boot_id": "1234abcd",
        "reset_reason": "watchdog",
        "platform_reason": "same_os_boot",
        "started_at": "2026-12-12T03:00:00.000Z",
        "db": {
            "ok": True,
            "revision": head_revision(),
            "error": None,
            "duplicate_readings": 0,
            "failed_batches": 0,
            "failed_records": 0,
        },
        "mqtt": {"connected": True, "last_received_at": None},
        "counts": dict.fromkeys(COUNTER_NAMES, 0),
        "clock_skew": {},
    }


async def test_health_reflects_link_and_counts(
    anonymous: httpx.AsyncClient, container: Container, clock: VirtualClock, link: FakeLink
) -> None:
    link.connected = False
    link.last_received_at = clock.now() + timedelta(seconds=5, milliseconds=250)
    skewed = clock.now() - timedelta(minutes=10)
    payload = {"readings": [reading("temp_air", 1.0)]}
    for device in ("mcu-cpp-01", "gw-01"):
        message = build(builder(device, clock), "telemetry", payload, ts=skewed)
        container.ingestor.handle(topic(device, "telemetry"), encode(message), clock.now())
    container.ingestor.handle(topic("mcu-cpp-01", "telemetry"), b"{", clock.now())
    await container.writer.drain()
    container.writer.queue_dropped = 3
    clock.advance(7)
    container.registry.check_stale(clock.now())

    body = (await anonymous.get("/health")).json()
    assert body["mqtt"] == {"connected": False, "last_received_at": "2026-12-12T03:00:05.250Z"}
    assert body["counts"]["clock_skew"] == 2
    assert body["counts"]["json_invalid"] == 1
    assert body["counts"]["queue_dropped"] == 3
    assert body["counts"]["stale_transitions"] == 1  # gw-01 の temp_air は周期が分からない
    assert body["clock_skew"] == {
        "gw-01": "2026-12-12T03:00:00.000Z",
        "mcu-cpp-01": "2026-12-12T03:00:00.000Z",
    }


async def test_health_needs_no_auth(anonymous: httpx.AsyncClient) -> None:
    response = await anonymous.get("/health")
    assert "www-authenticate" not in response.headers
    assert response.status_code == 200


async def test_health_reports_unusable_db(
    anonymous: httpx.AsyncClient, container: Container, tmp_path: Path
) -> None:
    """DB を開けなくても /health は応答する。"""
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database" * 100)
    engine = reader_engine(broken)
    container.repository = SqliteRepository(engine)
    body = (await anonymous.get("/health")).json()
    await engine.dispose()
    assert body["status"] == "degraded"
    assert body["db"]["ok"] is False
    assert body["db"]["error"] == "DatabaseError"
