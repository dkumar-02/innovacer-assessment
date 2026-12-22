"""Command line loader: ``python -m app.ingest``. Prints counts only."""

from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from app.config import load_settings
from app.ingest.loader import run_load, table_counts
from app.obs import configure_logging
from app.store.sqlite import SqliteMemberStore


def main(argv: Optional[List[str]] = None) -> int:
    """Run one load and print a summary. Exit code 1 if any pull is not complete."""
    parser = argparse.ArgumentParser(description="Load the exported files into the store.")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--tenant", default=None)
    parser.add_argument("--db", default=None)
    args = parser.parse_args(argv)

    settings = load_settings()
    store = SqliteMemberStore(args.db or settings.db_path)
    store.init_schema()
    configure_logging()
    tenant = args.tenant or settings.tenant_id
    before = table_counts(store, tenant)
    results = run_load(store, settings, data_dir=args.data_dir, tenant_id=tenant)
    summary = {
        "before": before,
        "after": table_counts(store, tenant),
        "pulls": [
            {"source": r.source, "status": r.status, "reason_code": r.reason_code,
             "counts": r.counts}
            for r in results
        ],
    }
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if all(r.status == "complete" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
