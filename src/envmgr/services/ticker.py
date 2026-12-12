"""次の期限まで待って tick(now) を呼ぶだけの常駐タスク（RequestTracker・HoldManager）。

時刻の判定はすべて tick の側（domain の純粋な関数）にあり、テストは tick を直接呼ぶ。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

from iotspec.clock import Clock

from envmgr.constants import TICKER_MAX_WAIT_S, TICKER_RETRY_S

__all__ = ["Ticker"]

logger = logging.getLogger(__name__)


class Ticker:
    def __init__(
        self, name: str, clock: Clock, tick: Callable[[datetime], Awaitable[datetime | None]]
    ) -> None:
        """tick は次に呼ぶべき時刻を返す（None なら wake されるまで待つ）。"""
        self._name = name
        self._clock = clock
        self._tick = tick
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def wake(self) -> None:
        """すぐに tick を呼ばせる。"""
        self._wake.set()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=self._name)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def _wait_s(self, until: datetime) -> float:
        # 時計が進められても気付けるよう、長くは眠らない
        remaining = (until - self._clock.now()).total_seconds()
        return min(max(remaining, 0.0), TICKER_MAX_WAIT_S)

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            try:
                until = await self._tick(self._clock.now())
                timeout = None if until is None else self._wait_s(until)
            except Exception:
                logger.exception("%s の処理に失敗した", self._name)
                timeout = TICKER_RETRY_S
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout)
