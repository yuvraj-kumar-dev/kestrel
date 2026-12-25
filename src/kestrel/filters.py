"""Deterministic hard filters. Cheap, explainable, run before any LLM scoring."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from kestrel.enrich import Enrichment, enrich
from kestrel.enrich.geo import CITY_ALIASES, COUNTRIES, expand, resolve_place
from kestrel.models import SENIORITY_RANK, FilterResult, JobPosting, Preferences
from kestrel.normalize import company_matches, normalize_company, normalize_title


@lru_cache(maxsize=4096)
def _term_re(term: str) -> re.Pattern:
    return re.compile(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])")


def _has_term(text: str, term: str) -> bool:
    return _term_re(term).search(text.lower()) is not None


def _title_has(title: str, term: str) -> bool:
    """Word-boundary match on the raw title, or on both sides normalized, so "ML" matches
    "machine learning" and "Sr." matches "senior" in either direction."""
    return _has_term(title, term) or _has_term(normalize_title(title), normalize_title(term))


def _pref_places(prefs: Preferences) -> tuple[set[str], set[str]]:
    """Preferred locations -> (city names lowercased, country codes)."""
    cities, countries = set(), set()
    for loc in prefs.locations:
        kind, value, country = resolve_place(loc.split(",")[0])
        if kind == "city":
            cities.add(value.lower())
        elif kind == "country":
            countries.add(value)
        else:
            low = loc.lower().strip()
            cities.add(CITY_ALIASES.get(low, low))
            if low in COUNTRIES:
                countries.add(COUNTRIES[low])
    return cities, countries


def _city_countries(prefs: Preferences) -> set[str]:
    """Countries of the preferred cities ("San Francisco" -> US)."""
    out = set()
    for loc in prefs.locations:
        kind, _, country = resolve_place(loc.split(",")[0])
        if kind == "city" and country:
            out.add(country)
    return out


def _remote_eligible(e: Enrichment, prefs: Preferences) -> tuple[bool, str]:
    loc = e.location
    if not loc.remote:
        return False, "not remote"
    user = prefs.remote_regions or ([prefs.home_country] if prefs.home_country else [])
    if not user or loc.remote_scope == "global":
        return True, ""
    if loc.remote_scope == "unknown":
        if prefs.remote_unknown_policy == "pass":
            return True, ""
        return False, "remote, but the posting names no region (remote_unknown_policy is fail)"
    if expand(loc.remote_regions) & expand(user):
        return True, ""
    return False, f"remote only within {', '.join(loc.remote_regions)}, not {', '.join(user)}"


def _location_reason(job: JobPosting, e: Enrichment, prefs: Preferences) -> str | None:
    remote_ok, remote_why = _remote_eligible(e, prefs)
    remote_ok = remote_ok and prefs.remote_ok
    if prefs.remote_only:
        return None if remote_ok else ("not remote (remote_only is set)" if not e.location.remote else remote_why)

    if prefs.locations:
        cities, countries = _pref_places(prefs)
        loc = e.location
        # A posting for a whole country ("United States") covers the preferred cities in it.
        country_wide = bool(loc.countries) and not loc.cities and not loc.places
        pref_countries = countries | _city_countries(prefs) | ({prefs.home_country} if prefs.home_country else set())
        onsite_ok = (
            any(c.lower() in cities for c in loc.cities)
            or bool(set(loc.countries) & countries)
            or (country_wide and bool(set(loc.countries) & pref_countries))
            or any(_has_term(job.location, p) for p in prefs.locations)
        )
        if onsite_ok or remote_ok:
            return None
        if not (loc.cities or loc.countries or loc.places or loc.regions or loc.remote):
            return None  # no usable location: unknown is not a mismatch
        if e.location.remote and remote_why:
            return remote_why
        return f"location '{job.location}' not in preferred locations"

    # No city list: on-site roles must be in the home country (if set), remote roles in the remote regions.
    if remote_ok:
        return None
    countries = e.location.countries
    home = prefs.home_country
    if (home in countries) if home else (countries or not e.location.remote):
        return None  # an on-site option where you can work
    if e.location.remote and remote_why:
        return remote_why
    if home and countries:
        return f"location '{job.location}' is outside {home}"
    return None  # not enough information to reject


MIN_PAY_CONFIDENCE = 0.7


def _comp_reason(e: Enrichment, prefs: Preferences) -> str | None:
    if not prefs.salary_floor:
        return None
    c = e.comp
    if c is not None and (c.confidence < MIN_PAY_CONFIDENCE or c.period_source == "inferred"):
        c = None  # a single guessed number must not drop a job: treat it as unknown
    if c is None or c.annual_max is None:
        return "no pay range stated (salary_unknown_policy is fail)" if prefs.salary_unknown_policy == "fail" else None
    if c.currency != prefs.salary_currency:
        # No FX conversion: a different currency counts as unknown.
        if prefs.salary_unknown_policy == "fail":
            return f"pay is in {c.currency}, floor is in {prefs.salary_currency}"
        return None
    if c.annual_max < prefs.salary_floor:
        return f"pay {c.currency} {c.annual_max:,.0f} max is below floor {prefs.salary_floor:,}"
    return None


def _seniority_reason(e: Enrichment, prefs: Preferences) -> str | None:
    level = e.seniority.level
    if not level:
        return None
    rank = SENIORITY_RANK[level]
    if prefs.seniority_min and rank < SENIORITY_RANK[prefs.seniority_min]:
        return f"seniority '{level}' below {prefs.seniority_min}"
    if prefs.seniority_max and rank > SENIORITY_RANK[prefs.seniority_max]:
        return f"seniority '{level}' above {prefs.seniority_max}"
    return None


def apply_filters(job: JobPosting, prefs: Preferences, now: datetime | None = None,
                  cheap_only: bool = False) -> FilterResult:
    """All hard filters. cheap_only runs just the ones that need no description (company,
    title, location, age, seniority): discovery uses them to decide which jobs are worth
    rendering, storing and hydrating in full."""
    now = now or datetime.now(UTC)
    e = job.enrichment or enrich(job)
    reasons: list[str] = []

    if any(company_matches(job.company, b) or company_matches(job.company_slug, b) for b in prefs.company_blocklist):
        reasons.append("company is on blocklist")

    if prefs.title_include and not any(_title_has(job.title, t) for t in prefs.title_include):
        reasons.append("title matches none of title_include")

    hit = next((t for t in prefs.title_exclude if _title_has(job.title, t)), None)
    if hit:
        reasons.append(f"title contains excluded term '{hit}'")

    if why := _location_reason(job, e, prefs):
        reasons.append(why)

    if prefs.max_age_days is not None and job.posted_at is not None:
        if job.posted_at < now - timedelta(days=prefs.max_age_days):
            reasons.append(f"posted more than {prefs.max_age_days} days ago")

    if why := _seniority_reason(e, prefs):  # from the title
        reasons.append(why)
    if cheap_only:
        return FilterResult(passed=not reasons, reasons=reasons)

    hit = next((p for p in prefs.description_exclude if p.lower() in job.description.lower()), None)
    if hit:
        reasons.append(f"description contains '{hit}'")

    if why := _comp_reason(e, prefs):
        reasons.append(why)
    if prefs.needs_sponsorship and e.sponsorship.status == "no":
        reasons.append("posting says it cannot sponsor visas")
    if prefs.exclude_clearance and e.clearance.status == "required":
        reasons.append(f"requires {'US citizenship' if e.clearance.kind == 'citizenship' else 'a security clearance'}")

    return FilterResult(passed=not reasons, reasons=reasons)


def company_reason(company: str, prefs: Preferences, rejected: dict, applied: dict,
                   now: datetime | None = None) -> str | None:
    """Per-company limits (1.5-17): cooldown after a rejection, and applications per week.
    rejected/applied come from Store.company_history()."""
    key = normalize_company(company)
    if prefs.company_cooldown_days and key in rejected:
        days = ((now or datetime.now(UTC)) - rejected[key]).days
        if days < prefs.company_cooldown_days:
            return f"{company} rejected you {days} days ago (cooldown {prefs.company_cooldown_days} days)"
    if prefs.max_per_company_per_week and applied.get(key, 0) >= prefs.max_per_company_per_week:
        return (f"already {applied[key]} application(s) to {company} this week "
                f"(max_per_company_per_week {prefs.max_per_company_per_week})")
    return None
