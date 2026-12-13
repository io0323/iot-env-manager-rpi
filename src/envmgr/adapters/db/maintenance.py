"""集約と保持期間の削除（詳細設計 第5章「集約と保持」）。時刻は引数で受け、何度実行しても同じ結果。

readings_raw は7日で約400万行になるので、全体を走査せず、(device_id, channel) ごとに主キーで絞る。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Final

from sqlalchemy import Table, delete, func, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.adapters.db.models import (
    Base,
    ClockSkewFinding,
    Event,
    Hold,
    Notification,
    Reading1h,
    Reading1m,
    ReadingRaw,
    Report,
    Request,
    ScheduleRun,
    ScheduleRunRenewal,
)
from envmgr.adapters.db.time import from_ms, to_ms
from envmgr.constants import (
    HOUR_MS,
    MINUTE_MS,
    RETENTION_1H_DAYS,
    RETENTION_1M_DAYS,
    RETENTION_CLOCK_SKEW_DAYS,
    RETENTION_EVENTS_DAYS,
    RETENTION_HOLDS_DAYS,
    RETENTION_NOTIFICATIONS_DAYS,
    RETENTION_RAW_DAYS,
    RETENTION_REPORTS_DAYS,
    RETENTION_REQUESTS_DAYS,
    RETENTION_SCHEDULE_RUNS_DAYS,
)

__all__ = [
    "aggregate_1h",
    "aggregate_1m",
    "bucket_range",
    "delete_expired",
    "expire_targets",
    "incremental_vacuum",
    "series_of",
]

_UPSERT: Final = """
ON CONFLICT (device_id, channel, bucket_ts) DO UPDATE SET
  "count" = excluded."count", "sum" = excluded."sum", sumsq = excluded.sumsq,
  "min" = excluded."min", "max" = excluded."max", fault_count = excluded.fault_count
"""

# quality: fault の値は count に入れず fault_count に数える
_AGGREGATE_1M: Final = text(
    """
INSERT INTO readings_1m
  (device_id, channel, bucket_ts, "count", "sum", sumsq, "min", "max", fault_count)
SELECT device_id, channel, ts / :width * :width AS bucket,
  SUM(quality <> 'fault'),
  COALESCE(SUM(CASE WHEN quality <> 'fault' THEN value END), 0.0),
  COALESCE(SUM(CASE WHEN quality <> 'fault' THEN value * value END), 0.0),
  MIN(CASE WHEN quality <> 'fault' THEN value END),
  MAX(CASE WHEN quality <> 'fault' THEN value END),
  SUM(quality = 'fault')
FROM readings_raw
WHERE device_id = :device_id AND channel = :channel AND ts >= :start AND ts < :end
GROUP BY device_id, channel, bucket
"""
    + _UPSERT
)

_AGGREGATE_1H: Final = text(
    """
INSERT INTO readings_1h
  (device_id, channel, bucket_ts, "count", "sum", sumsq, "min", "max", fault_count)
SELECT device_id, channel, bucket_ts / :width * :width AS bucket,
  SUM("count"), SUM("sum"), SUM(sumsq), MIN("min"), MAX("max"), SUM(fault_count)
FROM readings_1m
WHERE device_id = :device_id AND channel = :channel AND bucket_ts >= :start AND bucket_ts < :end
GROUP BY device_id, channel, bucket
"""
    + _UPSERT
)


async def series_of(conn: AsyncConnection, table: Table) -> list[tuple[str, str]]:
    """テーブルにある (device_id, channel) の一覧。主キーを飛び飛びに引き、全行を読まない。"""
    key = tuple_(table.c.device_id, table.c.channel)
    query = select(table.c.device_id, table.c.channel).order_by(table.c.device_id, table.c.channel)
    found: list[tuple[str, str]] = []
    while True:
        step = query.limit(1) if not found else query.where(key > found[-1]).limit(1)
        row = (await conn.execute(step)).first()
        if row is None:
            return found
        found.append((row[0], row[1]))


async def bucket_range(conn: AsyncConnection, table_name: str) -> tuple[datetime, datetime] | None:
    """集約のテーブルにある最初と最後の区間の始まり。1行もなければ None。"""
    table = Base.metadata.tables[table_name]
    edges: list[int] = []
    for device_id, channel in await series_of(conn, table):
        for edge in (func.min, func.max):  # 片方ずつなら、主キーの端を引くだけで済む
            value = await conn.scalar(
                select(edge(table.c.bucket_ts)).where(
                    table.c.device_id == device_id, table.c.channel == channel
                )
            )
            assert value is not None
            edges.append(value)
    return (from_ms(min(edges)), from_ms(max(edges))) if edges else None


async def _aggregate(
    conn: AsyncConnection, statement: Any, source: str, width: int, start: datetime, end: datetime
) -> None:
    for device_id, channel in await series_of(conn, Base.metadata.tables[source]):
        await conn.execute(
            statement,
            {
                "width": width,
                "device_id": device_id,
                "channel": channel,
                "start": to_ms(start),
                "end": to_ms(end),
            },
        )


async def aggregate_1m(conn: AsyncConnection, start: datetime, end: datetime) -> None:
    """[start, end) の readings_raw を1分ごとに集計し直す。start・end は分の区切り。"""
    await _aggregate(conn, _AGGREGATE_1M, "readings_raw", MINUTE_MS, start, end)


async def aggregate_1h(conn: AsyncConnection, start: datetime, end: datetime) -> None:
    """[start, end) の readings_1m を1時間ごとに集計し直す。start・end は時の区切り。"""
    await _aggregate(conn, _AGGREGATE_1H, "readings_1m", HOUR_MS, start, end)


_SERIES_RETENTION: Final[tuple[tuple[type[Base], str, int], ...]] = (
    (ReadingRaw, "ts", RETENTION_RAW_DAYS),
    (Reading1m, "bucket_ts", RETENTION_1M_DAYS),
    (Reading1h, "bucket_ts", RETENTION_1H_DAYS),
)
_ROW_RETENTION: Final[tuple[tuple[type[Base], str, int], ...]] = (
    (Event, "ts", RETENTION_EVENTS_DAYS),
    (ClockSkewFinding, "detected_at", RETENTION_CLOCK_SKEW_DAYS),
    (Request, "created_at", RETENTION_REQUESTS_DAYS),
    (Hold, "started_at", RETENTION_HOLDS_DAYS),
    (ScheduleRun, "planned_at", RETENTION_SCHEDULE_RUNS_DAYS),
    (ScheduleRunRenewal, "planned_at", RETENTION_SCHEDULE_RUNS_DAYS),
    (Notification, "created_at", RETENTION_NOTIFICATIONS_DAYS),
    (Report, "created_at", RETENTION_REPORTS_DAYS),
)


def expire_targets() -> list[str]:
    """保持期間のあるテーブル。"""
    return [m.__tablename__ for m, _, _ in (*_SERIES_RETENTION, *_ROW_RETENTION)]


async def delete_expired(conn: AsyncConnection, table_name: str, now: datetime) -> int:
    """保持期間を過ぎた（now − 保持期間 より前の）行を消し、件数を返す。ちょうどの行は残す。"""
    for model, column, days in _SERIES_RETENTION:
        if model.__tablename__ == table_name:
            table = Base.metadata.tables[table_name]
            limit = to_ms(now - timedelta(days=days))
            deleted = 0
            for device_id, channel in await series_of(conn, table):
                result = await conn.execute(
                    delete(table).where(
                        table.c.device_id == device_id,
                        table.c.channel == channel,
                        table.c[column] < limit,
                    )
                )
                deleted += result.rowcount
            return deleted
    for model, column, days in _ROW_RETENTION:
        if model.__tablename__ == table_name:
            table = Base.metadata.tables[table_name]
            result = await conn.execute(
                delete(table).where(table.c[column] < to_ms(now - timedelta(days=days)))
            )
            return result.rowcount
    raise ValueError(f"保持期間のないテーブル: {table_name}")


async def incremental_vacuum(conn: AsyncConnection) -> None:
    """空いたページを OS に返す。結果の行を最後まで読まないと1ページしか返らない。"""
    raw = await conn.get_raw_connection()
    driver: Any = raw.driver_connection
    await driver.execute_fetchall("PRAGMA incremental_vacuum")
