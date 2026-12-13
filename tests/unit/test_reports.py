"""レポートの期間（詳細設計 第9章「レポート」）：日本時間の0時と月曜で区切る。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from envmgr import texts
from envmgr.domain.reports import Period, due_periods, period_of
from tests.helpers import T0

JST = ZoneInfo("Asia/Tokyo")
MONDAY_6 = datetime(2026, 12, 14, 6, tzinfo=JST)


def test_day_starts_at_midnight_in_japan() -> None:
    day = period_of("daily", date(2026, 12, 11), JST)
    assert day.start == datetime(2026, 12, 10, 15, tzinfo=UTC)
    assert day.end == datetime(2026, 12, 11, 15, tzinfo=UTC)
    assert day.due_at == datetime(2026, 12, 11, 21, tzinfo=UTC)  # 翌朝6:00
    assert day.days == [date(2026, 12, 11)]
    assert day.previous == Period("daily", date(2026, 12, 10), JST)


@pytest.mark.parametrize("day", range(7, 14))
def test_week_starts_on_monday(day: int) -> None:
    week = period_of("weekly", date(2026, 12, day), JST)
    assert (week.first, week.last) == (date(2026, 12, 7), date(2026, 12, 13))
    assert week.start == datetime(2026, 12, 6, 15, tzinfo=UTC)
    assert week.end == datetime(2026, 12, 13, 15, tzinfo=UTC)
    assert week.due_at == MONDAY_6
    assert week.previous.first == date(2026, 11, 30)


def test_due_at_six_in_the_morning() -> None:
    def due(now: datetime) -> list[tuple[str, int]]:
        return [(p.kind, p.first.day) for p in due_periods(now, JST)]

    days = [("daily", d) for d in range(7, 13)]  # 12/7〜12/12
    just_before = MONDAY_6 - timedelta(milliseconds=1)
    assert due(just_before) == [("daily", 6), ("weekly", 30), *days]
    assert due(MONDAY_6) == [*days, ("daily", 13), ("weekly", 7)]
    assert len(due(T0)) == 8  # どの時刻でも、直近7日分（日次7つと週次1つ）


def test_titles() -> None:
    assert texts.report_title("daily", date(2026, 12, 11)) == "日次レポート 2026-12-11（金）"
    assert texts.report_title("weekly", date(2026, 12, 7)) == "週次レポート 2026-12-07（月）の週"
