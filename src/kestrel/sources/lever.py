"""Lever public Postings API (no auth for reads).

Slugs may be prefixed with "eu:" for companies hosted on Lever's EU instance.
"""

from __future__ import annotations

from kestrel.models import ApplyMethod, JobPosting
from kestrel.sanitize import Sanitized, sanitize_html, sanitize_text
from kestrel.sources.base import Source, prettify_slug
from kestrel.textutil import looks_remote, parse_datetime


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
    supports_conditional = True  # ETag + 304 verified 2026-12-24

    def board_url(self, slug: str) -> str:
        base, company = _split(slug)
        return f"{base}/v0/postings/{company}?mode=json"

    def exists_url(self, slug: str) -> str:
        return self.board_url(slug) + "&limit=1"

    def parse(self, slug: str, payload, lazy: bool = False) -> list[JobPosting]:
        _, company = _split(slug)
        jobs = []
        for j in payload:
            cats = j.get("categories") or {}
            location = cats.get("location", "") or ""
            workplace = (j.get("workplaceType") or "").lower()
            jobs.append(self._emit(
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
                    compensation=_salary(j.get("salaryRange")),
                    url=j.get("hostedUrl", ""),
                    apply_url=j.get("applyUrl") or f"{j.get('hostedUrl', '')}/apply",
                    apply_method=ApplyMethod.LEVER_FORM,
                    posted_at=parse_datetime(j.get("createdAt")),
                    posted_at_source="createdAt",
                    raw=j,
                ),
                lambda j=j: _render(j), lazy))
        return jobs


def _render(j: dict) -> Sanitized:
    # Use the HTML fields, not the *Plain ones: plain text may include hidden elements.
    parts = [sanitize_html(j.get("description")) if j.get("description") else sanitize_text(j.get("descriptionPlain"))]
    for lst in j.get("lists") or []:
        body = sanitize_html(lst.get("content"))
        parts.append(Sanitized(f"{sanitize_text(lst.get('text')).text}\n{body.text}", body.flags))
    parts.append(sanitize_html(j.get("additional")) if j.get("additional") else sanitize_text(j.get("additionalPlain")))
    return Sanitized("\n\n".join(p.text for p in parts if p.text.strip()), [f for p in parts for f in p.flags])
