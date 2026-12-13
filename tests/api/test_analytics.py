"""分析の API と画面（詳細設計 第8章・第9章、FR-05）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx
from iotspec.clock import format_ts

from envmgr.adapters.db.maintenance import aggregate_1m
from envmgr.adapters.db.store import SqliteStore
from tests.api.conftest import Browser
from tests.api.test_pages import text_of
from tests.helpers import T0
from tests.records import CPP, at, make_reading

DAY = 24 * 3600


async def fill(store: SqliteStore) -> None:
    """前の24時間は20度、直近の24時間は25度と、しきい値（30）を超えた2分。"""
    rows = [make_reading(at(-DAY - 600), 20.0), make_reading(at(-600), 25.0)]
    rows += [make_reading(at(-300 + s), 35.0) for s in (0, 60)]
    rows.append(make_reading(at(-30), 99.0, quality="fault"))
    await store.write_batch(rows)
    await store.transaction(lambda c: aggregate_1m(c, T0 - timedelta(days=3), T0))


def period(start: datetime, end: datetime) -> dict[str, Any]:
    return {
        "device": CPP,
        "channel": "temp_air",
        "from": format_ts(start),
        "to": format_ts(end),
    }


async def test_stats(client: httpx.AsyncClient, store: SqliteStore) -> None:
    await fill(store)
    body = (await client.get("/api/v1/stats", params=period(at(-DAY), T0))).json()
    assert body["exceeded"] == {
        "high": 30.0,
        "low": 10.0,
        "high_min": 2,
        "low_min": 0,
        "resolution": "1m",
    }
    previous = body["previous"]
    assert previous["from"] == "2026-12-10T03:00:00.000Z" and previous["to"] == body["from"]
    assert (previous["mean"], round(previous["diff"], 3)) == (20.0, 11.667)
    assert round(previous["rate"], 3) == 0.583

    body = (await client.get("/api/v1/stats", params=period(at(-91 * DAY), T0))).json()
    assert body["exceeded"]["resolution"] == "1h"
    soil = period(at(-DAY), T0) | {"channel": "soil"}
    body = (await client.get("/api/v1/stats", params=soil)).json()
    assert body["exceeded"] is None
    assert body["previous"]["diff"] is None and body["previous"]["rate"] is None


async def test_csv(client: httpx.AsyncClient, store: SqliteStore) -> None:
    await fill(store)
    path = "/api/v1/readings/export"
    response = await client.get(path, params=period(at(-360), T0))
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert "content-length" not in response.headers  # 長さを先に決めず、流しながら返す
    name = 'attachment; filename="mcu-cpp-01_temp_air_raw_20261212T1154_20261212T1200.csv"'
    assert response.headers["content-disposition"] == name
    assert response.content.startswith(b"\xef\xbb\xbfts,device_id,channel,value,quality\r\n")
    assert response.content.decode("utf-8-sig").split("\r\n")[1:] == [
        "2026-12-12 11:55:00.000,mcu-cpp-01,temp_air,35.0,good",
        "2026-12-12 11:56:00.000,mcu-cpp-01,temp_air,35.0,good",
        "2026-12-12 11:59:30.000,mcu-cpp-01,temp_air,99.0,fault",
        "",
    ]
    response = await client.get(path, params={**period(at(-DAY), T0), "resolution": "1m"})
    lines = response.text.split("\r\n")
    assert lines[0].endswith("ts,device_id,channel,mean,min,max,count,fault_count")
    assert len(lines) == 1 + 4 + 1
    bad = await client.get(path, params=period(T0, T0))
    assert bad.status_code == 422
    odd = await client.get(path, params=period(at(-1), T0) | {"channel": 'a"\r\nX: 1'})
    assert "a___X__1" in odd.headers["content-disposition"]


async def test_page(operator: Browser, store: SqliteStore) -> None:
    page = await operator.get("/analytics")
    assert "まだ計測値を受けていません" in text_of(page)
    await fill(store)
    body = text_of(page := await operator.get("/analytics"))
    for part in (
        "2026-12-11 12:00:00 〜 2026-12-12 12:00:00",
        "mcu-cpp-01/temp_air（degC）粒度：1分平均",
        "31.667",
        "上限 30 を超過：2分下限 10 を下回り：0分",
        "前日比",
        "+11.67 degC（+58.3%）前の平均：20",
        "1分平均がしきい値を超えた分数です",
    ):
        assert part in body, part
    link = page.text.split('href="/api/v1/readings/export?')[1].split('"')[0]
    csv = await operator.get("/api/v1/readings/export?" + link.replace("&amp;", "&"))
    assert csv.status_code == 200 and len(csv.text.split("\r\n")) == 6

    week = text_of(await operator.get("/analytics?range=7d&series=mcu-cpp-01/temp_air"))
    assert "前週比" in week and "比べる値がありません" in week
    custom = "/analytics?range=custom&series=mcu-cpp-01/temp_air&from=2026-08-01T00:00&to="
    long = text_of(await operator.get(custom + "2026-12-12T12:00"))
    assert "直前の期間との比較" in long and "1時間平均で数えています" in long


async def test_page_errors(operator: Browser, store: SqliteStore) -> None:
    await fill(store)
    for query, message in (
        ("range=24h", "チャネルを選んでください"),
        ("range=custom&series=mcu-cpp-01/temp_air", "期間の始まりと終わりを入れてください"),
        (
            "range=custom&series=x&from=2026-12-12T12:00&to=2026-12-12T11:00",
            "期間の始まりは終わりより前にしてください",
        ),
    ):
        assert message in text_of(await operator.get(f"/analytics?{query}"))
