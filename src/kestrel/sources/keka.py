"""Keka Hire career portals (Keka is an Indian HR and ATS suite used by many Indian startups).

Verified 2026-12-26 against hr.keka.com, niyo.keka.com, jupiter.keka.com and signzy.keka.com:

- GET https://{slug}.keka.com/careers/ is a small HTML shell that loads
  /ats/documents/{portal guid}/careerportal/...; the guid identifies the job list.
- GET https://{slug}.keka.com/careers/api/embedjobs/default/active/{guid} returns a JSON array of
  open jobs with the full HTML description, locations, an experience range ("0-1", "1-2 years"),
  publishedOn and, sometimes, a salary range. This is what Keka's own careers widget calls.
- GET .../careers/api/organization/default/careerportalinfo gives the company name.
- An unknown slug redirects (302) to keka.com, which has no portal guid: BoardNotFound.
- Job pages: https://{slug}.keka.com/careers/jobdetails/{id} (the apply form is on that page).

A company on a custom domain can be watched as keka:careers.example.com.
"""

from __future__ import annotations

import html
import re

from kestrel.http import RetryingClient
from kestrel.models import ApplyMethod, JobPosting
from kestrel.sanitize import sanitize_html
from kestrel.sources.base import BoardFetch, BoardNotFound, Source, prettify_slug
from kestrel.textutil import looks_remote, parse_datetime

_GUID = re.compile(r"/ats/documents/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/", re.I)


def host(slug: str) -> str:
    return slug if "." in slug else f"{slug}.keka.com"


def _salary(rng: dict | None) -> str:
    """Only a confident yearly figure (period 4, full amounts). Small numbers such as 3.5 are
    probably lakhs; that is a guess, so they are left out."""
    if not rng or rng.get("minimum") is None or rng.get("salaryPeriod") != 4:
        return ""
    lo, hi = rng["minimum"], rng.get("maximum") or rng["minimum"]
    if lo < 10000:
        return ""
    return f"{rng.get('currency', '')} {lo:,.0f} - {hi:,.0f} per year".strip()


def _experience(exp) -> str:
    exp = str(exp or "").strip()
    if not exp or exp.lower() == "none":
        return ""
    exp = re.sub(r"\s*(years?|yrs?)\s*$", "", exp, flags=re.I)
    return f"Requires {exp} years of experience."


class KekaSource(Source):
    name = "keka"

    def board_url(self, slug: str) -> str:
        return f"https://{host(slug)}/careers/"

    def jobs_url(self, slug: str, guid: str) -> str:
        return f"https://{host(slug)}/careers/api/embedjobs/default/active/{guid}"

    def portal_guid(self, client: RetryingClient, slug: str) -> str:
        resp = client.get(self.board_url(slug))
        if resp.status_code == 404:
            raise BoardNotFound(f"{self.name}:{slug}")
        resp.raise_for_status()
        m = _GUID.search(resp.text)
        if not m or (resp.url.host or "").lower() != host(slug).lower():
            raise BoardNotFound(f"{self.name}:{slug}")
        return m.group(1)

    def company_name(self, client: RetryingClient, slug: str) -> str | None:
        resp = client.get(f"https://{host(slug)}/careers/api/organization/default/careerportalinfo")
        if resp.status_code != 200:
            return None
        try:
            name = (resp.json() or {}).get("name") or ""
        except ValueError:
            return None
        name = re.sub(r"\s+(pvt\.?|private)\s+(ltd\.?|limited)\.?$", "", name.strip(), flags=re.I)
        return name or None

    def fetch_board(self, client: RetryingClient, slug: str, max_jobs: int | None = None,
                    validators: dict | None = None, lazy: bool = False) -> BoardFetch:
        guid = self.portal_guid(client, slug)
        resp = client.get(self.jobs_url(slug, guid))
        if resp.status_code == 404:
            raise BoardNotFound(f"{self.name}:{slug}")
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list):
            raise ValueError(f"keka:{slug}: expected a job list")
        return BoardFetch(self.parse(slug, payload, lazy=lazy, company=self.company_name(client, slug)))

    def parse(self, slug: str, payload, lazy: bool = False, company: str | None = None) -> list[JobPosting]:
        jobs = []
        for j in payload or []:
            locs = j.get("jobLocations") or []
            places = []
            for loc in locs:
                parts = [loc.get("city") or loc.get("name") or "", loc.get("countryName") or ""]
                places.append(", ".join(p for p in parts if p))
            location = " / ".join(dict.fromkeys(p for p in places if p))
            remote = looks_remote(location) or bool(re.search(r"\bremote\b", j.get("title") or "", re.I))
            url = f"https://{host(slug)}/careers/jobdetails/{j['id']}"
            exp = _experience(j.get("experience"))
            jobs.append(self._emit(JobPosting(
                source=self.name,
                company_slug=slug,
                external_id=str(j["id"]),
                company=company or prettify_slug(slug.split(".")[0]),
                title=html.unescape(j.get("title") or "").strip(),
                location=location,
                remote=remote,
                workplace_type="remote" if remote else "",
                department=j.get("departmentName") or "",
                compensation=_salary(j.get("salaryRange")),
                url=url,
                apply_url=url,
                apply_method=ApplyMethod.KEKA_FORM,
                posted_at=parse_datetime(j.get("publishedOn")),
                posted_at_source="publishedOn" if j.get("publishedOn") else "",
                raw=j,
            ), lambda j=j, exp=exp: sanitize_html((f"<p>{exp}</p>" if exp else "") + (j.get("description") or "")),
                lazy))
        return jobs
