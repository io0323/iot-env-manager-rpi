"""起動と停止の順序（詳細設計 第3章）：ロック → 起動要因 → … → offline → 印 → ロックを外す。"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Awaitable, Callable, Iterator, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from iotspec.ids import schedule_request_id
from iotspec.profile import PROFILE_DIR, load_profile
from iotspec.schema import validate
from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.adapters.db.engine import reader_engine
from envmgr.adapters.db.migrate import MigrationError
from envmgr.adapters.db.operations import SqliteOperations
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.mqtt.link import MqttLink, NotConnectedError
from envmgr.adapters.system.process_lock import LockHeldError
from envmgr.config import Settings, load_settings
from envmgr.contract_scenario import STEPS, run_contract_scenario
from envmgr.domain.boot import BootDecision
from envmgr.lifecycle import Container, build_container, package_version, state_payload_factory
from envmgr.services.records import NotificationRecord
from tests.helpers import (
    SESSION_SECRET,
    T0,
    FakeSender,
    build,
    builder,
    encode,
    reading,
    state_payload,
    topic,
    virtual_clock,
    wait_until,
    wait_until_async,
)
from tests.records import at, make_request, pulse, window


@pytest.fixture
def closed_port() -> Iterator[int]:
    """誰も待ち受けていないポート（接続は即座に拒否される）。"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    yield port


@pytest.fixture
def settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, closed_port: int, db_path: Path
) -> Settings:
    monkeypatch.setenv("APP04_DB_PATH", str(db_path))
    monkeypatch.setenv("APP04_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "x")
    monkeypatch.setenv("APP04_MQTT_URL", f"mqtt://127.0.0.1:{closed_port}")
    monkeypatch.setenv("APP04_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("APP04_SESSION_SECRET", SESSION_SECRET)
    return load_settings()


async def test_start_and_stop_write_marker_and_release_lock(settings: Settings) -> None:
    container = build_container(settings, os_boot_id=lambda: "os-1")
    assert container.boot == BootDecision("power_on", "no_previous_record")
    assert container.lock is not None and container.lock.held
    with pytest.raises(LockHeldError):
        build_container(settings, os_boot_id=lambda: "os-1")

    await container.start()
    assert isinstance(container.link, MqttLink)
    assert not container.link.connected  # ブローカーがない：再接続を待つ
    with pytest.raises(NotConnectedError):
        await container.link.publish("event", {"code": "BOOT", "severity": "info"})
    await container.stop()
    await container.stop()  # 2回目は何もしない
    assert not container.lock.held
    assert (settings.state_dir / "clean-shutdown").read_text() == "clean\n"

    # 正常停止のあと同じ OS で起動 → software。その次に異常終了の形（印なし）→ watchdog
    again = build_container(settings, os_boot_id=lambda: "os-1")
    assert again.boot == BootDecision("software", "clean_shutdown_marker")
    assert again.lock is not None
    again.lock.release()
    third = build_container(settings, os_boot_id=lambda: "os-1")
    assert third.boot == BootDecision("watchdog", "same_os_boot")
    assert third.lock is not None
    third.lock.release()


async def test_stop_writes_out_the_queue_and_start_restores_it(settings: Settings) -> None:
    """停止時に待ち行列を書き切り、次の起動で機器の状態と時刻ずれの記録を読み戻す。"""
    clock = virtual_clock()
    container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await container.start()
    device = builder("mcu-cpp-01", clock)
    channels = [{"channel": "temp_air", "unit": "degC", "period_ms": 2000}]
    for kind, payload in (
        ("state", state_payload("online", channels=channels)),
        ("telemetry", {"readings": [reading("temp_air", 21.5)]}),
    ):
        ts = clock.now() - timedelta(minutes=10)
        message = encode(build(device, kind, payload, ts=ts))
        container.ingestor.handle(topic("mcu-cpp-01", kind), message, clock.now())
    assert container.writer.pending > 0
    await container.stop()

    again = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await again.start()
    try:
        assert again.registry.status("mcu-cpp-01") == "online"
        assert again.registry.period_ms("mcu-cpp-01", "temp_air") == 2000
        record = again.registry.get("mcu-cpp-01")
        assert record is not None and record.latest["temp_air"].value == 21.5
        # 1時間以内の時刻ずれは、再起動をまたいでも新しい行にしない
        clock.advance(60)
        again.ingestor.handle(
            topic("mcu-cpp-01", "event"),
            encode(
                build(
                    device,
                    "event",
                    {"code": "BOOT", "severity": "info"},
                    ts=clock.now() - timedelta(minutes=10),
                )
            ),
            clock.now(),
        )
        assert again.ingestor.counts["clock_skew"] == 1
        await again.writer.submit(_nothing)
        await again.writer.drain()
        (finding,) = await again.repository.last_clock_skews()
        assert finding.detected_at == T0
    finally:
        await again.stop()


async def _stop_with_drops(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, dropped: int, *, fail: bool = False
) -> list[str]:
    """起動 → dropped 件を捨てる → 停止、で起きたことを順に返す。"""
    container = build_container(settings, os_boot_id=lambda: "os-1")
    await container.start()
    link, calls = container.link, list[str]()
    assert isinstance(link, MqttLink)
    link_stop, writer_stop = link.stop, container.writer.stop

    async def publish(kind: str, payload: Mapping[str, Any]) -> None:
        calls.append(f"{payload['code']} {payload['detail']['count']}")
        if fail:
            raise RuntimeError("だめ")

    async def stop_link() -> None:
        calls.append("offline")
        await link_stop()

    async def stop_writer() -> None:
        await writer_stop()
        calls.append(f"drained {container.writer.pending}")

    monkeypatch.setattr(link, "_boot_sent", True)
    monkeypatch.setattr(link, "publish", publish)
    monkeypatch.setattr(link, "stop", stop_link)
    monkeypatch.setattr(container.writer, "stop", stop_writer)
    container.writer.queue_dropped += dropped
    await container.stop()
    assert (settings.state_dir / "clean-shutdown").exists()
    return calls


async def test_stop_reports_remaining_drops_before_offline(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """未通知の捨てた件数は、待ち行列を書き切ったあと、state(offline) の前に1件で知らせる。"""
    calls = await _stop_with_drops(settings, monkeypatch, 7)
    assert calls == ["drained 0", "DATA_DROPPED 7", "offline"]


async def test_stop_without_drops_reports_nothing(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await _stop_with_drops(settings, monkeypatch, 0) == ["drained 0", "offline"]


async def test_stop_continues_when_the_report_fails(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = await _stop_with_drops(settings, monkeypatch, 1, fail=True)
    assert calls == ["drained 0", "DATA_DROPPED 1", "offline"]


async def test_aggregates_span_a_stop(settings: Settings) -> None:
    """停止をまたいでも、停止の直前に受けた値が 1m・1h の集約に入る（OQ-7）。"""
    clock = virtual_clock()
    device = builder("mcu-cpp-01", clock)

    async def run(values: list[float]) -> None:
        container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
        await container.start()
        for value in values:
            message = build(device, "telemetry", {"readings": [reading("temp_air", value)]})
            container.ingestor.handle(
                topic("mcu-cpp-01", "telemetry"), encode(message), clock.now()
            )
            clock.advance(60)
        await container.stop()

    await run([10.0, 20.0])
    clock.advance(timedelta(hours=5))
    await run([60.0])
    clock.advance(timedelta(hours=5))
    container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await container.start()
    try:
        for resolution in ("1m", "1h"):
            summary = await container.repository.summarize(
                "mcu-cpp-01", "temp_air", T0, clock.now(), resolution
            )
            assert (summary.count, summary.mean) == (3, 30.0), resolution
    finally:
        await container.stop()


async def test_restart_ends_holds_and_requests(settings: Settings) -> None:
    """残った保持と要求は、次の起動で restarted として終える。再開はしない（第3章・第6章）。"""
    clock = virtual_clock()
    container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await container.start()
    operations = SqliteOperations(container.writer)
    await operations.add_request(make_request(request_id="left"))
    hold = await operations.add_hold(
        target="mcu-cpp-01",
        actuator_id="pump",
        level=500,
        lease_s=60,
        started_at=T0,
        until=T0 + timedelta(hours=1),
        created_by="user:io",
    )
    await container.stop()
    row = await _read(settings, lambda r: r.request("left"))
    assert row is not None and row.status == "pending"  # 停止ではそのまま残す

    clock.advance(60)
    again = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await again.start()
    try:
        row = await again.repository.request("left")
        assert row is not None and (row.status, row.detail) == ("failed", "restarted")
        ended = await again.repository.hold(hold.id)
        assert ended is not None
        assert (ended.status, ended.end_reason, ended.ended_at) == (
            "ended",
            "restarted",
            clock.now(),
        )
        assert again.holds.active(hold.id) is None
        assert len(await again.repository.requests(limit=10)) == 1  # 更新を送っていない
    finally:
        await again.stop()


async def test_window_continues_over_a_restart(settings: Settings) -> None:
    """実物の DB で、再起動のあと次の送り直しの時刻から続ける（第7章）。"""
    clock = virtual_clock()
    container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await container.start()
    record = await container.schedules.create(window())
    for _ in range(2):
        clock.advance(60 if clock.now() == T0 else 20)
        await container.schedules.tick(clock.now())
    await container.stop()

    clock.advance(25)  # 105秒。100秒の分は送らない
    again = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await again.start()
    try:
        assert again.schedules.running_until(record.id) == at(180)
        for _ in range(5):
            await again.schedules.tick(clock.now())
            clock.advance(15)
        await again.schedules.settle()
        found = await again.repository.requests(limit=10)
        planned = {r.planned_at: r.request_id for r in found}
        assert planned == {
            at(s): schedule_request_id(record.id, at(s)) for s in (60, 80, 120, 140, 160)
        }
        (run,) = await again.repository.schedule_runs(record.id, limit=10)
        assert (run.planned_at, run.renewals) == (at(60), 4)
    finally:
        await again.stop()


async def test_schedules_wait_for_the_first_connection(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """停止中に過ぎて60秒以内に拾った pulse を、つながる前に failed にしない（起動 8 → 9）。"""
    clock = virtual_clock()
    container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await container.start()
    record = await container.schedules.create(pulse())
    await container.stop()

    clock.advance(90)
    again = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    connected = asyncio.Event()
    monkeypatch.setattr(again.link, "wait_ready", connected.wait)
    await again.start()
    try:
        await again.writer.submit(_nothing)
        assert await again.repository.schedule_runs(record.id, limit=10) == []
        connected.set()

        async def fired() -> bool:
            return bool(await again.repository.schedule_runs(record.id, limit=10))

        await wait_until_async(fired)
        (run,) = await again.repository.schedule_runs(record.id, limit=10)
        assert run.request_id == schedule_request_id(record.id, at(60))
    finally:
        await again.stop()


async def _read[T](settings: Settings, query: Callable[[SqliteRepository], Awaitable[T]]) -> T:
    engine = reader_engine(settings.db_path)
    try:
        return await query(SqliteRepository(engine))
    finally:
        await engine.dispose()


async def test_failed_catch_up_does_not_stop_the_start(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    container = build_container(settings, os_boot_id=lambda: "os-1")

    async def fail(_: object) -> None:
        raise RuntimeError("だめ")

    monkeypatch.setattr(container.maintenance, "catch_up", fail)
    await container.start()
    assert container.maintenance.scheduler.running
    await container.stop()
    assert "集計し直しに失敗" in caplog.text


async def _nothing(_: AsyncConnection) -> None:
    return None


def test_pending_migration_stops_the_start(settings: Settings, tmp_path: Path) -> None:
    missing = settings.model_copy(update={"db_path": tmp_path / "none.db"})
    with pytest.raises(MigrationError, match="app04 db upgrade"):
        build_container(missing, os_boot_id=lambda: "os-1")
    assert not (tmp_path / "none.db").exists()
    container = build_container(settings, os_boot_id=lambda: "os-1")  # ロックは残っていない
    assert container.lock is not None
    container.lock.release()


async def test_pending_migration_keeps_the_clean_shutdown_marker(
    settings: Settings, tmp_path: Path
) -> None:
    """移行を忘れて止まったあと、移行して起動すると watchdog でなく software（OQ-10）。"""
    container = build_container(settings, os_boot_id=lambda: "os-1")
    await container.start()
    await container.stop()
    marker = settings.state_dir / "clean-shutdown"
    missing = settings.model_copy(update={"db_path": tmp_path / "none.db"})
    for _ in range(2):  # 何度失敗しても消えない
        with pytest.raises(MigrationError):
            build_container(missing, os_boot_id=lambda: "os-2")
        assert marker.exists()
        assert (settings.state_dir / "os-boot-id").read_text() == "os-1\n"

    again = build_container(settings, os_boot_id=lambda: "os-1")
    assert again.boot == BootDecision("software", "clean_shutdown_marker")
    assert not marker.exists()
    assert again.lock is not None
    again.lock.release()


def test_lock_is_released_when_building_fails(settings: Settings, tmp_path: Path) -> None:
    broken = settings.model_copy(update={"profiles_dir": tmp_path})  # app-01.yaml がない
    with pytest.raises(FileNotFoundError):
        build_container(broken, os_boot_id=lambda: "os-1")
    container = build_container(settings, os_boot_id=lambda: "os-1")
    assert container.lock is not None
    container.lock.release()


def test_state_payload_from_profile_is_schema_valid(settings: Settings) -> None:
    container = build_container(settings, os_boot_id=lambda: "os-1")
    assert container.lock is not None
    container.lock.release()
    assert isinstance(container.link, MqttLink)
    link = container.link
    make = state_payload_factory(load_profile(PROFILE_DIR / "app-01.yaml"), package_version())
    online = make("online")
    assert online == {
        "status": "online",
        "mode": "normal",
        "channels": [],
        "actuators": [],
        "fw_version": package_version(),
    }
    envelope = link.builder.build("state", online)
    assert validate(envelope.to_dict()) == []
    # LWT（offline）は seq を進めず、次に使う seq を入れる
    will = link._will()
    assert will.retain and will.qos == 1
    assert will.topic == "iot/v1/home/app-01/state"
    assert isinstance(will.payload, str)
    lwt = json.loads(will.payload)
    assert validate(lwt) == []
    assert lwt["payload"]["status"] == "offline"
    assert lwt["seq"] == envelope.seq + 1
    assert link.builder.counter.peek("state") == lwt["seq"]
    assert link.subscriptions() == [
        "iot/v1/home/+/telemetry",
        "iot/v1/home/+/event",
        "iot/v1/home/+/state",
        "iot/v1/home/app-01/request/ack",
    ]


async def test_contract_scenario_runs_until_stopped(settings: Settings) -> None:
    container = build_container(settings, os_boot_id=lambda: "os-1")
    stop = asyncio.Event()
    task = asyncio.create_task(run_contract_scenario(container, stop))
    await asyncio.sleep(0)
    assert not task.done()
    stop.set()
    await asyncio.wait_for(task, 10)
    assert container.lock is not None and not container.lock.held
    assert (settings.state_dir / "clean-shutdown").exists()


async def test_contract_scenario_fires_schedule_1(settings: Settings) -> None:
    """3秒の行：一時 DB の schedule_id 1 を、表の時刻ちょうど（ミリ秒）を予定時刻にして発火する。"""
    container = build_container(settings, os_boot_id=lambda: "os-1")
    await container.start()
    try:
        action = next(s.action for s in STEPS if s.checks == ("schedule_request_id",))
        assert action is not None
        due = container.clock.now().replace(microsecond=123_456)
        await action(container, due)
        (run,) = await container.repository.schedule_runs(1, limit=10)
        assert run.planned_at == due.replace(microsecond=123_000)
        assert run.request_id == schedule_request_id(1, run.planned_at)
        next_at = container.schedules.next_at(1)
        assert next_at is not None and next_at - due > timedelta(days=4)
    finally:
        await container.stop()


def test_contract_scenario_table() -> None:
    """第11章の表。0秒の行は MqttLink の起動が兼ねる。"""
    assert [s.at_s for s in STEPS] == [0, 1, 2, 3, 4]
    assert [s.at_s for s in STEPS if s.action is None] == [0]
    assert STEPS[0].checks == ("boot_after_online",)


async def test_notifications_are_wired_and_survive_a_restart(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """event の受信から通知が出て、記録が残り、次の起動でも抑制と復旧が続く。"""
    sender = FakeSender("discord")
    monkeypatch.setattr("envmgr.lifecycle.make_senders", lambda settings: [sender])
    clock = virtual_clock()
    device = builder("mcu-cpp-01", clock)

    def receive(container: Container, kind: str, payload: dict[str, Any]) -> None:
        message = encode(build(device, kind, payload))
        container.ingestor.handle(topic("mcu-cpp-01", kind), message, clock.now())

    container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await container.start()
    receive(container, "state", state_payload())
    receive(container, "event", {"code": "SENSOR_FAULT", "severity": "warning"})
    await wait_until(lambda: len(sender.sent) == 1)
    container.writer.on_failure(3)
    await wait_until(lambda: len(sender.sent) == 2)
    await container.stop()

    container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await container.start()
    receive(container, "event", {"code": "SENSOR_FAULT", "severity": "warning"})
    receive(container, "event", {"code": "SENSOR_RECOVERED", "severity": "info"})
    rows: list[NotificationRecord] = []

    async def all_sent() -> bool:  # 送ったあとで、結果を記録する
        rows[:] = await container.repository.notifications(limit=10)
        return [r.status for r in rows] == ["sent"] * 3

    await wait_until_async(all_sent)
    await container.stop()
    assert [(r.kind, r.dedupe_key, r.status) for r in reversed(rows)] == [
        ("alert", "event:mcu-cpp-01:SENSOR_FAULT", "sent"),
        ("alert", "db:write", "sent"),
        ("recovery", "event:mcu-cpp-01:SENSOR_FAULT", "sent"),
    ]


async def test_missed_reports_are_made_after_a_start(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2日止まっていたあとの起動で、集約をそろえてから日次レポートを作り、知らせる。"""
    sender = FakeSender("discord")
    monkeypatch.setattr("envmgr.lifecycle.make_senders", lambda settings: [sender])
    clock = virtual_clock()
    container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await container.start()
    message = encode(
        build(builder("mcu-cpp-01", clock), "telemetry", {"readings": [reading("temp_air", 21.5)]})
    )
    container.ingestor.handle(topic("mcu-cpp-01", "telemetry"), message, clock.now())
    await container.stop()
    assert _reports(container.settings) == []

    clock.advance(2 * 24 * 3600)
    container = build_container(settings, clock=clock, os_boot_id=lambda: "os-1")
    await container.start()
    await wait_until(lambda: len(sender.sent) == 3)
    await container.stop()
    made = ["daily-2026-12-12", "daily-2026-12-13", "weekly-2026-12-07"]
    assert _reports(container.settings) == made
    html = (settings.data_dir / "reports/2026/daily-2026-12-12.html").read_text()
    assert "21.5" in html


def _reports(settings: Settings) -> list[str]:
    return sorted(p.stem for p in settings.data_dir.glob("reports/*/*.html"))
