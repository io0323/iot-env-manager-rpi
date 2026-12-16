"""性能試験（NFR-01〜03、`-m perf`）の fixture。

1年分の模擬データ（`app04 seed-history --days 365`）を入れた一時 DB で、本物の `app04 serve` を
別のプロセスで動かし、HTTP で測る（tests/process.py）。Mosquitto が要る。値は実時間で測るので、
手元の環境の値として docs/perf-results.md に記録する。結果は var/perf/results.json にも書く。
"""

from __future__ import annotations

import json
import os
import platform
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, Final

import pytest

from tests.integration.support import REPO_ROOT
from tests.process import AppProcess, live_devices, running_app

RESULTS: Final = REPO_ROOT / "var" / "perf" / "results.json"
HISTORY_DAYS: Final = 365
USERS: Final = [("viewer", "perf", "perf-password")]
CHART_SERIES: Final = (
    "mcu-cpp-01/temp_air",
    "mcu-cpp-01/humidity",
    "mcu-cpp-01/pressure",
    "mcu-cpp-01/lux",
    "mcu-cpp-01/soil",
    "mcu-cpp-01/temp_aux",
    "mcu-cpp-01/humidity_aux",
    "gw-01/cpu_temp",
)
"""30日のグラフで選ぶ系列（選べる上限の8つ）。"""


def percentile(values: list[float], fraction: float) -> float:
    """最近傍の順位による百分位（値の並びから1つを選ぶ。補間しない）。"""
    ordered = sorted(values)
    rank = max(1, round(fraction * len(ordered) + 0.5))
    return ordered[min(rank, len(ordered)) - 1]


class Results:
    """試験の結果。セッションの終わりに var/perf/results.json に書く。"""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {
            "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "environment": {
                "machine": platform.machine(),
                "system": f"{platform.system()} {platform.release()}",
                "python": platform.python_version(),
                "cpus": os.cpu_count(),
            },
        }

    def __setitem__(self, key: str, value: Any) -> None:
        self.values[key] = value
        print(f"\n{key}: {json.dumps(value, ensure_ascii=False)}")

    def write(self) -> None:
        RESULTS.parent.mkdir(parents=True, exist_ok=True)
        RESULTS.write_text(json.dumps(self.values, ensure_ascii=False, indent=2) + "\n")


@pytest.fixture(scope="session")
def results() -> Iterator[Results]:
    found = Results()
    yield found
    found.write()


@pytest.fixture(scope="session")
def app_process(tmp_path_factory: pytest.TempPathFactory) -> Iterator[AppProcess]:
    with running_app(
        tmp_path_factory.mktemp("perf"), history_days=HISTORY_DAYS, users=USERS
    ) as app:
        yield app


@pytest.fixture(scope="module")
def live(app_process: AppProcess) -> Iterator[None]:
    """NFR-01 の間だけシミュレータを流す（NFR-02 の負荷の送り手も mcu-cpp-01 の名義なので）。"""
    with live_devices(app_process, CHART_SERIES):
        yield
