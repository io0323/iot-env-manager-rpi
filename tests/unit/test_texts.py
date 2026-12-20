"""画面の文言：詳細設計 第6章「画面での結果の表示」の表（OQ-15）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from envmgr.domain.schedules import Action, Condition
from envmgr.services.records import ScheduleRunRecord
from envmgr.texts import (
    describe_action,
    describe_condition,
    describe_trigger,
    late_text,
    reason_text,
    result_text,
    run_text,
)
from tests.helpers import T0
from tests.records import CPP, make_request, pulse, window

DESIGN = Path(__file__).resolve().parents[2] / "docs" / "design" / "02-detailed-design.md"
DETAIL_ROWS = {
    "応答なし（20秒）": "no_response",
    "受理後に結果なし（60秒）": "no_result",
    "MQTT 切断中": "mqtt_disconnected",
    "gw-01 offline": "gateway_offline",
    "再起動": "restarted",
}


def design_table() -> dict[str, str]:
    """設計書の表の「reason・detail」→「文言」。"""
    text = DESIGN.read_text(encoding="utf-8")
    table = text.split("| reason・detail | 文言 |", 1)[1].split("\n\n", 1)[0]
    rows = re.findall(r"^\| (.+?) \| (.+?) \|$", table, re.MULTILINE)
    return {key.replace("\\_", "_"): value for key, value in rows if key != "---"}


def test_reasons_match_the_design() -> None:
    table = design_table()
    unsafe, _, approval = table.pop("unsafe").partition("（EMERGENCY 解除の承認では「")
    late = table.pop("遅れて届いた結果")
    assert late == "後から結果（実行／拒否／未確認）を受信しました"
    assert reason_text(make_request(status="rejected", reason="unsafe")) == unsafe
    record = make_request(status="rejected", reason="unsafe", origin="approval")
    assert reason_text(record) == approval.removesuffix("」）")
    assert len(table) == 16
    for key, expected in table.items():
        detail: Any = DETAIL_ROWS.get(key)
        reason = "gateway_timeout" if detail else key
        assert reason_text(make_request(reason=reason, detail=detail)) == expected


def test_result_wording() -> None:
    rejected = make_request(status="rejected", reason="busy")
    assert result_text(rejected) == "受け付けられませんでした（機器が別の処理をしています）"
    unknown = make_request(status="rejected", reason="new_reason")
    assert result_text(unknown) == "受け付けられませんでした（new_reason）"
    failed = make_request(status="failed", reason="target_offline")
    assert result_text(failed) == "実行を確認できませんでした（機器が offline です）"


@pytest.mark.parametrize(
    ("limited", "applied", "text"),
    [
        (True, {"level": 800}, "安全制約により 80% で実行しました"),
        (True, {"level": 0}, "安全制約により 0% で実行しました"),
        (True, {"level": 705, "max_on_s": 30}, "安全制約により 70.5%、max_on_s=30 で実行しました"),
        (True, None, "安全制約により制限して実行しました"),  # 仮の文言（OQ-26）
        (False, {"level": 300}, "実行しました"),
        (None, None, "実行しました"),  # 分からない
    ],
)
def test_limited_is_not_a_failure(limited: bool | None, applied: Any, text: str) -> None:
    record = make_request(status="done", limited=limited, applied=applied)
    assert result_text(record) == text


@pytest.mark.parametrize(
    ("status", "text"), [("done", "実行"), ("rejected", "拒否"), ("failed", "未確認")]
)
def test_late_result_is_in_japanese(status: Any, text: str) -> None:
    record = make_request(status="failed", detail="no_response", late_status=status)
    assert late_text(record) == f"後から結果（{text}）を受信しました"
    assert late_text(make_request()) is None


def test_schedule_wording() -> None:
    assert describe_trigger(pulse("07:00").trigger) == "毎日 07:00"
    weekdays = window("18:00", "22:00", ("mon", "tue", "wed", "thu", "fri"))
    assert describe_trigger(weekdays.trigger) == "月火水木金 18:00〜22:00"
    assert describe_action(Action(CPP, "pump", 705, 20)) == "mcu-cpp-01 pump を 70.5%（20秒）"
    assert describe_action(weekdays.action) == "mcu-cpp-01 led_grow を 70%"
    wet = Condition(CPP, "soil", ">=", 60)
    assert describe_condition(wet) == "mcu-cpp-01 soil が 60 以上なら見送り"


@pytest.mark.parametrize(
    ("result", "detail", "text"),
    [
        ("done", None, ""),
        ("resumed", None, ""),
        ("rejected", "busy", "受け付けられませんでした（機器が別の処理をしています）"),
        (
            "failed",
            "restarted",
            "実行を確認できませんでした（結果を待つ間に作品04が再起動しました）",
        ),
        ("failed", None, "実行を確認できませんでした（理由なし）"),
        ("skipped", "skip_if", "見送りの条件に当てはまったため、送っていません"),
        ("skipped", "missed", "予定の時刻を60秒より長く過ぎていたため、送っていません"),
    ],
)
def test_run_wording(result: Any, detail: str | None, text: str) -> None:
    run = ScheduleRunRecord(1, 1, T0, pulse().action, result, detail=detail)
    assert run_text(run) == text
