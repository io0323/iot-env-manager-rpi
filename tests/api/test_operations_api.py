"""操作 API（/api/v1、詳細設計 第6章・第8章）：要求・出力・保持・承認の正常系と誤り。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from iotspec.clock import format_ts

from envmgr.lifecycle import Container
from tests.api.conftest import Gateway, bearer
from tests.api.test_reference_api import problem
from tests.helpers import FakeLink
from tests.records import at

FAN = {
    "target": "mcu-cpp-01",
    "op": "set_actuator",
    "args": {"id": "fan_main", "level": 300},
    "lease_s": 20,
}
HOLD = {"target": "mcu-cpp-01", "actuator": "pump", "level": 500, "until": format_ts(at(900))}
OPERATOR = bearer("operator")


@pytest.fixture
def http(client: httpx.AsyncClient) -> httpx.AsyncClient:
    client.headers.update(OPERATOR)
    return client


async def test_request_lifecycle(http: httpx.AsyncClient, gateway: Gateway) -> None:
    created = await http.post("/api/v1/requests", json=FAN)
    assert created.status_code == 202
    body = created.json()
    assert body["status"] == "pending"
    assert created.headers["Location"] == f"/api/v1/requests/{body['request_id']}"
    await gateway.advance()
    await gateway.ack(body["request_id"], "accepted")
    await gateway.advance(1)
    await gateway.ack(body["request_id"], "done")

    found = (await http.get(created.headers["Location"])).json()
    assert found == {
        "request_id": body["request_id"],
        "origin": "manual",
        "kind": "manual",
        **FAN,
        "hold_id": None,
        "schedule_id": None,
        "planned_at": None,
        "status": "done",
        "reason": None,
        "detail": None,
        "cmd_id": "01JD3R0A000000000000000000",
        "attempts": 1,
        "created_at": format_ts(at(0)),
        "first_sent_at": format_ts(at(0)),
        "last_sent_at": format_ts(at(0)),
        "accepted_at": format_ts(at(0)),
        "finished_at": format_ts(at(1)),
        "late_status": None,
        "limited": None,
        "applied": None,
        "created_by": "token:operator",
    }
    problem(await http.get("/api/v1/requests/none"), 404, "not-found")


async def test_limited_result(http: httpx.AsyncClient, gateway: Gateway) -> None:
    """done の limited・applied を、1件と一覧の両方で返す（v0.2.9 #67）。"""
    location = (await http.post("/api/v1/requests", json=FAN)).headers["Location"]
    await gateway.advance()
    limits: dict[str, Any] = {"limited": True, "applied": {"level": 200}}
    await gateway.ack(location.rsplit("/", 1)[1], "done", **limits)
    (item,) = (await http.get("/api/v1/requests")).json()["items"]
    for found in (item, (await http.get(location)).json()):
        assert found["status"] == "done"
        assert {key: found[key] for key in limits} == limits


async def test_late_result(http: httpx.AsyncClient, gateway: Gateway) -> None:
    location = (await http.post("/api/v1/requests", json=FAN)).headers["Location"]
    await gateway.advance()
    await gateway.advance(20)
    await gateway.ack(location.rsplit("/", 1)[1], "done")
    found = (await http.get(location)).json()
    assert (found["status"], found["detail"], found["late_status"]) == (
        "failed",
        "no_response",
        "done",
    )


async def test_request_is_202_even_if_it_cannot_be_sent(
    http: httpx.AsyncClient, link: FakeLink
) -> None:
    link.connected = False
    created = await http.post("/api/v1/requests", json=FAN)
    assert (created.status_code, created.json()["status"]) == (202, "failed")
    found = (await http.get(created.headers["Location"])).json()
    assert (found["reason"], found["detail"]) == ("gateway_timeout", "mqtt_disconnected")


@pytest.mark.parametrize(
    ("change", "name"),
    [
        ({"args": {"id": "fan_main"}}, "args"),
        ({"args": {"id": "fan_main", "level": 1001}}, "args.level"),
        ({"args": {"id": "fan_main", "level": 1.5}}, "args.level"),
        ({"lease_s": 0}, "lease_s"),
        ({"lease_s": "20"}, "lease_s"),
        ({"op": "fly"}, "op"),
        ({"target": "Bad Device"}, "target"),
        ({"extra": 1}, "extra"),
    ],
)
async def test_request_validation(
    http: httpx.AsyncClient, link: FakeLink, change: dict[str, Any], name: str
) -> None:
    body = problem(
        await http.post("/api/v1/requests", json={**FAN, **change}), 422, "validation-error"
    )
    assert name in [e["name"] for e in body["errors"]]
    assert (await http.get("/api/v1/requests")).json()["items"] == []
    assert link.published == []


async def test_lists_are_paged(
    http: httpx.AsyncClient, gateway: Gateway, container: Container
) -> None:
    ids = []
    for _ in range(5):
        ids.append((await http.post("/api/v1/requests", json=FAN)).json()["request_id"])
        gateway.clock.advance(1)
    for actuator in ("a", "b", "c"):
        assert (
            await http.post("/api/v1/holds", json={**HOLD, "actuator": actuator})
        ).status_code == 201

    async def walk(path: str, key: str) -> list[Any]:
        seen, cursor = [], None
        while True:
            query = {"limit": "2"} | ({} if cursor is None else {"cursor": cursor})
            page = (await http.get(path, params=query)).json()
            assert len(page["items"]) <= 2
            seen += [item[key] for item in page["items"]]
            cursor = page["next_cursor"]
            if cursor is None:
                return seen

    requests = await walk("/api/v1/requests", "request_id")
    assert requests[3:] == ids[::-1] and len(set(requests)) == 8
    assert await walk("/api/v1/holds", "id") == [3, 2, 1]
    for path in ("/api/v1/requests", "/api/v1/holds"):
        problem(await http.get(path, params={"cursor": "だめ"}), 422, "validation-error")


async def test_hold_start_list_release(http: httpx.AsyncClient, gateway: Gateway) -> None:
    await gateway.online()
    await gateway.output("pump", 500, "manual")
    created = await http.post("/api/v1/holds", json=HOLD)
    assert created.status_code == 201
    hold = created.json()
    request_id = hold.pop("request_id")
    assert hold == {
        "id": 1,
        **HOLD,
        "lease_s": 60,
        "started_at": format_ts(at(0)),
        "status": "active",
        "end_reason": None,
        "ended_at": None,
        "created_by": "token:operator",
    }
    assert created.headers["Location"] == "/api/v1/holds/1"
    assert (await http.get("/api/v1/holds/1")).json() == hold
    first = (await http.get(f"/api/v1/requests/{request_id}")).json()
    assert (first["origin"], first["hold_id"], first["lease_s"]) == ("hold", 1, 60)

    items = (await http.get("/api/v1/actuators")).json()["items"]
    assert [(i["device_id"], i["actuator"]) for i in items] == [
        ("mcu-cpp-01", "fan_main"),
        ("mcu-cpp-01", "pump"),
    ]
    assert items[0]["hold"] is None and items[0]["level"] is None
    assert items[1] == {
        "device_id": "mcu-cpp-01",
        "actuator": "pump",
        "device_status": "online",
        "level": 500,
        "owner": "manual",
        "ts": format_ts(at(0)),
        "min": 0,
        "max": 1000,
        "max_on_s": 30,
        "hold": hold,
    }

    await gateway.advance(20)
    released = await http.delete("/api/v1/holds/1")
    assert released.status_code == 202
    await gateway.advance()
    release = (await http.get(released.headers["Location"])).json()
    assert (release["op"], release["args"], release["origin"]) == (
        "release",
        {"id": "pump"},
        "hold",
    )
    ended = (await http.get("/api/v1/holds", params={"status": "ended"})).json()["items"]
    assert [(h["end_reason"], h["ended_at"]) for h in ended] == [("released", format_ts(at(20)))]
    assert (await http.get("/api/v1/holds", params={"status": "active"})).json()["items"] == []
    problem(await http.delete("/api/v1/holds/1"), 409, "conflict")
    problem(await http.delete("/api/v1/holds/99"), 404, "not-found")
    problem(await http.get("/api/v1/holds/99"), 404, "not-found")


async def test_held_output_refuses_manual_requests(
    http: httpx.AsyncClient, gateway: Gateway
) -> None:
    """OQ-14：保持中の出力への set_actuator・release は 409。ほかの出力・操作は送れる。"""
    assert (await http.post("/api/v1/holds", json=HOLD)).status_code == 201
    pump: dict[str, Any] = {**FAN, "args": {"id": "pump", "level": 10}}
    release: dict[str, Any] = {"target": "mcu-cpp-01", "op": "release", "args": {"id": "pump"}}
    for body in (pump, release):
        refused = problem(await http.post("/api/v1/requests", json=body), 409, "hold-active")
        assert "DELETE /api/v1/holds/1" in refused["detail"]
    bad = {**pump, "args": {"id": "pump", "level": 1001}}
    problem(await http.post("/api/v1/requests", json=bad), 422, "validation-error")
    mode = {"target": "mcu-cpp-01", "op": "set_mode", "args": {"mode": "auto"}}
    others: list[dict[str, Any]] = [FAN, {**pump, "target": "mcu-c-01"}, mode]
    for body in others:
        assert (await http.post("/api/v1/requests", json=body)).status_code == 202
    again = await http.post("/api/v1/holds", json={**HOLD, "level": 900})  # 新しい保持は置き換え
    assert again.status_code == 201
    await gateway.settle()  # 前の保持の終わりは、応答のあとで記録される
    assert (await http.get("/api/v1/holds/1")).json()["end_reason"] == "superseded"
    await http.delete("/api/v1/holds/2")
    assert (await http.post("/api/v1/requests", json=pump)).status_code == 202


async def test_hold_that_cannot_start(http: httpx.AsyncClient, link: FakeLink) -> None:
    link.connected = False
    body = (await http.post("/api/v1/holds", json=HOLD)).json()
    assert (body["status"], body["end_reason"]) == ("ended", "failed")


@pytest.mark.parametrize(
    ("change", "name"),
    [
        ({"until": format_ts(at(0))}, "until"),
        ({"until": format_ts(at(24 * 3600 + 1))}, "until"),
        ({"until": "2026-12-12T15:00:00"}, "until"),
        ({"level": 1001}, "args.level"),
        ({"actuator": "Bad Name"}, "args.id"),
    ],
)
async def test_hold_validation(http: httpx.AsyncClient, change: dict[str, Any], name: str) -> None:
    body = problem(
        await http.post("/api/v1/holds", json={**HOLD, **change}), 422, "validation-error"
    )
    assert [e["name"] for e in body["errors"]] == [name]
    assert (await http.get("/api/v1/holds")).json()["items"] == []


async def test_approve_normal_only_in_emergency(http: httpx.AsyncClient, gateway: Gateway) -> None:
    path = "/api/v1/system/approve-normal"
    problem(await http.post(path), 409, "conflict")  # gw-01 の state を受けていない
    await gateway.online("ALERT")
    problem(await http.post(path), 409, "conflict")
    await gateway.online("EMERGENCY")
    accepted = await http.post(path)
    assert accepted.status_code == 202
    await gateway.advance()
    (payload,) = gateway.link.requests()
    assert payload == {
        "request_id": accepted.json()["request_id"],
        "kind": "manual",
        "target": "gw-01",
        "op": "set_mode",
        "args": {"mode": "NORMAL"},
    }
    found = (await http.get(accepted.headers["Location"])).json()
    assert found["origin"] == "approval"


async def test_stopping_refuses_changes(http: httpx.AsyncClient, container: Container) -> None:
    assert (await http.post("/api/v1/holds", json=HOLD)).status_code == 201
    container.tracker.close()
    for method, path, body in (
        ("POST", "/api/v1/requests", FAN),
        ("POST", "/api/v1/holds", HOLD),
        ("DELETE", "/api/v1/holds/1", None),
    ):
        problem(await http.request(method, path, json=body), 503, "service-unavailable")


CHANGES = [
    ("POST", "/api/v1/requests"),
    ("POST", "/api/v1/holds"),
    ("DELETE", "/api/v1/holds/1"),
    ("POST", "/api/v1/system/approve-normal"),
]
READS = [
    ("GET", "/api/v1/requests"),
    ("GET", "/api/v1/requests/x"),
    ("GET", "/api/v1/actuators"),
    ("GET", "/api/v1/holds"),
    ("GET", "/api/v1/holds/1"),
]


@pytest.mark.parametrize(("method", "path"), [*CHANGES, *READS])
async def test_authentication_is_required(
    anonymous: httpx.AsyncClient, method: str, path: str
) -> None:
    problem(await anonymous.request(method, path), 401, "unauthorized")


@pytest.mark.parametrize(("method", "path"), CHANGES)
async def test_changes_need_operator(client: httpx.AsyncClient, method: str, path: str) -> None:
    problem(await client.request(method, path), 403, "forbidden")


@pytest.mark.parametrize(("method", "path"), READS)
async def test_viewer_can_read(client: httpx.AsyncClient, method: str, path: str) -> None:
    assert (await client.request(method, path)).status_code in (200, 404)
