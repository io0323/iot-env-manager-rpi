"""参照 API（/api/v1、第8章）：正常系、入力の検証、認証と権限、Problem Details、カーソル。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from fastapi import Depends, FastAPI
from iotspec.clock import VirtualClock, format_ts

from envmgr.config import Settings
from envmgr.lifecycle import Container
from envmgr.web.app import create_app
from envmgr.web.auth import require_role
from tests.api.conftest import bearer
from tests.helpers import T0, build, builder, encode, reading, state_payload, topic

CPP, GW = "mcu-cpp-01", "gw-01"
PERIOD = {"from": "2026-12-12T11:00:00+09:00", "to": "2026-12-12T13:00:00+09:00"}
SERIES = {"device": CPP, "channel": "temp_air", **PERIOD}


def problem(response: httpx.Response, status: int, kind: str) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"/problems/{kind}"
    assert body["status"] == status
    assert body["title"]
    assert body["instance"] == response.request.url.path
    return body


class Device:
    """電文を Ingestor に直接渡す相手役。"""

    def __init__(self, container: Container, clock: VirtualClock, device_id: str) -> None:
        self.container, self.clock, self.device_id = container, clock, device_id
        self.builder = builder(device_id, clock)

    def send(self, kind: str, payload: dict[str, Any], ts: datetime | None = None) -> None:
        message = encode(build(self.builder, kind, payload, ts=ts))
        self.container.ingestor.handle(topic(self.device_id, kind), message, self.clock.now())


@pytest.fixture
def cpp(container: Container, clock: VirtualClock) -> Device:
    return Device(container, clock, CPP)


@pytest.fixture
def gw(container: Container, clock: VirtualClock) -> Device:
    return Device(container, clock, GW)


# ---------------------------------------------------------------- 認証と権限

PATHS = [
    "/api/v1/devices",
    "/api/v1/readings/latest",
    f"/api/v1/readings?{urlencode(SERIES)}",
    f"/api/v1/stats?{urlencode(SERIES)}",
    f"/api/v1/readings/export?{urlencode(SERIES)}",
    "/api/v1/events",
    "/api/v1/openapi.json",
]


@pytest.mark.parametrize("path", PATHS)
async def test_token_is_required(anonymous: httpx.AsyncClient, path: str) -> None:
    response = await anonymous.get(path)
    problem(response, 401, "unauthorized")
    assert response.headers["www-authenticate"] == "Bearer"
    response = await anonymous.get(path, headers={"Authorization": "Bearer unknown"})
    problem(response, 401, "unauthorized")
    assert 'error="invalid_token"' in response.headers["www-authenticate"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("role", ["viewer", "operator", "admin"])
async def test_every_role_can_read(client: httpx.AsyncClient, path: str, role: str) -> None:
    response = await client.get(path, headers=bearer(role))
    assert response.status_code == 200


async def test_insufficient_role_is_403(
    client: httpx.AsyncClient, settings: Settings, container: Container
) -> None:
    """P2 の参照 API はすべて viewer 以上なので、operator を求める仮の経路で確かめる。"""
    app: FastAPI = create_app(settings, container)

    @app.get("/operator-only", dependencies=[Depends(require_role("operator"))])
    async def operator_only() -> str:
        return "ok"

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as other:
        body = problem(
            await other.get("/operator-only", headers=bearer("viewer")), 403, "forbidden"
        )
        assert "operator" in body["detail"]
        for role in ("operator", "admin"):
            response = await other.get("/operator-only", headers=bearer(role))
            assert response.status_code == 200


async def test_default_docs_are_not_served(client: httpx.AsyncClient) -> None:
    """FastAPI 既定の /docs（CDN を使う）と認証なしの /openapi.json は出さない。"""
    for path in ("/docs", "/redoc", "/openapi.json"):
        problem(await client.get(path), 404, "not-found")


async def test_unexpected_error_is_problem_details(
    client: httpx.AsyncClient, container: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail() -> None:
        raise RuntimeError("秘密の内部情報")

    monkeypatch.setattr(container.repository, "devices", fail)
    body = problem(await client.get("/api/v1/devices"), 500, "internal-error")
    assert "秘密" not in str(body)


# ---------------------------------------------------------------- /devices


async def test_devices(
    client: httpx.AsyncClient, container: Container, clock: VirtualClock, cpp: Device, gw: Device
) -> None:
    channels = [{"channel": "temp_air", "unit": "degC", "period_ms": 2000}]
    cpp.send("state", state_payload("online", channels=channels))
    gw.send("state", state_payload("offline", mode="NORMAL"))
    c01 = Device(container, clock, "mcu-c-01")
    c01.send("state", state_payload("online", bridged_by=GW))
    unseen = Device(container, clock, "mcu-x-01")
    unseen.send("telemetry", {"readings": [reading("temp_air", 1.0)], "device_state": "NORMAL"})
    cpp.send("event", {"code": "BOOT", "severity": "info"}, ts=T0 + timedelta(minutes=6))
    await container.writer.drain()

    body = (await client.get("/api/v1/devices")).json()
    items = {d["device_id"]: d for d in body["items"]}
    assert {k: v["status"] for k, v in items.items()} == {
        CPP: "online",
        GW: "offline",
        "mcu-c-01": "unknown",
        "mcu-x-01": "unknown",
    }
    assert items[CPP]["channels"] == channels
    assert items[CPP]["last_state_at"] == "2026-12-12T03:00:00.000Z"
    assert items[CPP]["last_clock_skew"] == {
        "detected_at": "2026-12-12T03:00:00.000Z",
        "skew_ms": 360_000,
        "kind": "event",
    }
    assert items[GW]["last_clock_skew"] is None
    assert items["mcu-c-01"]["bridged_by"] == GW
    assert items["mcu-x-01"]["last_state_at"] is None


# ---------------------------------------------------------------- /readings/latest


async def test_latest_readings(
    client: httpx.AsyncClient, container: Container, clock: VirtualClock, cpp: Device
) -> None:
    cpp.send("telemetry", {"readings": [reading("temp_air", 21.5), reading("soil", 40.0, "pct")]})
    clock.advance(7)  # temp_air（2秒周期）は更新停止、soil（10秒周期）はまだ
    cpp.send("telemetry", {"readings": [reading("temp_air", 9.0)]}, ts=T0)  # 遅延到着
    await container.writer.drain()

    body = (await client.get("/api/v1/readings/latest")).json()
    items = {r["channel"]: r for r in body["items"]}
    assert items["temp_air"] == {
        "device_id": CPP,
        "channel": "temp_air",
        "value": 21.5,
        "unit": "degC",
        "quality": "good",
        "ts": "2026-12-12T03:00:00.000Z",
        "received_at": "2026-12-12T03:00:00.000Z",
        "stale": True,
        "device_status": "unknown",
    }
    assert items["soil"]["stale"] is False


# ---------------------------------------------------------------- /readings・/stats


async def test_readings_raw_and_stats(
    client: httpx.AsyncClient, container: Container, clock: VirtualClock, cpp: Device
) -> None:
    for value, quality in ((20.0, "good"), (24.0, "good"), (99.0, "fault")):
        cpp.send("telemetry", {"readings": [reading("temp_air", value, quality=quality)]})
        clock.advance(2)
    cpp.send("telemetry", {"readings": [reading("temp_air", 22.0)]}, ts=T0 - timedelta(hours=1))
    await container.writer.drain()

    period = {"from": "2026-12-12T12:00:00+09:00", "to": "2026-12-12T12:01:00+09:00"}
    params = {"device": CPP, "channel": "temp_air", **period}
    body = (await client.get("/api/v1/readings", params=params)).json()
    assert body["resolution"] == "raw"
    assert (body["from"], body["to"]) == ("2026-12-12T03:00:00.000Z", "2026-12-12T03:01:00.000Z")
    assert [(p["value"], p["quality"]) for p in body["points"]] == [
        (20.0, "good"),
        (24.0, "good"),
        (99.0, "fault"),
        (22.0, "good"),
    ]
    assert body["points"][0]["orig_ts"] is None
    assert body["points"][3] == {
        "ts": "2026-12-12T03:00:06.000Z",
        "value": 22.0,
        "quality": "good",
        "orig_ts": "2026-12-12T02:00:00.000Z",
    }

    stats = (await client.get("/api/v1/stats", params=params)).json()
    assert (stats["mean"], stats["min"], stats["max"]) == (22.0, 20.0, 24.0)
    assert stats["stddev"] == pytest.approx((8 / 3) ** 0.5)
    assert (stats["count"], stats["fault_count"], stats["resolution"]) == (3, 1, "raw")


async def test_aggregated_readings(
    client: httpx.AsyncClient, container: Container, clock: VirtualClock, cpp: Device
) -> None:
    for value in (20.0, 24.0):
        cpp.send("telemetry", {"readings": [reading("temp_air", value)]})
        clock.advance(2)
    await container.writer.drain()
    clock.advance(timedelta(hours=1))
    container.writer.start()
    try:
        await container.maintenance.aggregate_minutes(T0 + timedelta(minutes=2))
        await container.maintenance.aggregate_hours(clock.now())
    finally:
        await container.writer.stop()

    def params(hours: int, **extra: str) -> dict[str, str]:
        return {
            "device": CPP,
            "channel": "temp_air",
            "from": format_ts(T0 - timedelta(hours=1)),
            "to": format_ts(T0 + timedelta(hours=hours - 1)),
            **extra,
        }

    expected = {"mean": 22.0, "min": 20.0, "max": 24.0, "count": 2, "fault_count": 0}
    point = {"ts": "2026-12-12T03:00:00.000Z", **expected}
    for hours, resolution in ((6, "raw"), (7, "1m"), (48, "1m"), (49, "1h")):
        body = (await client.get("/api/v1/readings", params=params(hours))).json()
        assert body["resolution"] == resolution, hours
        if resolution != "raw":
            assert body["points"] == [point]
        stats = (await client.get("/api/v1/stats", params=params(hours))).json()
        assert stats["resolution"] == resolution
        assert {k: stats[k] for k in expected} == expected
        assert stats["stddev"] == pytest.approx(2.0)
    body = (await client.get("/api/v1/readings", params=params(6, resolution="1h"))).json()
    assert body["points"] == [point]


async def test_auto_uses_what_is_retained(
    client: httpx.AsyncClient, container: Container, clock: VirtualClock, cpp: Device
) -> None:
    """raw が消えた8日前の1時間は 1m、1m も消えた91日前は 1h で返し、使った粒度を応答に入れる。"""
    cpp.send("telemetry", {"readings": [reading("temp_air", 21.5)]})
    await container.writer.drain()
    container.writer.start()
    try:
        await container.maintenance.aggregate_minutes(T0 + timedelta(minutes=2))
        await container.maintenance.aggregate_hours(T0 + timedelta(hours=1))
        params = {
            "device": CPP,
            "channel": "temp_air",
            "from": format_ts(T0),
            "to": format_ts(T0 + timedelta(hours=1)),
        }
        for days, resolution in ((1, "raw"), (8, "1m"), (91, "1h")):
            clock.set(T0 + timedelta(days=days))
            await container.maintenance.expire(clock.now())
            body = (await client.get("/api/v1/readings", params=params)).json()
            assert (body["resolution"], len(body["points"])) == (resolution, 1), days
            stats = (await client.get("/api/v1/stats", params=params)).json()
            assert (stats["resolution"], stats["count"], stats["mean"]) == (resolution, 1, 21.5)
        # 粒度を指定したときは上げない
        body = (await client.get("/api/v1/readings", params={**params, "resolution": "raw"})).json()
        assert (body["resolution"], body["points"]) == ("raw", [])
    finally:
        await container.writer.stop()


async def test_no_data_is_empty(client: httpx.AsyncClient) -> None:
    body = (await client.get("/api/v1/readings", params=SERIES)).json()
    assert body["points"] == []
    stats = (await client.get("/api/v1/stats", params=SERIES)).json()
    assert (stats["count"], stats["mean"], stats["stddev"]) == (0, None, None)


@pytest.mark.parametrize(
    ("changes", "name"),
    [
        ({"device": None}, "device"),
        ({"channel": ""}, "channel"),
        ({"from": None}, "from"),
        ({"from": "2026-12-12T11:00:00"}, "from"),  # タイムゾーンがない
        ({"to": "yesterday"}, "to"),
        ({"to": PERIOD["from"]}, "from"),  # 空の期間
        ({"resolution": "5m"}, "resolution"),
    ],
)
async def test_readings_validation(
    client: httpx.AsyncClient, changes: dict[str, str | None], name: str
) -> None:
    params = {k: v for k, v in {**SERIES, **changes}.items() if v is not None}
    body = problem(await client.get("/api/v1/readings", params=params), 422, "validation-error")
    assert [e["name"] for e in body["errors"]] == [name]
    assert body["errors"][0]["in"] == "query"
    assert body["errors"][0]["reason"]


# ---------------------------------------------------------------- /events


async def test_events_filter_and_cursor(
    client: httpx.AsyncClient, container: Container, clock: VirtualClock, cpp: Device, gw: Device
) -> None:
    for i in range(5):
        # 2件ずつ同じ時刻にして、時刻が並んだときもカーソルが抜け・重複を出さないことを見る
        cpp.send("event", {"code": "THRESHOLD_HIGH", "severity": "warning", "detail": {"i": i}})
        gw.send("event", {"code": "BOOT", "severity": "info"})
        clock.advance(60)
    await container.writer.drain()

    everything = (await client.get("/api/v1/events")).json()
    assert everything["next_cursor"] is None
    ids = [e["msg_id"] for e in everything["items"]]
    assert len(ids) == len(set(ids)) == 10
    times = [e["ts"] for e in everything["items"]]
    assert times == sorted(times, reverse=True)

    paged: list[str] = []
    cursor: str | None = None
    sizes = []
    while True:
        params = {"limit": "3", **({} if cursor is None else {"cursor": cursor})}
        page = (await client.get("/api/v1/events", params=params)).json()
        sizes.append(len(page["items"]))
        paged += [e["msg_id"] for e in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert paged == ids
    assert sizes == [3, 3, 3, 1]

    params = {
        "device": CPP,
        "severity": "warning",
        "from": format_ts(T0 + timedelta(minutes=1)),
        "to": format_ts(T0 + timedelta(minutes=3)),
    }
    body = (await client.get("/api/v1/events", params=params)).json()
    assert [e["detail"]["i"] for e in body["items"]] == [2, 1]
    assert body["items"][0]["code"] == "THRESHOLD_HIGH"
    assert body["items"][0]["device_id"] == CPP


@pytest.mark.parametrize(
    ("params", "name"),
    [
        ({"limit": "101"}, "limit"),
        ({"limit": "0"}, "limit"),
        ({"severity": "fatal"}, "severity"),
        ({"cursor": "!!!"}, "cursor"),
        ({"cursor": "bm90IGpzb24"}, "cursor"),
        ({"cursor": "WzEsMl0"}, "cursor"),
        ({"from": "2026-12-12T03:00:00Z", "to": "2026-12-12T02:00:00Z"}, "from"),
        ({"from": "2026-12-12T03:00:00"}, "from"),
    ],
)
async def test_events_validation(
    client: httpx.AsyncClient, params: dict[str, str], name: str
) -> None:
    body = problem(await client.get("/api/v1/events", params=params), 422, "validation-error")
    assert [e["name"] for e in body["errors"]] == [name]


async def test_openapi_describes_the_api(client: httpx.AsyncClient) -> None:
    schema = (await client.get("/api/v1/openapi.json")).json()
    assert {"/api/v1/devices", "/api/v1/readings", "/health"} <= set(schema["paths"])
    names = {p["name"] for p in schema["paths"]["/api/v1/readings"]["get"]["parameters"]}
    assert names == {"device", "channel", "from", "to", "resolution"}
