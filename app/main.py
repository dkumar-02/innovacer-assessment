"""Application factory."""

from __future__ import annotations

from typing import Optional

from fastapi import FastAPI

from app.config import Settings, load_settings


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Build the FastAPI application.

    Args:
        settings: Optional settings. Read from the environment when omitted.

    Returns:
        The configured application.
    """
    cfg = settings or load_settings()
    app = FastAPI(title="Member Golden Record Service", docs_url=None, redoc_url=None)
    app.state.settings = cfg

    @app.get("/healthz")
    def healthz() -> dict:
        """Report that the process is alive. Returns no data."""
        return {"status": "ok"}

    return app
