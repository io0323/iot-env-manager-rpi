"""NFR-01 応答性：1年分の模擬データで、画面と参照系 API の応答時間を測る。

- ダッシュボード（`/`）の HTML が1秒以内
- 30日分のグラフ：`/charts` の HTML と、描画用のデータ（`/partials/charts/data`、選べる上限の
  8系列）の応答が合わせて2秒以内
- 参照系 API の95パーセンタイルが300ms以内（エンドポイントごとに測る）
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Final

import httpx
import pytest

from envmgr.web.charts import MAX_SERIES
from tests.perf.conftest import CHART_SERIES, Results, percentile
from tests.process import AppProcess

pytestmark = [pytest.mark.perf, pytest.mark.usefixtures("live")]

SAMPLES: Final = 50
WARMUP: Final = 3
DASHBOARD_LIMIT_S: Final = 1.0
CHART_LIMIT_S: Final = 2.0
API_P95_LIMIT_S: Final = 0.3


def timed(client: httpx.Client, url: str, params: object = None) -> float:
    started = time.perf_counter()
    response = client.get(url, params=params)  # type: ignore[arg-type]
    elapsed = time.perf_counter() - started
    assert response.status_code == 200, f"{url}: {response.status_code} {response.text[:200]}"
    return elapsed


def period(days: float) -> dict[str, str]:
    end = datetime.now(UTC)
    return {"from": (end - timedelta(days=days)).isoformat(), "to": end.isoformat()}


def reference_requests() -> dict[str, tuple[str, dict[str, str]]]:
    """測る参照系 API（名前 → パスと引数）。期間は呼ぶたびに今から数える。"""
    temp = {"device": "mcu-cpp-01", "channel": "temp_air"}
    return {
        "devices": ("/api/v1/devices", {}),
        "readings/latest": ("/api/v1/readings/latest", {}),
        "readings 6時間（raw）": ("/api/v1/readings", {**temp, **period(0.25)}),
        "readings 24時間（1m）": ("/api/v1/readings", {**temp, **period(1)}),
        "readings 30日（1h）": ("/api/v1/readings", {**temp, **period(30)}),
        "readings 365日（1h）": ("/api/v1/readings", {**temp, **period(365)}),
        "stats 24時間": ("/api/v1/stats", {**temp, **period(1)}),
        "stats 30日": ("/api/v1/stats", {**temp, **period(30)}),
        "stats 365日": ("/api/v1/stats", {**temp, **period(365)}),
        "events": ("/api/v1/events", {}),
        "requests": ("/api/v1/requests", {}),
        "holds": ("/api/v1/holds", {}),
        "schedules": ("/api/v1/schedules", {}),
        "actuators": ("/api/v1/actuators", {}),
        "reports": ("/api/v1/reports", {}),
        "notifications": ("/api/v1/notifications", {}),
        "health": ("/health", {}),
    }


def test_dashboard_within_one_second(app_process: AppProcess, results: Results) -> None:
    with app_process.browser() as client:
        for _ in range(WARMUP):
            timed(client, "/")
        times = [timed(client, "/") for _ in range(SAMPLES)]
    worst, p95 = max(times), percentile(times, 0.95)
    results["nfr01_dashboard"] = {"samples": SAMPLES, "p95_ms": ms(p95), "max_ms": ms(worst)}
    assert worst <= DASHBOARD_LIMIT_S


def test_30_day_chart_within_two_seconds(app_process: AppProcess, results: Results) -> None:
    assert len(CHART_SERIES) == MAX_SERIES
    params = {"range": "30d", "series": list(CHART_SERIES)}
    with app_process.browser() as client:
        for _ in range(WARMUP):
            timed(client, "/charts")
            timed(client, "/partials/charts/data", params)
        page = [timed(client, "/charts") for _ in range(SAMPLES)]
        data = [timed(client, "/partials/charts/data", params) for _ in range(SAMPLES)]
        body = client.get("/partials/charts/data", params=params)
    drawn = {s["id"]: len(s["x"]) for s in body.json()["series"]}
    assert set(drawn) == set(CHART_SERIES) and all(drawn.values()), drawn
    totals = [p + d for p, d in zip(page, data, strict=True)]
    results["nfr01_chart_30d"] = {
        "samples": SAMPLES,
        "series": len(CHART_SERIES),
        "points": sum(drawn.values()),
        "data_bytes": len(body.content),
        "page_p95_ms": ms(percentile(page, 0.95)),
        "data_p95_ms": ms(percentile(data, 0.95)),
        "total_max_ms": ms(max(totals)),
    }
    assert max(totals) <= CHART_LIMIT_S


def test_reference_api_p95_within_300ms(app_process: AppProcess, results: Results) -> None:
    measured = measure_reference_api(app_process, SAMPLES)
    results["nfr01_api"] = {name: summary(times) for name, times in measured.items()}
    slow = {n: ms(percentile(t, 0.95)) for n, t in measured.items()}
    assert all(p95 <= API_P95_LIMIT_S * 1000 for p95 in slow.values()), slow


def measure_reference_api(app_process: AppProcess, samples: int) -> dict[str, list[float]]:
    """参照系 API を順に呼ぶ（1巡で全部を1回ずつ）。名前 → 応答時間（秒）の並び。"""
    measured: dict[str, list[float]] = {name: [] for name in reference_requests()}
    with app_process.api() as client:
        for _ in range(WARMUP):
            for url, params in reference_requests().values():
                timed(client, url, params)
        for _ in range(samples):
            for name, (url, params) in reference_requests().items():
                measured[name].append(timed(client, url, params))
    return measured


def summary(times: list[float]) -> dict[str, float | int]:
    return {
        "samples": len(times),
        "p50_ms": ms(percentile(times, 0.5)),
        "p95_ms": ms(percentile(times, 0.95)),
        "max_ms": ms(max(times)),
    }


def ms(seconds: float) -> float:
    return round(seconds * 1000, 1)
