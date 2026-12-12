"""DbWriter（詳細設計 第5章「書き込み経路」）：書く間隔、あふれ、再試行、submit、停止。"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import pytest
from iotspec.clock import SystemClock, VirtualClock
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore
from envmgr.services.writer import DbWriter, WriterStoppedError
from tests.helpers import T0, virtual_clock, wait_until
from tests.memory import MemoryRepository
from tests.records import CPP, at, make_actuator, make_device, make_event, make_reading, make_skew


@pytest.fixture
def clock() -> VirtualClock:
    return virtual_clock()


@pytest.fixture
def memory() -> MemoryRepository:
    return MemoryRepository()


@pytest.fixture
def writer(memory: MemoryRepository, clock: VirtualClock) -> DbWriter:
    return DbWriter(memory, clock)


def locked() -> OperationalError:
    return OperationalError("INSERT", {}, Exception("database is locked"))


async def test_writes_after_one_second(
    writer: DbWriter, memory: MemoryRepository, clock: VirtualClock
) -> None:
    writer.put([make_reading()])
    clock.advance(timedelta(milliseconds=999))
    writer.put([make_reading(at(1))])
    await writer.tick(clock.now())
    assert memory.batches == []
    clock.advance(timedelta(milliseconds=1))
    await writer.tick(clock.now())
    assert [len(b) for b in memory.batches] == [2]  # たまっていた分を1トランザクションで
    await writer.tick(clock.now() + timedelta(minutes=1))
    assert len(memory.batches) == 1  # 空なら書かない


async def test_writes_at_500_without_waiting(
    writer: DbWriter, memory: MemoryRepository, clock: VirtualClock
) -> None:
    writer.put([make_reading(at(i)) for i in range(499)])
    await writer.tick(clock.now())
    assert memory.batches == []
    writer.put([make_reading(at(i)) for i in range(499, 1010)])
    await writer.tick(clock.now())
    assert [len(b) for b in memory.batches] == [500, 500]
    assert writer.pending == 10


async def test_overflow_drops_oldest_telemetry_and_keeps_event_and_state(
    memory: MemoryRepository, clock: VirtualClock, caplog: pytest.LogCaptureFixture
) -> None:
    writer = DbWriter(memory, clock, capacity=10)
    writer.put([make_event(), make_device(), make_skew()])
    writer.put([make_reading(at(i)) for i in range(5)])
    writer.put([make_actuator()])
    assert writer.queue_dropped == 0
    writer.put([make_reading(at(i)) for i in range(5, 10)])
    assert writer.queue_dropped == 4
    writer.put([make_event(msg_id=f"x{i}") for i in range(9)])
    assert writer.queue_dropped == 11  # 上限を超えても event は捨てない
    assert writer.pending == 12
    assert "あふれ" in caplog.text

    await writer.drain()
    assert len(memory.event_rows) == 10
    assert list(memory.device_rows) == [CPP]
    assert len(memory.skews) == 1
    assert memory.readings == {}


async def test_overflow_keeps_the_newest_readings(
    memory: MemoryRepository, clock: VirtualClock
) -> None:
    writer = DbWriter(memory, clock)  # 既定の上限 20,000
    writer.put([make_reading(at(i)) for i in range(20_003)])
    assert (writer.pending, writer.queue_dropped) == (20_000, 3)
    await writer.drain()
    assert min(ts for _, _, ts in memory.readings) == at(3)


async def test_retries_three_times_then_gives_up(
    writer: DbWriter, memory: MemoryRepository, caplog: pytest.LogCaptureFixture
) -> None:
    memory.failures = [locked()] * 3
    writer.put([make_reading()])
    await writer.drain()
    assert (len(memory.readings), writer.failed_batches) == (1, 0)

    memory.failures = [locked()] * 4
    writer.put([make_reading(at(1)), make_event()])
    writer.put([make_reading(at(2))])
    with caplog.at_level(logging.ERROR):
        await writer.drain()
    assert (writer.failed_batches, writer.failed_records) == (1, 3)
    assert memory.failures == []
    assert "3 件を捨てた" in caplog.text

    writer.put([make_reading(at(3))])  # 次のバッチは書ける
    await writer.drain()
    assert len(memory.readings) == 2


async def test_duplicates_are_counted(writer: DbWriter, memory: MemoryRepository) -> None:
    writer.put([make_reading(value=1.0), make_reading(value=2.0)])
    await writer.drain()
    assert writer.duplicate_readings == 1
    assert [r.value for r in memory.readings.values()] == [1.0]


async def test_submit_returns_result_error_and_retries(
    writer: DbWriter, memory: MemoryRepository, clock: VirtualClock
) -> None:
    calls = 0

    async def ok(_: AsyncConnection) -> int:
        nonlocal calls
        calls += 1
        return 42

    async def bad(_: AsyncConnection) -> int:
        nonlocal calls
        calls += 1
        raise ValueError("だめ")

    first = writer.submit(ok)
    assert not first.done()
    await writer.tick(clock.now())
    assert first.result() == 42

    calls = 0
    failed = writer.submit(bad)
    cancelled = writer.submit(ok)
    cancelled.cancel()
    await writer.tick(clock.now())
    assert isinstance(failed.exception(), ValueError)
    assert calls == 1  # 処理の誤りは再試行せず、取り消した処理は呼ばない

    memory.failures = [locked()] * 3
    retried = writer.submit(ok)
    await writer.tick(clock.now())
    assert retried.result() == 42
    memory.failures = [locked()] * 4
    given_up = writer.submit(ok)
    await writer.tick(clock.now())
    assert isinstance(given_up.exception(), OperationalError)


async def test_one_task_writes_everything_in_series(
    store: SqliteStore, repository: SqliteRepository, clock: VirtualClock
) -> None:
    """submit と計測値のバッチが重なっても、書き手は1つで、失敗も取りこぼしもない。"""
    writer = DbWriter(store, clock)
    writer.start()

    def count(i: int) -> asyncio.Future[int]:
        async def op(conn: AsyncConnection) -> int:
            await conn.execute(
                text("UPDATE events SET seq = seq + 1 WHERE msg_id = :m"), {"m": f"e{i % 2}"}
            )
            return i

        return writer.submit(op)

    writer.put([make_event(msg_id="e0"), make_event(msg_id="e1")])
    clock.advance(1)
    await count(0)  # event を書くより先に実行されるので、0行の更新になる
    await wait_until(lambda: writer.pending == 0)
    futures = []
    for i in range(50):
        futures.append(count(i))
        writer.put([make_reading(at(i * 100 + j)) for j in range(100)])
    assert await asyncio.gather(*futures) == list(range(50))
    await writer.stop()
    assert sum(e.seq for e in await repository.events(limit=10)) == 50
    assert len(await repository.raw_points(CPP, "temp_air", T0, at(5000))) == 5000
    assert (writer.failed_batches, writer.queue_dropped) == (0, 0)


async def test_stop_drains_the_queue(
    store: SqliteStore, repository: SqliteRepository, clock: VirtualClock
) -> None:
    """停止時は、まだ1秒たっていないものも書き切る。その後の submit は断る。"""
    writer = DbWriter(store, clock)
    writer.start()
    writer.put([make_reading(at(i)) for i in range(1234)])

    async def op(_: AsyncConnection) -> str:
        return "done"

    pending = writer.submit(op)
    await writer.stop()
    assert pending.result() == "done"
    assert writer.pending == 0
    assert len(await repository.raw_points(CPP, "temp_air", T0, at(1234))) == 1234
    with pytest.raises(WriterStoppedError):
        writer.submit(op)


async def test_running_task_wakes_up_by_itself(memory: MemoryRepository) -> None:
    """常駐タスクは、最初に積んでから書く間隔がたてば、次の電文を待たずに書く。"""
    writer = DbWriter(memory, SystemClock(), interval_s=0.01)
    writer.start()
    try:
        writer.put([make_event()])
        await wait_until(lambda: len(memory.event_rows) == 1)
    finally:
        await writer.stop()
