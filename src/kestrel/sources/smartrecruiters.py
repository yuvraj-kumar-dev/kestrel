"""SmartRecruiters public Posting API (no auth for reads).

Endpoints verified 2026-12-24:
  list:   GET https://api.smartrecruiters.com/v1/companies/{id}/postings?limit=100&offset=N
  detail: GET https://api.smartrecruiters.com/v1/companies/{id}/postings/{postingId}
Company ids are case-insensitive. Unknown companies answer 200 with totalFound=0, so an empty
board cannot be told apart from a missing one. The list has no description: discovery
hydrates only shortlisted jobs, one detail request each.
Terms: public career-site API used by companies' own career pages.
"""

from __future__ import annotations

import httpx

from kestrel.models import ApplyMethod, JobPosting
from kestrel.sanitize import Sanitized, sanitize_html
from kestrel.sources.base import BoardFetch, Source, prettify_slug
from kestrel.textutil import parse_datetime

API = "https://api.smartrecruiters.com/v1/companies"
PAGE = 100


class SmartRecruitersSource(Source):
    name = "smartrecruiters"
    empty_board_exists = False
    needs_hydration = True
    max_jobs = 2000  # default cap: big employers list thousands. Override per board in kestrel.yaml

    def board_url(self, slug: str) -> str:
        return f"{API}/{slug}/postings?limit={PAGE}&offset=0"

    def fetch_board(self, client, slug: str, max_jobs: int | None = None, validators: dict | None = None,
                    lazy: bool = False) -> BoardFetch:
        # Paged: a 304 on page one says nothing about later pages, so no conditional fetch.
        cap = max_jobs or self.max_jobs
        items, offset, complete = [], 0, True
        while True:
            if offset >= cap:
                complete = False  # stopped by the cap with more listed: closes nothing
                break
            resp = client.get(f"{API}/{slug}/postings?limit={min(PAGE, cap - offset)}&offset={offset}")
            resp.raise_for_status()
            data = resp.json()
            batch = data.get("content") or []
            items += batch
            offset += PAGE
            if not batch or offset >= data.get("totalFound", 0):
                break
        return BoardFetch(self.parse(slug, {"content": items}), complete)

    def count_jobs(self, client, slug: str) -> int:
        resp = client.get(f"{API}/{slug}/postings?limit=1")
        resp.raise_for_status()
        return int(resp.json().get("totalFound") or 0)

    def parse(self, slug: str, payload, lazy: bool = False) -> list[JobPosting]:
        jobs = [self._posting(slug, j) for j in payload.get("content") or []]  # no description in the list
        for job in jobs:
            job.change_key = self.change_key(job.raw)
        return jobs

    def _posting(self, slug: str, j: dict, description: Sanitized | None = None) -> JobPosting:
        loc = j.get("location") or {}
        remote, hybrid = bool(loc.get("remote")), bool(loc.get("hybrid"))
        url = j.get("postingUrl") or f"https://jobs.smartrecruiters.com/{slug}/{j['id']}"
        return JobPosting(
            source=self.name,
            company_slug=slug,
            external_id=str(j["id"]),
            company=(j.get("company") or {}).get("name") or prettify_slug(slug),
            title=(j.get("name") or "").strip(),
            location=", ".join(p.strip() for p in (loc.get("fullLocation") or "").split(",") if p.strip())
            or ", ".join(x for x in (loc.get("city"), loc.get("country")) if x),  # fullLocation has ", , " gaps
            remote=remote,
            workplace_type="remote" if remote else ("hybrid" if hybrid else ""),
            department=(j.get("department") or {}).get("label", ""),
            employment_type=(j.get("typeOfEmployment") or {}).get("label", ""),
            description=description.text if description else "",
            injection_flags=description.flags if description else [],
            url=url,
            apply_url=j.get("applyUrl") or url,
            apply_method=ApplyMethod.SMARTRECRUITERS_FORM,
            posted_at=parse_datetime(j.get("releasedDate")),
            posted_at_source="releasedDate",
            raw=j,
        )

    def hydrate_many(self, client, jobs: list[JobPosting]) -> list[JobPosting]:
        out = []
        for j in jobs:
            try:
                out.append(self.hydrate(client, j))
            except httpx.HTTPError:
                continue
        return out

    def hydrate(self, client, job: JobPosting) -> JobPosting:
        resp = client.get(f"{API}/{job.company_slug}/postings/{job.external_id}")
        resp.raise_for_status()
        return self.parse_detail(job.company_slug, resp.json())

    def parse_detail(self, slug: str, detail: dict) -> JobPosting:
        sections = (detail.get("jobAd") or {}).get("sections") or {}
        parts = []
        for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
            sec = sections.get(key) or {}
            if sec.get("text"):
                parts.append(f"<h3>{sec.get('title') or ''}</h3>{sec['text']}")
        return self._posting(slug, detail, sanitize_html("".join(parts)))
