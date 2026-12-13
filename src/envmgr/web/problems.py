"""エラーの応答：RFC 9457（application/problem+json）。type は /problems/{種類}（第8章）。"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

__all__ = ["PROBLEM_JSON", "ProblemError", "install"]

logger = logging.getLogger(__name__)

PROBLEM_JSON: Final = "application/problem+json"

_SLUGS: Final[Mapping[int, str]] = {
    401: "unauthorized",
    403: "forbidden",
    404: "not-found",
    405: "method-not-allowed",
    409: "conflict",
    422: "validation-error",
    500: "internal-error",
    503: "service-unavailable",
}


class ProblemError(HTTPException):
    """detail は人が読む理由、errors は項目ごとの誤り。slug は状態コードの既定でない種類。"""

    def __init__(
        self,
        status: int,
        detail: str,
        *,
        errors: list[dict[str, Any]] | None = None,
        headers: Mapping[str, str] | None = None,
        slug: str | None = None,
    ) -> None:
        super().__init__(status, detail, headers)
        self.errors = errors
        self.slug = slug


def _response(
    request: Request,
    status: int,
    detail: str | None,
    *,
    errors: list[dict[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
    slug: str | None = None,
) -> JSONResponse:
    title = HTTPStatus(status).phrase
    body: dict[str, Any] = {
        "type": f"/problems/{slug or _SLUGS.get(status, title.lower().replace(' ', '-'))}",
        "title": title,
        "status": status,
        "instance": request.url.path,
    }
    if detail and detail != title:
        body["detail"] = detail
    if errors:
        body["errors"] = errors
    return JSONResponse(body, status, headers=headers, media_type=PROBLEM_JSON)


def install(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException) -> JSONResponse:
        errors, slug = (exc.errors, exc.slug) if isinstance(exc, ProblemError) else (None, None)
        return _response(
            request, exc.status_code, exc.detail, errors=errors, headers=exc.headers, slug=slug
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"in": str(e["loc"][0]), "name": ".".join(map(str, e["loc"][1:])), "reason": e["msg"]}
            for e in exc.errors()
        ]
        return _response(request, 422, "入力に誤りがある", errors=errors)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.error("処理できなかった: %s %s", request.method, request.url.path, exc_info=exc)
        return _response(request, 500, None)
