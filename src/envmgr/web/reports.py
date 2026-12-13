"""保存したレポートの配信（画面と API で共通）。"""

from __future__ import annotations

from fastapi.responses import HTMLResponse

from envmgr.lifecycle import Container
from envmgr.web.problems import ProblemError

__all__ = ["report_response"]


async def report_response(container: Container, report_id: int) -> HTMLResponse:
    record = await container.repository.report(report_id)
    if record is None:
        raise ProblemError(404, "そのレポートはない")
    html = await container.reports.html(record)
    if html is None:
        raise ProblemError(404, "レポートのファイルがない")
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})
