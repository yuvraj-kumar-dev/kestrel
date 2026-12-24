"""Location string -> cities, countries, remote scope, hybrid."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from kestrel.enrich.geo import US_STATES, resolve_place

_NOISE = {"n/a", "na", "location", "locations", "multiple locations", "various", "hq", "headquarters", "tbd"}
_SEGMENT_SPLIT = re.compile(r"\s*(?:/|;|:|\||\(|\)|\bor\b|\band\b|&|•|\n)\s*", re.I)
_REMOTE = re.compile(r"\b(fully\s+)?(remote|distributed)(\s+first)?\b|\banywhere(?=\s+(in|within|across)\b)", re.I)
# Work-mode and travel words are not places ("Hybrid", "In-Office", "Travel Required").
_WORKMODE = re.compile(
    r"\b(hybrid|in[- ]office|on[- ]?site|office|flexible|travel(\s+required)?|\d+\s*%\s*travel|preferred|only)\b",
    re.I)
# Filler around a place: "Remote in the US", "Anywhere in the US", "based in London".
_FILLER = re.compile(
    r"\b(?:(?:anywhere|based|located|living|residing|working)\s+)?(?:in|within|from|across|throughout)\s+(?:the\s+)?"
    r"|\b(?:time\s*zones?|timezones?|business\s+hours)\b",
    re.I)


class LocationInfo(BaseModel):
    cities: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)  # ISO-2, from on-site places
    remote: bool = False
    # unknown: remote, but the posting names no geography (a bare "Remote"). Not global.
    remote_scope: Literal["none", "global", "regions", "unknown"] = "none"
    remote_regions: list[str] = Field(default_factory=list)  # ISO-2 or region codes (EU, EMEA, ...)
    regions: list[str] = Field(default_factory=list)  # region names outside a remote marker ("Europe")
    hybrid: bool = False
    places: list[str] = Field(default_factory=list)  # city/state/unknown names, lowercased, for comparing listings
    unresolved: list[str] = Field(default_factory=list)
    confidence: float = 0.0


def _add(lst: list, value):
    if value and value not in lst:
        lst.append(value)


def _resolve_parts(text: str):
    """Split on commas and dashes. Hyphens split only when the hyphenated name is not a place
    ("New-York" stays one place; "US- Chicago" and "NYC-Privy" split)."""
    for part in re.split(r"[,–—]|\s-\s", text):
        kind, value, country = resolve_place(part)
        if kind != "unknown" or "-" not in part:
            yield part, kind, value, country
            continue
        joined = resolve_place(part.replace("-", " "))
        if joined[0] != "unknown":
            yield (part, *joined)
            continue
        for sub in part.split("-"):
            yield (sub, *resolve_place(sub))


def parse_location(text: str, workplace_type: str = "", remote_flag: bool = False,
                   extra_countries: list[str] | None = None) -> LocationInfo:
    info = LocationInfo()
    text = text or ""
    # "Remote (US)" -> "Remote US" so the region stays with the remote marker
    text = re.sub(r"remote\s*\(([^)]+)\)", r"remote \1", text, flags=re.I)
    text = re.sub(r"\((hq|headquarters)\)", "", text, flags=re.I)
    text = re.sub(r"\bn/a\b", "", text, flags=re.I)

    remote_regions: list[str] = []
    remote_segments = 0
    for seg in _SEGMENT_SPLIT.split(text):
        seg = seg.strip(" \t-–—,.")
        if not seg or seg.lower() in _NOISE:
            continue
        is_remote = bool(_REMOTE.search(seg))
        rest = _REMOTE.sub(" ", seg) if is_remote else seg
        rest = _FILLER.sub(" ", _WORKMODE.sub(" ", rest))
        if is_remote:
            remote_segments += 1
        last_country = None
        for part, kind, value, country in _resolve_parts(rest):
            code = part.strip(" \t-–—.()")
            if code in US_STATES and last_country == "US":  # "San Francisco, CA" is California
                kind, value, country = "state", code, "US"
            last_country = country or last_country
            if kind == "unknown":
                if value and value.lower() not in _NOISE and not is_remote:
                    _add(info.unresolved, value)
                    _add(info.places, value.lower())
                continue
            if kind in ("city", "state") and not is_remote:
                _add(info.places, value.lower())
            if is_remote:
                _add(remote_regions, value if kind in ("region", "country") else country)
            elif kind == "city":
                _add(info.cities, value)
                _add(info.countries, country)
            elif kind == "region":
                if value == "GLOBAL":
                    remote_regions.append("GLOBAL")
                else:
                    _add(info.regions, value)
            else:
                _add(info.countries, country)

    for c in extra_countries or []:
        if c and len(c) == 2:
            _add(info.countries, c.upper())

    wt = (workplace_type or "").lower()
    info.hybrid = wt == "hybrid" or bool(re.search(r"\bhybrid\b", text, re.I))
    # An explicit hybrid/on-site workplace type beats a bare remote flag; remote text in the
    # location string always counts.
    info.remote = remote_segments > 0 or wt == "remote" or (remote_flag and wt not in ("hybrid", "onsite", "on-site"))

    if info.remote:
        regions = [r for r in remote_regions if r != "GLOBAL"]
        if regions and not info.cities:
            # "Remote, Canada or US": countries beside a remote marker, with no on-site city, widen it
            regions += [c for c in info.regions + info.countries if c not in regions]
        nearby = info.regions + [c for c in info.countries if c not in info.regions]
        if regions:
            info.remote_scope, info.remote_regions, info.confidence = "regions", regions, 0.9
        elif "GLOBAL" in remote_regions:
            info.remote_scope, info.confidence = "global", 0.8
        elif nearby:
            # Remote by workplace type next to a place ("Europe" + remote), or "Remote" beside
            # on-site places: remote within those places.
            info.remote_scope, info.remote_regions = "regions", nearby
            info.confidence = 0.7 if remote_segments == 0 else 0.5
        else:
            info.remote_scope, info.confidence = "unknown", 0.3  # a bare "Remote" is not "anywhere"
    else:
        info.confidence = 0.9 if (info.cities or info.countries) and not info.unresolved else 0.5
    if not (info.cities or info.countries or info.remote or info.regions):
        info.confidence = 0.0
    return info
