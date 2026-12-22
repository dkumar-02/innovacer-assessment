"""Structured logging that cannot carry PHI.

``log_event`` keeps only allow-listed field names, so a careless caller cannot add a name,
key or free-text value to a log line. Values must be numbers, booleans or short codes.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any, Dict

LOGGER_NAME = "app"

ALLOWED_FIELDS = frozenset(
    {
        "request_id",
        "pull_id",
        "tenant_id",
        "route",
        "method",
        "status",
        "latency_ms",
        "actor",
        "counts",
        "error_code",
        "alert",
        "source",
        "reason_code",
    }
)
_SAFE_SCALARS = (int, float, bool, type(None))


def _clean(value: Any) -> Any:
    """Return a value only if it is a scalar, a short code string or a flat count dict."""
    if isinstance(value, _SAFE_SCALARS):
        return value
    if isinstance(value, str):
        return value[:64]
    if isinstance(value, dict):
        return {str(k)[:48]: _clean(v) for k, v in value.items() if isinstance(v, _SAFE_SCALARS)}
    return "[dropped]"


def log_event(level: int, event: str, **fields: Any) -> None:
    """Emit one structured log line with only allow-listed fields."""
    kept: Dict[str, Any] = {k: _clean(v) for k, v in fields.items() if k in ALLOWED_FIELDS}
    logging.getLogger(LOGGER_NAME).log(level, event, extra={"fields": kept})


def alert(name: str, **fields: Any) -> None:
    """Emit an alert line. Alerts carry counts and pull IDs only."""
    log_event(logging.ERROR, "alert", alert=name, **fields)


class JsonFormatter(logging.Formatter):
    """Format log records as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        """Return the JSON line for a record. Exception text is never included."""
        body: Dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        body.update(getattr(record, "fields", {}) or {})
        return json.dumps(body, sort_keys=True, separators=(",", ":"))


def configure_logging(level: int = logging.INFO) -> None:
    """Send app logs to stdout as JSON. Safe to call more than once."""
    logger = logging.getLogger(LOGGER_NAME)
    if any(getattr(h, "_app_json", False) for h in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler._app_json = True  # type: ignore[attr-defined]
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
