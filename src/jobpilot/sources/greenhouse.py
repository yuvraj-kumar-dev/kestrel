"""Greenhouse public Job Board API (no auth for reads).

Docs: https://developers.greenhouse.io/job-board.html
"""

from __future__ import annotations

from jobpilot.models import ApplyMethod, JobPosting
from jobpilot.sanitize import sanitize_html
from jobpilot.sources.base import Source, prettify_slug
from jobpilot.textutil import looks_remote, parse_datetime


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
            location = (j.get("location") or {}).get("name", "") or ""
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
                    remote=looks_remote(location),
                    workplace_type="remote" if looks_remote(location) else "",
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
