"""Error type and handlers. Error bodies never echo request input."""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.obs import log_event

_STATUS_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    503: "unavailable",
}


class ApiError(Exception):
    """An expected error with a fixed code."""

    def __init__(self, status_code: int, error_code: str) -> None:
        """Create the error."""
        super().__init__(error_code)
        self.status_code = status_code
        self.error_code = error_code


def request_id_of(request: Request) -> str:
    """Return the request id set by the middleware, or an empty string."""
    return getattr(request.state, "request_id", "")


def error_response(request: Request, status: int, code: str, **extra: Any) -> JSONResponse:
    """Build the standard error body."""
    body: Dict[str, Any] = {"error_code": code, "request_id": request_id_of(request)}
    body.update(extra)
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(body, status_code=status, headers=headers)


def _field_names(exc: RequestValidationError) -> List[str]:
    """Return the names of invalid fields without their values."""
    names = []
    for item in exc.errors():
        loc = ".".join(str(part) for part in item.get("loc", ()) if part not in ("body", "query"))
        names.append(loc or "request")
    return sorted(set(names))


def install_error_handlers(app: FastAPI) -> None:
    """Register handlers that return codes only."""

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return error_response(request, exc.status_code, exc.error_code)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(request, 422, "validation_error", fields=_field_names(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, "error")
        return error_response(request, exc.status_code, code)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log_event(logging.ERROR, "unhandled_error", request_id=request_id_of(request),
                  error_code=type(exc).__name__)
        return error_response(request, 500, "internal_error")
