"""/settings（admin）と、/events の通知の表示（詳細設計 第8章・第9章）。"""

from __future__ import annotations

import re

import httpx
import pytest

from envmgr.config import load_settings
from envmgr.lifecycle import Container
from envmgr.services.notifier import Notifier
from envmgr.services.ports import SendError
from tests.api.conftest import Browser, Gateway
from tests.api.test_pages import buttons, text_of
from tests.helpers import FakeSender

TOKENS = "/partials/settings/tokens"
TEST_DISCORD = "/partials/settings/notifications/discord/test"


@pytest.fixture
async def admin(anonymous: httpx.AsyncClient, users: None) -> Browser:
    return await Browser(anonymous).login("admin")


async def test_only_admins_can_open_settings(operator: Browser, admin: Browser) -> None:
    # 同じクライアントなので、最後にログインした admin になっている
    page = await admin.get("/settings")
    assert page.status_code == 200 and 'href="/settings"' in page.text
    await operator.login("operator")
    assert (await operator.get("/settings")).status_code == 403
    assert 'href="/settings"' not in (await operator.get("/events")).text
    for path in (TOKENS, f"{TOKENS}/1/revoke", TEST_DISCORD):
        assert (await operator.post(path, name="x", role="viewer")).status_code == 403


async def test_changes_need_the_csrf_token(admin: Browser) -> None:
    admin.csrf = "wrong"
    for path in (TOKENS, f"{TOKENS}/1/revoke", TEST_DISCORD):
        assert (await admin.post(path, name="x", role="viewer")).status_code == 403


async def test_settings_page(
    admin: Browser, container: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP04_NOTIFY_DISCORD_URL", "https://discord.example/webhook-secret")
    container.settings = load_settings()
    page = await admin.get("/settings")
    text = text_of(page)
    assert "Discord 有効" in text and "メール 無効" in text
    assert "webhook-secret" not in page.text
    assert "<td>mcu-cpp-01/temp_air</td><td>10</td><td>30</td>" in page.text
    assert "トークンはありません" in text


async def test_token_is_shown_once(
    admin: Browser, container: Container, caplog: pytest.LogCaptureFixture
) -> None:
    issued = await admin.post(TOKENS, name=" 端末 ", role="operator")
    assert issued.status_code == 200 and issued.headers["cache-control"] == "no-store"
    found = re.search(r"app04_[\w-]{40,}", issued.text)
    assert found is not None
    token = found[0]
    page = await admin.get("/settings")
    assert "端末 operator 2026-12-12 12:00:00" in text_of(page) and token not in page.text
    assert token not in caplog.text

    headers = {"Authorization": f"Bearer {token}"}
    assert (await admin.http.get("/api/v1/devices", headers=headers)).status_code == 200
    (record,) = await container.repository.tokens()
    revoked = await admin.post(f"{TOKENS}/{record.id}/revoke")
    assert "トークンはありません" in text_of(revoked)
    assert (await admin.http.get("/api/v1/devices", headers=headers)).status_code == 401
    assert (await admin.post(f"{TOKENS}/{record.id}/revoke")).status_code == 200  # もう一度押した


async def test_token_input_errors(admin: Browser) -> None:
    blank = await admin.post(TOKENS, name="  ", role="viewer")
    assert blank.status_code == 422 and "名前を入れてください" in blank.text
    wrong = await admin.post(TOKENS, name="x", role="root")
    assert wrong.status_code == 422 and "役割" in wrong.text


async def test_test_message(admin: Browser, gateway: Gateway, sender: FakeSender) -> None:
    sent = await admin.post(TEST_DISCORD)
    assert "Discordへ送っています" in text_of(sent)
    await gateway.settle()  # 記録してから送る
    await gateway.advance()
    assert sender.titles == ["テスト送信"]
    assert "テスト送信作品04（app-01）の通知のテストです。 Discord 送信済み" in text_of(
        await admin.get("/events/notifications")
    )
    off = await admin.post("/partials/settings/notifications/email/test")
    assert off.status_code == 409 and "設定されていません" in off.text
    assert (await admin.post("/partials/settings/notifications/fax/test")).status_code == 422
    assert buttons(await admin.get("/settings"))["テスト送信"] is False  # 後ろ（メール）は無効


async def test_events_show_notifications(
    operator: Browser, gateway: Gateway, sender: FakeSender
) -> None:
    assert "通知はまだありません" in text_of(await operator.get("/events"))
    await gateway.online()
    sender.failures = [SendError("だめ")] * 4
    await gateway.receive(
        "mcu-cpp-01", "event", {"code": "SENSOR_FAULT", "severity": "critical", "message": "<b>"}
    )
    await gateway.advance()
    page = await operator.get("/events")
    assert "Discord 再送待ち（1回失敗）" in text_of(page) and "<b>" not in page.text
    for wait in (10, 60, 300):
        await gateway.advance(wait)
    for path in ("/events", "/events/notifications"):
        text = text_of(await operator.get(path))
        assert "[critical] mcu-cpp-01 SENSOR_FAULT" in text
        assert "Discord 送れませんでした（4回）" in text


async def test_notifications_are_paged(
    operator: Browser, container: Container, gateway: Gateway
) -> None:
    notifier = container.notifier
    assert isinstance(notifier, Notifier)
    for _ in range(101):
        notifier.send_test("discord")
    await gateway.advance()
    first = await operator.get("/events/notifications")
    assert first.text.count("<tr>") == 1 + 100
    more = re.search(r'href="(/events/notifications\?cursor=[^"]+)"', first.text)
    assert more is not None
    second = await operator.get(more[1])
    assert second.text.count("<tr>") == 1 + 1 and "さらに古い通知" not in second.text
