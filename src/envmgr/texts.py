"""画面・レポート・通知の文言（詳細設計 第6章「画面での結果の表示」の表、OQ-15）。

failed は「実行を確認できませんでした」と書き、「実行されなかった」とは書かない（共通仕様 #62）。
"""

from __future__ import annotations

from typing import Final

from envmgr.domain.requests import GATEWAY_TIMEOUT
from envmgr.domain.schedules import DAYS, Action, Condition, Trigger
from envmgr.domain.stats import Comparison
from envmgr.domain.thresholds import Exceeded, Threshold
from envmgr.services.records import RequestRecord, ScheduleRunRecord

__all__ = [
    "DEVICE_STATUS",
    "END_REASON",
    "OPERATOR",
    "ORIGIN",
    "REQUEST_STATUS",
    "RESOLUTION",
    "RUN_RESULT",
    "SCHEDULE_MODE",
    "WEEKDAYS",
    "comparison_text",
    "describe_action",
    "describe_condition",
    "describe_operation",
    "describe_trigger",
    "exceeded_lines",
    "late_text",
    "number",
    "reason_text",
    "result_text",
    "run_text",
]

DEVICE_STATUS: Final = {"online": "online", "offline": "offline", "unknown": "状態不明"}
REQUEST_STATUS: Final = {
    "pending": "応答待ち",
    "accepted": "受理",
    "done": "実行",
    "failed": "未確認",
    "rejected": "拒否",
}
ORIGIN: Final = {"manual": "", "hold": "保持", "schedule": "スケジュール", "approval": ""}
END_REASON: Final = {
    "released": "解除",
    "expired": "保持時間の終わり",
    "rejected": "更新が拒否された",
    "failed": "更新を確認できなかった",
    "restarted": "作品04の再起動",
    "superseded": "新しい保持に置き換え",
}
_REASON: Final = {
    "unsafe": "安全のため実行できません",
    "invalid_arg": "値が正しくありません",
    "unknown_op": "対応していない操作です",
    "unknown_target": "機器または出力が見つかりません",
    "expired": "指令の期限が切れました",
    "busy": "機器が別の処理をしています",
    "internal": "機器またはゲートウェイの内部エラーです",
    "not_permitted": "許可されていない操作です",
    "lower_priority": "より優先度の高い制御中です",
    "target_offline": "機器が offline です",
    "emergency_mode": "緊急モード（EMERGENCY）中です",
    GATEWAY_TIMEOUT: "ゲートウェイ（gw-01）から結果が届きません",
}
_DETAIL: Final = {
    "no_response": "ゲートウェイ（gw-01）から応答がありません",
    "no_result": "受理のあと、結果が届きません",
    "mqtt_disconnected": "MQTT につながっていないため、送っていません",
    "gateway_offline": "ゲートウェイ（gw-01）が offline のため、送っていません",
    "restarted": "結果を待つ間に作品04が再起動しました",
}

# スケジュールの文言は設計の表にない。仮のもの（OQ-21）
WEEKDAYS: Final = dict(zip(DAYS, "月火水木金土日", strict=True))
SCHEDULE_MODE: Final = {"pulse": "単発", "window": "区間"}
RUN_RESULT: Final = {
    "sent": "応答待ち",
    "done": "実行",
    "failed": "未確認",
    "rejected": "拒否",
    "skipped": "見送り",
    "resumed": "途中から再開",
}
_SKIPPED: Final = {
    "skip_if": "見送りの条件に当てはまったため、送っていません",
    "missed": "予定の時刻を60秒より長く過ぎていたため、送っていません",
}
RESOLUTION: Final = {"raw": "生の値", "1m": "1分平均", "1h": "1時間平均"}
OPERATOR: Final = {">=": "以上", "<=": "以下", ">": "より大きい", "<": "より小さい"}


def _explain(detail_or_reason: str | None) -> str:
    key = detail_or_reason or ""
    return _DETAIL.get(key) or _REASON.get(key) or key or "理由なし"


def reason_text(record: RequestRecord) -> str:
    """rejected・failed の理由。知らない reason はそのまま出す。"""
    if record.detail is None and record.origin == "approval" and record.reason == "unsafe":
        return "条件が回復していません"
    return _explain(record.detail or record.reason)


def result_text(record: RequestRecord) -> str:
    if record.status == "pending":
        return "応答を待っています"
    if record.status == "accepted":
        return "受理されました。結果を待っています"
    if record.status == "done":
        return "解除しました" if record.origin == "approval" else "実行しました"
    if record.status == "rejected":
        return f"受け付けられませんでした（{reason_text(record)}）"
    return f"実行を確認できませんでした（{reason_text(record)}）"


def late_text(record: RequestRecord) -> str | None:
    """遅れて届いた結果。英語の status は出さない。"""
    if record.late_status is None:
        return None
    return f"後から結果（{REQUEST_STATUS[record.late_status]}）を受信しました"


def describe_operation(record: RequestRecord) -> str:
    """要求の中身の短い説明。"""
    args = record.args or {}
    if record.op == "set_actuator":
        text = f"{record.target} {args.get('id')} を {args.get('level', 0) / 10:g}%"
        return text if record.lease_s is None else f"{text}（{record.lease_s}秒）"
    if record.op == "release":
        return f"{record.target} {args.get('id')} の解除"
    if record.op == "set_mode":
        return f"{record.target} のモードを {args.get('mode')}"
    return f"{record.target} {record.op}"


# ---------------------------------------------------------------- スケジュール


def describe_trigger(trigger: Trigger) -> str:
    days = "".join(WEEKDAYS[d] for d in trigger.days)
    label = "毎日" if len(trigger.days) == len(DAYS) else days
    if trigger.end is None:
        return f"{label} {trigger.start:%H:%M}"
    return f"{label} {trigger.start:%H:%M}〜{trigger.end:%H:%M}"


def describe_action(action: Action) -> str:
    text = f"{action.target} {action.actuator} を {action.level / 10:g}%"
    return text if action.duration_s is None else f"{text}（{action.duration_s}秒）"


def describe_condition(condition: Condition) -> str:
    c = condition
    return f"{c.device} {c.channel} が {c.value:g} {OPERATOR[c.op]}なら見送り"


def run_text(run: ScheduleRunRecord) -> str:
    """実行1回の結果の説明。window は、区間の初めの要求の結果。"""
    if run.result == "skipped":
        return _SKIPPED.get(run.detail or "", run.detail or "")
    if run.result == "rejected":
        return f"受け付けられませんでした（{_explain(run.detail)}）"
    if run.result == "failed":
        return f"実行を確認できませんでした（{_explain(run.detail)}）"
    return ""


# ---------------------------------------------------------------- 分析


def number(value: float | None) -> str:
    """表に出す数値（有効数字5桁）。"""
    return "—" if value is None else f"{value:.5g}"


def exceeded_lines(threshold: Threshold | None, exceeded: Exceeded | None) -> list[str]:
    """しきい値ごとの超過時間。しきい値がなければ空。"""
    if threshold is None or exceeded is None:
        return []
    lines = []
    if exceeded.high_min is not None:
        lines.append(f"上限 {threshold.high:g} を超過：{exceeded.high_min}分")
    if exceeded.low_min is not None:
        lines.append(f"下限 {threshold.low:g} を下回り：{exceeded.low_min}分")
    return lines


def comparison_text(comparison: Comparison | None, unit: str) -> str:
    """平均の差と変化率。"""
    if comparison is None:
        return "比べる値がありません"
    text = f"{comparison.diff:+.4g} {unit}"
    return text if comparison.rate is None else f"{text}（{comparison.rate:+.1%}）"
