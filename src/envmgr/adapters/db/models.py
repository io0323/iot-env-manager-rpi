"""SQLAlchemy のモデル（詳細設計 第5章「テーブル」のうち P4 までに使うもの）。

時刻の列はすべて UTC の Unix ミリ秒（INTEGER）。変換は adapters/db/time.py で行う。
通知とレポートは P5 の移行で足す。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, CheckConstraint, Float, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = [
    "ApiToken",
    "Base",
    "ClockSkewFinding",
    "Device",
    "Event",
    "Hold",
    "LatestActuator",
    "LatestReading",
    "Reading1h",
    "Reading1m",
    "ReadingRaw",
    "Request",
    "Schedule",
    "ScheduleRun",
    "ScheduleRunRenewal",
    "User",
]

# 主キーの順に並べて持ち、索引を二重に持たない（時系列は機器・チャネルごとに読む）
_CLUSTERED: dict[str, Any] = {"sqlite_with_rowid": False}


class Base(DeclarativeBase):
    type_annotation_map = {str: String, int: Integer, float: Float}  # noqa: RUF012


class ReadingRaw(Base):
    __tablename__ = "readings_raw"
    __table_args__ = _CLUSTERED

    device_id: Mapped[str] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(primary_key=True)
    ts: Mapped[int] = mapped_column(primary_key=True)
    value: Mapped[float]
    quality: Mapped[str]
    unit: Mapped[str]
    orig_ts: Mapped[int | None]
    received_at: Mapped[int]
    boot_id: Mapped[str]


class _Bucket:
    device_id: Mapped[str] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(primary_key=True)
    bucket_ts: Mapped[int] = mapped_column(primary_key=True)
    count: Mapped[int]
    sum: Mapped[float]
    sumsq: Mapped[float]
    min: Mapped[float | None]
    max: Mapped[float | None]
    fault_count: Mapped[int]


class Reading1m(_Bucket, Base):
    __tablename__ = "readings_1m"
    __table_args__ = _CLUSTERED


class Reading1h(_Bucket, Base):
    __tablename__ = "readings_1h"
    __table_args__ = _CLUSTERED


class LatestReading(Base):
    __tablename__ = "latest_readings"
    __table_args__ = _CLUSTERED

    device_id: Mapped[str] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(primary_key=True)
    ts: Mapped[int]
    value: Mapped[float]
    quality: Mapped[str]
    unit: Mapped[str]
    received_at: Mapped[int]
    boot_id: Mapped[str]


class LatestActuator(Base):
    __tablename__ = "latest_actuators"
    __table_args__ = _CLUSTERED

    device_id: Mapped[str] = mapped_column(primary_key=True)
    actuator_id: Mapped[str] = mapped_column(primary_key=True)
    level: Mapped[int]
    owner: Mapped[str | None]
    ts: Mapped[int]
    received_at: Mapped[int]


class Device(Base):
    __tablename__ = "devices"

    device_id: Mapped[str] = mapped_column(primary_key=True)
    status: Mapped[str | None]
    """最新の state の status（online／offline）。None は state を一度も受けていない。"""
    boot_id: Mapped[str | None]
    mode: Mapped[str | None]
    bridged_by: Mapped[str | None]
    fw_version: Mapped[str | None]
    channels: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    actuators: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    last_state_at: Mapped[int | None]
    last_seen_at: Mapped[int | None]


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_ts_msg_id", "ts", "msg_id"),
        Index("ix_events_device_id_ts", "device_id", "ts"),
    )

    msg_id: Mapped[str] = mapped_column(primary_key=True)
    device_id: Mapped[str]
    boot_id: Mapped[str]
    seq: Mapped[int]
    code: Mapped[str]
    severity: Mapped[str]
    message: Mapped[str | None]
    channel: Mapped[str | None]
    value: Mapped[float | None]
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    ts: Mapped[int]
    orig_ts: Mapped[int | None]
    received_at: Mapped[int]


class ClockSkewFinding(Base):
    __tablename__ = "clock_skew_findings"
    __table_args__ = (Index("ix_clock_skew_findings_device_id", "device_id", "detected_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str]
    kind: Mapped[str]
    ts: Mapped[int]
    received_at: Mapped[int]
    skew_ms: Mapped[int]
    detected_at: Mapped[int]


class ApiToken(Base):
    __tablename__ = "api_tokens"
    __table_args__ = (
        CheckConstraint("role IN ('viewer', 'operator', 'admin')", name="ck_api_tokens_role"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    role: Mapped[str]
    token_hash: Mapped[str] = mapped_column(unique=True)
    """SHA-256（16進）。平文は持たない。"""
    created_at: Mapped[int]


class Request(Base):
    """要求（第6章）。作った時刻・detail（failed の内訳）は、設計書の「主な列」に足したもの。"""

    __tablename__ = "requests"
    __table_args__ = (
        CheckConstraint(
            "origin IN ('manual', 'hold', 'schedule', 'approval')", name="ck_requests_origin"
        ),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'done', 'failed', 'rejected')",
            name="ck_requests_status",
        ),
        Index("ix_requests_created_at", "created_at", "request_id"),
        Index("ix_requests_hold_id", "hold_id"),
    )

    request_id: Mapped[str] = mapped_column(primary_key=True)
    origin: Mapped[str]
    kind: Mapped[str]
    target: Mapped[str]
    op: Mapped[str]
    args: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    lease_s: Mapped[int | None]
    schedule_id: Mapped[int | None]
    planned_at: Mapped[int | None]
    hold_id: Mapped[int | None]
    status: Mapped[str]
    reason: Mapped[str | None]
    detail: Mapped[str | None]
    """作品04が自分で failed にしたときの内訳（domain/requests.py の FailureDetail）。"""
    cmd_id: Mapped[str | None]
    attempts: Mapped[int]
    created_at: Mapped[int]
    first_sent_at: Mapped[int | None]
    last_sent_at: Mapped[int | None]
    accepted_at: Mapped[int | None]
    finished_at: Mapped[int | None]
    late_status: Mapped[str | None]
    limited: Mapped[bool | None]
    """done で受けた limited。NULL は、丸められたかどうか分からない（v0.2.9 #67）。"""
    applied: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_by: Mapped[str]


class Hold(Base):
    """保持（第6章）。終わった時刻は、設計書の「主な列」に足したもの。"""

    __tablename__ = "holds"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'ended')", name="ck_holds_status"),
        Index("ix_holds_started_at", "started_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    target: Mapped[str]
    actuator_id: Mapped[str]
    level: Mapped[int]
    lease_s: Mapped[int]
    started_at: Mapped[int]
    until: Mapped[int]
    status: Mapped[str]
    end_reason: Mapped[str | None]
    ended_at: Mapped[int | None]
    created_by: Mapped[str]


class Schedule(Base):
    """スケジュール（第7章）。消した ID を使い回すと、前の予定と request_id・履歴が重なるので
    AUTOINCREMENT にする。
    """

    __tablename__ = "schedules"
    __table_args__ = (
        CheckConstraint("mode IN ('pulse', 'window')", name="ck_schedules_mode"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    enabled: Mapped[bool]
    mode: Mapped[str]
    trigger: Mapped[dict[str, Any]] = mapped_column(JSON)
    action: Mapped[dict[str, Any]] = mapped_column(JSON)
    skip_if: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    updated_at: Mapped[int]


class ScheduleRun(Base):
    """予定1回の実行。action・ends_at・ended_at は、設計書の「主な列」に足したもの
    （編集のあとに再起動しても、続いている window を元の内容で続けるため）。
    """

    __tablename__ = "schedule_runs"
    __table_args__ = (
        UniqueConstraint("schedule_id", "planned_at", name="uq_schedule_runs_planned"),
        CheckConstraint(
            "result IN ('sent', 'done', 'failed', 'rejected', 'skipped', 'resumed')",
            name="ck_schedule_runs_result",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    schedule_id: Mapped[int]
    planned_at: Mapped[int]
    result: Mapped[str]
    request_id: Mapped[str | None]
    detail: Mapped[str | None]
    action: Mapped[dict[str, Any]] = mapped_column(JSON)
    ends_at: Mapped[int | None]
    """window の終わりの予定時刻。pulse は None。"""
    ended_at: Mapped[int | None]
    """window を終えた時刻（時間切れ・無効化・削除・見送り）。続いていれば None。"""


class ScheduleRunRenewal(Base):
    """window の送り直し（k ≥ 1）。"""

    __tablename__ = "schedule_run_renewals"
    __table_args__ = (
        CheckConstraint(
            "result IN ('sent', 'done', 'failed', 'rejected')",
            name="ck_schedule_run_renewals_result",
        ),
        _CLUSTERED,
    )

    run_id: Mapped[int] = mapped_column(primary_key=True)
    planned_at: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str]
    result: Mapped[str]


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('viewer', 'operator', 'admin')", name="ck_users_role"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    role: Mapped[str]
    password_hash: Mapped[str]
    """Argon2id。平文は持たない。"""
    created_at: Mapped[int]


class Notification(Base):
    """通知1件（送り先ごとに1行、第9章「通知」）。"""

    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint("channel IN ('discord', 'email', 'none')", name="ck_notifications_channel"),
        CheckConstraint(
            "kind IN ('alert', 'recovery', 'report', 'test')", name="ck_notifications_kind"
        ),
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'off')", name="ck_notifications_status"
        ),
        Index("ix_notifications_created_at", "created_at", "id"),
        Index("ix_notifications_dedupe_key", "dedupe_key", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str]
    """none は、送り先が1つも設定されていないとき。"""
    dedupe_key: Mapped[str]
    kind: Mapped[str]
    title: Mapped[str]
    body: Mapped[str]
    created_at: Mapped[int]
    sent_at: Mapped[int | None]
    attempts: Mapped[int]
    status: Mapped[str]


class Report(Base):
    """作ったレポート（第9章「レポート」）。同じ期間は1行で、作り直すと置き換える。"""

    __tablename__ = "reports"
    __table_args__ = (
        UniqueConstraint("kind", "period_start", name="uq_reports_period"),
        CheckConstraint("kind IN ('daily', 'weekly')", name="ck_reports_kind"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    period_start: Mapped[int]
    period_end: Mapped[int]
    path: Mapped[str]
    """APP04_DATA_DIR からの相対パス。"""
    created_at: Mapped[int]
