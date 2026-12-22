"""Admin surface: aggregate status, a minimal HTML view, and metrics. Aggregates only."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from app.api.deps import Principal, get_settings, get_store, now_utc, require_admin
from app.api.views import freshness
from app.config import Settings
from app.domain.safety import block_reasons, is_contactable
from app.ingest.loader import table_counts
from app.store.base import MemberStore

router = APIRouter()

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Ingest status</title>
<style>body{font-family:sans-serif;margin:2rem;max-width:60rem}td,th{padding:.2rem .6rem;
text-align:left}table{border-collapse:collapse;margin-bottom:1rem}th{border-bottom:1px solid #999}
</style></head><body>
<h1>Ingest status</h1>
<p>Counts only. No member data is shown. The key stays in memory and is cleared after
15 minutes without activity or on reload.</p>
<input id="key" type="password" placeholder="admin key" autocomplete="off">
<button id="load">Show status</button> <button id="ingest">Reload bundled files</button>
<span id="msg"></span><div id="out"></div>
<script>
let key = null, timer = null;
const IDLE_MS = 15 * 60 * 1000;
const out = document.getElementById("out"), msg = document.getElementById("msg");
function clearAll() { key = null; out.replaceChildren(); msg.textContent = "Session expired."; }
function touch() { clearTimeout(timer); if (key) timer = setTimeout(clearAll, IDLE_MS); }
function table(title, obj) {
  const h = document.createElement("h3"); h.textContent = title; out.appendChild(h);
  const t = document.createElement("table");
  for (const [k, v] of Object.entries(obj)) {
    const r = t.insertRow(); r.insertCell().textContent = k;
    r.insertCell().textContent = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);
  }
  out.appendChild(t);
}
async function call(path, method) {
  const res = await fetch(path, {method, headers: {Authorization: "Bearer " + key}});
  if (!res.ok) { msg.textContent = "Request failed (" + res.status + ")"; return null; }
  msg.textContent = ""; return res.json();
}
async function show() {
  const data = await call("/admin/status", "GET"); if (!data) return;
  out.replaceChildren();
  table("Freshness", {last_synced_at: data.last_synced_at, stale: data.stale});
  table("Counts", data.counts); table("Not contactable, by reason", data.not_contactable_by_reason);
  table("Dead letters by code", data.dead_letters);
  data.recent_pulls.forEach((p, i) => table("Pull " + (i + 1), p));
}
document.getElementById("load").onclick = () => { key = document.getElementById("key").value;
  document.getElementById("key").value = ""; touch(); show(); };
document.getElementById("ingest").onclick = async () => { touch();
  if (key && await call("/admin/ingest", "POST")) show(); };
document.addEventListener("click", touch); document.addEventListener("keydown", touch);
</script></body></html>
"""


@router.get("/admin", response_class=HTMLResponse)
def admin_page() -> HTMLResponse:
    """Serve the status page shell. It contains no data and needs no key to load."""
    headers = {
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'"
        ),
        "Cache-Control": "no-store",
    }
    return HTMLResponse(_PAGE, headers=headers)


def build_status(
    store: MemberStore, tenant_id: str, last_synced_at: Any, stale: bool
) -> Dict[str, Any]:
    """Return aggregate counts for a tenant. Never any member value."""
    reasons: Counter = Counter()
    contactable = 0
    for member in store.list_members(tenant_id, limit=1_000_000):
        if is_contactable(member):
            contactable += 1
        else:
            reasons.update(block_reasons(member))
    pulls = store.recent_pulls(tenant_id, 10)
    counts = table_counts(store, tenant_id)
    counts["contactable_members"] = contactable
    counts["audit_rows"] = store.count_audit(tenant_id)
    counts["safety_conflicts_ignored_recent"] = sum(
        p["counts"].get("safety_conflicts_ignored", 0) for p in pulls
    )
    return {
        "tenant_id": tenant_id,
        "last_synced_at": last_synced_at,
        "stale": stale,
        "counts": counts,
        "not_contactable_by_reason": dict(sorted(reasons.items())),
        "dead_letters": store.dead_letter_counts(tenant_id),
        "recent_pulls": [
            {
                "pull_id": p["pull_id"],
                "source": p["source"],
                "status": p["status"],
                "reason_code": p["reason_code"],
                "started_at": p["started_at"],
                "finished_at": p["finished_at"],
                "counts": p["counts"],
            }
            for p in pulls
        ],
    }


@router.get("/admin/status")
def admin_status(
    principal: Principal = Depends(require_admin),
    store: MemberStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    now=Depends(now_utc),
) -> Dict[str, Any]:
    """Return ingest and safety statistics for the caller's tenant."""
    last, stale = freshness(store, principal.tenant_id, now, settings.stale_after_minutes)
    status = build_status(store, principal.tenant_id, last, stale)
    store.add_audit(principal.tenant_id, principal.actor, "admin_status", None, None, 200)
    return status


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(
    request: Request,
    principal: Principal = Depends(require_admin),
    store: MemberStore = Depends(get_store),
) -> PlainTextResponse:
    """Return Prometheus text. Requires the admin key. Labels hold no member data."""
    tenant = principal.tenant_id
    gauges = {
        "members_total": store.count_members(tenant),
        "claims_total": store.count_claims(tenant),
        "outcomes_total": store.count_outcomes(tenant),
        "dead_letters_total": sum(store.dead_letter_counts(tenant).values()),
    }
    return PlainTextResponse(request.app.state.metrics.render(gauges))
