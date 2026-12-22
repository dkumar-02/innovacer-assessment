"""Application factory."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime
from typing import Callable, Optional

from fastapi import FastAPI, Request

from app.api.admin import router as admin_router
from app.api.errors import error_response, install_error_handlers
from app.api.exports import router as exports_router
from app.api.routes import router
from app.clock import utc_now
from app.config import Settings, load_settings
from app.ingest.loader import seed_if_empty
from app.metrics import Metrics
from app.obs import configure_logging, log_event
from app.store.base import MemberStore
from app.store.sqlite import SqliteMemberStore


def create_app(
    settings: Optional[Settings] = None,
    *,
    store: Optional[MemberStore] = None,
    clock: Callable[[], datetime] = utc_now,
    configure_logs: Optional[bool] = None,
) -> FastAPI:
    """Build the FastAPI application.

    Args:
        settings: Settings. Read from the environment when omitted.
        store: A ``MemberStore``. A SQLite store at ``settings.db_path`` when omitted.
        clock: Time source, replaceable in tests.
        configure_logs: Install the JSON log handler. Defaults to True only when settings
            come from the environment (the deployed case).

    Returns:
        The configured application.
    """
    from_env = settings is None
    cfg = settings or load_settings()
    if configure_logs or (configure_logs is None and from_env):
        configure_logging()
    db = store or SqliteMemberStore(cfg.db_path)
    db.init_schema()
    if cfg.seed_on_start:
        seed_if_empty(db, cfg)

    app = FastAPI(title="Member Golden Record Service", docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.settings = cfg
    app.state.store = db
    app.state.clock = clock
    app.state.ingest_lock = threading.Lock()
    app.state.metrics = Metrics()
    install_error_handlers(app)

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        """Attach a request id, log the route template, never the real path."""
        request_id = uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001 - reported by class name only
            log_event(logging.ERROR, "unhandled_error", request_id=request_id,
                      error_code=type(exc).__name__)
            response = error_response(request, 500, "internal_error")
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("Cache-Control", "no-store")
        route = request.scope.get("route")
        template = getattr(route, "path", "unmatched")
        elapsed = time.perf_counter() - started
        app.state.metrics.observe(template, request.method, response.status_code, elapsed)
        principal = getattr(request.state, "principal", None)
        log_event(
            logging.INFO,
            "request",
            request_id=request_id,
            route=template,
            method=request.method,
            status=response.status_code,
            latency_ms=round(elapsed * 1000, 1),
            tenant_id=principal.tenant_id if principal else None,
            actor=principal.actor if principal else None,
        )
        return response

    app.include_router(router)
    app.include_router(admin_router)
    app.include_router(exports_router)
    return app
