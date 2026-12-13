"""分析とレポートの読み出し（詳細設計 第9章）。pandas を使うのはここだけ。

同期の読み出し専用エンジンを使うので、asyncio.to_thread の中で呼ぶ。取り込み経路では使わない。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Any, Final

import pandas as pd
from sqlalchemy import func, select

from envmgr.adapters.db.engine import sync_reader_engine
from envmgr.adapters.db.models import Base
from envmgr.adapters.db.time import from_ms, to_ms
from envmgr.constants import EXPORT_CHUNK_ROWS
from envmgr.domain.stats import Resolution, Summary

__all__ = ["AnalyticsReader"]

_BOM: Final = "﻿"
_RAW_COLUMNS: Final = ("ts", "device_id", "channel", "value", "quality")
_BUCKET_COLUMNS: Final = (
    "ts",
    "device_id",
    "channel",
    "mean",
    "min",
    "max",
    "count",
    "fault_count",
)
_TIME_FORMAT: Final = "%Y-%m-%d %H:%M:%S"


class AnalyticsReader:
    def __init__(self, db_path: Path, timezone: tzinfo) -> None:
        self._engine = sync_reader_engine(db_path)
        self._zone = timezone

    def close(self) -> None:
        self._engine.dispose()

    def buckets(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> pd.DataFrame:
        """[start, end) の集約。列は ts（表示用のタイムゾーン）・mean と集約の列。"""
        c = Base.metadata.tables[f"readings_{resolution}"].c
        statement = (
            select(
                c.bucket_ts.label("ts"),
                c["count"],
                c["sum"],
                c.sumsq,
                c["min"],
                c["max"],
                c.fault_count,
            )
            .where(
                c.device_id == device_id,
                c.channel == channel,
                c.bucket_ts >= to_ms(start),
                c.bucket_ts < to_ms(end),
            )
            .order_by(c.bucket_ts)
        )
        frame = self._read(statement)
        frame["mean"] = frame["sum"].where(frame["count"] > 0) / frame["count"]
        frame["ts"] = self._local(frame["ts"])
        return frame

    def series(self, start: datetime, end: datetime) -> list[tuple[str, str]]:
        """[start, end) に計測値（故障を含む）のある (機器, チャネル)。1時間集約から探す。"""
        c = Base.metadata.tables["readings_1h"].c
        statement = (
            select(c.device_id, c.channel)
            .where(c.bucket_ts >= to_ms(start), c.bucket_ts < to_ms(end))
            .distinct()
            .order_by(c.device_id, c.channel)
        )
        with self._engine.connect() as conn:
            return [(device_id, channel) for device_id, channel in conn.execute(statement)]

    def points(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> list[tuple[datetime, float | None, int]]:
        """区間ごとの (始まり, 平均, 故障の件数)。値のない区間の平均は None。"""
        frame = self.buckets(device_id, channel, start, end, resolution)
        mean = frame["mean"].astype(object).where(frame["mean"].notna(), None)
        columns = (frame["ts"].dt.to_pydatetime(), mean, frame["fault_count"])
        return list(zip(*(list(c) for c in columns), strict=True))

    def days(
        self, device_id: str, channel: str, start: datetime, end: datetime
    ) -> dict[date, Summary]:
        """表示用のタイムゾーンの日ごとの合計（1時間集約から）。"""
        frame = self.buckets(device_id, channel, start, end, "1h")
        totals = {"count": "sum", "sum": "sum", "sumsq": "sum", "min": "min", "max": "max"}
        days = frame.groupby(frame["ts"].dt.date).agg({**totals, "fault_count": "sum"})
        return {
            day: Summary(
                count=int(r["count"]),
                sum=float(r["sum"]),
                sumsq=float(r["sumsq"]),
                min=None if pd.isna(r["min"]) else float(r["min"]),
                max=None if pd.isna(r["max"]) else float(r["max"]),
                fault_count=int(r["fault_count"]),
            )
            for day, r in zip(days.index, days.to_dict("records"), strict=True)
        }

    def result_counts(
        self, start: datetime, end: datetime
    ) -> tuple[dict[tuple[str, str], int], dict[str, int]]:
        """[start, end) の、要求の (origin, status) ごとの件数と、スケジュールの結果ごとの件数。"""
        requests, runs = (Base.metadata.tables[t].c for t in ("requests", "schedule_runs"))
        with self._engine.connect() as conn:
            by_status = conn.execute(
                select(requests.origin, requests.status, func.count())
                .where(requests.created_at >= to_ms(start), requests.created_at < to_ms(end))
                .group_by(requests.origin, requests.status)
            ).all()
            by_result = conn.execute(
                select(runs.result, func.count())
                .where(runs.planned_at >= to_ms(start), runs.planned_at < to_ms(end))
                .group_by(runs.result)
            ).all()
        return {(o, s): n for o, s, n in by_status}, {r: n for r, n in by_result}

    def first_data_at(self) -> datetime | None:
        """残っている集約の最初の区間の始まり。"""
        tables = [Base.metadata.tables[f"readings_{r}"].c for r in ("1m", "1h")]
        with self._engine.connect() as conn:
            found = [conn.execute(select(func.min(c.bucket_ts))).scalar_one() for c in tables]
        return min((from_ms(ts) for ts in found if ts is not None), default=None)

    def csv(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> Iterator[str]:
        """CSV を少しずつ返す。主キーの続きから引き直し、長いトランザクションを作らない。"""
        raw = resolution == "raw"
        table = Base.metadata.tables[f"readings_{resolution}"].c
        ts = table.ts if raw else table.bucket_ts
        if raw:
            columns: list[Any] = [ts.label("ts"), table.value, table.quality]
        else:
            # 値が1つもない区間（fault だけ）は 0 で割らず、平均を空にする
            mean = (table["sum"] / table["count"]).label("mean")
            columns = [ts.label("ts"), mean, table["min"], table["max"]]
            columns += [table["count"], table.fault_count]
        yield _BOM + ",".join(_RAW_COLUMNS if raw else _BUCKET_COLUMNS) + "\r\n"
        after = to_ms(start) - 1
        while True:
            frame = self._read(
                select(*columns)
                .where(
                    table.device_id == device_id,
                    table.channel == channel,
                    ts > after,
                    ts < to_ms(end),
                )
                .order_by(ts)
                .limit(EXPORT_CHUNK_ROWS)
            )
            if frame.empty:
                return
            after = int(frame["ts"].iloc[-1])
            local = self._local(frame["ts"])
            frame["ts"] = local.dt.strftime(_TIME_FORMAT)
            if raw:
                frame["ts"] += local.dt.strftime(".%f").str[:4]
            frame.insert(1, "device_id", device_id)
            frame.insert(2, "channel", channel)
            yield frame.to_csv(index=False, header=False, lineterminator="\r\n")
            if len(frame) < EXPORT_CHUNK_ROWS:
                return

    def _read(self, statement: Any) -> pd.DataFrame:
        with self._engine.connect() as conn:
            return pd.read_sql_query(statement, conn)

    def _local(self, ts: pd.Series[Any]) -> pd.Series[Any]:
        return pd.to_datetime(ts, unit="ms", utc=True).dt.tz_convert(self._zone)
