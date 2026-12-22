"""Measure member lookup latency at 20,000 synthetic records.

Usage: ``python -m scripts.bench_lookup [members] [requests]``. Uses synthetic data only and a
temporary database. Each lookup includes authentication, the query and the audit-row write.
"""

from __future__ import annotations

import random
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient

from app.clock import utc_now
from app.config import ApiKey, Settings
from app.ingest.loader import run_members_pull
from app.main import create_app
from app.store.sqlite import SqliteMemberStore

RISKS = ["Low", "Moderate", "High", "Very High"]
GAPS = ["GSD", "BCS-E", "COL-E"]


def synthetic_page(page: int, size: int, start: int) -> Dict[str, Any]:
    """Build one synthetic page shaped like the source export."""
    rows = []
    for i in range(start, start + size):
        rows.append({
            "member_key": f"SYN-M-{i:06d}", "first_name": f"First{i}", "last_name": f"Last{i}",
            "sex": "F", "birth_year": 1940 + i % 50, "preferred_language": "en",
            "phone": f"(585) 555-{i % 10000:04d}", "care_manager": f"Manager {i % 13}",
            "risk_level": RISKS[i % 4], "open_gaps": GAPS[: 1 + i % 3],
            "last_contact_at": "2026-10-01T10:00:00Z", "last_contact_outcome": "voicemail",
            "contact_prefs": {"phone": True, "sms": False, "do_not_contact": i % 17 == 0},
            "enrollment_status": "active",
        })
    return {"snapshot_date": "2026-12-10", "page": page, "page_size": size,
            "total_pages": 0, "data": rows}


def main(total: int = 20_000, requests: int = 2_000) -> None:
    """Load ``total`` synthetic members, then time ``requests`` random lookups."""
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(
            db_path=str(Path(tmp) / "bench.db"),
            api_keys={"k": ApiKey("cascadia", "reader", "bench")},
        )
        store = SqliteMemberStore(settings.db_path)
        store.init_schema()
        pages = [synthetic_page(n + 1, 100, n * 100) for n in range(total // 100)]
        for page in pages:
            page["total_pages"] = len(pages)
        started = time.perf_counter()
        result = run_members_pull(store, settings, "cascadia", pages, utc_now())
        print(f"loaded {store.count_members('cascadia')} members "
              f"({result.status}) in {time.perf_counter() - started:.1f}s")
        client = TestClient(create_app(settings, store=store))
        headers = {"Authorization": "Bearer k"}
        timings: List[float] = []
        for _ in range(requests):
            key = f"SYN-M-{random.randrange(total):06d}"
            begin = time.perf_counter()
            response = client.get(f"/v1/members/{key}", headers=headers)
            timings.append((time.perf_counter() - begin) * 1000)
            assert response.status_code == 200
        timings.sort()
        pick = lambda q: timings[min(len(timings) - 1, int(len(timings) * q))]  # noqa: E731
        print(f"lookups={requests} p50={pick(0.50):.1f}ms p95={pick(0.95):.1f}ms "
              f"p99={pick(0.99):.1f}ms mean={statistics.mean(timings):.1f}ms")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 20_000,
         int(sys.argv[2]) if len(sys.argv) > 2 else 2_000)
