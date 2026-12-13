"""スケジュールの画面（/schedules、詳細設計 第8章）：一覧、登録・編集のフォーム、実行履歴。

更新は操作したときだけ。フォームの誤りはその場に出し、通ったら画面ごと開き直す（HX-Redirect）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Annotated, Any, Final

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, Response
from iotspec.constants import LEASE_MIN_S
from pydantic import BaseModel, ValidationError

from envmgr.constants import (
    PAGE_LIMIT_MAX,
    PULSE_DURATION_MAX_S,
    SCHEDULE_NAME_MAX,
    SCHEDULE_SKIP_IF_MAX,
)
from envmgr.domain.access import allows
from envmgr.domain.schedules import Definition
from envmgr.lifecycle import Container
from envmgr.services.outputs import list_outputs
from envmgr.services.requests import NotAcceptingError, RequestInvalidError
from envmgr.web.auth import PageUser
from envmgr.web.charts import available_series
from envmgr.web.cursor import decode_cursor, encode_cursor
from envmgr.web.problems import ProblemError
from envmgr.web.routers.partials import (
    STOPPING_TEXT,
    ContainerDep,
    OperatorPage,
    ViewerPage,
    form_error,
)
from envmgr.web.routers.schedules import ScheduleId
from envmgr.web.schedules import SCHEDULE_IN
from envmgr.web.views import render

__all__ = ["router"]

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)

LIST_PATH: Final = "/schedules"
GONE_TEXT: Final = "そのスケジュールはもうありません"


# ---------------------------------------------------------------- フォーム


class ScheduleForm(BaseModel):
    """フォームの中身。検証は API と同じ ScheduleIn で行うので、ここでは文字のまま受ける。"""

    name: str = ""
    enabled: str = ""
    mode: str = "pulse"
    days: list[str] = []
    at: str = ""
    start: str = ""
    end: str = ""
    output: str = ""
    percent: str = ""
    seconds: str = ""
    skip_series: list[str] = []
    skip_op: list[str] = []
    skip_value: list[str] = []
    """見送りの条件。同じ位置の3つで1つの条件。計測値が空の行は使わない。"""


_LABELS: Final = {
    "name": "名前",
    "days": "曜日",
    "at": "時刻",
    "start": "開始",
    "end": "終了",
    "target": "出力先",
    "actuator": "出力先",
    "level": "出力",
    "duration_s": "動かす秒数",
    "skip_if": "見送りの条件",
}


class FormError(ValueError):
    """フォームに出す誤り。"""


def _number(value: str, label: str) -> float:
    try:
        return float(value)
    except ValueError as exc:
        raise FormError(f"入力に誤りがあります：{label}") from exc


def _definition(form: ScheduleForm) -> Definition:
    target, _, actuator = form.output.partition("/")
    level = _number(form.percent, "出力") * 10
    if not 0 <= level <= 1000:  # inf・nan もここで落ちる
        raise FormError("入力に誤りがあります：出力")
    action: dict[str, Any] = {"target": target, "actuator": actuator, "level": round(level)}
    trigger: dict[str, Any] = {"days": form.days}
    if form.mode == "window":
        trigger |= {"start": form.start, "end": form.end}
    else:
        trigger |= {"at": form.at}
        if not form.seconds.isascii() or not form.seconds.isdigit():
            raise FormError("入力に誤りがあります：動かす秒数")
        action["duration_s"] = int(form.seconds)
    if not len(form.skip_series) == len(form.skip_op) == len(form.skip_value):
        raise FormError("入力に誤りがあります：見送りの条件")
    skip_if = []
    for series, op, text in zip(form.skip_series, form.skip_op, form.skip_value, strict=True):
        if series:
            device, _, channel = series.partition("/")
            value = _number(text, "見送りの条件")
            skip_if.append({"device": device, "channel": channel, "op": op, "value": value})
    body = {
        "name": form.name.strip(),
        "enabled": form.enabled != "",
        "mode": form.mode,
        "trigger": trigger,
        "action": action,
        "skip_if": skip_if,
    }
    try:
        return SCHEDULE_IN.validate_python(body).definition()
    except ValidationError as exc:
        if form.mode == "window" and form.start and form.start >= form.end:
            raise FormError("開始は終了より前にしてください（日をまたげません）") from exc
        found = [_LABELS[p] for e in exc.errors() for p in e["loc"] if p in _LABELS]
        names = "、".join(dict.fromkeys(found)) or "種類"
        raise FormError(f"入力に誤りがあります：{names}") from exc


@dataclass(frozen=True)
class FormView:
    """フォームに入れておく値。"""

    path: str
    submit: str
    definition: Definition | None
    outputs: list[str]
    series: list[str]


async def _form_view(container: Container, path: str, definition: Definition | None) -> FormView:
    """選べる出力・チャネル。いまの定義のものは、機器を受信していなくても選べるままにする。"""
    outputs = [
        f"{o.device_id}/{o.actuator_id}" for o in list_outputs(container.registry, container.holds)
    ]
    series = [s.id for s in await available_series(container)]
    if definition is not None:
        outputs.append(f"{definition.action.target}/{definition.action.actuator}")
        series += [f"{c.device}/{c.channel}" for c in definition.skip_if]
    return FormView(
        path,
        "登録" if definition is None else "保存",
        definition,
        sorted(set(outputs)),
        sorted(set(series)),
    )


def _form_context() -> dict[str, Any]:
    return {
        "name_max": SCHEDULE_NAME_MAX,
        "seconds_min": LEASE_MIN_S,
        "seconds_max": PULSE_DURATION_MAX_S,
        "skip_if_max": SCHEDULE_SKIP_IF_MAX,
    }


# ---------------------------------------------------------------- 画面


def _can_edit(user: PageUser) -> bool:
    return allows(user.identity.role, "operator")


@router.get(LIST_PATH)
async def schedules(request: Request, container: ContainerDep, user: ViewerPage) -> Response:
    loop = container.schedules
    rows = [
        {"record": r, "next_at": loop.next_at(r.id), "running_until": loop.running_until(r.id)}
        for r in await container.repository.schedules()
    ]
    return render(
        request,
        "schedules.html",
        user=user,
        page="schedules",
        rows=rows,
        can_edit=_can_edit(user),
        form=await _form_view(container, f"/partials{LIST_PATH}", None),
        **_form_context(),
    )


@router.get(f"{LIST_PATH}/{{schedule_id}}")
async def schedule(
    request: Request,
    container: ContainerDep,
    user: ViewerPage,
    schedule_id: ScheduleId,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
) -> Response:
    """1件の編集と実行履歴。"""
    record = await container.repository.schedule(schedule_id)
    if record is None:
        raise ProblemError(404, GONE_TEXT)
    found = await container.repository.schedule_runs(
        schedule_id,
        before=None if cursor is None else decode_cursor(cursor, int),
        limit=PAGE_LIMIT_MAX + 1,
    )
    page = found[:PAGE_LIMIT_MAX]
    return render(
        request,
        "schedule.html",
        user=user,
        page="schedules",
        record=record,
        next_at=container.schedules.next_at(schedule_id),
        running_until=container.schedules.running_until(schedule_id),
        runs=page,
        next_cursor=encode_cursor(page[-1].planned_at, page[-1].id)
        if len(found) > PAGE_LIMIT_MAX
        else None,
        can_edit=_can_edit(user),
        form=await _form_view(container, f"/partials{LIST_PATH}/{schedule_id}", record.definition),
        **_form_context(),
    )


# ---------------------------------------------------------------- 操作


def _reload(path: str) -> Response:
    return Response(status_code=204, headers={"HX-Redirect": path})


async def _save(
    request: Request, container: Container, definition: Definition, schedule_id: int | None
) -> Response:
    loop = container.schedules
    try:
        if schedule_id is None:
            await loop.create(definition)
        elif await loop.update(schedule_id, definition) is None:
            return form_error(request, GONE_TEXT, 409)
    except RequestInvalidError as exc:
        return form_error(request, f"入力に誤りがあります：{exc}")
    except NotAcceptingError:
        return form_error(request, STOPPING_TEXT, 503)
    return _reload(LIST_PATH)


@router.post(f"/partials{LIST_PATH}")
async def create(
    request: Request,
    container: ContainerDep,
    _: OperatorPage,
    form: Annotated[ScheduleForm, Form()],
) -> Response:
    try:
        definition = _definition(form)
    except FormError as exc:
        return form_error(request, str(exc))
    return await _save(request, container, definition, None)


@router.post(f"/partials{LIST_PATH}/{{schedule_id}}")
async def edit(
    request: Request,
    container: ContainerDep,
    _: OperatorPage,
    schedule_id: ScheduleId,
    form: Annotated[ScheduleForm, Form()],
) -> Response:
    try:
        definition = _definition(form)
    except FormError as exc:
        return form_error(request, str(exc))
    return await _save(request, container, definition, schedule_id)


@router.post(f"/partials{LIST_PATH}/{{schedule_id}}/enabled")
async def set_enabled(
    request: Request,
    container: ContainerDep,
    _: OperatorPage,
    schedule_id: ScheduleId,
    enabled: Annotated[bool, Form()],
) -> Response:
    record = await container.repository.schedule(schedule_id)
    if record is None:
        return form_error(request, GONE_TEXT, 409)
    definition = replace(record.definition, enabled=enabled)
    return await _save(request, container, definition, schedule_id)


@router.post(f"/partials{LIST_PATH}/{{schedule_id}}/delete")
async def delete(
    request: Request, container: ContainerDep, _: OperatorPage, schedule_id: ScheduleId
) -> Response:
    try:
        await container.schedules.delete(schedule_id)  # もう消えていても、開き直せば分かる
    except NotAcceptingError:
        return form_error(request, STOPPING_TEXT, 503)
    return _reload(LIST_PATH)
