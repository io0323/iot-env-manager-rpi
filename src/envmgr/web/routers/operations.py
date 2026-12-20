"""操作 API（/api/v1、詳細設計 第8章）：要求・出力・保持・EMERGENCY 解除の承認。

変更は operator 以上、参照は viewer 以上。受け付けた要求を実行するかどうかは作品03が決める。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Response
from iotspec.clock import ensure_utc, format_ts
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from envmgr.constants import API_PREFIX, PAGE_LIMIT_MAX
from envmgr.domain.access import Identity
from envmgr.domain.holds import EndReason, HoldStatus
from envmgr.domain.requests import FailureDetail, Origin, RequestStatus
from envmgr.lifecycle import Container
from envmgr.services.approval import NotEmergencyError, approve_normal
from envmgr.services.holds import HoldActiveError, HoldUntilError
from envmgr.services.outputs import list_outputs
from envmgr.services.records import HoldRecord, RequestRecord
from envmgr.services.requests import Command, NotAcceptingError, RequestInvalidError
from envmgr.web.auth import container_of, require_role
from envmgr.web.cursor import decode_cursor, encode_cursor
from envmgr.web.problems import ProblemError

__all__ = ["ContainerDep", "Cursor", "Limit", "Operator", "Viewer", "router", "stopping_error"]

router = APIRouter(prefix=API_PREFIX)

ContainerDep = Annotated[Container, Depends(container_of)]
Viewer = Depends(require_role("viewer"))
Operator = Annotated[Identity, Depends(require_role("operator"))]
Cursor = Annotated[str | None, Query(max_length=256)]
Limit = Annotated[int, Query(ge=1, le=PAGE_LIMIT_MAX)]


# ---------------------------------------------------------------- 入力と応答の形


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RequestIn(_Input):
    """中身（op ごとの args など）の検査は、共通仕様の request の Schema で行う。"""

    target: str
    op: str
    args: dict[str, Any] | None = None
    lease_s: int | None = Field(
        default=None, strict=True, description="set_actuator のリース（秒）。省略時は60秒"
    )


class HoldIn(_Input):
    target: str
    actuator: str
    level: int = Field(strict=True, description="出力 0〜1000‰")
    until: AwareDatetime = Field(description="終わりの時刻。24時間以内")


class RequestOut(BaseModel):
    request_id: str
    origin: Origin
    kind: str
    target: str
    op: str
    args: dict[str, Any] | None
    lease_s: int | None
    hold_id: int | None
    schedule_id: int | None
    planned_at: str | None = Field(description="スケジュールの予定時刻。request_id のもと")
    status: RequestStatus
    reason: str | None
    detail: FailureDetail | None = Field(description="作品04が自分で failed にしたときの内訳")
    cmd_id: str | None
    attempts: int
    created_at: str
    first_sent_at: str | None
    last_sent_at: str | None
    accepted_at: str | None
    finished_at: str | None
    late_status: RequestStatus | None = Field(
        description="作品04が failed にしたあとで届いた、作品03の結果"
    )
    limited: bool | None = Field(
        description="done のとき、安全制約で丸められたか。null は分からない（失敗ではない）"
    )
    applied: dict[str, Any] | None = Field(description='実際に適用された値（例 {"level": 800}）')
    created_by: str


class RequestsOut(BaseModel):
    items: list[RequestOut]
    next_cursor: str | None


class AcceptedOut(BaseModel):
    request_id: str
    status: RequestStatus


class HoldOut(BaseModel):
    id: int
    target: str
    actuator: str
    level: int
    lease_s: int
    started_at: str
    until: str
    status: HoldStatus
    end_reason: EndReason | None
    ended_at: str | None
    created_by: str


class HoldStartedOut(HoldOut):
    request_id: str = Field(description="最初の request")


class HoldsOut(BaseModel):
    items: list[HoldOut]
    next_cursor: str | None


class ActuatorOut(BaseModel):
    device_id: str
    actuator: str
    device_status: Literal["online", "offline", "unknown"]
    level: int | None
    owner: str | None
    ts: str | None
    min: float | None
    max: float | None
    max_on_s: float | None
    hold: HoldOut | None


class ActuatorsOut(BaseModel):
    items: list[ActuatorOut]


def _ts(value: datetime | None) -> str | None:
    return None if value is None else format_ts(value)


def _request_out(r: RequestRecord) -> RequestOut:
    return RequestOut(
        request_id=r.request_id,
        origin=r.origin,
        kind=r.kind,
        target=r.target,
        op=r.op,
        args=r.args,
        lease_s=r.lease_s,
        hold_id=r.hold_id,
        schedule_id=r.schedule_id,
        planned_at=_ts(r.planned_at),
        status=r.status,
        reason=r.reason,
        detail=r.detail,
        cmd_id=r.cmd_id,
        attempts=r.attempts,
        created_at=format_ts(r.created_at),
        first_sent_at=_ts(r.first_sent_at),
        last_sent_at=_ts(r.last_sent_at),
        accepted_at=_ts(r.accepted_at),
        finished_at=_ts(r.finished_at),
        late_status=r.late_status,
        limited=r.limited,
        applied=r.applied,
        created_by=r.created_by,
    )


def _hold_out(h: HoldRecord) -> HoldOut:
    return HoldOut(
        id=h.id,
        target=h.target,
        actuator=h.actuator_id,
        level=h.level,
        lease_s=h.lease_s,
        started_at=format_ts(h.started_at),
        until=format_ts(h.until),
        status=h.status,
        end_reason=h.end_reason,
        ended_at=_ts(h.ended_at),
        created_by=h.created_by,
    )


# ---------------------------------------------------------------- 誤り


def _invalid(exc: RequestInvalidError) -> ProblemError:
    return ProblemError(
        422,
        "request の Schema に適合しない",
        errors=[
            {"in": "body", "name": pointer.strip("/").replace("/", "."), "reason": reason}
            for pointer, reason in exc.errors
        ],
    )


def stopping_error() -> ProblemError:
    return ProblemError(503, "停止中のため、新しい要求を受け付けない")


def _accepted(response: Response, record: RequestRecord) -> AcceptedOut:
    response.headers["Location"] = f"{API_PREFIX}/requests/{record.request_id}"
    return AcceptedOut(request_id=record.request_id, status=record.status)


# ---------------------------------------------------------------- 要求


@router.post("/requests", status_code=202)
async def create_request(
    body: RequestIn, container: ContainerDep, identity: Operator, response: Response
) -> AcceptedOut:
    """手動操作の要求。gw-01 が offline でも MQTT の切断中でも 202 を返し、状態は failed になる。

    保持中の出力への set_actuator・release は 409（hold-active）。
    """
    try:
        record = await container.holds.submit_manual(
            Command(body.target, body.op, body.args, body.lease_s), identity.label
        )
    except RequestInvalidError as exc:
        raise _invalid(exc) from exc
    except HoldActiveError as exc:
        raise ProblemError(
            409,
            f"この出力は保持中。先に DELETE {API_PREFIX}/holds/{exc.hold.id} で解除する",
            slug="hold-active",
        ) from exc
    except NotAcceptingError as exc:
        raise stopping_error() from exc
    return _accepted(response, record)


@router.get("/requests", dependencies=[Viewer])
async def list_requests(
    container: ContainerDep, cursor: Cursor = None, limit: Limit = PAGE_LIMIT_MAX
) -> RequestsOut:
    """要求の履歴（新しい順）。続きは next_cursor を cursor に渡す。"""
    found = await container.repository.requests(
        before=None if cursor is None else decode_cursor(cursor, str), limit=limit + 1
    )
    page = found[:limit]
    return RequestsOut(
        items=[_request_out(r) for r in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].request_id)
        if len(found) > limit
        else None,
    )


@router.get("/requests/{request_id}", dependencies=[Viewer])
async def get_request(
    container: ContainerDep, request_id: Annotated[str, Path(max_length=64)]
) -> RequestOut:
    record = await container.repository.request(request_id)
    if record is None:
        raise ProblemError(404, "その request_id の要求はない")
    return _request_out(record)


# ---------------------------------------------------------------- 出力


@router.get("/actuators", dependencies=[Viewer])
async def actuators(container: ContainerDep) -> ActuatorsOut:
    """出力ごとの level・owner（telemetry）と、続いている保持。"""
    return ActuatorsOut(
        items=[
            ActuatorOut(
                device_id=o.device_id,
                actuator=o.actuator_id,
                device_status=o.device_status,
                level=None if o.current is None else o.current.level,
                owner=None if o.current is None else o.current.owner,
                ts=None if o.current is None else format_ts(o.current.ts),
                min=None if o.spec is None else o.spec.min,
                max=None if o.spec is None else o.spec.max,
                max_on_s=None if o.spec is None else o.spec.max_on_s,
                hold=None if o.hold is None else _hold_out(o.hold),
            )
            for o in list_outputs(container.registry, container.holds)
        ]
    )


# ---------------------------------------------------------------- 保持


@router.post("/holds", status_code=201)
async def start_hold(
    body: HoldIn, container: ContainerDep, identity: Operator, response: Response
) -> HoldStartedOut:
    """保持を始める。同じ出力で続いている保持は終わる（superseded）。"""
    try:
        hold, request = await container.holds.start_hold(
            target=body.target,
            actuator_id=body.actuator,
            level=body.level,
            until=ensure_utc(body.until),
            created_by=identity.label,
        )
    except HoldUntilError as exc:
        raise ProblemError(
            422,
            "入力に誤りがある",
            errors=[{"in": "body", "name": "until", "reason": str(exc)}],
        ) from exc
    except RequestInvalidError as exc:
        raise _invalid(exc) from exc
    except NotAcceptingError as exc:
        raise stopping_error() from exc
    response.headers["Location"] = f"{API_PREFIX}/holds/{hold.id}"
    return HoldStartedOut(**_hold_out(hold).model_dump(), request_id=request.request_id)


@router.get("/holds", dependencies=[Viewer])
async def list_holds(
    container: ContainerDep,
    status: Annotated[HoldStatus | None, Query()] = None,
    cursor: Cursor = None,
    limit: Limit = PAGE_LIMIT_MAX,
) -> HoldsOut:
    """保持の一覧（新しい順）。続きは next_cursor を cursor に渡す。"""
    found = await container.repository.holds(
        status=status,
        before=None if cursor is None else decode_cursor(cursor, int),
        limit=limit + 1,
    )
    page = found[:limit]
    return HoldsOut(
        items=[_hold_out(h) for h in page],
        next_cursor=encode_cursor(page[-1].started_at, page[-1].id) if len(found) > limit else None,
    )


HoldId = Annotated[int, Path(ge=1, le=2**63 - 1)]


@router.get("/holds/{hold_id}", dependencies=[Viewer])
async def get_hold(container: ContainerDep, hold_id: HoldId) -> HoldOut:
    hold = await container.repository.hold(hold_id)
    if hold is None:
        raise ProblemError(404, "その ID の保持はない")
    return _hold_out(hold)


@router.delete("/holds/{hold_id}", status_code=202)
async def release_hold(
    container: ContainerDep, hold_id: HoldId, identity: Operator, response: Response
) -> AcceptedOut:
    """保持の解除：更新を止め、release の request を送る。"""
    try:
        record = await container.holds.release(hold_id, identity.label)
    except NotAcceptingError as exc:
        raise stopping_error() from exc
    if record is None:
        if await container.repository.hold(hold_id) is None:
            raise ProblemError(404, "その ID の保持はない")
        raise ProblemError(409, "その保持はもう終わっている")
    return _accepted(response, record)


# ---------------------------------------------------------------- EMERGENCY 解除の承認


@router.post("/system/approve-normal", status_code=202)
async def approve(container: ContainerDep, identity: Operator, response: Response) -> AcceptedOut:
    """EMERGENCY の解除を承認する。条件が回復していなければ、要求は rejected（unsafe）になる。"""
    try:
        record = await approve_normal(container.registry, container.tracker, identity.label)
    except NotEmergencyError as exc:
        raise ProblemError(409, str(exc)) from exc
    except NotAcceptingError as exc:
        raise stopping_error() from exc
    return _accepted(response, record)
