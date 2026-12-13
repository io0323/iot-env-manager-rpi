"""分析とレポートの読み出し（詳細設計 第9章）。pandas を使うのはここと services/reports.py だけ。

同期の読み出し専用エンジンを使うので、asyncio.to_thread の中で呼ぶ。取り込み経路では使わない。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, Final

import pandas as pd
from sqlalchemy import select

from envmgr.adapters.db.engine import sync_reader_engine
from envmgr.adapters.db.models import Base
from envmgr.adapters.db.time import to_ms
from envmgr.constants import EXPORT_CHUNK_ROWS
from envmgr.domain.stats import Resolution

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
