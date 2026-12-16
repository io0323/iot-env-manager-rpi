"""レポートの API と画面（詳細設計 第8章・第9章、FR-10・11）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from functools import partial
from zoneinfo import ZoneInfo

import httpx

from envmgr.adapters.db.maintenance import aggregate_1h, aggregate_1m
from envmgr.adapters.db.operations import _add_notifications
from envmgr.adapters.db.store import SqliteStore
from envmgr.domain.reports import period_of
from envmgr.lifecycle import Container
from envmgr.services.records import NotificationRecord
from tests.api.conftest import Browser, bearer
from tests.api.test_pages import text_of
from tests.helpers import T0
from tests.records import make_reading

JST = ZoneInfo("Asia/Tokyo")
DAILY = period_of("daily", date(2026, 12, 11), JST)
WEEKLY = period_of("weekly", date(2026, 11, 30), JST)


async def make(container: Container, store: SqliteStore) -> None:
    await store.write_batch([make_reading(DAILY.start, 21.5)])
    await store.transaction(lambda c: aggregate_1m(c, DAILY.start, DAILY.end))
    await store.transaction(lambda c: aggregate_1h(c, DAILY.start, DAILY.end))
    for period in (WEEKLY, DAILY):
        await container.reports.create(period)


async def test_reports_api(
    client: httpx.AsyncClient, container: Container, store: SqliteStore
) -> None:
    await make(container, store)
    first = (await client.get("/api/v1/reports", params={"limit": 1})).json()
    assert first["items"] == [
        {
            "id": 2,
            "kind": "daily",
            "period_start": "2026-12-10T15:00:00.000Z",
            "period_end": "2026-12-11T15:00:00.000Z",
            "created_at": "2026-12-12T03:00:00.000Z",
        }
    ]
    params = {"limit": 1, "cursor": first["next_cursor"]}
    second = (await client.get("/api/v1/reports", params=params)).json()
    assert [r["id"] for r in second["items"]] == [1] and second["next_cursor"] is None

    body = await client.get("/api/v1/reports/2")
    assert body.status_code == 200
    assert body.headers["content-type"] == "text/html; charset=utf-8"
    assert "日次レポート 2026-12-11" in body.text
    assert (await client.get("/api/v1/reports/9")).status_code == 404
    assert (await client.get("/api/v1/reports/0")).status_code == 422


async def test_reports_need_a_login(client: httpx.AsyncClient) -> None:
    client.headers.pop("Authorization")
    for path in ("/api/v1/reports", "/api/v1/reports/1"):
        assert (await client.get(path)).status_code == 401
    for path in ("/reports", "/reports/1"):
        response = await client.get(path)
        assert response.status_code == 303 and response.headers["location"].startswith("/login")


async def test_reports_page(operator: Browser, container: Container, store: SqliteStore) -> None:
    assert "まだレポートはありません" in text_of(await operator.get("/reports"))
    await make(container, store)
    page = await operator.get("/reports")
    text = text_of(page)
    assert text.index("日次レポート 2026-12-11（金）") < text.index(
        "週次レポート 2026-11-30（月）の週"
    )
    assert '<a href="/reports/2">' in page.text

    report = await operator.get("/reports/2")
    assert report.text == await container.reports.html(
        await container.repository.report(2)  # type: ignore[arg-type]
    )
    container.settings.data_dir.joinpath("reports/2026/daily-2026-12-11.html").unlink()
    missing = await operator.get("/reports/2")
    assert missing.status_code == 404 and "ファイルがない" in missing.text


async def test_notifications_api(client: httpx.AsyncClient, store: SqliteStore) -> None:
    """通知の履歴（OQ-24）：viewer 以上、新しい順、カーソル。"""
    records = [
        NotificationRecord(None, "discord", "test", "test", f"題名{i}", "本文", T0 + timedelta(i))
        for i in range(3)
    ]
    sent = replace(records[2], status="sent", attempts=1, sent_at=T0 + timedelta(2, 1))
    await store.transaction(partial(_add_notifications, [*records[:2], sent]))
    first = (await client.get("/api/v1/notifications", params={"limit": 2})).json()
    assert first["items"][0] == {
        "id": 3,
        "channel": "discord",
        "dedupe_key": "test",
        "kind": "test",
        "title": "題名2",
        "body": "本文",
        "status": "sent",
        "attempts": 1,
        "created_at": "2026-12-14T03:00:00.000Z",
        "sent_at": "2026-12-14T03:00:01.000Z",
    }
    assert [n["id"] for n in first["items"]] == [3, 2]
    params = {"limit": 2, "cursor": first["next_cursor"]}
    second = (await client.get("/api/v1/notifications", params=params)).json()
    assert [n["id"] for n in second["items"]] == [1] and second["next_cursor"] is None
    assert (await client.get("/api/v1/notifications", params={"limit": 101})).status_code == 422
    bad = await client.get("/api/v1/notifications", params={"cursor": "x"})
    assert bad.status_code == 422
    client.headers.pop("Authorization")
    assert (await client.get("/api/v1/notifications")).status_code == 401


async def test_there_is_no_api_for_settings_or_tokens(client: httpx.AsyncClient) -> None:
    """OQ-24：通知の設定と API トークンは画面とコマンドだけ。"""
    client.headers.update(bearer("admin"))
    paths = (await client.get("/api/v1/openapi.json")).json()["paths"]
    assert "/api/v1/notifications" in paths
    assert not [p for p in paths if "token" in p or "setting" in p]
    assert set(paths["/api/v1/notifications"]) == {"get"}
