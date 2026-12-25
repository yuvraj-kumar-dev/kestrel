"""Greenhouse public Job Board API (no auth for reads).

Docs: https://developers.greenhouse.io/job-board.html

Verified 2026-12-24: GET /v1/boards/{token}/jobs (no content) is about 13x smaller than
?content=true and carries title, location, first_published, updated_at, absolute_url and
company_name, but not offices or departments. Both lists send an ETag and answer
If-None-Match with 304. GET /v1/boards/{token}/jobs/{id} returns one job with content.
Discovery fetches the light list and hydrates only the jobs that pass the cheap filters, unless
the board names cities only in offices (location "Hybrid" or "N/A"); then it takes the full
list once, so dedupe and location filters see the same data either way.
"""

from __future__ import annotations

import re

import httpx

from kestrel.models import ApplyMethod, JobPosting
from kestrel.sanitize import sanitize_html
from kestrel.sources.base import BoardFetch, BoardNotFound, Source, prettify_slug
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


API = "https://boards-api.greenhouse.io/v1/boards"
# Hydrate one job at a time up to this many per board; beyond it one full-list fetch is cheaper.
PER_JOB_HYDRATION_MAX = 25


def _needs_offices(j: dict) -> bool:
    name = ((j.get("location") or {}).get("name") or "").strip()
    return not name or name.lower() in ("n/a", "na", "tbd", "-") or bool(_MODE_ONLY.match(name))


class GreenhouseSource(Source):
    name = "greenhouse"
    supports_conditional = True

    def board_url(self, slug: str) -> str:
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"

    def count_jobs(self, client, slug: str) -> int:
        resp = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")  # no content: small
        resp.raise_for_status()
        return len(resp.json().get("jobs", []))

    def exists_url(self, slug: str) -> str:
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}"

    def change_key(self, raw: dict) -> str:
        # updated_at moves on every edit and is the same in the light list and the full posting
        return f"{raw.get('updated_at')}|{raw.get('title')}|{(raw.get('location') or {}).get('name')}"

    def fetch_board(self, client, slug: str, max_jobs: int | None = None, validators: dict | None = None,
                    lazy: bool = False) -> BoardFetch:
        if not lazy:  # callers that want every description now: one full-list request
            return super().fetch_board(client, slug, max_jobs, validators, lazy)
        resp = client.get(f"{API}/{slug}/jobs", headers=self.conditional_headers(validators) or None)
        if resp.status_code == 304:
            return BoardFetch(not_modified=True, etag=(validators or {}).get("etag"))
        if resp.status_code == 404:
            raise BoardNotFound(f"{self.name}:{slug}")
        resp.raise_for_status()
        items = resp.json().get("jobs", [])
        etag = resp.headers.get("etag")
        if any(_needs_offices(j) for j in items):
            full = client.get(self.board_url(slug))
            full.raise_for_status()
            return BoardFetch(self.parse(slug, full.json(), lazy=True), etag=etag)
        return BoardFetch(self.parse(slug, {"jobs": items}, lazy=True), etag=etag)

    def hydrate(self, client, job: JobPosting) -> JobPosting:
        resp = client.get(f"{API}/{job.company_slug}/jobs/{job.external_id}")
        resp.raise_for_status()
        return self.parse(job.company_slug, {"jobs": [resp.json()]})[0]

    def hydrate_many(self, client, jobs: list[JobPosting]) -> list[JobPosting]:
        out = []
        for slug in {j.company_slug for j in jobs}:
            mine = [j for j in jobs if j.company_slug == slug]
            if len(mine) > PER_JOB_HYDRATION_MAX:
                want = {j.external_id for j in mine}
                full = Source.fetch_board(self, client, slug, lazy=True)  # the full list, rendered on demand
                out += [j.materialize() for j in full.jobs if j.external_id in want]
                continue
            for j in mine:
                try:
                    out.append(self.hydrate(client, j))
                except httpx.HTTPError:  # a job that just closed: skip, retried next run
                    continue
        return out
    def parse(self, slug: str, payload, lazy: bool = False) -> list[JobPosting]:
        jobs = []
        for j in payload.get("jobs", []):
            location, workplace = _location(j)
            departments = j.get("departments") or []
            hosted = f"https://job-boards.greenhouse.io/{slug}/jobs/{j['id']}"
            jobs.append(self._emit(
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
                    url=j.get("absolute_url") or hosted,
                    # Always apply through the hosted form, which our submitter knows,
                    # not the company's custom careers page.
                    apply_url=hosted,
                    apply_method=ApplyMethod.GREENHOUSE_FORM,
                    # updated_at changes on every edit: only a low-confidence fallback
                    posted_at=parse_datetime(j.get("first_published") or j.get("updated_at")),
                    posted_at_source="first_published" if j.get("first_published") else "updated_at",
                    raw=j,
                ),
                lambda j=j: sanitize_html(j.get("content")), lazy))
        return jobs
