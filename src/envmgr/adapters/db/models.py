"""SQLAlchemy のモデル（詳細設計 第5章「テーブル」のうち P2 で使うもの）。

時刻の列はすべて UTC の Unix ミリ秒（INTEGER）。変換は adapters/db/time.py で行う。
requests・holds・schedules ほかは後のフェーズの移行で足す。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, CheckConstraint, Float, Index, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = [
    "ApiToken",
    "Base",
    "ClockSkewFinding",
    "Device",
    "Event",
    "LatestActuator",
    "LatestReading",
    "Reading1h",
    "Reading1m",
    "ReadingRaw",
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
