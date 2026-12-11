"""集約・統計・役割・断のまとめの純粋な関数。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from envmgr.domain.access import allows, as_role, hash_token
from envmgr.domain.stats import Summary, choose_resolution, hour_window, minute_window
from tests.helpers import T0


@pytest.mark.parametrize(
    ("hours", "expected"),
    [(1, "raw"), (6, "raw"), (6.001, "1m"), (48, "1m"), (48.001, "1h"), (24 * 365, "1h")],
)
def test_auto_resolution(hours: float, expected: str) -> None:
    assert choose_resolution(T0, T0 + timedelta(hours=hours)) == expected


def test_windows_are_aligned_and_exclude_the_current_bucket() -> None:
    now = T0 + timedelta(minutes=5, seconds=5)
    assert minute_window(now) == (T0 - timedelta(minutes=5), T0 + timedelta(minutes=5))
    assert hour_window(now) == (T0 - timedelta(hours=2), T0)
    # 時差が30分の地域の時刻で渡しても、UTC の区切りになる
    local = now.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert hour_window(local) == hour_window(now)


def test_stddev_never_goes_negative_by_rounding() -> None:
    assert Summary(3, 0.3, 0.03 - 1e-18, 0.1, 0.1).stddev == pytest.approx(0.0, abs=1e-8)
    assert Summary(1, 2.0, 3.999999, 2.0, 2.0).stddev == 0.0
    assert Summary().mean is None
    assert Summary().stddev is None


def test_roles() -> None:
    assert allows("admin", "viewer") and allows("operator", "operator")
    assert not allows("viewer", "operator")
    assert as_role("admin") == "admin"
    with pytest.raises(ValueError, match="root"):
        as_role("root")
    assert hash_token("a") != hash_token("b")


def test_naive_time_is_rejected() -> None:
    with pytest.raises(ValueError, match="naive"):
        minute_window(datetime(2026, 12, 12))
