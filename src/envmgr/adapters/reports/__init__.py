"""レポートの HTML（詳細設計 第9章「レポート」、D5）。

図の定義だけを Plotly で作り、plotly.min.js は /static のものを読む。紙に刷ることを考え、
明るい配色だけにする。同じ入力からは同じ HTML ができる。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import plotly.io as pio
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup

from envmgr import texts
from envmgr.domain.reports import Period
from envmgr.domain.thresholds import Threshold
from envmgr.services.reports import ChannelReport, DailyReport, WeeklyReport

__all__ = ["render_report"]

_LINE: Final = "#257de0"
_BAND: Final = "rgba(37,125,224,0.15)"
_FAULT: Final = "#dc3c3d"
_LIMIT: Final = "#5f5f5f"
_GRID: Final = "#d8d8d8"
_HEIGHT: Final = "220px"

_environment = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parent),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def render_report(report: DailyReport | WeeklyReport) -> str:
    period = report.period
    draw = _minutes if period.kind == "daily" else _days
    return _environment.get_template(f"{period.kind}.html").render(
        report=report,
        period=period,
        title=texts.report_title(period.kind, period.first),
        figures=[draw(period, c, f"figure-{i}") for i, c in enumerate(report.channels, 1)],
        local=lambda value: value.astimezone(period.zone).strftime("%Y-%m-%d %H:%M:%S"),
        texts=texts,
    )


def _short(value: float | None) -> float | None:
    """図の値は有効数字6桁にして、HTML を小さくする。"""
    return None if value is None else float(f"{value:.6g}")


def _figure(data: list[dict[str, Any]], x: dict[str, Any], c: ChannelReport, div_id: str) -> Markup:
    axis = {"gridcolor": _GRID, "zeroline": False}
    layout = {
        "margin": {"l": 56, "r": 12, "t": 8, "b": 32},
        "paper_bgcolor": "#ffffff",
        "plot_bgcolor": "#ffffff",
        "font": {"color": "#191919"},
        "showlegend": False,
        "hovermode": "x unified",
        "xaxis": axis | x,
        "yaxis": axis | {"title": {"text": c.unit}, "automargin": True},
        "shapes": _limits(c.found.threshold),
    }
    html = pio.to_html(
        {"data": data, "layout": layout},
        config={"displayModeBar": False, "responsive": True},
        include_plotlyjs=False,
        full_html=False,
        default_height=_HEIGHT,
        div_id=div_id,
        validate=False,
    )
    return Markup(html)  # 図の JSON は Plotly が < と > をエスケープする


def _limits(threshold: Threshold | None) -> list[dict[str, Any]]:
    """しきい値の参照線。"""
    if threshold is None:
        return []
    return [
        {
            "type": "line",
            "xref": "paper",
            "x0": 0,
            "x1": 1,
            "y0": value,
            "y1": value,
            "line": {"color": _LIMIT, "width": 1, "dash": "dash"},
        }
        for value in (threshold.high, threshold.low)
        if value is not None
    ]


def _minutes(period: Period, c: ChannelReport, div_id: str) -> Markup:
    zone = period.zone

    def times(points: Sequence[tuple[datetime, float | None]]) -> list[str]:
        return [ts.astimezone(zone).strftime("%Y-%m-%d %H:%M") for ts, _ in points]

    data: list[dict[str, Any]] = [
        {
            "type": "scatter",
            "mode": "lines+markers",
            "name": c.channel,
            "x": times(c.line.points),
            "y": [_short(value) for _, value in c.line.points],
            "line": {"color": _LINE, "width": 1.5},
            "marker": {"size": 2},  # 1点だけ離れた値も見えるように
            "connectgaps": False,
        }
    ]
    if c.line.faults:
        data.append(
            {
                "type": "scatter",
                "mode": "markers",
                "name": "故障を含む区間",
                "x": times(c.line.faults),
                "y": [_short(value) for _, value in c.line.faults],
                "marker": {"color": _FAULT, "symbol": "x", "size": 7},
            }
        )
    whole_day = times([(period.start, None), (period.end, None)])
    return _figure(data, {"type": "date", "range": whole_day, "tickformat": "%H:%M"}, c, div_id)


def _days(period: Period, c: ChannelReport, div_id: str) -> Markup:
    """日ごとの平均の線と、最小〜最大の帯。"""
    days = [c.days.get(day) for day in period.days]
    x = [f"{day:%m/%d}（{texts.weekday(day)}）" for day in period.days]
    edge: dict[str, Any] = {"type": "scatter", "mode": "lines", "x": x, "line": {"width": 0}}
    low = edge | {"name": "最小", "y": [None if d is None else _short(d.min) for d in days]}
    high = edge | {"name": "最大", "y": [None if d is None else _short(d.max) for d in days]}
    mean = {
        "type": "scatter",
        "mode": "lines+markers",
        "name": "平均",
        "x": x,
        "y": [None if d is None else _short(d.mean) for d in days],
        "line": {"color": _LINE, "width": 2},
        "marker": {"size": 7},
    }
    data = [low, high | {"fill": "tonexty", "fillcolor": _BAND}, mean]
    return _figure(data, {"type": "category"}, c, div_id)
