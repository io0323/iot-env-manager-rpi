"""スケジュールの API（/api/v1/schedules、詳細設計 第7章・第8章）。変更は operator 以上。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Path, Response
from iotspec.clock import format_ts
from pydantic import BaseModel, Field

from envmgr.constants import API_PREFIX, PAGE_LIMIT_MAX
from envmgr.domain.schedules import Definition, Mode, RunResult
from envmgr.lifecycle import Container
from envmgr.services.records import ScheduleRecord, ScheduleRunRecord
from envmgr.services.requests import NotAcceptingError, RequestInvalidError
from envmgr.web.cursor import decode_cursor, encode_cursor
from envmgr.web.problems import ProblemError
from envmgr.web.routers.operations import (
    ContainerDep,
    Cursor,
    Limit,
    Operator,
    Viewer,
    stopping_error,
)
from envmgr.web.schedules import ScheduleIn

__all__ = ["ScheduleId", "router"]

router = APIRouter(prefix=f"{API_PREFIX}/schedules")

ScheduleId = Annotated[int, Path(ge=1, le=2**63 - 1)]

_FIELDS = {
    "target": "action.target",
    "args.id": "action.actuator",
    "args.level": "action.level",
    "lease_s": "action.duration_s",
}
"""request の Schema の項目 → 定義の項目。"""


class ScheduleOut(BaseModel):
    id: int
    name: str
    enabled: bool
    mode: Mode
    trigger: dict[str, Any]
    action: dict[str, Any]
    skip_if: list[dict[str, Any]]
    updated_at: str
    next_at: str | None = Field(description="次の予定時刻。無効なら null")
    running_until: str | None = Field(description="実行中の window の終わりの時刻")


class SchedulesOut(BaseModel):
    items: list[ScheduleOut]


class ScheduleRunOut(BaseModel):
    id: int
    schedule_id: int
    planned_at: str
    result: RunResult
    detail: str | None = Field(description="見送りの種類（skip_if・missed）か、要求の失敗の理由")
    request_id: str | None
    action: dict[str, Any] = Field(description="実行したときの内容")
    ends_at: str | None = Field(description="window の終わりの予定時刻")
    ended_at: str | None
    renewals: int = Field(description="window の送り直しの件数")
    renewals_failed: int = Field(description="そのうち failed・rejected の件数")


class ScheduleRunsOut(BaseModel):
    items: list[ScheduleRunOut]
    next_cursor: str | None


def _ts(value: datetime | None) -> str | None:
    return None if value is None else format_ts(value)


def _schedule_out(container: Container, record: ScheduleRecord) -> ScheduleOut:
    d = record.definition
    return ScheduleOut(
        id=record.id,
        name=d.name,
        enabled=d.enabled,
        mode=d.mode,
        trigger=d.trigger.to_json(),
        action=d.action.to_json(),
        skip_if=[c.to_json() for c in d.skip_if],
        updated_at=format_ts(record.updated_at),
        next_at=_ts(container.schedules.next_at(record.id)),
        running_until=_ts(container.schedules.running_until(record.id)),
    )


def _run_out(r: ScheduleRunRecord) -> ScheduleRunOut:
    return ScheduleRunOut(
        id=r.id,
        schedule_id=r.schedule_id,
        planned_at=format_ts(r.planned_at),
        result=r.result,
        detail=r.detail,
        request_id=r.request_id,
        action=r.action.to_json(),
        ends_at=_ts(r.ends_at),
        ended_at=_ts(r.ended_at),
        renewals=r.renewals,
        renewals_failed=r.renewals_failed,
    )


def _not_found() -> ProblemError:
    return ProblemError(404, "その ID のスケジュールはない")


async def _save(
    container: Container, definition: Definition, schedule_id: int | None
) -> ScheduleRecord:
    loop = container.schedules
    try:
        record = await (
            loop.create(definition) if schedule_id is None else loop.update(schedule_id, definition)
        )
    except RequestInvalidError as exc:
        names = [(p.strip("/").replace("/", "."), reason) for p, reason in exc.errors]
        raise ProblemError(
            422,
            "request の Schema に適合しない",
            errors=[
                {"in": "body", "name": _FIELDS.get(name, name), "reason": reason}
                for name, reason in names
            ],
        ) from exc
    except NotAcceptingError as exc:
        raise stopping_error() from exc
    if record is None:
        raise _not_found()
    return record


@router.get("", dependencies=[Viewer])
async def list_schedules(container: ContainerDep) -> SchedulesOut:
    """スケジュールの一覧（ID の順）。"""
    return SchedulesOut(
        items=[_schedule_out(container, r) for r in await container.repository.schedules()]
    )


@router.post("", status_code=201)
async def create_schedule(
    body: ScheduleIn, container: ContainerDep, _: Operator, response: Response
) -> ScheduleOut:
    """登録する。最初の実行は、これより後に始まる予定から。"""
    record = await _save(container, body.definition(), None)
    response.headers["Location"] = f"{router.prefix}/{record.id}"
    return _schedule_out(container, record)


@router.get("/{schedule_id}", dependencies=[Viewer])
async def get_schedule(container: ContainerDep, schedule_id: ScheduleId) -> ScheduleOut:
    record = await container.repository.schedule(schedule_id)
    if record is None:
        raise _not_found()
    return _schedule_out(container, record)


@router.put("/{schedule_id}")
async def replace_schedule(
    body: ScheduleIn, container: ContainerDep, schedule_id: ScheduleId, _: Operator
) -> ScheduleOut:
    """定義をまるごと置き換える。

    実行中の window は、その回の終わりまで元の内容で続ける。enabled=false ならその場で止める。
    """
    return _schedule_out(container, await _save(container, body.definition(), schedule_id))


@router.delete("/{schedule_id}", status_code=204)
async def delete_schedule(container: ContainerDep, schedule_id: ScheduleId, _: Operator) -> None:
    """消す。実行中の window はその場で止める。実行履歴は保持期間まで残る。"""
    try:
        found = await container.schedules.delete(schedule_id)
    except NotAcceptingError as exc:
        raise stopping_error() from exc
    if not found:
        raise _not_found()


@router.get("/{schedule_id}/runs", dependencies=[Viewer])
async def list_runs(
    container: ContainerDep,
    schedule_id: ScheduleId,
    cursor: Cursor = None,
    limit: Limit = PAGE_LIMIT_MAX,
) -> ScheduleRunsOut:
    """実行履歴（予定時刻の新しい順）。消したスケジュールの履歴も読める。"""
    found = await container.repository.schedule_runs(
        schedule_id,
        before=None if cursor is None else decode_cursor(cursor, int),
        limit=limit + 1,
    )
    if not found and await container.repository.schedule(schedule_id) is None:
        raise _not_found()
    page = found[:limit]
    return ScheduleRunsOut(
        items=[_run_out(r) for r in page],
        next_cursor=encode_cursor(page[-1].planned_at, page[-1].id) if len(found) > limit else None,
    )
