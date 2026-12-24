"""Pipeline operations shared by the CLI and (later) the MCP server."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx

from kestrel.config import Workspace
from kestrel.filters import apply_filters, company_reason
from kestrel.http import RetryingClient
from kestrel.models import Stage
from kestrel.sources import SOURCES, board_name, fetch_watchlist, parse_board_ref
from kestrel.store import Store, row_to_posting


@dataclass
class DiscoverResult:
    per_board: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    new: int = 0
    updated: int = 0
    duplicate: int = 0
    closed: int = 0


def discover(ws: Workspace, store: Store, boards: list[str] | None = None) -> DiscoverResult:
    refs = boards or ws.watchlist
    report = fetch_watchlist(refs, caps=ws.board_caps)
    counts = store.upsert(report.jobs)
    result = DiscoverResult(per_board=report.per_board, errors=report.errors, **counts)

    for ref, n in report.per_board.items():
        source, slug = parse_board_ref(ref)
        store.record_board(source.name, slug, job_count=n)
    for ref, err in report.errors.items():
        try:
            source, slug = parse_board_ref(ref)
        except ValueError:
            continue
        store.record_board(source.name, slug, error=err)

    for ref in report.per_board:
        if name := board_name(ref):
            source, slug = parse_board_ref(ref)
            store.set_company_name(source.name, slug, name, "watchlist")

    # Only close jobs on boards that answered in full; a failed or capped fetch closes nothing.
    for ref in report.per_board:
        if ref in report.incomplete:
            continue
        source, slug = parse_board_ref(ref)
        seen = {j.id for j in report.jobs if j.source == source.name and j.company_slug == slug}
        result.closed += store.close_missing(source.name, slug, seen)
    store.update_signals()
    return result


def hydrate_shortlisted(ws: Workspace, store: Store, limit: int = 200) -> int:
    """Fetch descriptions for shortlisted jobs from sources whose lists omit them, then
    re-filter those jobs (sponsorship, clearance, pay live in the description)."""
    todo = [r for r in store.query(stages=[Stage.SHORTLISTED.value], limit=None)
            if SOURCES.get(r["source"]) and SOURCES[r["source"]].needs_hydration and not r["description"]]
    if not todo:
        return 0
    client = RetryingClient()
    done = []
    try:
        for row in todo[:limit]:
            try:
                done.append(SOURCES[row["source"]].hydrate(client, row_to_posting(row)))
            except (httpx.HTTPError, ValueError, KeyError):
                continue
    finally:
        client.close()
    store.upsert(done)
    prefs = ws.preferences()
    updates = []
    for job in done:
        res = apply_filters(row_to_posting(store.get(job.id)), prefs)
        updates.append((job.id, Stage.SHORTLISTED if res.passed else Stage.FILTERED_OUT, res.reasons))
    store.set_stages(updates)
    return len(done)


def apply_company_limits(ws: Workspace, store: Store) -> int:
    """Move shortlisted jobs that now break a per-company limit to FILTERED_OUT. Run after
    recording a rejection, and (Stage 3) after approving an application."""
    prefs = ws.preferences()
    rejected, applied = store.company_history()
    updates = []
    for row in store.query(stages=[Stage.SHORTLISTED.value], limit=None):
        if why := company_reason(row["company"], prefs, rejected, applied):
            updates.append((row["id"], Stage.FILTERED_OUT, [*json.loads(row["filter_reasons"] or "[]"), why]))
    store.set_stages(updates)
    return len(updates)


def run_filters(ws: Workspace, store: Store, refilter: bool = False) -> dict[str, int]:
    """Move DISCOVERED jobs to SHORTLISTED or FILTERED_OUT. With refilter, also re-check
    jobs already sorted by an earlier run (useful after editing preferences)."""
    prefs = ws.preferences()
    store.reenrich()  # no-op unless rows predate the current extractors
    stages = [Stage.DISCOVERED.value]
    if refilter:
        stages += [Stage.SHORTLISTED.value, Stage.FILTERED_OUT.value]
    counts = {"shortlisted": 0, "filtered_out": 0}
    updates = []
    rejected, applied = store.company_history()
    for row in store.query(stages=stages, limit=None):
        if row["duplicate_of"] or row["already_applied"]:
            continue  # stays filtered out; reasons were set at discovery
        res = apply_filters(row_to_posting(row), prefs)
        if why := company_reason(row["company"], prefs, rejected, applied):
            res.passed = False
            res.reasons.append(why)
        stage = Stage.SHORTLISTED if res.passed else Stage.FILTERED_OUT
        updates.append((row["id"], stage, res.reasons))
        counts[stage.value] += 1
    store.set_stages(updates)
    return counts
