"""Tiny Prometheus-style metrics. Labels are route templates and status codes only."""

from __future__ import annotations

import threading
from typing import Dict, Mapping, Tuple


class Metrics:
    """Thread-safe request counters and latency sums."""

    def __init__(self) -> None:
        """Create empty counters."""
        self._lock = threading.Lock()
        self._requests: Dict[Tuple[str, str, int], int] = {}
        self._latency_sum: Dict[str, float] = {}
        self._latency_count: Dict[str, int] = {}

    def observe(self, route: str, method: str, status: int, seconds: float) -> None:
        """Record one finished request."""
        with self._lock:
            key = (route, method, status)
            self._requests[key] = self._requests.get(key, 0) + 1
            self._latency_sum[route] = self._latency_sum.get(route, 0.0) + seconds
            self._latency_count[route] = self._latency_count.get(route, 0) + 1

    def render(self, gauges: Mapping[str, int]) -> str:
        """Return the Prometheus text format, including database gauges."""
        lines = ["# TYPE http_requests_total counter"]
        with self._lock:
            for (route, method, status), count in sorted(self._requests.items()):
                lines.append(
                    f'http_requests_total{{route="{route}",method="{method}",status="{status}"}} {count}'
                )
            lines.append("# TYPE http_request_seconds_sum counter")
            for route, total in sorted(self._latency_sum.items()):
                lines.append(f'http_request_seconds_sum{{route="{route}"}} {total:.6f}')
            lines.append("# TYPE http_request_seconds_count counter")
            for route, count in sorted(self._latency_count.items()):
                lines.append(f'http_request_seconds_count{{route="{route}"}} {count}')
        for name, value in sorted(gauges.items()):
            lines.append(f"# TYPE {name} gauge")
            lines.append(f"{name} {value}")
        return "\n".join(lines) + "\n"
