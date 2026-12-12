"""過去データの一括生成（`app04 seed-history`、詳細設計 第10章「模擬データ」）。

保持の形に合わせて DB に直接書く：

- readings_raw：直近7日
- readings_1m：90日（直近7日は raw から集約し、それより前は直接作る）
- readings_1h：全期間（直近90日は readings_1m から集約し、それより前は直接作る）

値は (seed, 機器, チャネル, 粒度, 日) から作る乱数列で決まるので、同じ種なら、いつ実行しても同じ
時刻の値は同じになる。すでにある行（実際に受けた値）は上書きしない。
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Any, Final

from iotspec.clock import ensure_utc
from iotspec.constants import DEVICE_GW_01, DEVICE_MCU_CPP_01
from iotspec.profile import load_profile
from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.adapters.db.maintenance import aggregate_1h, aggregate_1m
from envmgr.adapters.db.store import SqliteStore
from envmgr.adapters.db.time import from_ms, to_ms
from envmgr.constants import DAY_MS, HOUR_MS, MINUTE_MS, RETENTION_1M_DAYS, RETENTION_RAW_DAYS

__all__ = ["SERIES", "Series", "seed_history"]

_HOURS_PER_DAY = 24.0
_HOUR = timedelta(hours=1)

Curve = Callable[[float], float]
"""現地時刻（エポックからの時間数）→ 雑音を除いた値。"""


def _diurnal(mean: float, amplitude: float, peak_hour: float) -> Curve:
    """日周変動（正弦波）。amplitude が負なら peak_hour が谷。"""

    def curve(hours: float) -> float:
        return mean + amplitude * math.cos(2 * math.pi * (hours - peak_hour) / _HOURS_PER_DAY)

    return curve


def _daylight(maximum: float, sunrise: float, sunset: float) -> Curve:
    """日の出から日の入りまで半周期の正弦、夜は0。"""

    def curve(hours: float) -> float:
        hour = hours % _HOURS_PER_DAY
        if not sunrise <= hour < sunset:
            return 0.0
        return maximum * math.sin(math.pi * (hour - sunrise) / (sunset - sunrise))

    return curve


def _soil(high: float, low: float, cycle_days: int, water_hour: float, rise_h: float) -> Curve:
    """cycle_days 日かけて high から low まで下がり、water_hour の給水で rise_h 時間で戻る。"""
    cycle = cycle_days * _HOURS_PER_DAY

    def curve(hours: float) -> float:
        since = (hours - water_hour) % cycle
        if since < rise_h:
            return low + (high - low) * since / rise_h
        return high - (high - low) * (since - rise_h) / (cycle - rise_h)

    return curve


def _constant(value: float) -> Curve:
    return lambda _: value


@dataclass(frozen=True)
class Series:
    device_id: str
    channel: str
    curve: Curve
    noise: float
    low: float = -math.inf
    high: float = math.inf
    quiet_at_zero: bool = False
    """雑音を除いた値が0のとき（夜の照度）は雑音も付けない。"""

    def noise_at(self, base: float) -> float:
        return 0.0 if self.quiet_at_zero and base == 0.0 else self.noise

    def clamp(self, value: float) -> float:
        return min(self.high, max(self.low, value))


_CPP, _GW = DEVICE_MCU_CPP_01, DEVICE_GW_01

SERIES: Final[tuple[Series, ...]] = (
    Series(_CPP, "temp_air", _diurnal(24.0, 6.0, 14.0), 0.2),
    Series(_CPP, "humidity", _diurnal(55.0, -10.0, 14.0), 1.0, 0.0, 100.0),
    Series(_CPP, "pressure", _constant(1013.2), 0.3),
    Series(_CPP, "lux", _daylight(20000.0, 6.0, 18.0), 150.0, 0.0, quiet_at_zero=True),
    Series(_CPP, "soil", _soil(60.0, 35.0, 3, 7.0, 0.5), 0.1, 0.0, 100.0),
    Series(_CPP, "temp_aux", _diurnal(23.5, 5.0, 14.0), 0.2),
    Series(_CPP, "humidity_aux", _diurnal(57.0, -9.0, 14.0), 1.0, 0.0, 100.0),
    # gw-01 の自己監視（品質の件数のチャネルは起動からの累積なので作らない）
    Series(_GW, "cpu_temp", _diurnal(50.0, 4.0, 15.0), 0.5),
    Series(_GW, "cpu_usage", _constant(18.0), 3.0, 0.0, 100.0),
    Series(_GW, "mem_used", _constant(42.0), 0.5, 0.0, 100.0),
    Series(_GW, "disk_used", _constant(35.0), 0.05, 0.0, 100.0),
)

_INSERT_RAW: Final = (
    "INSERT INTO readings_raw "
    "(device_id, channel, ts, value, quality, unit, orig_ts, received_at, boot_id) "
    "VALUES (?, ?, ?, ?, 'good', ?, NULL, ?, ?) ON CONFLICT DO NOTHING"
)


def _insert_bucket(table: str) -> str:
    return (
        f"INSERT INTO {table} "
        '(device_id, channel, bucket_ts, "count", "sum", sumsq, "min", "max", fault_count) '
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0) ON CONFLICT DO NOTHING"
    )


class _Generator:
    def __init__(self, seed: int, timezone: tzinfo) -> None:
        self._seed = seed
        self._timezone = timezone
        self.boot_id = f"{seed & 0xFFFFFFFF:08x}"

    def _rng(self, series: Series, resolution: str, day: int) -> random.Random:
        key = f"{self._seed}:{series.device_id}:{series.channel}:{resolution}:{day}"
        return random.Random(key)

    def _local_hours(self, day: int) -> float:
        """その日（UTC）の始まりの、現地時刻でのエポックからの時間数。"""
        start = from_ms(day * DAY_MS)
        offset = start.astimezone(self._timezone).utcoffset()
        assert offset is not None
        return day * _HOURS_PER_DAY + offset / _HOUR

    def raw(self, series: Series, day: int, start: int, end: int) -> Iterator[tuple[Any, ...]]:
        spec = next(
            c for c in load_profile(series.device_id).channels if c.channel == series.channel
        )
        rng, local = self._rng(series, "raw", day), self._local_hours(day)
        for offset in range(0, DAY_MS, spec.period_ms):
            base = series.curve(local + offset / HOUR_MS)
            value = round(series.clamp(base + rng.gauss(0.0, series.noise_at(base))), 3)
            ts = day * DAY_MS + offset
            if start <= ts < end:
                yield (
                    series.device_id,
                    series.channel,
                    ts,
                    value,
                    spec.unit,
                    ts,
                    self.boot_id,
                )

    def buckets(
        self, series: Series, resolution: str, width: int, day: int, start: int, end: int
    ) -> Iterator[tuple[Any, ...]]:
        """集約の行を直接作る。区間の中央の値を平均とし、ばらつきは雑音の大きさに合わせる。"""
        spec = next(
            c for c in load_profile(series.device_id).channels if c.channel == series.channel
        )
        count = width // spec.period_ms
        rng, local = self._rng(series, resolution, day), self._local_hours(day)
        for offset in range(0, DAY_MS, width):
            base = series.curve(local + (offset + width / 2) / HOUR_MS)
            noise = series.noise_at(base)
            mean = series.clamp(base + rng.gauss(0.0, noise / math.sqrt(count)))
            spread = 2 * noise + abs(rng.gauss(0.0, noise / 2))
            low, high = series.clamp(mean - spread), series.clamp(mean + spread)
            ts = day * DAY_MS + offset
            if start <= ts < end:
                # 分散は min・max の範囲を超えない（(max−平均)(平均−min) が上限）
                variance = min(noise**2, (high - mean) * (mean - low))
                yield (
                    series.device_id,
                    series.channel,
                    ts,
                    count,
                    count * mean,
                    count * (mean * mean + variance),
                    low,
                    high,
                )


async def seed_history(
    store: SqliteStore,
    *,
    now: datetime,
    days: int,
    seed: int,
    timezone: tzinfo,
    series_list: Sequence[Series] = SERIES,
) -> dict[str, int]:
    """now までの days 日分を作り、テーブルごとの期間内の行数を返す。"""
    end = to_ms(ensure_utc(now)) // MINUTE_MS * MINUTE_MS
    last_hour = end // HOUR_MS * HOUR_MS

    def back(limit_days: int) -> int:
        """limit_days 日前以降の、最初の時の区切り。"""
        return -(-(end - min(days, limit_days) * DAY_MS) // HOUR_MS) * HOUR_MS

    raw_from, minute_from, hour_from = back(RETENTION_RAW_DAYS), back(RETENTION_1M_DAYS), back(days)
    generator = _Generator(seed, timezone)

    async def insert(sql: str, rows: list[tuple[Any, ...]]) -> None:
        if not rows:
            return

        async def op(conn: AsyncConnection) -> None:
            await conn.exec_driver_sql(sql, rows)

        await store.transaction(op)

    for series in series_list:
        for day in range(hour_from // DAY_MS, minute_from // DAY_MS + 1):
            await insert(
                _insert_bucket("readings_1h"),
                list(generator.buckets(series, "1h", HOUR_MS, day, hour_from, minute_from)),
            )
        for day in range(minute_from // DAY_MS, raw_from // DAY_MS + 1):
            await insert(
                _insert_bucket("readings_1m"),
                list(generator.buckets(series, "1m", MINUTE_MS, day, minute_from, raw_from)),
            )
        for day in range(raw_from // DAY_MS, end // DAY_MS + 1):
            await insert(_INSERT_RAW, list(generator.raw(series, day, raw_from, end)))

    await store.transaction(lambda conn: aggregate_1m(conn, from_ms(raw_from), from_ms(end)))
    await store.transaction(
        lambda conn: aggregate_1h(conn, from_ms(minute_from), from_ms(last_hour))
    )

    async def count(conn: AsyncConnection) -> dict[str, int]:
        result: dict[str, int] = {}
        for table, column, start in (
            ("readings_raw", "ts", raw_from),
            ("readings_1m", "bucket_ts", minute_from),
            ("readings_1h", "bucket_ts", hour_from),
        ):
            row = await conn.exec_driver_sql(
                f"SELECT COUNT(*) FROM {table} WHERE {column} >= ? AND {column} < ?", (start, end)
            )
            result[table] = int(row.scalar_one())
        return result

    return await store.transaction(count)
