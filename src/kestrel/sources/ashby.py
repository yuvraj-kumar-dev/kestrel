"""Ashby public Posting API (no auth for reads).

Docs: https://developers.ashbyhq.com/docs/public-job-posting-api

ETag + 304 verified 2026-12-24. The board sends Cache-Control max-age=60, so two runs under a
minute apart may see the same cached board; that is harmless.
"""

from __future__ import annotations

from kestrel.models import ApplyMethod, JobPosting
from kestrel.sanitize import sanitize_html, sanitize_text
from kestrel.sources.base import Source, prettify_slug
from kestrel.textutil import looks_remote, parse_datetime


class AshbySource(Source):
    name = "ashby"
    supports_conditional = True  # ETag + 304 verified 2026-12-24

    def board_url(self, slug: str) -> str:
        return f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"

    def parse(self, slug: str, payload, lazy: bool = False) -> list[JobPosting]:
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
            jobs.append(self._emit(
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
                    compensation=comp,
                    url=j.get("jobUrl", ""),
                    apply_url=j.get("applyUrl") or f"{j.get('jobUrl', '')}/application",
                    apply_method=ApplyMethod.ASHBY_FORM,
                    posted_at=parse_datetime(j.get("publishedAt")),
                    posted_at_source="publishedAt",
                    raw=j,
                ),
                lambda j=j: (sanitize_html(j["descriptionHtml"]) if j.get("descriptionHtml")
                             else sanitize_text(j.get("descriptionPlain"))), lazy))
        return jobs
