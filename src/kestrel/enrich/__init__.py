"""Deterministic enrichment: runs after fetch, before filtering. No LLM.

Every extractor returns a value plus a confidence. Stage 2's LLM extraction may only fill
fields these leave unknown; it never overrides them.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from kestrel.enrich.comp import Compensation, extract_comp
from kestrel.enrich.eligibility import (
    Clearance,
    Seniority,
    Sponsorship,
    extract_clearance,
    extract_seniority,
    extract_sponsorship,
)
from kestrel.enrich.location import LocationInfo, parse_location

if TYPE_CHECKING:
    from kestrel.models import JobPosting

ENRICH_VERSION = 5  # bump when extractor output changes; stored rows are re-enriched


class Enrichment(BaseModel):
    version: int = ENRICH_VERSION
    location: LocationInfo = Field(default_factory=LocationInfo)
    comp: Compensation | None = None
    sponsorship: Sponsorship = Field(default_factory=Sponsorship)
    clearance: Clearance = Field(default_factory=Clearance)
    seniority: Seniority = Field(default_factory=Seniority)
    posted_at_source: str = ""


# The raw keys enrich() reads, per source. A light row (failed the cheap filters) keeps only these,
# so reenrich still gives the same answer while the rest of the payload is not stored (PF4).
RAW_KEYS: dict[str, tuple[str, ...]] = {
    "lever": ("country", "salaryRange"),
    "smartrecruiters": ("location",),
    "recruitee": ("country_code", "salary"),
    "workable": ("locations",),
    "ashby": ("address", "compensation"),
}


def enrich_raw(source: str, raw: dict) -> dict:
    """The part of raw that enrichment reads."""
    return {k: raw[k] for k in RAW_KEYS.get(source, ()) if k in (raw or {})}


def dump_enrichment(e: Enrichment) -> str:
    """Compact JSON: defaults left out (pydantic fills them back in), version always kept because
    upsert compares it in SQL."""
    d = e.model_dump(mode="json", exclude_defaults=True)
    d["version"] = e.version
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"))


def _extra_countries(job: JobPosting) -> list[str]:
    raw = job.raw or {}
    if job.source == "lever" and raw.get("country"):
        return [raw["country"]]
    if job.source == "smartrecruiters" and (raw.get("location") or {}).get("country"):
        return [raw["location"]["country"].upper()]
    if job.source == "recruitee" and raw.get("country_code"):
        return [raw["country_code"].upper()]
    if job.source == "workable":
        return [x["countryCode"].upper() for x in raw.get("locations") or [] if x.get("countryCode")]
    if job.source == "ashby":
        country = ((raw.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
        if country:
            from kestrel.enrich.geo import COUNTRIES

            code = COUNTRIES.get(country.lower())
            return [code] if code else []
    return []


def enrich(job: JobPosting) -> Enrichment:
    loc = parse_location(job.location, job.workplace_type, job.remote, _extra_countries(job))
    country_hint = loc.countries[0] if len(loc.countries) == 1 else None
    return Enrichment(
        location=loc,
        comp=extract_comp(job.source, job.raw, job.compensation, job.description, country_hint),
        sponsorship=extract_sponsorship(job.description),
        clearance=extract_clearance(job.description),
        seniority=extract_seniority(job.title, job.description),
        posted_at_source=job.posted_at_source,
    )
