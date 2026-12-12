"""テンプレートの共通部分：Jinja2 の環境、時刻の表示、静的ファイルの置き場所。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

from fastapi import Request
from fastapi.responses import Response
from fastapi.templating import Jinja2Templates

from envmgr.lifecycle import Container
from envmgr.web import texts
from envmgr.web.auth import container_of

__all__ = ["STATIC_DIR", "local_time", "render"]

_HERE: Final = Path(__file__).resolve().parent
STATIC_DIR: Final = _HERE / "static"

_templates = Jinja2Templates(directory=_HERE / "templates")


def local_time(value: datetime | None, container: Container) -> str:
    """表示用の時刻（設定のタイムゾーン、既定は Asia/Tokyo）。"""
    if value is None:
        return "なし"
    return value.astimezone(container.settings.tzinfo).strftime("%Y-%m-%d %H:%M:%S")


def _duration(value: timedelta) -> str:
    seconds = max(0, round(value.total_seconds()))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}時間{minutes}分"
    return f"{minutes}分{seconds}秒" if minutes else f"{seconds}秒"


def _raw_json(value: object) -> str:
    return "" if value is None else json.dumps(value, ensure_ascii=False)


_templates.env.filters.update(duration=_duration, raw_json=_raw_json)
_templates.env.globals.update(texts=texts)


def render(
    request: Request,
    name: str,
    *,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
    **context: Any,
) -> Response:
    container = container_of(request)
    context.setdefault("now", container.clock.now())
    context["local"] = lambda value: local_time(value, container)
    response = _templates.TemplateResponse(
        request, name, context, status_code=status_code, headers=headers
    )
    response.headers["Cache-Control"] = "no-store"
    return response
