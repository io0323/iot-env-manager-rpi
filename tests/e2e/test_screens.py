"""画面の E2E：ログイン、ダッシュボード、グラフ、操作、保持、スケジュール、CSV、幅360px、
ブローカーが止まったとき（NFR-09・NFR-10、詳細設計 第8章・第11章）。

ブローカーを止める試験は、ほかの試験に響かないよう最後に置く（このファイルの順に動く）。
"""

from __future__ import annotations

import re
import subprocess
from datetime import UTC, datetime, timedelta
from typing import Final

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.e2e.conftest import PHONE, screenshot
from tests.integration.support import REPO_ROOT
from tests.process import AppProcess, poll_until

pytestmark = pytest.mark.e2e

POLL_MS: Final = 15_000
"""5秒ごとの部分の更新を待つ上限。"""
PAGES: Final = ("/", "/charts", "/control", "/schedules", "/analytics", "/events", "/reports")
PHONE_SHOTS: Final = {"/": "phone-dashboard", "/control": "phone-control"}


def output_card(page: Page, device: str, actuator: str) -> Locator:
    return page.locator("article.card").filter(has=page.locator(f"#form-{device}-{actuator}"))


def test_login_is_required_and_wrong_passwords_are_refused(page: Page) -> None:
    page.goto("/control")
    expect(page).to_have_url(re.compile(r"/login\?next=%2Fcontrol$"))
    page.get_by_label("ユーザー名").fill("operator")
    page.get_by_label("パスワード").fill("wrong")
    page.get_by_role("button", name="ログイン").click()
    expect(page.get_by_text("ユーザー名かパスワードが違います")).to_be_visible()


def test_dashboard_shows_the_latest_values(operator: Page) -> None:
    expect(operator.get_by_role("heading", name="ダッシュボード")).to_be_visible()
    expect(operator.get_by_text("temp_air").first).to_be_visible()
    expect(operator.get_by_text("データ更新停止中")).to_have_count(0)
    operator.wait_for_load_state("networkidle")
    screenshot(operator, "dashboard")


def test_30_day_chart(operator: Page) -> None:
    operator.goto("/charts")
    operator.get_by_label("期間").select_option("30d")
    for series in ("mcu-cpp-01/temp_air", "mcu-cpp-01/humidity"):
        operator.locator(f'input[name="series"][value="{series}"]').check()
    operator.get_by_role("button", name="表示").click()
    expect(operator.locator("#chart-message")).to_have_text("粒度：1時間平均")
    expect(operator.locator("#chart .main-svg").first).to_be_visible()
    screenshot(operator, "charts")


def test_single_operation_shows_progress_until_the_end(operator: Page) -> None:
    operator.goto("/control")
    card = output_card(operator, "mcu-cpp-01", "fan_main")
    card.get_by_label("出力（%）").fill("40")
    card.get_by_label("単発の秒数").fill("10")
    card.get_by_role("button", name="単発").click()
    result = card.locator("#result-mcu-cpp-01-fan_main .notice")
    expect(result).to_contain_text("実行しました")
    expect(result).to_contain_text("mcu-cpp-01 fan_main を 40%（10秒）")
    expect(result).not_to_have_attribute("hx-get", re.compile(".+"))  # 終端で問い合わせをやめる
    screenshot(operator, "control")


def test_hold_and_release(operator: Page) -> None:
    operator.goto("/control")
    card = output_card(operator, "mcu-cpp-01", "led_grow")
    card.get_by_label("出力（%）").fill("60")
    card.get_by_role("button", name="保持").click()
    expect(card.locator("#result-mcu-cpp-01-led_grow")).to_contain_text("実行しました")
    expect(card.get_by_text("保持中", exact=True)).to_be_visible(timeout=POLL_MS)
    expect(card.get_by_role("button", name="単発")).to_be_disabled()  # OQ-14
    card.get_by_role("button", name="解除").click()
    expect(card.get_by_text("保持中", exact=True)).to_have_count(0, timeout=POLL_MS)
    expect(card.get_by_role("button", name="単発")).to_be_enabled()


def test_create_a_schedule(operator: Page) -> None:
    operator.goto("/schedules")
    form = operator.locator("#schedule-form")
    form.get_by_label("名前").fill("E2E 朝の水やり")
    form.get_by_label("出力先").select_option("mcu-cpp-01/pump")
    form.get_by_label("出力（%）").fill("80")
    form.get_by_label("単発（決まった時刻に、秒数だけ動かす）").check()
    form.get_by_label("時刻", exact=True).fill("06:30")
    form.get_by_label(re.compile("動かす秒数")).fill("15")
    form.locator('button[type="submit"]').click()  # 保存すると一覧を読み込み直す
    expect(operator.get_by_role("link", name="E2E 朝の水やり")).to_be_visible()
    expect(operator).to_have_url("/schedules")
    screenshot(operator, "schedules")


def test_csv_download(operator: Page) -> None:
    operator.goto("/analytics?range=24h&series=mcu-cpp-01/temp_air&series=mcu-cpp-01/soil")
    expect(operator.locator("table.stats tbody tr")).to_have_count(2)
    screenshot(operator, "analytics")
    with operator.expect_download() as info:
        operator.get_by_role("link", name="CSV").first.click()
    path = info.value.path()
    text = path.read_text(encoding="utf-8")
    assert text.startswith("﻿")  # Excel 向けの BOM
    header, first = text.lstrip("﻿").splitlines()[:2]
    assert header.split(",")[0] == "ts" and "mcu-cpp-01" in first


def test_daily_and_weekly_reports(operator: Page) -> None:
    """起動のときに作った直近7日分のレポートを、一覧から開ける（FR-10・11）。"""
    operator.goto("/reports")
    expect(operator.get_by_role("link", name=re.compile("^週次レポート")).first).to_be_visible()
    operator.get_by_role("link", name=re.compile("^日次レポート")).first.click()
    expect(operator.get_by_role("heading", name=re.compile("^日次レポート"))).to_be_visible()
    expect(operator.locator("figure .main-svg").first).to_be_visible()
    screenshot(operator, "report")


def test_phone_width(operator: Page) -> None:
    """幅360px で横にはみ出さない（NFR-10）。"""
    operator.set_viewport_size(PHONE)
    for path in PAGES:
        operator.goto(path)
        operator.wait_for_load_state("networkidle")
        overflow = operator.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert overflow <= 0, f"{path} が {overflow}px はみ出す"
        if path in PHONE_SHOTS:
            screenshot(operator, PHONE_SHOTS[path])


def mqtt_connected(app: AppProcess) -> bool:
    mqtt = app.health()["mqtt"]
    assert isinstance(mqtt, dict)
    return mqtt["connected"] is True


def _compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args, "mosquitto"], cwd=REPO_ROOT, check=True)


def test_screens_and_api_work_while_the_broker_is_down(operator: Page, e2e_app: AppProcess) -> None:
    """ブローカーが止まっても、画面と API は保存済みのデータで動き、帯を出す（NFR-09）。"""
    _compose("stop")
    try:
        poll_until(lambda: not mqtt_connected(e2e_app), 30)
        operator.goto("/")
        expect(operator.get_by_text(re.compile(r"データ更新停止中（最終受信："))).to_be_visible()
        screenshot(operator, "broker-down")

        operator.goto("/control")
        expect(operator.get_by_text("データ更新停止中").first).to_be_visible()
        card = output_card(operator, "mcu-cpp-01", "fan_main")
        expect(card.get_by_role("button", name="単発")).to_be_disabled()
        expect(card.get_by_role("button", name="単発")).to_have_attribute(
            "title", "MQTT 切断中のため操作できません"
        )

        operator.goto("/charts")
        operator.get_by_role("button", name="表示").click()
        expect(operator.locator("#chart-message")).to_have_text(re.compile("^粒度："))

        end = datetime.now(UTC)
        period = {"from": (end - timedelta(days=1)).isoformat(), "to": end.isoformat()}
        with e2e_app.api() as client:
            found = client.get(
                "/api/v1/readings", params={"device": "mcu-cpp-01", "channel": "temp_air", **period}
            )
        assert found.status_code == 200 and len(found.json()["points"]) > 0
    finally:
        _compose("start")
    poll_until(lambda: mqtt_connected(e2e_app), 60)
    operator.goto("/")
    expect(operator.get_by_text("データ更新停止中")).to_have_count(0)
