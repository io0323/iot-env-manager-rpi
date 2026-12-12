"""ログイン・セッション・CSRF（詳細設計 第8章「認証と権限」）。"""

from __future__ import annotations

import httpx
import pytest
from iotspec.clock import VirtualClock
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.config import Settings
from envmgr.lifecycle import Container
from envmgr.web.app import create_app
from tests.api.conftest import PASSWORD, Browser, bearer
from tests.api.test_operations_api import FAN
from tests.api.test_reference_api import problem

REQUESTS = "/api/v1/requests"


async def post_login(
    http: httpx.AsyncClient, name: str, password: str, next_: str = "/"
) -> httpx.Response:
    return await http.post("/login", data={"name": name, "password": password, "next": next_})


async def test_login_sets_a_signed_cookie(anonymous: httpx.AsyncClient, users: None) -> None:
    assert "パスワード" in (await anonymous.get("/login")).text
    response = await post_login(anonymous, "viewer", PASSWORD, "/charts")
    assert (response.status_code, response.headers["location"]) == (303, "/charts")
    cookie = response.headers["set-cookie"]
    parts = {p.strip().lower() for p in cookie.split(";")[1:]}
    assert parts == {"httponly", "samesite=lax", "max-age=43200", "path=/"}
    assert (await anonymous.get("/")).status_code == 200
    assert (await anonymous.get("/api/v1/devices")).status_code == 200  # API もセッションで読める

    value = anonymous.cookies["app04_session"]
    anonymous.cookies.clear()
    anonymous.cookies.set("app04_session", value[:-2] + ("AA" if value[-2:] != "AA" else "BB"))
    problem(await anonymous.get("/api/v1/devices"), 401, "unauthorized")


async def test_secure_cookie(settings: Settings, container: Container, users: None) -> None:
    secure = settings.model_copy(update={"cookie_secure": True})
    container.writer.start()
    transport = httpx.ASGITransport(app=create_app(secure, container))
    async with httpx.AsyncClient(transport=transport, base_url="https://test") as http:
        response = await post_login(http, "viewer", PASSWORD)
    await container.writer.stop()
    assert "; Secure" in response.headers["set-cookie"]


@pytest.mark.parametrize(
    ("name", "password"), [("viewer", "wrong"), ("nobody", PASSWORD), ("", "")]
)
async def test_wrong_credentials(
    anonymous: httpx.AsyncClient, users: None, name: str, password: str
) -> None:
    response = await post_login(anonymous, name, password)
    assert response.status_code == 401
    assert "ユーザー名かパスワードが違います" in response.text
    assert "set-cookie" not in response.headers


async def test_five_failures_lock_for_15_minutes(
    anonymous: httpx.AsyncClient, users: None, clock: VirtualClock
) -> None:
    for _ in range(5):
        assert (await post_login(anonymous, "viewer", "wrong")).status_code == 401
    locked = await post_login(anonymous, "viewer", PASSWORD)  # 正しくても拒否する
    assert (locked.status_code, locked.headers["retry-after"]) == (429, "900")
    assert "あと約15分" in locked.text
    assert (await post_login(anonymous, "operator", PASSWORD)).status_code == 303
    clock.advance(900)
    assert (await post_login(anonymous, "viewer", PASSWORD)).status_code == 303


@pytest.mark.parametrize(
    "target", ["https://evil.example/", "//evil.example/", "/\\evil.example", "", "/\r\nX: y"]
)
async def test_next_stays_on_this_site(
    anonymous: httpx.AsyncClient, users: None, target: str
) -> None:
    response = await post_login(anonymous, "viewer", PASSWORD, target)
    assert response.headers["location"] == "/"


async def test_csrf_is_required_for_session_changes(operator: Browser) -> None:
    http = operator.http
    for headers in ({}, {"X-CSRF-Token": "wrong"}, {"X-CSRF-Token": operator.csrf[:-1]}):
        problem(await http.post(REQUESTS, json=FAN, headers=headers), 403, "forbidden")
        for path in ("/partials/outputs/mcu-cpp-01/pump/release", "/logout"):
            assert (await http.post(path, headers=headers)).status_code == 403
    good = {"X-CSRF-Token": operator.csrf}
    created = await http.post(REQUESTS, json=FAN, headers=good)
    assert created.status_code == 202
    found = (await http.get(created.headers["location"])).json()
    assert found["created_by"] == "user:operator"


async def test_csrf_token_is_per_login(operator: Browser) -> None:
    old = operator.csrf
    await operator.login("operator")
    assert operator.csrf != old
    response = await operator.http.post(REQUESTS, json=FAN, headers={"X-CSRF-Token": old})
    problem(response, 403, "forbidden")


async def test_bearer_needs_no_csrf(client: httpx.AsyncClient, users: None) -> None:
    assert (await client.post(REQUESTS, json=FAN, headers=bearer("operator"))).status_code == 202
    # 正しくないトークンは、セッションがあっても 401
    await post_login(client, "operator", PASSWORD)
    response = await client.get(REQUESTS, headers={"Authorization": "Bearer wrong"})
    problem(response, 401, "unauthorized")


async def test_session_ends_after_12_hours(operator: Browser, clock: VirtualClock) -> None:
    clock.advance(12 * 3600 - 1)
    assert (await operator.get("/")).status_code == 200
    clock.advance(1)
    response = await operator.get("/events?range=30d")
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fevents%3Frange%3D30d"


async def test_role_is_read_on_every_request(operator: Browser, write_engine: AsyncEngine) -> None:
    headers = {"X-CSRF-Token": operator.csrf}
    async with write_engine.begin() as conn:
        await conn.execute(text("UPDATE users SET role = 'viewer' WHERE name = 'operator'"))
    problem(await operator.http.post(REQUESTS, json=FAN, headers=headers), 403, "forbidden")
    async with write_engine.begin() as conn:
        await conn.execute(text("DELETE FROM users WHERE name = 'operator'"))
    problem(await operator.get(REQUESTS), 401, "unauthorized")


async def test_logout(operator: Browser) -> None:
    response = await operator.post("/logout")
    assert (response.status_code, response.headers["hx-redirect"]) == (204, "/login")
    assert (await operator.get("/")).status_code == 303
