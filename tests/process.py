"""本物の `app04 serve` とシミュレータを別のプロセスで動かす部品（性能試験と画面の E2E で使う）。

Mosquitto が要る（MQTT 結合テストと同じ IOTSPEC_MQTT_URL・IOTSPEC_MQTT_PASSWORD）。
"""

from __future__ import annotations

import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Final
from zoneinfo import ZoneInfo

import httpx

from envmgr.domain.reports import due_periods
from tests.helpers import SESSION_SECRET
from tests.integration.support import BROKER_URL, PASSWORD, REPO_ROOT

APP04: Final = str(Path(sys.executable).with_name("app04"))
IOTSPEC_SIM: Final = str(Path(sys.executable).with_name("iotspec-sim"))
DEMO_SCENARIO: Final = REPO_ROOT / "sim" / "scenarios" / "app04_demo.yaml"
JST: Final = ZoneInfo("Asia/Tokyo")
START_TIMEOUT_S: Final = 300.0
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


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def broker_env() -> dict[str, str]:
    return {**os.environ, "IOTSPEC_MQTT_URL": BROKER_URL, "IOTSPEC_MQTT_PASSWORD": PASSWORD}


def run_app04(env: dict[str, str], *args: str, stdin: str | None = None) -> str:
    done = subprocess.run(
        [APP04, *args], env=env, input=stdin, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, f"app04 {' '.join(args)}: {done.stderr}"
    return done.stdout


def simulate_now(
    site: str, workdir: Path, output: IO[str] | None = None
) -> subprocess.Popen[bytes]:
    """sim/scenarios/app04_demo.yaml を `iotspec-sim run --start now` で流し始める。

    site は iotspec-sim の引数にないので、シナリオに書き足す（docker-compose.yml の sim と同じ）。
    """
    scenario = workdir / "scenario.yaml"
    scenario.write_text(f"site: {site}\n{DEMO_SCENARIO.read_text('utf-8')}", encoding="utf-8")
    command = [IOTSPEC_SIM, "run", str(scenario), "--speed", "1", "--start", "now"]
    return subprocess.Popen(command, env=broker_env(), stdout=output, stderr=subprocess.STDOUT)


def stop_process(process: subprocess.Popen[bytes] | None) -> None:
    if process is not None and process.poll() is None:
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=30)


class AppProcess:
    """別のプロセスで動かす `app04 serve`（一時 DB、テストごとの site）。

    users は (役割, 名前, パスワード)。最初のユーザーの名前で、同じ役割の API トークンも作る。
    """

    def __init__(
        self, workdir: Path, *, history_days: int, users: Collection[tuple[str, str, str]]
    ) -> None:
        self.site = f"t{secrets.token_hex(4)}"
        self.workdir = workdir
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.db_path = workdir / "app04.db"
        self.history_days = history_days
        self.users = list(users)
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
        self.log = (workdir / "app04.log").open("w")
        self._process: subprocess.Popen[bytes] | None = None

    def prepare(self) -> None:
        run_app04(self.env, "db", "upgrade")
        run_app04(self.env, "seed-history", "--days", str(self.history_days))
        for role, name, password in self.users:
            run_app04(self.env, "user", "create", "--role", role, "--name", name, stdin=password)
        role, name, _ = self.users[0]
        self.token = run_app04(self.env, "token", "create", "--role", role, "--name", name).strip()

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
            assert self.running, "app04 が止まった"
            try:
                health = httpx.get(f"{self.base_url}/health", timeout=5).json()
                with self.api() as client:
                    reports = client.get("/api/v1/reports").json()["items"]
            except httpx.HTTPError:
                return False
            state.update(mqtt=bool(health["mqtt"]["connected"]), reports=len(reports))
            # 止まっていた分のレポート（直近7日分）を作り終えてから使う
            return bool(state["mqtt"]) and len(reports) >= expected

        poll_until(ready, START_TIMEOUT_S, describe=lambda: f"{state}、レポートは {expected} 件")

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def health(self) -> dict[str, object]:
        response = httpx.get(f"{self.base_url}/health", timeout=5)
        found: dict[str, object] = response.json()
        return found

    def api(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url, headers={"Authorization": f"Bearer {self.token}"}, timeout=30
        )

    @contextmanager
    def browser(self) -> Iterator[httpx.Client]:
        """最初のユーザーの、画面のセッションでログインしたクライアント。"""
        _, name, password = self.users[0]
        with httpx.Client(base_url=self.base_url, timeout=30) as client:
            response = client.post("/login", data={"name": name, "password": password})
            assert response.status_code == 303, response.text
            yield client

    def stop(self) -> None:
        stop_process(self._process)
        self.log.close()


@contextmanager
def running_app(
    workdir: Path, *, history_days: int, users: Collection[tuple[str, str, str]]
) -> Iterator[AppProcess]:
    app = AppProcess(workdir, history_days=history_days, users=users)
    try:
        app.prepare()
        app.start()
        yield app
    finally:
        app.stop()


@contextmanager
def live_devices(app: AppProcess, series: Collection[str]) -> Iterator[subprocess.Popen[bytes]]:
    """sim/scenarios/app04_demo.yaml の mcu-cpp-01・gw-01 簡易版を今の時刻から流す。

    seed-history は最新値を作らないので、画面に最新値と系列が出るよう、本物に近い受信を続ける。
    series（"機器/チャネル"）の最新値がそろうまで待つ（いちばん長い周期は10秒）。
    """
    process = simulate_now(app.site, app.workdir, app.log)
    try:

        def all_latest() -> bool:
            assert process.poll() is None, "シミュレータが止まった"
            with app.api() as client:
                items = client.get("/api/v1/readings/latest").json()["items"]
            return set(series) <= {f"{r['device_id']}/{r['channel']}" for r in items}

        poll_until(all_latest, 60)
        yield process
    finally:
        stop_process(process)
