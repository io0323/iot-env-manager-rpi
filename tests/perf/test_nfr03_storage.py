"""NFR-03 ストレージ：2年運用した形のデータで、DB ファイルが2GB以内に収まることを確かめる。

`app04 seed-history --days 730` で保持の形（raw 7日・1分集約 90日・1時間集約 2年）のデータを、
11チャネル（mcu-cpp-01 の7つと gw-01 の自己監視4つ）について、プロファイルの実際の周期で作る。
そのあと本番と同じ保持の削除と incremental_vacuum をかけ、WAL を書き戻してから、ファイルの
大きさを測る。
"""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import pytest

from envmgr.adapters.db.engine import writer_engine
from envmgr.adapters.db.maintenance import delete_expired, expire_targets, incremental_vacuum
from envmgr.constants import RETENTION_1H_DAYS
from tests.helpers import SESSION_SECRET
from tests.perf.conftest import Results
from tests.process import run_app04

pytestmark = pytest.mark.perf

LIMIT_BYTES: Final = 2 * 1024**3
TABLES: Final = ("readings_raw", "readings_1m", "readings_1h")


def files_size(db_path: Path) -> int:
    """DB と、あれば WAL・共有メモリのファイルの大きさの合計。"""
    paths = [
        db_path,
        db_path.with_name(db_path.name + "-wal"),
        db_path.with_name(db_path.name + "-shm"),
    ]
    return sum(p.stat().st_size for p in paths if p.exists())


async def test_two_years_fit_in_2gb(tmp_path: Path, results: Results) -> None:
    db_path = tmp_path / "app04.db"
    env = {
        **os.environ,
        "APP04_DB_PATH": str(db_path),
        "APP04_STATE_DIR": str(tmp_path / "state"),
        "APP04_DATA_DIR": str(tmp_path / "data"),
        "APP04_MQTT_PASSWORD": "unused",
        "APP04_SESSION_SECRET": SESSION_SECRET,
    }
    run_app04(env, "db", "upgrade")
    started = time.monotonic()
    run_app04(env, "seed-history", "--days", str(RETENTION_1H_DAYS))
    seed_s = time.monotonic() - started
    before = files_size(db_path)

    engine = writer_engine(db_path)
    try:
        now = datetime.now(UTC)
        deleted = {}
        for table in expire_targets():
            async with engine.begin() as conn:
                deleted[table] = await delete_expired(conn, table, now)
        async with engine.begin() as conn:
            await incremental_vacuum(conn)
    finally:
        await engine.dispose()

    with sqlite3.connect(db_path) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        rows = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES}
        channels = db.execute(
            "SELECT count(*) FROM (SELECT DISTINCT device_id, channel FROM readings_1h)"
        ).fetchone()[0]
        auto_vacuum = db.execute("PRAGMA auto_vacuum").fetchone()[0]
    after = files_size(db_path)
    results["nfr03_storage"] = {
        "days": RETENTION_1H_DAYS,
        "channels": channels,
        "rows": rows,
        "deleted": {t: n for t, n in deleted.items() if n},
        "seed_s": round(seed_s, 1),
        "bytes_before_vacuum": before,
        "bytes": after,
        "mib": round(after / 1024**2, 1),
        "auto_vacuum": auto_vacuum,
    }
    assert channels >= 10
    assert auto_vacuum == 2  # incremental（DB を作るときに設定する）
    assert after <= LIMIT_BYTES
