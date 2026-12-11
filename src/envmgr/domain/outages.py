"""UPSTREAM_LOST を次の UPSTREAM_RESTORED までの1回の断にまとめる（共通仕様 #54、第4章）。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final

__all__ = ["UPSTREAM_LOST", "UPSTREAM_RESTORED", "Outage", "group_outages"]

UPSTREAM_LOST: Final = "UPSTREAM_LOST"
UPSTREAM_RESTORED: Final = "UPSTREAM_RESTORED"


@dataclass(frozen=True)
class Outage:
    device_id: str
    lost_at: datetime
    restored_at: datetime | None = None
    """None はまだ復旧していない。"""
    lost_events: int = 1
    """まとめた UPSTREAM_LOST の件数。"""


def group_outages(events: Iterable[tuple[str, str, datetime]]) -> list[Outage]:
    """(device_id, code, ts) の時刻順の並びから断の一覧を作る（lost_at の順）。

    対になる UPSTREAM_LOST のない UPSTREAM_RESTORED は無視する。
    """
    open_: dict[str, Outage] = {}
    closed: list[Outage] = []
    for device_id, code, ts in events:
        current = open_.get(device_id)
        if code == UPSTREAM_LOST:
            open_[device_id] = (
                Outage(device_id, ts)
                if current is None
                else replace(current, lost_events=current.lost_events + 1)
            )
        elif code == UPSTREAM_RESTORED and current is not None:
            closed.append(replace(current, restored_at=ts))
            del open_[device_id]
    return sorted([*closed, *open_.values()], key=lambda o: (o.lost_at, o.device_id))
