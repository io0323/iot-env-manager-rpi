"""画面の HTML（詳細設計 第6章「画面での結果の表示」・第8章「画面の更新」）。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from functools import partial

import httpx
import pytest
from iotspec.clock import VirtualClock

from envmgr.adapters.db.maintenance import aggregate_1m
from envmgr.adapters.db.store import SqliteStore
from envmgr.lifecycle import Container
from envmgr.services.records import EventRecord
from tests.api.conftest import Browser, Gateway
from tests.helpers import T0, FakeLink, reading, state_payload
from tests.records import CPP, GW, at, make_event, make_reading, make_skew

PAGES = ["/", "/charts", "/analytics", "/control", "/events", "/schedules", "/api/docs"]
PUMP = "/partials/outputs/mcu-cpp-01/pump"
ONCE = {"percent": "50", "seconds": "20"}


def text_of(response: httpx.Response) -> str:
    """タグを除いた中身（空白は1つにまとめる）。"""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", response.text))


def buttons(response: httpx.Response) -> dict[str, bool]:
    """ボタンの文字 → 押せるか。"""
    found = re.findall(r"<button([^>]*)>([^<]+)</button>", response.text)
    return {label: " disabled" not in attributes for attributes, label in found}


@pytest.mark.parametrize("path", PAGES)
async def test_pages_need_login(anonymous: httpx.AsyncClient, operator: Browser, path: str) -> None:
    page = await operator.get(path)
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert 'name="viewport" content="width=device-width' in page.text
    assert 'aria-current="page"' in page.text
    operator.http.cookies.clear()
    redirected = await anonymous.get(path)
    assert redirected.status_code == 303
    assert redirected.headers["location"].startswith("/login?next=")


async def test_partials_send_the_whole_page_to_login(anonymous: httpx.AsyncClient) -> None:
    response = await anonymous.get("/partials/dashboard", headers={"HX-Request": "true"})
    assert (response.status_code, response.headers["hx-redirect"]) == (401, "/login")


async def test_static_files_are_bundled(anonymous: httpx.AsyncClient) -> None:
    for name in (
        "vendor/htmx.min.js",
        "vendor/plotly.min.js",
        "app.css",
        "charts.js",
        "dashboard.js",
    ):
        assert (await anonymous.get(f"/static/{name}")).status_code == 200


# ---------------------------------------------------------------- ダッシュボード


async def test_dashboard(
    operator: Browser, gateway: Gateway, store: SqliteStore, clock: VirtualClock
) -> None:
    await gateway.online()
    channels = [{"channel": c, "unit": "degC", "period_ms": 2000} for c in ("temp_air", "temp_aux")]
    await gateway.receive("mcu-cpp-01", "state", state_payload(channels=channels))
    await gateway.receive(
        "mcu-cpp-01", "telemetry", {"readings": [reading("temp_aux", 9, quality="fault")]}
    )
    await store.write_batch(
        [
            make_skew(T0 - timedelta(hours=23), GW),
            make_skew(T0 - timedelta(hours=25), CPP),
            make_event(T0, "boot", code="SENSOR_FAULT", message="<b>だめ</b>"),
        ]
    )
    page = await operator.get("/")
    assert 'hx-get="/partials/dashboard" hx-trigger="every 5s"' in page.text
    body = text_of(page)
    assert "システムのモード：NORMAL" in body
    assert "センサー故障" in body and "更新停止" not in body
    assert "SENSOR_FAULT" in body and "<b>だめ" not in page.text
    # 24時間以内の時刻ずれだけ。gw-01 も出す
    assert body.count("時刻ずれ") == 1
    assert body.index("gw-01") < body.index("時刻ずれ") < body.index("mcu-cpp-01")
    assert "データ更新停止中" not in body
    assert "2026-12-12 12:00:00" in body  # Asia/Tokyo

    clock.advance(7)  # 周期2秒の3倍を超えた
    assert "更新停止" in text_of(await operator.get("/partials/dashboard"))


async def test_dashboard_marks_disconnection_and_unknown(
    operator: Browser, gateway: Gateway, link: FakeLink
) -> None:
    assert "まだ機器からの電文を受けていません" in text_of(await operator.get("/"))
    await gateway.receive("gw-01", "state", state_payload("offline"))
    await gateway.receive("mcu-c-01", "state", state_payload(bridged_by="gw-01"))
    await gateway.receive("mcu-c-01", "telemetry", {"readings": [reading("temp_board", 30)]})
    link.connected, link.last_received_at = False, at(-60)
    body = text_of(await operator.get("/"))
    assert "データ更新停止中（最終受信：2026-12-12 11:59:00）" in body
    assert body.count("状態不明") == 2  # 機器の欄と、値のカード
    link.last_received_at = None  # 再起動のあと：保存済みの最終受信を出す
    assert "最終受信：2026-12-12 12:00:00" in text_of(await operator.get("/"))


async def test_mode_follows_system_mode_changed(operator: Browser, gateway: Gateway) -> None:
    await gateway.online("EMERGENCY")
    detail = {"from": "EMERGENCY", "to": "NORMAL", "reason": "approved_by_request"}
    event = {"code": "SYSTEM_MODE_CHANGED", "severity": "info", "detail": detail}
    await gateway.receive("mcu-cpp-01", "event", event)  # gw-01 以外の発行は使わない
    assert "モード：EMERGENCY" in text_of(await operator.get("/partials/control"))
    await gateway.receive("gw-01", "event", event)
    assert "モード：NORMAL" in text_of(await operator.get("/partials/control"))


async def test_sparklines(operator: Browser, store: SqliteStore) -> None:
    """最新値カードの小グラフ：直近24時間の1分集約。カードの更新とは別に取る。"""
    rows = [make_reading(at(s - 24 * 3600), value) for s, value in ((-60, 9), (0, 1), (30, 3))]
    await store.write_batch([*rows, make_reading(at(-300), 5), make_reading(at(-60), 99)])
    for start in (at(-25 * 3600), at(-3600)):
        end = start + timedelta(hours=2)
        await store.transaction(partial(aggregate_1m, start=start, end=end))
    page = await operator.get("/")
    for response in (page, await operator.get("/partials/dashboard")):
        assert 'id="spark-mcu-cpp-01-temp_air" hx-preserve="true"' in response.text
        assert 'data-series="mcu-cpp-01/temp_air"' in response.text
    data = (await operator.get("/partials/sparklines")).json()
    assert (data["from"], data["to"]) == ("2026-12-11 12:00:00.000", "2026-12-12 12:00:00.000")
    line = data["series"]["mcu-cpp-01/temp_air"]
    assert [y for y in line["y"] if y is not None] == [2, 5, 99]
    assert None in line["y"]  # 間が空いたところで線を切る
    assert line["x"][0] == "2026-12-11 12:00:00.000"


async def test_api_docs_use_the_bundled_swagger_ui(operator: Browser) -> None:
    page = await operator.get("/api/docs")
    assert 'data-openapi="/api/v1/openapi.json"' in page.text
    paths = set(re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text))
    assert {"/static/vendor/swagger-ui-bundle.js", "/static/vendor/swagger-ui.css"} <= paths
    for path in paths:
        assert (await operator.get(path)).status_code == 200
    viewer = await operator.login("viewer")
    assert (await viewer.get("/api/docs")).status_code == 200
    schema = (await viewer.get("/api/v1/openapi.json")).json()
    assert "/api/v1/schedules/{schedule_id}/runs" in schema["paths"]


# ---------------------------------------------------------------- 操作


async def test_once_is_polled_until_the_end(operator: Browser, gateway: Gateway) -> None:
    await gateway.online()
    page = await operator.get("/control")
    assert 'hx-trigger="every 5s"' in page.text
    assert "最大60秒で戻ります" in page.text and "lease" not in text_of(page)
    assert buttons(page) == {"ログアウト": True, "単発": True, "保持": True, "解除": True}

    sent = await operator.post(f"{PUMP}/once", **ONCE)
    assert sent.status_code == 200
    await gateway.advance()
    (payload,) = gateway.link.requests()
    assert (payload["args"], payload["lease_s"]) == ({"id": "pump", "level": 500}, 20)
    path = f"/partials/requests/{payload['request_id']}"
    assert f'hx-get="{path}" hx-trigger="every 1s" hx-swap="outerHTML"' in sent.text

    waiting = await operator.get(path)
    assert (waiting.status_code, "応答を待っています" in waiting.text) == (200, True)
    await gateway.ack(payload["request_id"], "accepted")
    accepted = await operator.get(path)
    assert (accepted.status_code, "受理されました" in accepted.text) == (200, True)
    await gateway.ack(payload["request_id"], "done")
    done = await operator.get(path)
    assert done.status_code == 286  # htmx のポーリングを止める
    assert "実行しました" in done.text and "hx-get" not in done.text


@pytest.mark.parametrize(
    ("reason", "text"),
    [
        ("target_offline", "機器が offline です"),
        ("lower_priority", "より優先度の高い制御中です"),
        ("unsafe", "安全のため実行できません"),
    ],
)
async def test_rejected_shows_the_reason(
    operator: Browser, gateway: Gateway, reason: str, text: str
) -> None:
    await gateway.online()
    await operator.post(f"{PUMP}/once", **ONCE)
    await gateway.advance()
    request_id = gateway.link.requests()[0]["request_id"]
    await gateway.ack(request_id, "rejected", reason)
    response = await operator.get(f"/partials/requests/{request_id}")
    assert response.status_code == 286
    assert f"受け付けられませんでした（{text}）" in response.text


async def test_failed_is_unconfirmed_and_shows_the_output(
    operator: Browser, gateway: Gateway
) -> None:
    await gateway.online()
    await gateway.output("pump", 500, "manual")
    await operator.post(f"{PUMP}/once", **ONCE)
    await gateway.advance()
    request_id = gateway.link.requests()[0]["request_id"]
    await gateway.advance(20)
    response = await operator.get(f"/partials/requests/{request_id}")
    body = text_of(response)
    assert response.status_code == 286
    assert "実行を確認できませんでした（ゲートウェイ（gw-01）から応答がありません）" in body
    assert "現在の出力 50%（level 500）、owner manual" in body
    assert "実行されなかった" not in body and "後から" not in body
    await gateway.ack(request_id, "done")
    assert "後から結果（実行）を受信しました" in text_of(await operator.get("/partials/control"))


async def test_hold_and_release(operator: Browser, gateway: Gateway) -> None:
    await gateway.online()
    started = await operator.post(f"{PUMP}/hold", percent="80", duration="60")
    assert started.status_code == 200
    await gateway.advance(90)
    card = text_of(await operator.get(PUMP))
    assert "保持中 80%、残り 58分30秒（2026-12-12 13:00:00 まで）" in card
    page = await operator.get(PUMP)
    assert buttons(page) == {"単発": False, "保持": True, "解除": True}  # OQ-14
    assert "先に「解除」してください" in page.text
    refused = await operator.post(f"{PUMP}/once", **ONCE)
    assert refused.status_code == 409 and "保持中のため" in refused.text
    released = await operator.post(f"{PUMP}/release")
    assert "mcu-cpp-01 pump の解除" in text_of(released)
    await gateway.advance()
    page = await operator.get(PUMP)
    assert "保持中" not in page.text and all(buttons(page).values())
    assert [p["op"] for p in gateway.link.requests()][-1] == "release"
    # 保持していなくても、単発のリースを release で手放せる
    await operator.post(f"{PUMP}/release")
    await gateway.advance()
    assert [p["op"] for p in gateway.link.requests()][-2:] == ["release"] * 2


async def test_limited_is_shown_but_not_as_a_failure(operator: Browser, gateway: Gateway) -> None:
    """安全制約で丸められた要求と保持（v0.2.9 #67、OQ-12）。"""
    await gateway.online()
    text = "安全制約により 30% で実行しました"
    for action, form in (("once", ONCE), ("hold", {"percent": "80", "duration": "60"})):
        await operator.post(f"{PUMP}/{action}", **form)
        await gateway.advance()
        request_id = gateway.link.requests()[-1]["request_id"]
        await gateway.ack(request_id, "done", limited=True, applied={"level": 300})
        response = await operator.get(f"/partials/requests/{request_id}")
        assert response.status_code == 286
        assert text in response.text and 'class="notice good"' in response.text
    assert text_of(await operator.get("/partials/control")).count(text) == 2
    assert text in (await operator.get(PUMP)).text  # 保持のカード
    await gateway.advance(20)
    await gateway.ack(gateway.link.requests()[-1]["request_id"], "done")
    assert "安全制約" not in (await operator.get(PUMP)).text  # 次の更新には無い


async def test_hold_until_a_local_time(
    operator: Browser, gateway: Gateway, container: Container
) -> None:
    await gateway.online()
    await operator.post(f"{PUMP}/hold", percent="80", duration="until", until="2026-12-12T14:30")
    hold = container.holds.active_for("mcu-cpp-01", "pump")
    assert hold is not None and hold.until == T0 + timedelta(hours=2, minutes=30)


@pytest.mark.parametrize(
    ("action", "form", "text"),
    [
        ("once", {**ONCE, "percent": "101"}, "入力に誤りがあります：出力"),
        ("once", {**ONCE, "percent": "nan"}, "入力に誤りがあります：出力"),
        ("once", {**ONCE, "seconds": "601"}, "入力に誤りがあります：単発の秒数"),
        ("once", {}, "入力に誤りがあります：出力、単発の秒数"),
        ("hold", {"percent": "50", "duration": "30"}, "保持時間を選んでください"),
        ("hold", {"percent": "50", "duration": "until"}, "終わりの時刻を入れてください"),
        (
            "hold",
            {"percent": "50", "duration": "until", "until": "2026-12-12T11:00"},
            "今より後の時刻にする",
        ),
        (
            "hold",
            {"percent": "50", "duration": "until", "until": "2026-12-13T12:01"},
            "24時間以内にする",
        ),
    ],
)
async def test_form_errors_are_shown_in_place(
    operator: Browser, gateway: Gateway, action: str, form: dict[str, str], text: str
) -> None:
    await gateway.online()
    response = await operator.post(f"{PUMP}/{action}", **form)
    assert response.status_code == 422 and text in text_of(response)
    assert response.headers["content-type"].startswith("text/html")
    await gateway.advance()
    assert gateway.link.requests() == []


async def test_buttons_are_disabled_when_it_cannot_work(
    operator: Browser, gateway: Gateway, link: FakeLink
) -> None:
    await gateway.online()
    off = {"単発": False, "保持": False, "解除": False}
    link.connected = False
    page = await operator.get(PUMP)
    assert buttons(page) == off and "MQTT 切断中のため操作できません" in page.text
    assert "データ更新停止中" in (await operator.get("/partials/control")).text
    link.connected = True
    assert all(buttons(await operator.get(PUMP)).values())
    await gateway.receive("mcu-cpp-01", "state", state_payload("offline"))
    # offline の state には出力の一覧がないので、telemetry で受けた出力で確かめる
    await gateway.output("pump", 0, "none")
    page = await operator.get(PUMP)
    assert buttons(page) == off and "offline のため" in page.text
    await gateway.receive("gw-01", "state", state_payload("offline"))
    specs = [{"id": "fan_main", "min": 0, "max": 1000, "max_on_s": None}]
    state = state_payload(actuators=specs, bridged_by="gw-01")
    await gateway.receive("mcu-c-01", "state", state)
    page = await operator.get("/partials/outputs/mcu-c-01/fan_main")
    assert buttons(page) == off and "状態が不明のため" in page.text
    assert (await operator.get("/partials/outputs/mcu-c-01/none")).status_code == 404


async def test_viewer_cannot_operate(operator: Browser, gateway: Gateway) -> None:
    await gateway.online("EMERGENCY")
    viewer = await operator.login("viewer")
    page = await viewer.get("/control")
    assert buttons(page) == {
        "ログアウト": True,
        "解除を承認": False,
        "単発": False,
        "保持": False,
        "解除": False,
    }
    for path in (f"{PUMP}/once", f"{PUMP}/hold", f"{PUMP}/release", "/partials/approve-normal"):
        assert (await viewer.post(path, **ONCE)).status_code == 403


async def test_stopping_is_explained(
    operator: Browser, gateway: Gateway, container: Container
) -> None:
    await gateway.online("EMERGENCY")
    await operator.post(f"{PUMP}/hold", percent="50", duration="15")
    container.tracker.close()
    for path in (f"{PUMP}/once", f"{PUMP}/hold", f"{PUMP}/release", "/partials/approve-normal"):
        response = await operator.post(path, **ONCE, duration="15")
        assert response.status_code == 503 and "停止中" in response.text


async def test_approval(operator: Browser, gateway: Gateway) -> None:
    await gateway.online()
    assert "解除を承認" not in (await operator.get("/control")).text
    assert (await operator.post("/partials/approve-normal")).status_code == 409
    await gateway.online("EMERGENCY")
    page = await operator.get("/control")
    assert buttons(page)["解除を承認"] and "hx-confirm=" in page.text

    for status, reason, text in (
        ("rejected", "unsafe", "受け付けられませんでした（条件が回復していません）"),
        ("done", None, "解除しました"),
    ):
        await operator.post("/partials/approve-normal")
        await gateway.advance()
        request_id = gateway.link.requests()[-1]["request_id"]
        await gateway.ack(request_id, status, reason)
        response = await operator.get(f"/partials/requests/{request_id}")
        assert response.status_code == 286 and text in response.text


# ---------------------------------------------------------------- イベント


async def test_events_group_outages(operator: Browser, store: SqliteStore) -> None:
    def upstream(code: str, hours: float, msg_id: str) -> object:
        return make_event(T0 - timedelta(hours=hours), msg_id, code=code, severity="warning")

    events = [
        upstream("UPSTREAM_LOST", 200, "a"),  # 期間の前に始まり、期間の中で復旧した
        upstream("UPSTREAM_RESTORED", 100, "b"),
        upstream("UPSTREAM_LOST", 3, "c"),
        upstream("UPSTREAM_LOST", 2.5, "d"),
        upstream("UPSTREAM_RESTORED", 2, "e"),
        upstream("UPSTREAM_LOST", 1, "f"),
    ]
    await store.write_batch(events)  # type: ignore[arg-type]
    page = await operator.get("/events")
    body = text_of(page)
    assert "UPSTREAM" not in body  # 1件ずつでなく、断にまとめる
    assert re.findall(r"続いている 1時間0分|1時間0分|100時間0分", body) == [
        "続いている 1時間0分",
        "1時間0分",
        "100時間0分",
    ]
    assert "接続断" not in (await operator.get("/events?severity=info")).text
    assert (await operator.get("/events?range=1d")).text.count("時間0分") == 2


async def test_event_details_of_the_gateway(operator: Browser, store: SqliteStore) -> None:
    """CLOCK_SKEW・DEVICE_OFFLINE・ONLINE は、対象の機器と元の時刻を出す（v0.2.9 #66）。"""

    def event(msg_id: str, code: str, detail: dict[str, object]) -> EventRecord:
        return make_event(T0, msg_id, device_id=GW, code=code, severity="warning", detail=detail)

    await store.write_batch(
        [
            event("a", "CLOCK_SKEW", {"device_id": "mcu-c-01", "ts": "2026-12-12T02:50:00.000Z"}),
            event("b", "CLOCK_SKEW", {"device_id": "mcu-c-02", "ts": "x"}),  # 形の違う古い行
            event("c", "DEVICE_OFFLINE", {"device_id": "mcu-c-03"}),
            event("d", "DEVICE_ONLINE", {"device_id": "mcu-c-04"}),
            event("e", "RULE_FIRED", {"rule_id": "r1"}),
        ]
    )
    page = await operator.get("/events")
    body = text_of(page)
    skew = "ずれた機器：mcu-c-01元の時刻：2026-12-12 11:50:00（受信時刻より10分0秒前）"
    assert skew in body
    assert "<code>{&#34;device_id&#34;: &#34;mcu-c-02&#34;, &#34;ts&#34;: &#34;x&#34;}" in page.text
    assert "対象の機器：mcu-c-03" in body and "対象の機器：mcu-c-04" in body
    assert "<code>{&#34;rule_id&#34;: &#34;r1&#34;}</code>" in page.text
    assert skew in text_of(await operator.get("/partials/dashboard"))
    assert "CLOCK_SKEW" not in text_of(await operator.get("/events?device=mcu-cpp-01"))


async def test_dropped_data_is_shown_by_source(operator: Browser, store: SqliteStore) -> None:
    """source ごとに足し、「少なくとも」と出す。知らない source も名前のまま（v0.2.9 #69）。"""
    assert "捨てられたデータ" not in (await operator.get("/events")).text
    found = [("history", 5), ("history", 2), ("somewhere_new", 3)]
    await store.write_batch(
        [
            make_event(
                at(-i),
                f"{i}",
                device_id=GW,
                code="DATA_DROPPED",
                severity="warning",
                detail={"source": source, "count": count},
            )
            for i, (source, count) in enumerate(found)
        ]
    )
    body = text_of(await operator.get("/events"))
    assert "gw-01 history 少なくとも 7件 2026-12-12 12:00:00" in body
    assert "gw-01 somewhere_new 少なくとも 3件" in body
    assert "捨てた場所：somewhere_new件数：3件" in body  # 1件ずつの知らせは、その件数
    for query in ("device=mcu-cpp-01", "severity=info"):
        assert "捨てられたデータ" not in (await operator.get(f"/events?{query}")).text


async def test_events_are_paged(operator: Browser, store: SqliteStore) -> None:
    await store.write_batch([make_event(at(-i), f"{i:03}", code=f"E_{i:03}") for i in range(150)])
    first = await operator.get("/events?severity=info&range=7d")
    link = re.search(r'href="(/events\?[^"]+cursor=[^"]+)"', first.text)
    assert link is not None and "E_099" in first.text and "E_100" not in first.text
    second = await operator.get(link[1].replace("&amp;", "&"))
    assert "E_100" in second.text and "E_149" in second.text and "E_099" not in second.text
    assert "さらに古い" not in second.text


# ---------------------------------------------------------------- グラフ


async def test_chart_data(operator: Browser, store: SqliteStore) -> None:
    def temp(seconds: float, value: float, quality: str = "good") -> object:
        return make_reading(at(seconds), value, quality=quality)

    await store.write_batch(
        [temp(-40, 1), temp(-38, 2), temp(-36, -9, "fault"), temp(-34, 3), temp(-20, 4)]  # type: ignore[list-item]
    )
    assert "mcu-cpp-01/temp_air（degC）" in (await operator.get("/charts")).text
    data = (
        await operator.get("/partials/charts/data?range=1h&series=mcu-cpp-01/temp_air&series=no/x")
    ).json()
    assert data["resolution"] == "raw"
    (series,) = data["series"]  # 知らないチャネルは除く
    assert series["y"] == [1, 2, None, 3, None, 4]  # 故障の点と、周期の3倍を超えた間隔で切る
    assert series["fault_y"] == [-9] and series["fault_x"] == ["2026-12-12 11:59:24.000"]
    assert (series["count"], series["fault_count"], series["max"]) == (4, 1, 4)


async def test_chart_resolution_and_range(
    operator: Browser, store: SqliteStore, container: Container
) -> None:
    start = T0 - timedelta(minutes=10)
    await store.write_batch(
        [
            make_reading(start + timedelta(minutes=m, seconds=s), 1.0)
            for m in (0, 1, 6)
            for s in (0, 2)
        ]
        + [make_reading(start + timedelta(minutes=1, seconds=4), 99, quality="fault")]
    )
    await container.maintenance.aggregate_minutes(T0)
    base = "/partials/charts/data?series=mcu-cpp-01/temp_air"
    for range_, used in (("1h", "raw"), ("24h", "1m"), ("7d", "1h"), ("30d", "1h")):
        assert (await operator.get(f"{base}&range={range_}")).json()["resolution"] == used
    data = (await operator.get(f"{base}&range=24h")).json()["series"][0]
    assert data["y"] == [1, 1, None, 1]  # 集約では区間の幅の3倍で切る
    assert data["fault_x"] == ["2026-12-12 11:51:00.000"]

    custom = "&range=custom&from=2026-12-12T11:00&to=2026-12-12T12:00"
    found = (await operator.get(base + custom)).json()
    assert datetime.fromisoformat(found["from"]).hour == 11 and len(found["series"][0]["x"]) > 0
    for bad in ("&range=custom", "&range=custom&from=2026-12-12T12:00&to=2026-12-12T11:00"):
        assert (await operator.get(base + bad)).status_code == 422
    assert (await operator.get("/partials/charts/data?range=1h")).status_code == 422
    assert (await operator.get(base + "&series=a/b" * 8)).status_code == 422
