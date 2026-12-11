"""送信の上限（kind ごと 平均10件/秒・瞬間50件/秒）と再接続のバックオフ。時刻は VirtualClock。"""

from __future__ import annotations

from iotspec.clock import VirtualClock

from envmgr.adapters.mqtt.link import Backoff
from envmgr.adapters.mqtt.throttle import PublishThrottle
from tests.helpers import virtual_clock


def make(clock: VirtualClock) -> tuple[PublishThrottle, list[float]]:
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(seconds)

    return PublishThrottle(clock, sleep=sleep), sleeps


def test_burst_of_50_then_blocked() -> None:
    clock = virtual_clock()
    throttle, _ = make(clock)
    assert all(throttle.try_acquire("request") for _ in range(50))
    assert not throttle.try_acquire("request")
    # kind ごとに別のバケツ
    assert throttle.try_acquire("event")


def test_average_rate_is_10_per_second() -> None:
    clock = virtual_clock()
    throttle, _ = make(clock)
    for _ in range(50):
        throttle.try_acquire("request")
    clock.advance(1.0)  # 直近1秒の窓が空き、トークンは10件分たまる
    sent = sum(throttle.try_acquire("request") for _ in range(100))
    assert sent == 10


def test_burst_window_limits_even_with_tokens() -> None:
    """トークンが残っていても、直近1秒に50件送っていれば待たせる。"""
    clock = virtual_clock()
    throttle, _ = make(clock)
    for _ in range(40):
        assert throttle.try_acquire("state")
    clock.advance(0.9)  # トークン 10 + 9 = 19、窓の中は40件
    sent = sum(throttle.try_acquire("state") for _ in range(19))
    assert sent == 10  # 窓の上限 50 で止まる


async def test_acquire_waits_instead_of_dropping() -> None:
    clock = virtual_clock()
    throttle, sleeps = make(clock)
    start = clock.now()
    for _ in range(60):
        await throttle.acquire("request")
    # 51件目以降は待たされる（10件を送るのに約1秒）
    assert throttle.waited > 0
    assert sum(sleeps) > 0
    elapsed = (clock.now() - start).total_seconds()
    assert 0.9 <= elapsed <= 1.2


def test_backoff_doubles_up_to_30_seconds_and_resets() -> None:
    backoff = Backoff()
    assert [backoff.next() for _ in range(7)] == [1, 2, 4, 8, 16, 30, 30]
    backoff.reset()
    assert backoff.next() == 1
