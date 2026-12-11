"""送信の上限（共通仕様 第4章「送信量の上限」、詳細設計 第2章）。

kind ごとに平均10件/秒・瞬間50件/秒。超える分は待たせる（捨てない）。
判定は iotspec の RateLimiter（トークンバケット＋直近1秒の件数）をそのまま使う。
時刻は Clock、待ちは注入できる sleep で行い、テストでは VirtualClock を進める。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from iotspec.clock import Clock
from iotspec.constants import KINDS, PUBLISH_RATE_AVG_PER_S, PUBLISH_RATE_BURST_PER_S
from iotspec.sim.ratelimit import RateLimiter

from envmgr.constants import PUBLISH_RETRY_INTERVAL_S

__all__ = ["PublishThrottle", "Sleep"]

Sleep = Callable[[float], Awaitable[None]]


class PublishThrottle:
    def __init__(
        self,
        clock: Clock,
        *,
        rate_per_s: float = PUBLISH_RATE_AVG_PER_S,
        burst: int = PUBLISH_RATE_BURST_PER_S,
        sleep: Sleep = asyncio.sleep,
        retry_interval_s: float = PUBLISH_RETRY_INTERVAL_S,
    ) -> None:
        self._limiters = {kind: RateLimiter(clock, rate_per_s, burst) for kind in KINDS}
        self._sleep = sleep
        self._retry_interval_s = retry_interval_s
        self.waited = 0
        """上限に掛かって待った回数（観測用）。"""

    def try_acquire(self, kind: str) -> bool:
        """いま1件送ってよければ True（その1件を数える）。"""
        return self._limiters[kind].try_acquire()

    async def acquire(self, kind: str) -> None:
        """1件送ってよくなるまで待つ。"""
        while not self.try_acquire(kind):
            self.waited += 1
            await self._sleep(self._retry_interval_s)
