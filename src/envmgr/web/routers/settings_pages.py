"""設定の画面（/settings、詳細設計 第8章、admin）：通知の送り先、しきい値、API トークン。

通知の送り先としきい値は表示だけで、変えるには環境変数・YAML を直して起動し直す。
秘密（Webhook の URL、SMTP のパスワード、トークンのハッシュ）は出さない。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response

from envmgr.constants import USER_NAME_MAX
from envmgr.domain.access import ROLES, Role
from envmgr.lifecycle import Container
from envmgr.web.auth import PageUser, require_page_role
from envmgr.web.cursor import RowId
from envmgr.web.routers.partials import ContainerDep, form_error
from envmgr.web.views import render

__all__ = ["router"]

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)

AdminPage = Annotated[PageUser, Depends(require_page_role("admin"))]
Destination = Literal["discord", "email"]


async def _tokens(container: Container) -> dict[str, Any]:
    return {"tokens": await container.repository.tokens()}


@router.get("/settings")
async def settings(request: Request, container: ContainerDep, user: AdminPage) -> Response:
    enabled = container.notifier.channels
    return render(
        request,
        "settings.html",
        user=user,
        page="settings",
        destinations=[(c, c in enabled) for c in ("discord", "email")],
        thresholds=sorted(container.thresholds.items()),
        thresholds_file=container.settings.thresholds_file,
        roles=ROLES,
        name_max=USER_NAME_MAX,
        **await _tokens(container),
    )


@router.post("/partials/settings/notifications/{channel}/test")
async def send_test(
    request: Request, container: ContainerDep, _: AdminPage, channel: Destination
) -> Response:
    if channel not in container.notifier.channels:
        return form_error(request, "この送り先は設定されていません", 409)
    container.notifier.send_test(channel)
    return render(request, "partials/test_sent.html", channel=channel)


@router.post("/partials/settings/tokens")
async def issue_token(
    request: Request,
    container: ContainerDep,
    user: AdminPage,
    role: Annotated[Role, Form()],
    name: Annotated[str, Form(max_length=USER_NAME_MAX)] = "",
) -> Response:
    """発行する。平文はこの応答にだけ入れる。"""
    if not name.strip():
        return form_error(request, "名前を入れてください")
    token = await container.accounts.issue_token(name.strip(), role, user.identity)
    return render(request, "partials/tokens.html", issued=token, **await _tokens(container))


@router.post("/partials/settings/tokens/{token_id}/revoke")
async def revoke_token(
    request: Request, container: ContainerDep, user: AdminPage, token_id: RowId
) -> Response:
    """失効させる。もうなければ何もしない。"""
    await container.accounts.revoke_token(token_id, user.identity)
    return render(request, "partials/tokens.html", issued=None, **await _tokens(container))
