"""API テストの部品：一時 DB、偽物の MqttLink（FakeLink）、トークン付きの httpx クライアント。"""

from __future__ import annotations

import html
import json
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from iotspec.clock import VirtualClock
from iotspec.profile import PROFILE_DIR
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from envmgr.adapters.db.analytics import AnalyticsReader
from envmgr.adapters.db.operations import SqliteOperations, insert_user
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore, insert_token
from envmgr.adapters.profiles import ProfileStore
from envmgr.adapters.reports import render_report
from envmgr.config import Settings, load_settings
from envmgr.domain.access import ROLES, hash_token
from envmgr.domain.boot import BootDecision
from envmgr.domain.thresholds import Threshold
from envmgr.lifecycle import Container
from envmgr.services.accounts import Accounts, hash_password
from envmgr.services.holds import HoldManager
from envmgr.services.ingestor import Ingestor
from envmgr.services.maintenance import Maintenance
from envmgr.services.notifier import Notifier
from envmgr.services.registry import DeviceRegistry
from envmgr.services.reports import ReportService
from envmgr.services.requests import RequestTracker
from envmgr.services.schedules import ScheduleLoop
from envmgr.services.writer import DbWriter
from envmgr.web.app import create_app
from tests.helpers import (
    SESSION_SECRET,
    T0,
    FakeLink,
    FakeSender,
    build,
    builder,
    encode,
    state_payload,
    topic,
    virtual_clock,
)


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_path: Path) -> Settings:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "x")
    monkeypatch.setenv("APP04_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("APP04_DB_PATH", str(db_path))
    monkeypatch.setenv("APP04_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("APP04_SESSION_SECRET", SESSION_SECRET)
    return load_settings()


@pytest.fixture
def clock() -> VirtualClock:
    return virtual_clock()


@pytest.fixture
def link(clock: VirtualClock) -> FakeLink:
    return FakeLink(clock=clock)


@pytest.fixture
def sender() -> FakeSender:
    return FakeSender()


@pytest.fixture
def container(
    settings: Settings,
    clock: VirtualClock,
    link: FakeLink,
    sender: FakeSender,
    store: SqliteStore,
    repository: SqliteRepository,
) -> Container:
    registry = DeviceRegistry(ProfileStore(PROFILE_DIR))
    writer = DbWriter(store, clock)
    operations = SqliteOperations(writer)
    tracker = RequestTracker(operations, link, registry, clock)
    notifier = Notifier(operations, repository, registry, clock, settings.tzinfo, [sender])
    holds = HoldManager(operations, tracker, clock, on_abnormal_end=notifier.on_hold_ended)
    tracker.add_listener(notifier.on_request_finished)
    thresholds = {("mcu-cpp-01", "temp_air"): Threshold(30.0, 10.0)}
    analytics = AnalyticsReader(settings.db_path, settings.tzinfo)
    reports = ReportService(
        operations,
        repository,
        analytics,
        registry,
        thresholds,
        clock,
        settings.tzinfo,
        settings.data_dir,
        render_report,
        on_created=notifier.on_report,
    )
    return Container(
        settings=settings,
        clock=clock,
        version="0.0.0.test",
        boot=BootDecision("watchdog", "same_os_boot"),
        boot_id=link.boot_id,
        registry=registry,
        ingestor=Ingestor(
            settings.site, registry, tracker, records=writer, on_event=notifier.on_event
        ),
        link=link,
        repository=repository,
        writer=writer,
        maintenance=Maintenance(writer, registry, clock, settings.tzinfo, link, reports),
        tracker=tracker,
        holds=holds,
        notifier=notifier,
        schedules=ScheduleLoop(operations, repository, tracker, registry, clock, settings.tzinfo),
        accounts=Accounts(repository, operations, clock),
        analytics=analytics,
        reports=reports,
        thresholds=thresholds,
        started_at=clock.now(),
    )


@pytest.fixture
async def anonymous(settings: Settings, container: Container) -> AsyncIterator[httpx.AsyncClient]:
    """トークンなしのクライアント。DbWriter だけを動かし、要求・保持はテストが tick で進める。"""
    container.writer.start()
    transport = httpx.ASGITransport(app=create_app(settings, container), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    await container.schedules.settle()
    await container.holds.settle()
    await container.tracker.settle()
    await container.notifier.stop()
    await container.writer.stop()
    container.analytics.close()


def bearer(role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer token-{role}"}


@pytest.fixture
async def client(anonymous: httpx.AsyncClient, write_engine: AsyncEngine) -> httpx.AsyncClient:
    """viewer のトークンを持つクライアント。DB には役割ごとのトークンがある。"""
    async with write_engine.begin() as conn:
        for role in ROLES:
            await insert_token(conn, role, role, hash_token(f"token-{role}"), T0)
    anonymous.headers.update(bearer("viewer"))
    return anonymous


class Gateway:
    """gw-01 と mcu-cpp-01 の電文を Ingestor に入れ、常駐タスクの代わりに tick を呼ぶ。"""

    def __init__(self, container: Container, clock: VirtualClock, link: FakeLink) -> None:
        self.container, self.clock, self.link = container, clock, link
        self._builders = {d: builder(d, clock) for d in ("gw-01", "mcu-cpp-01", "mcu-c-01")}

    async def receive(self, device: str, kind: str, payload: dict[str, Any]) -> None:
        where = topic("app-01" if kind == "request/ack" else device, kind)
        message = encode(build(self._builders[device], kind, payload))
        assert self.container.ingestor.handle(where, message, self.clock.now()).accepted
        await self.settle()

    async def online(self, mode: str = "NORMAL") -> None:
        await self.receive("gw-01", "state", state_payload(mode=mode))
        actuators = [
            {"id": "fan_main", "min": 0, "max": 1000, "max_on_s": None},
            {"id": "pump", "min": 0, "max": 1000, "max_on_s": 30},
        ]
        await self.receive("mcu-cpp-01", "state", state_payload(actuators=actuators))

    async def output(self, actuator_id: str, level: int, owner: str) -> None:
        actuators = [{"id": actuator_id, "level": level, "owner": owner}]
        await self.receive("mcu-cpp-01", "telemetry", {"readings": [], "actuators": actuators})

    async def ack(
        self, request_id: str, status: str, reason: str | None = None, **limits: Any
    ) -> None:
        payload = {"request_id": request_id, "status": status, "reason": reason, **limits}
        if status in ("accepted", "done"):
            payload["cmd_id"] = "01JD3R0A000000000000000000"
        await self.receive("gw-01", "request/ack", payload)

    async def advance(self, seconds: float = 0) -> None:
        self.clock.advance(seconds)
        await self.container.schedules.tick(self.clock.now())
        await self.container.holds.tick(self.clock.now())
        await self.container.tracker.tick(self.clock.now())
        await self.container.notifier.tick(self.clock.now())
        await self.settle()

    async def settle(self) -> None:
        await self.container.tracker.settle()
        await self.container.schedules.settle()
        await self.container.holds.settle()
        await self.container.notifier.settle()
        await self.container.writer.submit(_nothing)
        while self.container.writer.pending:
            await self.container.writer._write_one_batch()


async def _nothing(_: AsyncConnection) -> None:
    return None


@pytest.fixture
def gateway(container: Container, clock: VirtualClock, link: FakeLink) -> Gateway:
    return Gateway(container, clock, link)


PASSWORD = "correct horse"
_PASSWORD_HASH = hash_password(PASSWORD)


@pytest.fixture
async def users(write_engine: AsyncEngine) -> None:
    """役割と同じ名前のユーザー。パスワードは全員 PASSWORD。"""
    async with write_engine.begin() as conn:
        for role in ROLES:
            await insert_user(conn, role, role, _PASSWORD_HASH, T0)


class Browser:
    """ログインした画面。CSRF のトークンはページの hx-headers から読む。"""

    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http
        self.csrf = ""

    async def login(self, name: str) -> Browser:
        response = await self.http.post("/login", data={"name": name, "password": PASSWORD})
        assert response.status_code == 303, response.text
        page = (await self.http.get("/events")).text
        found = re.search(r'hx-headers="([^"]+)"', page)
        assert found is not None
        self.csrf = json.loads(html.unescape(found[1]))["X-CSRF-Token"]
        return self

    async def get(self, path: str) -> httpx.Response:
        return await self.http.get(path)

    async def post(self, path: str, **data: Any) -> httpx.Response:
        """htmx のボタンと同じ送り方。"""
        headers = {"X-CSRF-Token": self.csrf, "HX-Request": "true"}
        return await self.http.post(path, data=data, headers=headers)


@pytest.fixture
async def operator(anonymous: httpx.AsyncClient, users: None) -> Browser:
    return await Browser(anonymous).login("operator")
