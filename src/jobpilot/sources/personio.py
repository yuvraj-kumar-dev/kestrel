"""Personio public XML job feed (no auth for reads).

Endpoint verified 2026-12-24: GET https://{slug}.jobs.personio.de/xml?language=en  (404 if unknown;
.jobs.personio.com serves the same feed). Without language=... the jobDescriptions are empty.
Terms: public XML feed Personio provides for publishing jobs.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from jobpilot.models import ApplyMethod, JobPosting
from jobpilot.sanitize import sanitize_html
from jobpilot.sources.base import Source, prettify_slug
from jobpilot.textutil import looks_remote, parse_datetime


def _text(el, tag: str) -> str:
    return (el.findtext(tag) or "").strip()


class PersonioSource(Source):
    name = "personio"

    def board_url(self, slug: str) -> str:
        return f"https://{slug}.jobs.personio.de/xml?language=en"

    def decode(self, resp):
        return ET.fromstring(resp.content)

    def parse(self, slug: str, payload) -> list[JobPosting]:
        root = payload if isinstance(payload, ET.Element) else ET.fromstring(payload)
        jobs = []
        for p in root.findall("position"):
            sections = [f"<h3>{_text(d, 'name')}</h3>{d.findtext('value') or ''}"
                        for d in p.findall("jobDescriptions/jobDescription")]
            clean = sanitize_html("".join(sections))
            offices = [_text(p, "office")] + [_text(o, ".") for o in p.findall("additionalOffices/office")]
            location = " / ".join(o for o in offices if o)
            job_id = _text(p, "id")
            url = f"https://{slug}.jobs.personio.de/job/{job_id}"
            jobs.append(JobPosting(
                source=self.name,
                company_slug=slug,
                external_id=job_id,
                company=_text(p, "subcompany") or prettify_slug(slug),
                title=_text(p, "name"),
                location=location,
                remote=looks_remote(location),
                workplace_type="remote" if looks_remote(location) else "",
                department=_text(p, "department"),
                employment_type=" ".join(x for x in (_text(p, "employmentType"), _text(p, "schedule")) if x),
                description=clean.text,
                injection_flags=clean.flags,
                url=url,
                apply_url=_text(p, "applyUrl") or url,
                apply_method=ApplyMethod.PERSONIO_FORM,
                posted_at=parse_datetime(_text(p, "createdAt")),
                posted_at_source="createdAt",
                raw={"seniority": _text(p, "seniority"), "office": _text(p, "office")},
            ))
        return jobs
