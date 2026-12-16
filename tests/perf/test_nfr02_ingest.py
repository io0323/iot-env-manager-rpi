"""NFR-02 取り込み性能：毎秒200件の telemetry を5分間送り、取りこぼしなく保存できることを確かめる。

- 負荷の送り手は別のプロセス（tests/perf/load_telemetry.py、iotspec の EnvelopeBuilder）
- 送った件数と、DB に保存された件数（その boot_id の readings_raw）が一致する
- /health の queue_dropped・duplicate_readings・failed_records と、捨てた電文の件数が0
- 送っている間の参照系 API の95パーセンタイルも300ms以内（NFR-01 と同じエンドポイント）
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from typing import Final

import pytest

from tests.integration.support import BROKER_URL, PASSWORD, REPO_ROOT
from tests.perf.conftest import Results, percentile
from tests.perf.test_nfr01_response import API_P95_LIMIT_S, ms, reference_requests, summary, timed
from tests.process import AppProcess, poll_until

pytestmark = pytest.mark.perf

RATE: Final = 200
DURATION_S: Final = 300
STORE_TIMEOUT_S: Final = 30.0
"""送り終えてから、DbWriter が書き終えるまでの上限（1秒ごとの一括書き込み）。"""


def stored(app_process: AppProcess, boot_id: str) -> int:
    with sqlite3.connect(f"file:{app_process.db_path}?mode=ro", uri=True) as db:
        row = db.execute(
            "SELECT count(*) FROM readings_raw WHERE boot_id = ?", (boot_id,)
        ).fetchone()
    return int(row[0])


def test_200_messages_per_second_for_5_minutes(app_process: AppProcess, results: Results) -> None:
    env = {**os.environ, "IOTSPEC_MQTT_URL": BROKER_URL, "IOTSPEC_MQTT_PASSWORD": PASSWORD}
    command = [
        sys.executable,
        "-m",
        "tests.perf.load_telemetry",
        "--site",
        app_process.site,
        "--rate",
        str(RATE),
        "--duration-s",
        str(DURATION_S),
    ]
    load = subprocess.Popen(command, cwd=REPO_ROOT, env=env, stdout=subprocess.PIPE, text=True)
    measured: dict[str, list[float]] = {name: [] for name in reference_requests()}
    with app_process.api() as client:
        while load.poll() is None:  # 送っている間、参照系 API を順に呼び続ける
            for name, (url, params) in reference_requests().items():
                measured[name].append(timed(client, url, params))
        assert load.returncode == 0
        assert load.stdout is not None
        sent = json.loads(load.stdout.read())

        poll_until(
            lambda: stored(app_process, sent["boot_id"]) >= sent["sent"],
            STORE_TIMEOUT_S,
            describe=lambda: f"保存 {stored(app_process, sent['boot_id'])} 件 / 送信 {sent}",
        )
        health = client.get("/health").json()
    saved = stored(app_process, sent["boot_id"])
    results["nfr02_ingest"] = {
        **sent,
        "stored": saved,
        "queue_dropped": health["counts"]["queue_dropped"],
        "duplicate_readings": health["db"]["duplicate_readings"],
        "failed_records": health["db"]["failed_records"],
        "counts": health["counts"],
    }
    results["nfr02_api_under_load"] = {name: summary(times) for name, times in measured.items()}
    assert sent["sent"] == RATE * DURATION_S
    assert sent["elapsed_s"] <= DURATION_S * 1.02  # 送り手が遅れて、負荷が軽くなっていない
    assert saved == sent["sent"]
    rejected = ("json_invalid", "schema_invalid", "topic_mismatch", "duplicates", "gaps")
    assert {k: health["counts"][k] for k in rejected} == dict.fromkeys(rejected, 0)
    assert health["counts"]["queue_dropped"] == 0
    assert health["db"]["duplicate_readings"] == 0 and health["db"]["failed_records"] == 0
    slow = {n: ms(percentile(t, 0.95)) for n, t in measured.items()}
    assert all(p95 <= API_P95_LIMIT_S * 1000 for p95 in slow.values()), slow
