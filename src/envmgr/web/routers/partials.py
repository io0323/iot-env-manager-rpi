"""htmx の部分（詳細設計 第8章「画面の更新」）：5秒ごとの更新、要求の経過、操作のフォーム。

操作は REST API と同じ service を呼ぶ。終端になった要求の部分は HTTP 286 を返し、
ポーリングを止める。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, FastAPI, Form, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from iotspec.constants import DEVICE_GW_01, LEASE_MAX_S, LEASE_MIN_S

from envmgr.constants import (
    CLOCK_SKEW_SHOWN_H,
    CONTROL_REQUESTS,
    DASHBOARD_EVENTS,
    HOLD_PRESETS_MIN,
)
from envmgr.domain.access import allows
from envmgr.domain.requests import TERMINAL
from envmgr.lifecycle import Container
from envmgr.services.approval import EMERGENCY, NotEmergencyError, approve_normal, system_mode
from envmgr.services.holds import HoldActiveError, HoldUntilError
from envmgr.services.outputs import Output, list_outputs
from envmgr.services.records import RequestRecord
from envmgr.services.registry import ActuatorOutput
from envmgr.services.requests import Command, NotAcceptingError, RequestInvalidError
from envmgr.web.auth import PageUser, container_of, require_page_role
from envmgr.web.charts import MAX_SERIES, RANGES, available_series, chart_data, sparklines
from envmgr.web.problems import ProblemError
from envmgr.web.views import render

__all__ = [
    "STOPPING_TEXT",
    "ContainerDep",
    "OperatorPage",
    "RangeName",
    "ViewerPage",
    "chosen_period",
    "control_context",
    "dashboard_context",
    "form_error",
    "install_form_errors",
    "output_views",
    "router",
]

router = APIRouter(prefix="/partials", include_in_schema=False, default_response_class=HTMLResponse)

ContainerDep = Annotated[Container, Depends(container_of)]
ViewerPage = Annotated[PageUser, Depends(require_page_role("viewer"))]
OperatorPage = Annotated[PageUser, Depends(require_page_role("operator"))]
DeviceId = Annotated[str, Path(max_length=64)]
RangeName = Literal["1h", "24h", "7d", "30d", "custom"]
ActuatorId = Annotated[str, Path(max_length=64)]

STOP_POLLING: Final = 286
"""htmx がポーリングを止める状態コード。"""
STOPPING_TEXT: Final = "停止中のため、新しい要求を受け付けられません"
HOLD_ACTIVE_TEXT: Final = "保持中のため「単発」は使えません。先に「解除」してください"


# ---------------------------------------------------------------- 共通の帯


async def _link_context(container: Container) -> dict[str, Any]:
    """MQTT の切断中の帯。再起動のあとまだ何も受けていなければ、保存済みの最終受信を出す。"""
    last = container.link.last_received_at
    if last is None:
        seen = [d.last_seen_at for d in await container.repository.devices() if d.last_seen_at]
        last = max(seen, default=None)
    return {"connected": container.link.connected, "last_received_at": last}


# ---------------------------------------------------------------- ダッシュボード


async def dashboard_context(container: Container) -> dict[str, Any]:
    now, registry, repository = container.clock.now(), container.registry, container.repository
    shown_since = now - timedelta(hours=CLOCK_SKEW_SHOWN_H)
    skews = {
        s.device_id: s for s in await repository.last_clock_skews() if s.detected_at >= shown_since
    }
    devices = []
    for device_id in registry.device_ids():
        device = registry.get(device_id)
        assert device is not None
        devices.append(
            {
                "id": device_id,
                "status": registry.status(device_id),
                "mode": device.mode,
                "device_state": device.device_state,
                "last_seen_at": device.last_seen_at,
                "skew": skews.get(device_id),
            }
        )
    readings = [
        {
            "row": r,
            "stale": bool(registry.is_stale(r.device_id, r.channel, r.received_at, now)),
            "status": registry.status(r.device_id),
        }
        for r in await repository.latest_readings()
    ]
    return {
        **await _link_context(container),
        "mode": system_mode(registry),
        "devices": devices,
        "readings": readings,
        "events": await repository.events(limit=DASHBOARD_EVENTS),
    }


@router.get("/dashboard")
async def dashboard(request: Request, container: ContainerDep, _: ViewerPage) -> Response:
    return render(request, "partials/dashboard.html", **await dashboard_context(container))


@router.get("/sparklines")
async def sparklines_data(container: ContainerDep, _: ViewerPage) -> Response:
    """最新値カードの小グラフのデータ。5秒ごとの部分とは別に、画面の JS が取る。"""
    return JSONResponse(await sparklines(container))


# ---------------------------------------------------------------- グラフ


def _parse_local(value: str, container: Container) -> datetime:
    """datetime-local の値（タイムゾーンなし）を、表示用のタイムゾーンの時刻として読む。"""
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=container.settings.tzinfo)


def chosen_period(
    container: Container, range_: RangeName, from_: str, to: str
) -> tuple[datetime, datetime]:
    """画面で選んだ期間 [始まり, 終わり)。"""
    now = container.clock.now()
    if range_ != "custom":
        return now - RANGES[range_][1], now
    try:
        start, end = _parse_local(from_, container), _parse_local(to, container)
    except ValueError as exc:
        raise ProblemError(422, "期間の始まりと終わりを入れてください") from exc
    if start >= end:
        raise ProblemError(422, "期間の始まりは終わりより前にしてください")
    return start, end


@router.get("/charts/data")
async def charts_data(
    container: ContainerDep,
    _: ViewerPage,
    series: Annotated[list[str], Query(min_length=1, max_length=MAX_SERIES)],
    range_: Annotated[RangeName, Query(alias="range")] = "24h",
    from_: Annotated[str, Query(alias="from", max_length=40)] = "",
    to: Annotated[str, Query(max_length=40)] = "",
) -> Response:
    start, end = chosen_period(container, range_, from_, to)
    known = {s.id: s for s in await available_series(container)}
    keys = [known[s] for s in dict.fromkeys(series) if s in known]
    return JSONResponse(await chart_data(container, keys, start, end))


# ---------------------------------------------------------------- 操作


@dataclass(frozen=True)
class OutputView:
    """出力のカード1枚。"""

    output: Output
    blocked: str | None
    """ボタンを無効にする理由。None なら操作できる。"""

    @property
    def once_blocked(self) -> str | None:
        """「単発」を無効にする理由。保持中の出力には送れない（OQ-14）。"""
        return self.blocked or (None if self.output.hold is None else HOLD_ACTIVE_TEXT)

    @property
    def key(self) -> str:
        return f"{self.output.device_id}-{self.output.actuator_id}"

    @property
    def path(self) -> str:
        return f"/partials/outputs/{self.output.device_id}/{self.output.actuator_id}"


def _blocked(container: Container, user: PageUser, device_id: str) -> str | None:
    if not allows(user.identity.role, "operator"):
        return "操作の権限がありません"
    if not container.link.connected:
        return "MQTT 切断中のため操作できません"
    status = container.registry.status(device_id)
    if status == "offline":
        return "機器が offline のため操作できません"
    if status == "unknown":
        return "機器の状態が不明のため操作できません"
    return None


def output_views(container: Container, user: PageUser) -> list[OutputView]:
    return [
        OutputView(o, _blocked(container, user, o.device_id))
        for o in list_outputs(container.registry, container.holds)
    ]


async def control_context(container: Container, user: PageUser) -> dict[str, Any]:
    """/control の5秒ごとに更新する部分（帯、モード、直近の要求）。"""
    mode = system_mode(container.registry)
    return {
        **await _link_context(container),
        "mode": mode,
        "emergency": mode == EMERGENCY,
        "approval_blocked": _blocked(container, user, DEVICE_GW_01),
        "requests": await container.repository.requests(limit=CONTROL_REQUESTS),
    }


@router.get("/control")
async def control(request: Request, container: ContainerDep, user: ViewerPage) -> Response:
    return render(request, "partials/control.html", **await control_context(container, user))


@router.get("/outputs/{device_id}/{actuator_id}")
async def output(
    request: Request,
    container: ContainerDep,
    user: ViewerPage,
    device_id: DeviceId,
    actuator_id: ActuatorId,
) -> Response:
    for view in output_views(container, user):
        if (view.output.device_id, view.output.actuator_id) == (device_id, actuator_id):
            return render(request, "partials/output.html", view=view)
    raise ProblemError(404, "その出力はない")


def _current(container: Container, record: RequestRecord) -> ActuatorOutput | None:
    """要求の対象の、telemetry の現在の出力（failed の横に並べる。共通仕様 #62）。"""
    device = container.registry.get(record.target)
    actuator_id = (record.args or {}).get("id")
    if device is None or not isinstance(actuator_id, str):
        return None
    return device.actuators.get(actuator_id)


def _request_fragment(request: Request, container: Container, record: RequestRecord) -> Response:
    finished = record.status in TERMINAL
    return render(
        request,
        "partials/request.html",
        status_code=STOP_POLLING if finished else 200,
        request_=record,
        finished=finished,
        current=_current(container, record),
    )


def form_error(request: Request, message: str, status: int = 422) -> Response:
    """フォームの誤り。htmx は 422・409・503 の中身も差し込む（layout.html の htmx-config）。"""
    return render(request, "partials/error.html", status_code=status, message=message)


def install_form_errors(app: FastAPI) -> None:
    """htmx の部分の入力の誤りは、Problem Details でなく画面に差し込める HTML で返す。"""
    problem_details: Any = app.exception_handlers[RequestValidationError]
    names = {
        "percent": "出力",
        "seconds": "単発の秒数",
        "duration": "保持時間",
        "until": "指定時刻",
        "name": "名前",
        "role": "役割",
    }

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> Response:
        if request.method == "GET" or not request.url.path.startswith(f"{router.prefix}/"):
            response: Response = await problem_details(request, exc)
            return response
        fields = [names.get(str(e["loc"][-1]), str(e["loc"][-1])) for e in exc.errors()]
        return form_error(request, f"入力に誤りがあります：{'、'.join(dict.fromkeys(fields))}")


@router.get("/requests/{request_id}")
async def request_progress(
    request: Request,
    container: ContainerDep,
    _: ViewerPage,
    request_id: Annotated[str, Path(max_length=64)],
) -> Response:
    record = await container.repository.request(request_id)
    if record is None:
        raise ProblemError(404, "その request_id の要求はない")
    return _request_fragment(request, container, record)


async def _submit(
    request: Request, container: Container, user: PageUser, command: Command
) -> Response:
    try:
        record = await container.holds.submit_manual(command, user.identity.label)
    except RequestInvalidError as exc:
        return form_error(request, f"入力に誤りがあります：{exc}")
    except HoldActiveError:
        return form_error(request, HOLD_ACTIVE_TEXT, 409)
    except NotAcceptingError:
        return form_error(request, STOPPING_TEXT, 503)
    return _request_fragment(request, container, record)


def _level(percent: float) -> int:
    """画面の % を共通仕様の level（0〜1000‰）にする。"""
    return round(percent * 10)


Percent = Annotated[float, Form(ge=0, le=100, allow_inf_nan=False)]


@router.post("/outputs/{device_id}/{actuator_id}/once")
async def once(
    request: Request,
    container: ContainerDep,
    user: OperatorPage,
    device_id: DeviceId,
    actuator_id: ActuatorId,
    percent: Percent,
    seconds: Annotated[int, Form(ge=LEASE_MIN_S, le=LEASE_MAX_S)],
) -> Response:
    """単発：lease_s を動かす秒数にした request 1件。"""
    args = {"id": actuator_id, "level": _level(percent)}
    return await _submit(
        request, container, user, Command(device_id, "set_actuator", args, seconds)
    )


@router.post("/outputs/{device_id}/{actuator_id}/hold")
async def hold(
    request: Request,
    container: ContainerDep,
    user: OperatorPage,
    device_id: DeviceId,
    actuator_id: ActuatorId,
    percent: Percent,
    duration: Annotated[str, Form(max_length=16)],
    until: Annotated[str, Form(max_length=40)] = "",
) -> Response:
    """保持：duration は分（15・60）か until（指定時刻まで）。"""
    if duration == "until":
        try:
            end = _parse_local(until, container)
        except ValueError:
            return form_error(request, "保持の終わりの時刻を入れてください")
    elif duration in {str(m) for m in HOLD_PRESETS_MIN}:
        end = container.clock.now() + timedelta(minutes=int(duration))
    else:
        return form_error(request, "保持時間を選んでください")
    try:
        _, record = await container.holds.start_hold(
            target=device_id,
            actuator_id=actuator_id,
            level=_level(percent),
            until=end,
            created_by=user.identity.label,
        )
    except HoldUntilError as exc:
        return form_error(request, f"保持の終わりの時刻に誤りがあります：{exc}")
    except RequestInvalidError as exc:
        return form_error(request, f"入力に誤りがあります：{exc}")
    except NotAcceptingError:
        return form_error(request, STOPPING_TEXT, 503)
    return _request_fragment(request, container, record)


@router.post("/outputs/{device_id}/{actuator_id}/release")
async def release(
    request: Request,
    container: ContainerDep,
    user: OperatorPage,
    device_id: DeviceId,
    actuator_id: ActuatorId,
) -> Response:
    """解除：続いている保持があれば終え、release を送る。なければ release だけを送る。"""
    active = container.holds.active_for(device_id, actuator_id)
    if active is not None:
        try:
            record = await container.holds.release(active.id, user.identity.label)
        except NotAcceptingError:
            return form_error(request, STOPPING_TEXT, 503)
        if record is not None:
            return _request_fragment(request, container, record)
    return await _submit(
        request, container, user, Command(device_id, "release", {"id": actuator_id})
    )


@router.post("/approve-normal")
async def approve(request: Request, container: ContainerDep, user: OperatorPage) -> Response:
    try:
        record = await approve_normal(container.registry, container.tracker, user.identity.label)
    except NotEmergencyError:
        return form_error(request, "いまは EMERGENCY ではありません", 409)
    except NotAcceptingError:
        return form_error(request, STOPPING_TEXT, 503)
    return _request_fragment(request, container, record)
