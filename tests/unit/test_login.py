"""ログインの試行の制限と、グラフの線の規則（詳細設計 第5章・第8章）。"""

from __future__ import annotations

from datetime import timedelta

from envmgr.domain.login import LoginThrottle
from envmgr.domain.series import Point, build_line
from tests.helpers import T0
from tests.records import at


def test_five_failures_lock_the_name_for_15_minutes() -> None:
    throttle = LoginThrottle()
    for i in range(4):
        throttle.begin("io", at(i))
        assert throttle.locked_for("io", at(i)) is None
    throttle.begin("io", at(4))
    assert throttle.locked_for("io", at(4)) == timedelta(minutes=15)
    assert throttle.locked_for("other", at(4)) is None
    assert throttle.locked_for("io", at(4 + 899)) == timedelta(seconds=1)
    assert throttle.locked_for("io", at(4 + 900)) is None
    throttle.begin("io", at(905))  # 解けたら、また5回まで
    assert throttle.locked_for("io", at(905)) is None


def test_success_resets_the_count() -> None:
    throttle = LoginThrottle()
    for _ in range(2):
        for _ in range(4):
            throttle.begin("io", T0)
        throttle.success("io")
    assert throttle.locked_for("io", T0) is None


def test_tracked_names_are_bounded() -> None:
    throttle = LoginThrottle(capacity=3)
    for i in range(10):
        throttle.begin(f"name{i}", T0)
    assert list(throttle._names) == ["name7", "name8", "name9"]


def test_line_is_cut_beyond_three_periods() -> None:
    period = timedelta(seconds=2)
    line = build_line([Point(at(0), 1), Point(at(6), 2), Point(at(12.001), 3)], period)
    assert line.points == [(at(0), 1), (at(6), 2), (at(8), None), (at(12.001), 3)]
    assert build_line([Point(at(0), 1), Point(at(999), 2)], None).points == [
        (at(0), 1),
        (at(999), 2),
    ]
    assert build_line([], period).points == []


def test_fault_points_are_taken_out_of_the_line() -> None:
    points = [Point(at(0), 1), Point(at(2), -999, fault=True), Point(at(4), 3)]
    line = build_line(points, timedelta(seconds=2))
    assert line.points == [(at(0), 1), (at(2), None), (at(4), 3)]
    assert line.faults == [(at(2), -999)]
