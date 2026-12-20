"""画面・レポート・通知の文言（詳細設計 第6章「画面での結果の表示」の表、OQ-15）。

failed は「実行を確認できませんでした」と書き、「実行されなかった」とは書かない（共通仕様 #62）。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, Final

from iotspec.clock import parse_ts

from envmgr.constants import DATA_DROPPED
from envmgr.domain.reports import ReportKind
from envmgr.domain.requests import GATEWAY_TIMEOUT
from envmgr.domain.schedules import DAYS, Action, Condition, Trigger
from envmgr.domain.stats import Comparison
from envmgr.domain.thresholds import Exceeded, Threshold
from envmgr.services.records import (
    EventRecord,
    HoldRecord,
    NotificationRecord,
    ReportRecord,
    RequestRecord,
    ScheduleRunRecord,
)

__all__ = [
    "CHANNEL",
    "DEVICE_STATUS",
    "END_REASON",
    "OPERATOR",
    "ORIGIN",
    "REPORT_KIND",
    "REQUEST_ORIGIN",
    "REQUEST_STATUS",
    "RESOLUTION",
    "RUN_RESULT",
    "SCHEDULE_MODE",
    "TEST_NOTICE",
    "WEEKDAYS",
    "comparison_text",
    "describe_action",
    "describe_condition",
    "describe_operation",
    "describe_trigger",
    "detail_lines",
    "duration",
    "event_alert",
    "event_details",
    "exceeded_lines",
    "hold_alert",
    "late_text",
    "notification_status",
    "number",
    "offline_alert",
    "online_again",
    "reason_text",
    "recovered_event",
    "report_notice",
    "report_title",
    "request_alert",
    "result_text",
    "run_text",
    "weekday",
    "write_alert",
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


def _applied_text(applied: dict[str, Any]) -> str:
    """適用された値。level は画面の単位（%）、知らない項目はそのまま。"""
    parts = []
    for key, value in applied.items():
        is_level = key == "level" and isinstance(value, int | float)
        parts.append(f"{value / 10:g}%" if is_level else f"{key}={value}")
    return "、".join(parts)


def _done_text(record: RequestRecord) -> str:
    if record.origin == "approval":
        return "解除しました"
    if not record.limited:  # None は、丸められたかどうか分からない（v0.2.9 #67）
        return "実行しました"
    if not record.applied:
        return "安全制約により制限して実行しました"  # 仮の文言（OQ-26）
    return f"安全制約により {_applied_text(record.applied)} で実行しました"


def result_text(record: RequestRecord) -> str:
    if record.status == "pending":
        return "応答を待っています"
    if record.status == "accepted":
        return "受理されました。結果を待っています"
    if record.status == "done":
        return _done_text(record)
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


# ---------------------------------------------------------------- レポートと通知
# 文面は設計にない。仮のもの（OQ-23）

REQUEST_ORIGIN: Final = {
    "manual": "手動",
    "hold": "保持",
    "schedule": "スケジュール",
    "approval": "EMERGENCY の解除",
}
REPORT_KIND: Final = {"daily": "日次レポート", "weekly": "週次レポート"}
CHANNEL: Final = {"discord": "Discord", "email": "メール", "none": "送り先なし"}
TEST_NOTICE: Final = ("テスト送信", "作品04（app-01）の通知のテストです。")


def _time(value: datetime, zone: tzinfo) -> str:
    return value.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S")


def duration(value: timedelta) -> str:
    seconds = max(0, round(value.total_seconds()))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}時間{minutes}分"
    return f"{minutes}分{seconds}秒" if minutes else f"{seconds}秒"


def _original_time(ts: str, received_at: datetime, zone: tzinfo) -> str:
    """ずれた電文の元の時刻と、event の受信時刻との差。"""
    original = parse_ts(ts)
    ahead = original > received_at
    gap = duration(abs(received_at - original))
    return f"{_time(original, zone)}（受信時刻より{gap}{'後' if ahead else '前'}）"


def detail_lines(event: EventRecord, zone: tzinfo) -> list[str]:
    """共通仕様 第6章で形の決まった detail を1行ずつ（v0.2.9 #66）。ほかのコードは空。"""
    detail = event.detail or {}
    try:
        if event.code == "CLOCK_SKEW":
            return [
                f"ずれた機器：{detail['device_id']}",
                f"元の時刻：{_original_time(detail['ts'], event.received_at, zone)}",
            ]
        if event.code in ("DEVICE_OFFLINE", "DEVICE_ONLINE"):
            return [f"対象の機器：{detail['device_id']}"]
        if event.code == DATA_DROPPED:
            # 知らない source も名前をそのまま出す（#69）
            return [f"捨てた場所：{detail['source']}", f"件数：{detail['count']}件"]
    except (KeyError, TypeError, ValueError):
        pass  # v0.2.8 までに保存した行は、形を検査していない
    return []


def event_details(event: EventRecord, zone: tzinfo) -> list[str]:
    """値・message・detail を1行ずつ。"""
    lines = []
    if event.channel is not None:
        value = "" if event.value is None else f" = {event.value:g}"
        lines.append(f"チャネル：{event.channel}{value}")
    if event.message is not None:
        lines.append(event.message)
    known = detail_lines(event, zone)
    lines.extend(known)
    if event.detail is not None and not known:
        lines.append(f"detail：{json.dumps(event.detail, ensure_ascii=False)}")
    return lines


def _event_body(event: EventRecord, zone: tzinfo) -> str:
    return "\n".join([f"時刻：{_time(event.ts, zone)}", *event_details(event, zone)])


def event_alert(event: EventRecord, zone: tzinfo) -> tuple[str, str]:
    return f"[{event.severity}] {event.device_id} {event.code}", _event_body(event, zone)


def recovered_event(event: EventRecord, zone: tzinfo) -> tuple[str, str]:
    return f"[復旧] {event.device_id} {event.code}", _event_body(event, zone)


def offline_alert(device_id: str, since: datetime, zone: tzinfo) -> tuple[str, str]:
    return f"{device_id} が offline です", f"{_time(since, zone)} から続いています。"


def online_again(device_id: str, at: datetime, zone: tzinfo) -> tuple[str, str]:
    return f"[復旧] {device_id} が online に戻りました", f"時刻：{_time(at, zone)}"


def request_alert(record: RequestRecord) -> tuple[str, str]:
    origin = ORIGIN[record.origin]
    body = describe_operation(record) + (f"（{origin}）" if origin else "")
    return "要求の実行を確認できませんでした", f"{body}\n{reason_text(record)}"


def hold_alert(hold: HoldRecord) -> tuple[str, str]:
    body = f"{hold.target} {hold.actuator_id} を {hold.level / 10:g}%"
    return "保持が途中で終わりました", f"{body}\n{END_REASON[hold.end_reason or 'failed']}"


def write_alert(records: int) -> tuple[str, str]:
    return "DB に書き込めません", f"再試行しても書けず、{records}件の記録を捨てました。"


def weekday(day: date) -> str:
    return WEEKDAYS[DAYS[day.weekday()]]


def report_title(kind: ReportKind, first: date) -> str:
    """例：日次レポート 2026-12-11（金）、週次レポート 2026-12-07（月）の週。"""
    title = f"{REPORT_KIND[kind]} {first}（{weekday(first)}）"
    return f"{title}の週" if kind == "weekly" else title


def report_notice(report: ReportRecord, zone: tzinfo) -> tuple[str, str]:
    first = report.period_start.astimezone(zone).date()
    title = f"{report_title(report.kind, first)} を作りました"
    return title, f"画面の /reports/{report.id} で見られます。"


def notification_status(record: NotificationRecord) -> str:
    if record.status == "sent":
        return "送信済み"
    if record.status == "off":
        return "記録のみ"
    if record.status == "failed":
        return f"送れませんでした（{record.attempts}回）"
    return "送信待ち" if record.attempts == 0 else f"再送待ち（{record.attempts}回失敗）"
