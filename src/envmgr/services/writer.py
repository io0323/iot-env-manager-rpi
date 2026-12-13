"""DbWriter：DB への書き込みを1つのタスクに直列にまとめる（詳細設計 第5章「書き込み経路」）。

- put(records)：有界の待ち行列に積む（待たない）。1秒または500件ごとに1トランザクションで書く
- submit(op)：計測値以外の書き込みを同じタスクで直列に行い、結果を Future で返す
- あふれたら古い telemetry（計測値と出力）から捨てる。event・state・時刻ずれの記録は残す
- 失敗はバッチ単位で3回まで再試行し、それでも失敗したらログ（error）と件数に残して捨てる
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta

from iotspec.clock import Clock
from sqlalchemy.exc import OperationalError

from envmgr.constants import (
    WRITER_BATCH_INTERVAL_S,
    WRITER_BATCH_SIZE,
    WRITER_MAX_RETRIES,
    WRITER_QUEUE_CAPACITY,
)
from envmgr.services.ports import BatchStore, DbOp
from envmgr.services.records import ActuatorRecord, ReadingRecord, Record

__all__ = ["DbWriter", "WriterStoppedError"]

logger = logging.getLogger(__name__)

type _Queue = deque[tuple[datetime, Record]]


class WriterStoppedError(RuntimeError):
    """停止した後の submit。"""


def _ignore(records: int) -> None:
    """on_failure の既定（何もしない）。"""


class DbWriter:
    def __init__(
        self,
        store: BatchStore,
        clock: Clock,
        *,
        capacity: int = WRITER_QUEUE_CAPACITY,
        batch_size: int = WRITER_BATCH_SIZE,
        interval_s: float = WRITER_BATCH_INTERVAL_S,
        max_retries: int = WRITER_MAX_RETRIES,
    ) -> None:
        self._store = store
        self._clock = clock
        self._capacity = capacity
        self._batch_size = batch_size
        self._interval = timedelta(seconds=interval_s)
        self._max_retries = max_retries
        self._telemetry: _Queue = deque()
        """あふれたら古いものから捨ててよいもの。"""
        self._kept: _Queue = deque()
        """捨てないもの（event・state・時刻ずれの記録）。"""
        self._ops: deque[Callable[[], Awaitable[None]]] = deque()
        self._wake = asyncio.Event()
        self._stopping = False
        self._task: asyncio.Task[None] | None = None
        self.queue_dropped = 0
        """待ち行列があふれて捨てた件数（計測値・出力を1件ずつ数える）。"""
        self.duplicate_readings = 0
        """主キー（機器・チャネル・時刻）が重なって捨てた計測値の件数。"""
        self.failed_batches = 0
        """再試行しても書けなかったバッチの数。"""
        self.failed_records = 0
        self.on_failure: Callable[[int], None] = _ignore
        """バッチを捨てたときに、捨てた件数を渡す先（Notifier）。"""

    # ------------------------------------------------------------ 積む

    @property
    def pending(self) -> int:
        return len(self._telemetry) + len(self._kept)

    def put(self, records: Sequence[Record]) -> None:
        now = self._clock.now()
        was_empty = self.pending == 0
        for record in records:
            droppable = isinstance(record, ReadingRecord | ActuatorRecord)
            (self._telemetry if droppable else self._kept).append((now, record))
        dropped = 0
        while self.pending > self._capacity and self._telemetry:
            self._telemetry.popleft()
            dropped += 1
        if dropped:
            if self.queue_dropped == 0:
                logger.warning("書き込みの待ち行列があふれ、古い telemetry を捨てた")
            self.queue_dropped += dropped
        if was_empty or self.pending >= self._batch_size:
            self._wake.set()

    def submit[T](self, op: DbOp[T]) -> asyncio.Future[T]:
        """op を DbWriter のタスクで、1つのトランザクションとして実行する。

        DB のロックなど（OperationalError）は再試行し、それ以外の例外はそのまま Future に渡す。
        """
        if self._stopping:
            raise WriterStoppedError("DbWriter は停止した")
        future: asyncio.Future[T] = asyncio.get_running_loop().create_future()

        async def run() -> None:
            if future.cancelled():
                return
            try:
                result = await self._with_retry(
                    lambda: self._store.transaction(op), OperationalError
                )
            except Exception as exc:
                if not future.done():
                    future.set_exception(exc)
            else:
                if not future.done():
                    future.set_result(result)

        self._ops.append(run)
        self._wake.set()
        return future

    # ------------------------------------------------------------ 書く

    async def tick(self, now: datetime) -> None:
        """時刻 now に書くべきものを書く：submit された処理、500件たまったもの、1秒たったもの。"""
        while self._ops:
            await self._ops.popleft()()
        due = self._is_due(now)
        while self.pending >= self._batch_size or (due and self.pending):
            await self._write_one_batch()

    async def drain(self) -> None:
        """待ち行列を書き切る。"""
        while self._ops or self.pending:
            while self._ops:
                await self._ops.popleft()()
            if self.pending:
                await self._write_one_batch()

    def _oldest(self) -> datetime | None:
        return min((q[0][0] for q in (self._telemetry, self._kept) if q), default=None)

    def _is_due(self, now: datetime) -> bool:
        oldest = self._oldest()
        # 時計が戻っても待ち続けないよう、差の大きさで見る
        return oldest is not None and abs(now - oldest) >= self._interval

    async def _write_one_batch(self) -> None:
        batch: list[Record] = []
        for queue in (self._kept, self._telemetry):
            while queue and len(batch) < self._batch_size:
                batch.append(queue.popleft()[1])
        try:
            self.duplicate_readings += await self._with_retry(
                lambda: self._store.write_batch(batch), Exception
            )
        except Exception:
            self.failed_batches += 1
            self.failed_records += len(batch)
            logger.exception(
                "DB に書けず、%d 件を捨てた（再試行 %d 回）", len(batch), self._max_retries
            )
            self.on_failure(len(batch))

    async def _with_retry[T](
        self, action: Callable[[], Awaitable[T]], retry_on: type[Exception]
    ) -> T:
        attempt = 0
        while True:
            try:
                return await action()
            except retry_on as exc:
                if attempt >= self._max_retries:
                    raise
                attempt += 1
                logger.warning("DB への書き込みを再試行する（%d 回目）: %s", attempt, exc)

    # ------------------------------------------------------------ 常駐

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="db-writer")

    async def stop(self) -> None:
        """新しい submit を断り、待ち行列を書き切ってから終わる（第3章「停止の順序」4）。"""
        self._stopping = True
        self._wake.set()
        if self._task is not None:
            await self._task
            self._task = None
        await self.drain()

    def _wait_s(self) -> float | None:
        oldest = self._oldest()
        if oldest is None:
            return None  # 何もない。put・submit・stop で起きる
        remaining = oldest + self._interval - self._clock.now()
        return min(max(remaining, timedelta(0)), self._interval).total_seconds()

    async def _run(self) -> None:
        while not self._stopping:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._wait_s())
            self._wake.clear()
            await self.tick(self._clock.now())
