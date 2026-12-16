"""画面の E2E（Playwright、`-m e2e`）の fixture。

本物の `app04 serve`（一時 DB、30日分の模擬データ）と、iotspec-sim の gw-01 簡易版・mcu-cpp-01 を
別のプロセスで動かし、Chromium で操作する（tests/process.py）。Mosquitto が要る。

スクリーンショットは E2E_SCREENSHOT_DIR（既定 var/e2e）に書く。README の画像を作り直すときは
`E2E_SCREENSHOT_DIR=docs/images uv run pytest -m e2e`。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Page, ViewportSize, expect

from tests.integration.support import REPO_ROOT
from tests.process import AppProcess, live_devices, running_app

HISTORY_DAYS: Final = 30
OPERATOR: Final = ("operator", "operator", "operator-password")
SERIES: Final = ("mcu-cpp-01/temp_air", "mcu-cpp-01/soil", "gw-01/cpu_temp")
DESKTOP: Final = ViewportSize(width=1280, height=860)
PHONE: Final = ViewportSize(width=360, height=740)
SCREENSHOTS: Final = Path(os.environ.get("E2E_SCREENSHOT_DIR", REPO_ROOT / "var" / "e2e"))


@pytest.fixture(scope="session")
def e2e_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[AppProcess]:
    with (
        running_app(
            tmp_path_factory.mktemp("e2e"), history_days=HISTORY_DAYS, users=[OPERATOR]
        ) as app,
        live_devices(app, SERIES),
    ):
        yield app


@pytest.fixture(scope="session")
def base_url(e2e_app: AppProcess) -> str:
    return e2e_app.base_url


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, Any]) -> dict[str, Any]:
    return {
        **browser_context_args,
        "viewport": DESKTOP,
        "locale": "ja-JP",
        "timezone_id": "Asia/Tokyo",
        "accept_downloads": True,
    }


@pytest.fixture
def operator(page: Page) -> Page:
    """operator でログインしたページ。"""
    page.goto("/login")
    page.get_by_label("ユーザー名").fill(OPERATOR[1])
    page.get_by_label("パスワード").fill(OPERATOR[2])
    page.get_by_role("button", name="ログイン").click()
    expect(page).to_have_url("/")
    return page


def screenshot(page: Page, name: str) -> None:
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=SCREENSHOTS / f"{name}.png", full_page=True)
