"""集約・統計・役割・断のまとめの純粋な関数。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from envmgr.domain.access import allows, as_role, hash_token
from envmgr.domain.stats import (
    Summary,
    catch_up_hours_from,
    catch_up_minutes_from,
    choose_resolution,
    hour_window,
    minute_window,
)
from tests.helpers import T0


@pytest.mark.parametrize(
    ("hours", "expected"),
    [(1, "raw"), (6, "raw"), (6.001, "1m"), (48, "1m"), (48.001, "1h"), (24 * 365, "1h")],
)
def test_auto_resolution(hours: float, expected: str) -> None:
    end = T0 + timedelta(hours=hours)
    assert choose_resolution(T0, end, T0) == expected


@pytest.mark.parametrize(
    ("hours", "age_days", "expected"),
    [
        (1, 7, "raw"),  # ちょうど届く
        (1, 7.001, "1m"),
        (24, 7.001, "1m"),
        (1, 90, "1m"),
        (1, 90.001, "1h"),  # raw も 1m も残っていない
        (24, 90.001, "1h"),
        (1, 800, "1h"),  # 1h も過ぎていれば、これより粗い粒度はない
    ],
)
def test_auto_resolution_steps_up_to_what_is_retained(
    hours: float, age_days: float, expected: str
) -> None:
    """期間の始まりが粒度の保持期間より前なら、残っている粒度まで上げる（OQ-8）。"""
    now = T0 + timedelta(days=age_days)
    assert choose_resolution(T0, T0 + timedelta(hours=hours), now) == expected


def test_windows_are_aligned_and_exclude_the_current_bucket() -> None:
    now = T0 + timedelta(minutes=5, seconds=5)
    assert minute_window(now) == (T0 - timedelta(minutes=5), T0 + timedelta(minutes=5))
    assert hour_window(now) == (T0 - timedelta(hours=2), T0)
    # 時差が30分の地域の時刻で渡しても、UTC の区切りになる
    local = now.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert hour_window(local) == hour_window(now)


def test_catch_up_starts_before_the_last_bucket() -> None:
    """1分集約は最後の区間の10分前から、1時間集約は2時間前から（OQ-7）。"""
    now = T0 + timedelta(hours=5, seconds=30)
    assert catch_up_minutes_from(T0, now) == T0 - timedelta(minutes=10)
    assert catch_up_hours_from(T0, None) == T0 - timedelta(hours=2)
    # raw の保持期間（7日）より前は除く。途中で切れる分も除く
    assert catch_up_minutes_from(T0 - timedelta(days=30), T0) == T0 - timedelta(days=7)
    half = T0 + timedelta(seconds=30)
    from_next = T0 - timedelta(days=7) + timedelta(minutes=1)
    assert catch_up_minutes_from(T0 - timedelta(days=30), half) == from_next
    # 集約がまだ1つもない
    assert catch_up_minutes_from(None, T0) == T0 - timedelta(days=7)
    assert catch_up_hours_from(None, T0 + timedelta(minutes=34)) == T0
    assert catch_up_hours_from(None, None) is None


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
