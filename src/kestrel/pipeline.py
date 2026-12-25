"""Pipeline operations shared by the CLI and (later) the MCP server."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx

from kestrel.config import Workspace
from kestrel.enrich import enrich
from kestrel.filters import apply_filters, company_reason
from kestrel.http import RetryingClient
from kestrel.models import Stage
from kestrel.sources import SOURCES, board_name, iter_watchlist, parse_board_ref
from kestrel.store import Store, row_to_posting


@dataclass
class DiscoverResult:
    per_board: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    new: int = 0
    updated: int = 0
    duplicate: int = 0
    unchanged: int = 0
    closed: int = 0
    not_modified: set[str] = field(default_factory=set)  # boards that answered 304
    incomplete: set[str] = field(default_factory=set)  # boards cut short by a job cap


def cheap_keep(ws: Workspace, store: Store):
    """keep(job) for Store.upsert: True when the job passes the filters that need no
    description, so its description is worth rendering and storing (PF2, PF3)."""
    prefs = ws.preferences()
    rejected, applied = store.company_history()

    def keep(job) -> bool:
        job.enrichment = enrich(job)  # location and title only: the description is not rendered yet
        if company_reason(job.company, prefs, rejected, applied):
            return False
        return apply_filters(job, prefs, cheap_only=True).passed

    return keep


def discover(ws: Workspace, store: Store, boards: list[str] | None = None, keep=None,
             on_board=None, client: RetryingClient | None = None) -> DiscoverResult:
    """Fetch every board, conditionally, and store each one as it arrives, in its own transaction.

    keep: see cheap_keep (None renders every description). on_board(ref, status, detail) is called
    per board as it finishes: status is ok | unchanged | empty | fail."""
    refs = boards or ws.watchlist
    result = DiscoverResult()
    own = client is None
    client = client or RetryingClient()
    validators = store.validators()
    try:
        for res in iter_watchlist(refs, client, caps=ws.board_caps, validators=validators, lazy=True):
            try:
                source, slug = parse_board_ref(res.ref)
            except ValueError as exc:
                result.errors[res.ref] = str(exc)
                continue
            if res.error:
                result.errors[res.ref] = res.error
                store.record_board(source.name, slug, error=res.error)
                _report(on_board, res.ref, "fail", res.error)
                continue
            got = res.fetch
            if name := board_name(res.ref):
                store.set_company_name(source.name, slug, name, "watchlist")
            if got.not_modified:  # nothing changed, so nothing closed either
                store.record_board(source.name, slug, unchanged=True)
                result.not_modified.add(res.ref)
                result.per_board[res.ref] = store.board_job_count(source.name, slug)
                _report(on_board, res.ref, "unchanged", result.per_board[res.ref])
                continue
            counts = store.upsert(got.jobs, keep)
            for k, v in counts.items():
                setattr(result, k, getattr(result, k) + v)
            result.per_board[res.ref] = len(got.jobs)
            # A truncated crawl keeps no validators: the next run must fetch it in full.
            store.record_board(source.name, slug, job_count=len(got.jobs),
                               etag=got.etag if got.complete else None,
                               last_modified=got.last_modified if got.complete else None,
                               changed=bool(counts["new"] or counts["updated"]))
            if got.complete:
                result.closed += store.close_missing(source.name, slug, {j.id for j in got.jobs})
            else:
                result.incomplete.add(res.ref)
            _report(on_board, res.ref, "empty" if not got.jobs else "ok", len(got.jobs))
    finally:
        if own:
            client.close()
    if result.new or result.updated or result.duplicate or result.closed or not store.signals_current():
        store.update_signals()
    return result


def _report(on_board, ref, status, detail):
    if on_board:
        on_board(ref, status, detail)


def compact(ws: Workspace, store: Store) -> dict[str, int]:
    """PF4: jobs that fail a cheap filter keep no description. Runs after migrating to v11, after
    `filter --all` and from `doctor --fix`."""
    prefs = ws.preferences()
    light = []
    for row in store.query(stages=[Stage.FILTERED_OUT.value], limit=None, open_only=False):
        if row["description"] and not row["duplicate_of"]:
            job = row_to_posting(row)
            if not apply_filters(job, prefs, cheap_only=True).passed:
                light.append(row["id"])
    return store.compact(light)


def hydrate_shortlisted(ws: Workspace, store: Store, limit: int = 200,
                        client: RetryingClient | None = None) -> int:
    """Fetch descriptions for shortlisted light rows (jobs stored without one because the list
    omits it, or because they first failed a cheap filter), then re-filter them: pay, sponsorship
    and clearance live in the description. Returns jobs hydrated."""
    todo = [r for r in store.query(stages=[Stage.SHORTLISTED.value], limit=None)
            if not r["hydrated"] and r["source"] in SOURCES][:limit]
    if not todo:
        return 0
    keys = {r["id"]: r["raw_hash"] for r in todo}
    own = client is None
    client = client or RetryingClient()
    done = []
    try:
        for source_name in {r["source"] for r in todo}:
            rows = [row_to_posting(r) for r in todo if r["source"] == source_name]
            try:
                done += SOURCES[source_name].hydrate_many(client, rows)
            except (httpx.HTTPError, ValueError, KeyError):
                continue
    finally:
        if own:
            client.close()
    for job in done:
        job.change_key = keys.get(job.id) or job.change_key  # keep the list's key: a detail differs from it
    store.upsert(done, force=True)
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
