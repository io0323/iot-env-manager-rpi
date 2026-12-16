"""性能試験（NFR-01〜03、`-m perf`）の fixture。

1年分の模擬データ（`app04 seed-history --days 365`）を入れた一時 DB で、本物の `app04 serve` を
別のプロセスで動かし、HTTP で測る。Mosquitto が要る（MQTT 結合テストと同じ
IOTSPEC_MQTT_URL・IOTSPEC_MQTT_PASSWORD）。値は実時間で測るので、手元の環境の値として
docs/perf-results.md に記録する。
結果は var/perf/results.json にも書く。
"""

from __future__ import annotations

import json
import os
import platform
import secrets
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

import httpx
import pytest

from envmgr.domain.reports import due_periods
from tests.helpers import SESSION_SECRET
from tests.integration.support import BROKER_URL, PASSWORD, REPO_ROOT

APP04: Final = str(Path(sys.executable).with_name("app04"))
RESULTS: Final = REPO_ROOT / "var" / "perf" / "results.json"
JST: Final = ZoneInfo("Asia/Tokyo")
HISTORY_DAYS: Final = 365
USER, USER_PASSWORD = "perf", "perf-password"
START_TIMEOUT_S: Final = 300.0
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
"""起動してから、止まっていた分のレポートを作り終えるまでの上限。"""


def poll_until(
    predicate: Callable[[], bool],
    timeout: float,
    interval: float = 0.2,
    describe: Callable[[], str] = lambda: "",
) -> None:
    """predicate が真になるまで待つ（上限 timeout 秒）。間に合わなければ AssertionError。"""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(f"{timeout} 秒待っても条件が成り立たない {describe()}")
        time.sleep(interval)


def percentile(values: list[float], fraction: float) -> float:
    """最近傍の順位による百分位（値の並びから1つを選ぶ。補間しない）。"""
    ordered = sorted(values)
    rank = max(1, round(fraction * len(ordered) + 0.5))
    return ordered[min(rank, len(ordered)) - 1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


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


def run_app04(env: dict[str, str], *args: str, stdin: str | None = None) -> str:
    done = subprocess.run(
        [APP04, *args], env=env, input=stdin, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, f"app04 {' '.join(args)}: {done.stderr}"
    return done.stdout


class AppProcess:
    """別のプロセスで動かす `app04 serve`。"""

    def __init__(self, workdir: Path) -> None:
        self.site = f"perf{secrets.token_hex(3)}"
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.db_path = workdir / "app04.db"
        self.env = {
            **os.environ,
            "APP04_DB_PATH": str(self.db_path),
            "APP04_STATE_DIR": str(workdir / "state"),
            "APP04_DATA_DIR": str(workdir / "data"),
            "APP04_MQTT_URL": BROKER_URL,
            "APP04_MQTT_PASSWORD": PASSWORD,
            "APP04_SITE": self.site,
            "APP04_SESSION_SECRET": SESSION_SECRET,
        }
        self.token = ""
        self.seed_s = 0.0
        self.log = (workdir / "app04.log").open("w")
        self._process: subprocess.Popen[bytes] | None = None

    def prepare(self) -> None:
        run_app04(self.env, "db", "upgrade")
        started = time.monotonic()
        run_app04(self.env, "seed-history", "--days", str(HISTORY_DAYS))
        self.seed_s = time.monotonic() - started
        user = ("--role", "viewer", "--name", USER)
        run_app04(self.env, "user", "create", *user, stdin=USER_PASSWORD)
        self.token = run_app04(self.env, "token", "create", *user).strip()

    def start(self) -> None:
        self._process = subprocess.Popen(
            [APP04, "serve", "--host", "127.0.0.1", "--port", str(self.port)],
            env=self.env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        expected = len(due_periods(datetime.now(UTC), JST))
        state = {"mqtt": False, "reports": 0}

        def ready() -> bool:
            assert self._process is not None and self._process.poll() is None, "app04 が止まった"
            try:
                health = httpx.get(f"{self.base_url}/health", timeout=5).json()
                with self.api() as client:
                    reports = client.get("/api/v1/reports").json()["items"]
            except httpx.HTTPError:
                return False
            state.update(mqtt=bool(health["mqtt"]["connected"]), reports=len(reports))
            # 止まっていた分のレポート（直近7日分）を作り終えてから測る
            return bool(state["mqtt"]) and len(reports) >= expected

        poll_until(ready, START_TIMEOUT_S, describe=lambda: f"{state}、レポートは {expected} 件")

    def api(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url, headers={"Authorization": f"Bearer {self.token}"}, timeout=30
        )

    @contextmanager
    def browser(self) -> Iterator[httpx.Client]:
        """画面のセッションでログインしたクライアント。"""
        with httpx.Client(base_url=self.base_url, timeout=30) as client:
            response = client.post("/login", data={"name": USER, "password": USER_PASSWORD})
            assert response.status_code == 303, response.text
            yield client

    def stop(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._process.send_signal(signal.SIGTERM)
            self._process.wait(timeout=30)
        self.log.close()


@pytest.fixture(scope="session")
def app_process(tmp_path_factory: pytest.TempPathFactory) -> Iterator[AppProcess]:
    app = AppProcess(tmp_path_factory.mktemp("perf"))
    try:
        app.prepare()
        app.start()
        yield app
    finally:
        app.stop()


@pytest.fixture(scope="module")
def live_devices(app_process: AppProcess) -> Iterator[None]:
    """sim/scenarios/app04_demo.yaml の mcu-cpp-01・gw-01 簡易版を今の時刻から流す。

    seed-history は最新値を作らないので、画面に最新値と系列が出るよう、本物に近い受信を続ける。
    グラフで選ぶ系列の最新値がそろってから測る（いちばん長い周期は10秒）。
    """
    env = {**os.environ, "IOTSPEC_MQTT_URL": BROKER_URL, "IOTSPEC_MQTT_PASSWORD": PASSWORD}
    scenario = REPO_ROOT / "sim" / "scenarios" / "app04_demo.yaml"
    command = [sys.executable, "-m", "envmgr.sim.live", str(scenario), "--site", app_process.site]
    process = subprocess.Popen(command, env=env, stdout=app_process.log, stderr=subprocess.STDOUT)
    try:

        def all_latest() -> bool:
            assert process.poll() is None, "シミュレータが止まった"
            with app_process.api() as client:
                items = client.get("/api/v1/readings/latest").json()["items"]
            return set(CHART_SERIES) <= {f"{r['device_id']}/{r['channel']}" for r in items}

        poll_until(all_latest, 60)
        yield
    finally:
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=30)
