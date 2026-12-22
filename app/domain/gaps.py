"""Open care gaps: the snapshot list minus gaps closed by later claims."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from app.domain.types import MEASURE_CODES


def open_gaps(
    snapshot_gaps: Iterable[str],
    snapshot_event_time: Optional[str],
    claims: Iterable[Dict[str, Any]],
) -> List[str]:
    """Return the gaps still open.

    A gap listed by the snapshot is closed by a ``closes_gap`` claim for the same measure
    code whose ``service_date`` is on or after the snapshot date. Informational claims and
    non-measure codes never change gaps. The result does not depend on load order. A newer
    snapshot that still lists a gap reopens it.

    Args:
        snapshot_gaps: Gap codes from the snapshot.
        snapshot_event_time: UTC ISO time of the snapshot (only the date part is used).
        claims: Claim rows with ``code``, ``service_date`` and ``note``.
    """
    if not snapshot_event_time:
        return []
    snapshot_date = snapshot_event_time[:10]
    closed = {
        claim["code"]
        for claim in claims
        if claim.get("note") == "closes_gap"
        and claim.get("code") in MEASURE_CODES
        and str(claim.get("service_date", "")) >= snapshot_date
    }
    return sorted(code for code in set(snapshot_gaps) if code not in closed)
