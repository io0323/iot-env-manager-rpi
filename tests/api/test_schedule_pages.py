"""スケジュールの画面（/schedules、詳細設計 第8章）。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from envmgr.lifecycle import Container
from tests.api.conftest import Browser, Gateway
from tests.api.test_pages import buttons, text_of
from tests.helpers import FakeLink, reading, state_payload
from tests.records import CPP

PATH = "/partials/schedules"
PULSE: dict[str, Any] = {
    "name": "朝の給水",
    "enabled": "1",
    "mode": "pulse",
    "days": ["mon", "sat"],
    "at": "12:01",
    "seconds": "20",
    "start": "",
    "end": "",
    "output": "mcu-cpp-01/pump",
    "percent": "70.5",
    "skip_series": "",
    "skip_op": ">=",
    "skip_value": "",
}
WINDOW = {**PULSE, "name": "照明", "mode": "window", "at": "", "start": "12:01", "end": "12:03"}
WET = {"skip_series": "mcu-cpp-01/soil", "skip_op": ">=", "skip_value": "60"}


def moved(response: httpx.Response) -> bool:
    return (response.status_code, response.headers.get("hx-redirect")) == (204, "/schedules")


async def test_create_edit_and_delete(operator: Browser, gateway: Gateway) -> None:
    page = await operator.get("/schedules")
    assert "スケジュールはまだありません" in text_of(page)
    assert buttons(page)["登録"] is False  # 出力を持つ機器をまだ受けていない
    await gateway.online()
    channels = [{"channel": "soil", "unit": "pct", "period_ms": 10000}]
    actuators = [{"id": "pump", "min": 0, "max": 1000, "max_on_s": 30}]
    state = state_payload(channels=channels, actuators=actuators)
    await gateway.receive(CPP, "state", state)
    await gateway.receive(CPP, "telemetry", {"readings": [reading("soil", 10, unit="pct")]})
    page = await operator.get("/schedules")
    assert buttons(page)["登録"] is True
    assert '<option value="mcu-cpp-01/pump">' in page.text
    assert '<option value="mcu-cpp-01/soil">' in page.text

    assert moved(await operator.post(PATH, **PULSE))
    assert moved(await operator.post(PATH, **{**WINDOW, **WET}))
    body = text_of(await operator.get("/schedules"))
    assert "朝の給水 単発 月土 12:01 mcu-cpp-01 pump を 70.5%（20秒）" in body
    assert "次回：2026-12-12 12:01:00" in body
    assert "照明 区間 月土 12:01〜12:03 mcu-cpp-01 pump を 70.5%" in body
    assert "mcu-cpp-01 soil が 60 以上なら見送り" in body

    edit = await operator.get("/schedules/2")
    for part in (
        'name="start" value="12:01"',
        'name="end" value="12:03"',
        'value="window" checked',
        'value="mcu-cpp-01/soil" selected',
        'name="skip_value" step="any" value="60"',
        'value="sat" checked',
        'name="percent" min="0" max="100" step="0.1" value="70.5"',
    ):
        assert part in edit.text
    assert 'value="tue" checked' not in edit.text
    assert moved(await operator.post(f"{PATH}/2", **{**PULSE, "name": "夜", "enabled": ""}))
    assert "次回：無効" in text_of(await operator.get("/schedules/2"))
    assert moved(await operator.post(f"{PATH}/2/enabled", enabled="true"))
    assert "次回：2026-12-12 12:01:00" in text_of(await operator.get("/schedules/2"))

    assert moved(await operator.post(f"{PATH}/2/delete"))
    assert moved(await operator.post(f"{PATH}/2/delete"))
    assert (await operator.get("/schedules/2")).status_code == 404
    for path, data in (("2", PULSE), ("2/enabled", {"enabled": "true"})):
        gone = await operator.post(f"{PATH}/{path}", **data)
        assert gone.status_code == 409 and "もうありません" in text_of(gone)


async def test_several_conditions(operator: Browser, gateway: Gateway) -> None:
    """見送りの条件は4つまで。空の行は使わない。"""
    await gateway.online()
    rows = {
        "skip_series": ["mcu-cpp-01/soil", "", "mcu-cpp-01/temp_air", ""],
        "skip_op": [">=", ">=", "<", ">="],
        "skip_value": ["60", "", "5.5", ""],
    }
    assert moved(await operator.post(PATH, **{**PULSE, **rows}))
    body = text_of(await operator.get("/schedules"))
    assert "mcu-cpp-01 soil が 60 以上なら見送り" in body
    assert "mcu-cpp-01 temp_air が 5.5 より小さいなら見送り" in body
    edit = await operator.get("/schedules/1")
    assert edit.text.count('name="skip_series"') == 4
    assert 'step="any" value="60"' in edit.text and 'step="any" value="5.5"' in edit.text


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"name": " "}, "入力に誤りがあります：名前"),
        ({"days": []}, "入力に誤りがあります：曜日"),
        ({"at": ""}, "入力に誤りがあります：時刻"),
        ({"seconds": "601"}, "入力に誤りがあります：動かす秒数"),
        ({"seconds": "1.5"}, "入力に誤りがあります：動かす秒数"),
        ({"percent": "100.1"}, "入力に誤りがあります：出力"),
        ({"percent": "nan"}, "入力に誤りがあります：出力"),
        ({"output": ""}, "入力に誤りがあります：出力先"),
        ({"output": "mcu-cpp-01/Bad Name"}, "入力に誤りがあります"),
        ({"mode": "cron"}, "入力に誤りがあります：種類"),
        ({**WET, "skip_value": ""}, "入力に誤りがあります：見送りの条件"),
        ({**WET, "skip_op": "=="}, "入力に誤りがあります：見送りの条件"),
        ({**WET, "skip_op": [">=", "<"]}, "入力に誤りがあります：見送りの条件"),
        ({k: [v] * 5 for k, v in WET.items()}, "入力に誤りがあります：見送りの条件"),
        ({"mode": "window", "start": "22:00", "end": "06:00"}, "開始は終了より前に"),
        ({"mode": "window", "start": "", "end": "06:00"}, "入力に誤りがあります：開始"),
    ],
)
async def test_form_errors_are_shown_in_place(
    operator: Browser, change: dict[str, Any], message: str
) -> None:
    response = await operator.post(PATH, **{**PULSE, **change})
    assert response.status_code == 422
    assert message in text_of(response)
    assert "スケジュールはまだありません" in text_of(await operator.get("/schedules"))


async def test_history(operator: Browser, gateway: Gateway, link: FakeLink) -> None:
    await gateway.online()
    await operator.post(PATH, **{**WINDOW, "days": ["sat", "sun"]})
    await gateway.advance(60)
    await gateway.ack(link.requests()[-1]["request_id"], "rejected", "lower_priority")
    await gateway.advance(20)
    await gateway.ack(link.requests()[-1]["request_id"], "rejected", "lower_priority")
    page = await operator.get("/schedules")
    assert "実行中 2026-12-12 12:03:00 まで 次回：2026-12-13 12:01:00" in text_of(page)
    body = text_of(await operator.get("/schedules/1"))
    assert "2026-12-12 12:01:00 mcu-cpp-01 pump を 70.5% 拒否 1件（失敗 1件）" in body
    assert "受け付けられませんでした（より優先度の高い制御中です）" in body
    assert "終わりまで元の内容で続きます" in body
    assert "スケジュール" in text_of(await operator.get("/partials/control"))

    assert moved(await operator.post(f"{PATH}/1/enabled", enabled="false"))
    await gateway.advance()
    assert link.requests()[-1]["op"] == "release"
    assert "実行中" not in text_of(await operator.get("/schedules/1"))


async def test_history_is_paged(operator: Browser, gateway: Gateway) -> None:
    await operator.post(PATH, **{**PULSE, "days": ["sat"]})
    await gateway.advance(105 * 7 * 86400)
    await operator.login("operator")  # セッションの12時間を過ぎた
    first = await operator.get("/schedules/1")
    assert text_of(first).count("見送り ") >= 100 and "さらに古い履歴" in first.text
    cursor = first.text.split("?cursor=", 1)[1].split('"', 1)[0]
    rest = await operator.get(f"/schedules/1?cursor={cursor}")
    assert "さらに古い履歴" not in rest.text
    assert "2026-12-12 12:01:00" not in first.text


async def test_viewer_can_only_read(operator: Browser, gateway: Gateway) -> None:
    await gateway.online()
    await operator.post(PATH, **PULSE)
    viewer = await operator.login("viewer")
    page = await viewer.get("/schedules")
    assert set(buttons(page)) == {"ログアウト"} and "新しいスケジュール" not in page.text
    assert "編集" not in text_of(await viewer.get("/schedules/1"))
    for path in ("", "/1", "/1/enabled", "/1/delete"):
        assert (await viewer.post(f"{PATH}{path}", **PULSE)).status_code == 403


async def test_stopping_is_explained(
    operator: Browser, gateway: Gateway, container: Container
) -> None:
    await gateway.online()
    await operator.post(PATH, **PULSE)
    container.tracker.close()
    for path in ("", "/1", "/1/delete"):
        response = await operator.post(f"{PATH}{path}", **PULSE)
        assert response.status_code == 503 and "停止中" in text_of(response)
