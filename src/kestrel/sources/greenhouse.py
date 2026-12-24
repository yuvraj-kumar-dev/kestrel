"""Greenhouse public Job Board API (no auth for reads).

Docs: https://developers.greenhouse.io/job-board.html
"""

from __future__ import annotations

import re

from kestrel.models import ApplyMethod, JobPosting
from kestrel.sanitize import sanitize_html
from kestrel.sources.base import Source, prettify_slug
from kestrel.textutil import looks_remote, parse_datetime

_MODE_ONLY = re.compile(r"^\s*((hybrid|in-?office|on-?site|distributed|remote|flexible)\s*[;,/]?\s*)+$", re.I)


def _location(j: dict) -> tuple[str, str]:
    """(location text, workplace type). Some boards (e.g. Cloudflare) put only the work mode in
    location.name ("Hybrid", "In-Office", "Distributed"); the cities are in `offices`."""
    name = ((j.get("location") or {}).get("name") or "").strip()
    if name.lower() in ("n/a", "na", "tbd", "-"):
        name = ""  # Stripe: location "N/A", the real one is in offices ("US")
    low = name.lower()
    mode = ("hybrid" if "hybrid" in low else "remote" if ("remote" in low or "distributed" in low)
            else "onsite" if ("office" in low or "site" in low) else "")
    if name and not _MODE_ONLY.match(name):
        return name, "remote" if looks_remote(name) else ""
    offices = [o.get("location") or o.get("name") or "" for o in j.get("offices") or []]
    offices = [o for o in offices if o]
    if not offices:
        return name, mode
    return f"{name}: {' / '.join(offices)}" if name else " / ".join(offices), mode


class GreenhouseSource(Source):
    name = "greenhouse"

    def board_url(self, slug: str) -> str:
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"

    def count_jobs(self, client, slug: str) -> int:
        resp = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")  # no content: small
        resp.raise_for_status()
        return len(resp.json().get("jobs", []))

    def exists_url(self, slug: str) -> str:
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}"

    def parse(self, slug: str, payload) -> list[JobPosting]:
        jobs = []
        for j in payload.get("jobs", []):
            location, workplace = _location(j)
            departments = j.get("departments") or []
            hosted = f"https://job-boards.greenhouse.io/{slug}/jobs/{j['id']}"
            clean = sanitize_html(j.get("content"))
            jobs.append(
                JobPosting(
                    source=self.name,
                    company_slug=slug,
                    external_id=str(j["id"]),
                    company=j.get("company_name") or prettify_slug(slug),
                    title=j.get("title", "").strip(),
                    location=location,
                    remote=workplace == "remote",
                    workplace_type=workplace,
                    department=departments[0]["name"] if departments else "",
                    description=clean.text,
                    injection_flags=clean.flags,
                    url=j.get("absolute_url") or hosted,
                    # Always apply through the hosted form, which our submitter knows,
                    # not the company's custom careers page.
                    apply_url=hosted,
                    apply_method=ApplyMethod.GREENHOUSE_FORM,
                    # updated_at changes on every edit: only a low-confidence fallback
                    posted_at=parse_datetime(j.get("first_published") or j.get("updated_at")),
                    posted_at_source="first_published" if j.get("first_published") else "updated_at",
                    raw=j,
                )
            )
        return jobs
