"""Deterministic hard filters. Cheap, explainable, run before any LLM scoring."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from jobpilot.models import FilterResult, JobPosting, Preferences


def _has_term(text: str, term: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])", text.lower()) is not None


def apply_filters(job: JobPosting, prefs: Preferences, now: datetime | None = None) -> FilterResult:
    now = now or datetime.now(timezone.utc)
    reasons: list[str] = []

    blocked = {b.lower() for b in prefs.company_blocklist}
    if job.company.lower() in blocked or job.company_slug.lower() in blocked:
        reasons.append("company is on blocklist")

    if prefs.title_include and not any(_has_term(job.title, t) for t in prefs.title_include):
        reasons.append("title matches none of title_include")

    hit = next((t for t in prefs.title_exclude if _has_term(job.title, t)), None)
    if hit:
        reasons.append(f"title contains excluded term '{hit}'")

    if prefs.remote_only:
        if not job.remote:
            reasons.append("not remote (remote_only is set)")
    elif prefs.locations:
        loc_ok = any(_has_term(job.location, loc) for loc in prefs.locations)
        if not loc_ok and not (job.remote and prefs.remote_ok):
            reasons.append(f"location '{job.location}' not in preferred locations")

    if prefs.max_age_days is not None and job.posted_at is not None:
        if job.posted_at < now - timedelta(days=prefs.max_age_days):
            reasons.append(f"posted more than {prefs.max_age_days} days ago")

    hit = next((p for p in prefs.description_exclude if p.lower() in job.description.lower()), None)
    if hit:
        reasons.append(f"description contains '{hit}'")

    return FilterResult(passed=not reasons, reasons=reasons)
