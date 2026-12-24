"""Recruitee public careers API (no auth for reads).

Endpoint verified 2026-12-24: GET https://{slug}.recruitee.com/api/offers/  (404 for unknown slugs).
Includes full HTML description and requirements, and a structured salary when published.
Terms: public careers-site API used by companies' own career pages.
"""

from __future__ import annotations

from jobpilot.models import ApplyMethod, JobPosting
from jobpilot.sanitize import sanitize_html
from jobpilot.sources.base import Source, prettify_slug
from jobpilot.textutil import parse_datetime


class RecruiteeSource(Source):
    name = "recruitee"

    def board_url(self, slug: str) -> str:
        return f"https://{slug}.recruitee.com/api/offers/"

    def parse(self, slug: str, payload) -> list[JobPosting]:
        jobs = []
        for o in payload.get("offers") or []:
            if o.get("status") not in (None, "published"):
                continue
            clean = sanitize_html((o.get("description") or "") + (o.get("requirements") or ""))
            remote, hybrid = bool(o.get("remote")), bool(o.get("hybrid"))
            url = o.get("careers_url") or f"https://{slug}.recruitee.com/o/{o.get('slug')}"
            jobs.append(JobPosting(
                source=self.name,
                company_slug=slug,
                external_id=str(o["id"]),
                company=o.get("company_name") or prettify_slug(slug),
                title=(o.get("title") or "").strip(),
                location=o.get("location") or o.get("city") or "",
                remote=remote,
                workplace_type="remote" if remote else ("hybrid" if hybrid else ("onsite" if o.get("on_site") else "")),
                department=o.get("department") or "",
                employment_type=o.get("employment_type_code") or "",
                description=clean.text,
                injection_flags=clean.flags,
                url=url,
                apply_url=o.get("careers_apply_url") or f"{url}/c/new",
                apply_method=ApplyMethod.RECRUITEE_FORM,
                posted_at=parse_datetime(o.get("published_at") or o.get("created_at")),
                posted_at_source="published_at" if o.get("published_at") else "created_at",
                raw=o,
            ))
        return jobs
