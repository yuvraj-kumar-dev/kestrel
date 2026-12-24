"""Workable public job widget API (no auth for reads).

Endpoint verified 2026-12-24:
  GET https://apply.workable.com/api/v1/widget/accounts/{subdomain}?details=true  (404 if unknown)
details=true adds the HTML description. The account name is in the payload.
Terms: public widget API meant for embedding a company's jobs on its own site.
"""

from __future__ import annotations

from jobpilot.models import ApplyMethod, JobPosting
from jobpilot.sanitize import sanitize_html
from jobpilot.sources.base import Source, prettify_slug
from jobpilot.textutil import parse_datetime


class WorkableSource(Source):
    name = "workable"

    def board_url(self, slug: str) -> str:
        return f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"

    def exists_url(self, slug: str) -> str:
        return f"https://apply.workable.com/api/v1/widget/accounts/{slug}"

    def parse(self, slug: str, payload) -> list[JobPosting]:
        company = payload.get("name") or prettify_slug(slug)
        jobs = []
        for j in payload.get("jobs") or []:
            locs = [x for x in j.get("locations") or [] if not x.get("hidden")]
            location = " / ".join(", ".join(p for p in (x.get("city"), x.get("country")) if p) for x in locs) \
                or ", ".join(p for p in (j.get("city"), j.get("country")) if p)
            remote = bool(j.get("telecommuting"))
            clean = sanitize_html(j.get("description"))
            url = j.get("url") or f"https://apply.workable.com/{slug}/j/{j['shortcode']}/"
            jobs.append(JobPosting(
                source=self.name,
                company_slug=slug,
                external_id=j["shortcode"],
                company=company,
                title=(j.get("title") or "").strip(),
                location=location,
                remote=remote,
                workplace_type="remote" if remote else "",
                department=j.get("department") or "",
                employment_type=j.get("employment_type") or "",
                description=clean.text,
                injection_flags=clean.flags,
                url=url,
                apply_url=j.get("application_url") or f"{url}apply",
                apply_method=ApplyMethod.WORKABLE_FORM,
                posted_at=parse_datetime(j.get("published_on") or j.get("created_at")),
                posted_at_source="published_on" if j.get("published_on") else "created_at",
                raw=j,
            ))
        return jobs
