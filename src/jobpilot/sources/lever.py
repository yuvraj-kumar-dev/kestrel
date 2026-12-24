"""Lever public Postings API (no auth for reads).

Slugs may be prefixed with "eu:" for companies hosted on Lever's EU instance.
"""

from __future__ import annotations

from jobpilot.models import ApplyMethod, JobPosting
from jobpilot.sources.base import Source, prettify_slug
from jobpilot.textutil import html_to_text, looks_remote, parse_datetime


def _split(slug: str) -> tuple[str, str]:
    if slug.startswith("eu:"):
        return "https://api.eu.lever.co", slug[3:]
    return "https://api.lever.co", slug


def _salary(rng: dict | None) -> str:
    if not rng or rng.get("min") is None:
        return ""
    cur = rng.get("currency", "")
    interval = (rng.get("interval") or "").replace("-", " ")
    return f"{cur} {rng['min']:,} - {rng.get('max', rng['min']):,} {interval}".strip()


class LeverSource(Source):
    name = "lever"

    def board_url(self, slug: str) -> str:
        base, company = _split(slug)
        return f"{base}/v0/postings/{company}?mode=json"

    def parse(self, slug: str, payload) -> list[JobPosting]:
        _, company = _split(slug)
        jobs = []
        for j in payload:
            cats = j.get("categories") or {}
            location = cats.get("location", "") or ""
            workplace = (j.get("workplaceType") or "").lower()
            parts = [j.get("descriptionPlain", "")]
            for lst in j.get("lists") or []:
                parts.append(f"{lst.get('text', '')}\n{html_to_text(lst.get('content'))}")
            parts.append(j.get("additionalPlain", ""))
            jobs.append(
                JobPosting(
                    source=self.name,
                    company_slug=slug,
                    external_id=j["id"],
                    company=prettify_slug(company),
                    title=j.get("text", "").strip(),
                    location=location,
                    remote=workplace == "remote" or looks_remote(location),
                    workplace_type=workplace if workplace != "unspecified" else "",
                    department=cats.get("team", "") or cats.get("department", ""),
                    employment_type=cats.get("commitment", ""),
                    description="\n\n".join(p.strip() for p in parts if p and p.strip()),
                    compensation=_salary(j.get("salaryRange")),
                    url=j.get("hostedUrl", ""),
                    apply_url=j.get("applyUrl") or f"{j.get('hostedUrl', '')}/apply",
                    apply_method=ApplyMethod.LEVER_FORM,
                    posted_at=parse_datetime(j.get("createdAt")),
                    posted_at_source="createdAt",
                    raw=j,
                )
            )
        return jobs
