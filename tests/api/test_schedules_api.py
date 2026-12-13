"""スケジュールの API（/api/v1/schedules、詳細設計 第7章・第8章）：CRUD・検証・権限・実行履歴。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from iotspec.clock import format_ts
from iotspec.ids import schedule_request_id

from envmgr.lifecycle import Container
from tests.api.conftest import Gateway, bearer
from tests.api.test_reference_api import problem
from tests.helpers import FakeLink
from tests.records import CPP, at

PATH = "/api/v1/schedules"
EVERY_DAY = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PULSE: dict[str, Any] = {
    "name": "朝の給水",
    "enabled": True,
    "mode": "pulse",
    "trigger": {"days": EVERY_DAY, "at": "12:01"},
    "action": {"target": CPP, "actuator": "pump", "level": 1000, "duration_s": 20},
    "skip_if": [{"device": CPP, "channel": "soil", "op": ">=", "value": 60}],
}
WINDOW: dict[str, Any] = {
    "name": "照明",
    "enabled": True,
    "mode": "window",
    "trigger": {"days": ["sat"], "start": "12:01", "end": "12:03"},
    "action": {"target": CPP, "actuator": "led_grow", "level": 700},
    "skip_if": [],
}


@pytest.fixture
def http(client: httpx.AsyncClient) -> httpx.AsyncClient:
    client.headers.update(bearer("operator"))
    return client


async def test_crud(http: httpx.AsyncClient) -> None:
    created = await http.post(PATH, json=PULSE)
    assert created.status_code == 201
    assert created.headers["Location"] == f"{PATH}/1"
    expected = {
        "id": 1,
        **PULSE,
        "updated_at": format_ts(at(0)),
        "next_at": "2026-12-12T03:01:00.000Z",
        "running_until": None,
    }
    assert created.json() == expected == (await http.get(f"{PATH}/1")).json()
    minimal = {k: v for k, v in WINDOW.items() if k not in ("enabled", "skip_if")}
    second = (await http.post(PATH, json=minimal)).json()
    assert {k: second[k] for k in WINDOW} == WINDOW
    assert (await http.get(PATH)).json()["items"] == [expected, second]

    days = {**WINDOW["trigger"], "days": ["sun", "mon"]}
    replaced = await http.put(f"{PATH}/1", json={**WINDOW, "trigger": days, "enabled": False})
    assert replaced.status_code == 200
    body = replaced.json()
    assert (body["mode"], body["enabled"], body["next_at"]) == ("window", False, None)
    assert body["trigger"]["days"] == ["mon", "sun"]  # 曜日の順にそろえる
    assert (await http.get(f"{PATH}/1")).json() == body

    deleted = await http.delete(f"{PATH}/1")
    assert (deleted.status_code, deleted.content) == (204, b"")
    for response in (
        await http.get(f"{PATH}/1"),
        await http.put(f"{PATH}/1", json=PULSE),
        await http.delete(f"{PATH}/1"),
        await http.get(f"{PATH}/1/runs"),
    ):
        problem(response, 404, "not-found")


def changed(base: dict[str, Any], part: str, **values: Any) -> dict[str, Any]:
    return {**base, part: {**base[part], **values}}


CONDITION = PULSE["skip_if"][0]


@pytest.mark.parametrize(
    ("body", "name"),
    [
        ({**PULSE, "mode": "cron"}, ""),
        ({**PULSE, "name": ""}, "pulse.name"),
        ({**PULSE, "extra": 1}, "pulse.extra"),
        ({**PULSE, "trigger": WINDOW["trigger"]}, "pulse.trigger.at"),
        (changed(PULSE, "trigger", at="24:00"), "pulse.trigger.at"),
        (changed(PULSE, "trigger", at="7:00"), "pulse.trigger.at"),
        (changed(PULSE, "trigger", days=[]), "pulse.trigger.days"),
        (changed(PULSE, "trigger", days=["mon", "mon"]), "pulse.trigger.days"),
        (changed(PULSE, "trigger", days=["monday"]), "pulse.trigger.days.0"),
        (changed(PULSE, "action", duration_s=0), "pulse.action.duration_s"),
        (changed(PULSE, "action", duration_s=601), "pulse.action.duration_s"),
        (changed(PULSE, "action", level=1001), "pulse.action.level"),
        (changed(PULSE, "action", level=1.5), "pulse.action.level"),
        (changed(PULSE, "action", target="Bad Device"), "action.target"),
        (changed(PULSE, "action", actuator="Bad Name"), "action.actuator"),
        ({**PULSE, "skip_if": [{**CONDITION, "op": "=="}]}, "pulse.skip_if.0.op"),
        ({**PULSE, "skip_if": [CONDITION] * 5}, "pulse.skip_if"),
        (changed(WINDOW, "trigger", end="12:01"), "window.trigger"),
        (changed(WINDOW, "trigger", start="22:00", end="06:00"), "window.trigger"),
        (changed(WINDOW, "action", duration_s=20), "window.action.duration_s"),
    ],
)
async def test_validation(http: httpx.AsyncClient, body: dict[str, Any], name: str) -> None:
    for response in (await http.post(PATH, json=body), await http.put(f"{PATH}/1", json=body)):
        errors = problem(response, 422, "validation-error")["errors"]
        assert name in [e["name"] for e in errors]
    assert (await http.get(PATH)).json()["items"] == []


async def test_up_to_four_conditions(http: httpx.AsyncClient) -> None:
    conditions = [{**CONDITION, "value": v} for v in (50, 60, 70, 80)]
    created = await http.post(PATH, json={**PULSE, "skip_if": conditions})
    assert created.status_code == 201
    assert (await http.get(f"{PATH}/1")).json()["skip_if"] == conditions


async def test_duration_limits_are_accepted(http: httpx.AsyncClient) -> None:
    for seconds in (1, 600):
        body = changed(PULSE, "action", duration_s=seconds)
        assert (await http.post(PATH, json=body)).status_code == 201


async def test_roles(http: httpx.AsyncClient) -> None:
    await http.post(PATH, json=PULSE)
    changes = [("POST", PATH, PULSE), ("PUT", f"{PATH}/1", PULSE), ("DELETE", f"{PATH}/1", None)]
    reads = [PATH, f"{PATH}/1", f"{PATH}/1/runs"]
    for method, path, body in changes:
        refused = await http.request(method, path, json=body, headers=bearer("viewer"))
        problem(refused, 403, "forbidden")
    for path in reads:
        assert (await http.get(path, headers=bearer("viewer"))).status_code == 200
    del http.headers["Authorization"]
    for method, path, body in [*changes, *(("GET", p, None) for p in reads)]:
        problem(await http.request(method, path, json=body), 401, "unauthorized")


async def test_stopping(http: httpx.AsyncClient, container: Container) -> None:
    await http.post(PATH, json=PULSE)
    container.tracker.close()
    for response in (
        await http.post(PATH, json=PULSE),
        await http.put(f"{PATH}/1", json=PULSE),
        await http.delete(f"{PATH}/1"),
    ):
        problem(response, 503, "service-unavailable")


async def test_runs(http: httpx.AsyncClient, gateway: Gateway, link: FakeLink) -> None:
    await gateway.online()
    await http.post(PATH, json=WINDOW)
    await gateway.advance(60)
    request_id = schedule_request_id(1, at(60))
    await gateway.ack(request_id, "rejected", "lower_priority")
    assert (await http.get(f"{PATH}/1")).json()["running_until"] == format_ts(at(180))
    await gateway.advance(20)
    await gateway.ack(schedule_request_id(1, at(80)), "done")
    await gateway.advance(20)
    await gateway.ack(schedule_request_id(1, at(100)), "rejected", "lower_priority")

    run = {
        "id": 1,
        "schedule_id": 1,
        "planned_at": format_ts(at(60)),
        "result": "rejected",
        "detail": "lower_priority",
        "request_id": request_id,
        "action": WINDOW["action"],
        "ends_at": format_ts(at(180)),
        "ended_at": None,
        "renewals": 2,
        "renewals_failed": 1,
    }
    body = (await http.get(f"{PATH}/1/runs")).json()
    assert body == {"items": [run], "next_cursor": None}
    request = (await http.get(f"/api/v1/requests/{request_id}")).json()
    assert (request["origin"], request["created_by"]) == ("schedule", "schedule:1")
    assert (request["schedule_id"], request["planned_at"]) == (1, format_ts(at(60)))

    assert (await http.delete(f"{PATH}/1")).status_code == 204  # その場で止める
    await gateway.advance()
    assert link.requests()[-1]["op"] == "release"
    (kept,) = (await http.get(f"{PATH}/1/runs")).json()["items"]  # 履歴は残る
    assert kept == {**run, "ended_at": format_ts(at(100))}


async def test_runs_are_paged(http: httpx.AsyncClient, gateway: Gateway) -> None:
    await http.post(PATH, json=PULSE)
    await gateway.advance(5 * 86400)
    seen: list[str] = []
    query = {"limit": "2"}
    while True:
        page = (await http.get(f"{PATH}/1/runs", params=query)).json()
        seen += [r["planned_at"] for r in page["items"]]
        assert {(r["result"], r["detail"]) for r in page["items"]} == {("skipped", "missed")}
        if page["next_cursor"] is None:
            break
        query["cursor"] = page["next_cursor"]
    assert seen == [format_ts(at(60 + 86400 * d)) for d in reversed(range(5))]
    problem(await http.get(f"{PATH}/1/runs", params={"cursor": "x"}), 422, "validation-error")


async def test_held_output_does_not_stop_a_schedule(
    http: httpx.AsyncClient, gateway: Gateway, link: FakeLink
) -> None:
    """OQ-14 の 409 は手動だけ。スケジュールの要求は送り、優先度は作品03が決める。"""
    hold = {"target": CPP, "actuator": "pump", "level": 500, "until": format_ts(at(900))}
    assert (await http.post("/api/v1/holds", json=hold)).status_code == 201
    await http.post(PATH, json=PULSE)
    await gateway.advance(60)
    assert "schedule" in [r["kind"] for r in link.requests()]
