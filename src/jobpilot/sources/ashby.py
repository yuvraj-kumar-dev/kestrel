"""Ashby public Posting API (no auth for reads).

Docs: https://developers.ashbyhq.com/docs/public-job-posting-api
"""

from __future__ import annotations

from jobpilot.models import ApplyMethod, JobPosting
from jobpilot.sanitize import sanitize_html, sanitize_text
from jobpilot.sources.base import Source, prettify_slug
from jobpilot.textutil import looks_remote, parse_datetime


class AshbySource(Source):
    name = "ashby"

    def board_url(self, slug: str) -> str:
        return f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"

    def parse(self, slug: str, payload) -> list[JobPosting]:
        jobs = []
        for j in payload.get("jobs", []):
            if j.get("isListed") is False:
                continue
            locations = [j.get("location", "")] + [
                s.get("location", "") for s in j.get("secondaryLocations") or []
            ]
            location = " / ".join(loc for loc in locations if loc)
            workplace = (j.get("workplaceType") or "").lower()
            comp = (j.get("compensation") or {}).get("compensationTierSummary", "") or ""
            clean = (sanitize_html(j["descriptionHtml"]) if j.get("descriptionHtml")
                     else sanitize_text(j.get("descriptionPlain")))
            jobs.append(
                JobPosting(
                    source=self.name,
                    company_slug=slug,
                    external_id=j["id"],
                    company=prettify_slug(slug),
                    title=j.get("title", "").strip(),
                    location=location,
                    remote=bool(j.get("isRemote")) or workplace == "remote" or looks_remote(location),
                    workplace_type=workplace,
                    department=j.get("department", "") or j.get("team", ""),
                    employment_type=j.get("employmentType", ""),
                    description=clean.text,
                    injection_flags=clean.flags,
                    compensation=comp,
                    url=j.get("jobUrl", ""),
                    apply_url=j.get("applyUrl") or f"{j.get('jobUrl', '')}/application",
                    apply_method=ApplyMethod.ASHBY_FORM,
                    posted_at=parse_datetime(j.get("publishedAt")),
                    posted_at_source="publishedAt",
                    raw=j,
                )
            )
        return jobs
