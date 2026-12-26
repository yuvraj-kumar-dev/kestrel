"""Map careers and job URLs to (source, slug[, job id]).

One table of patterns per ATS. Board slugs feed the watchlist; job ids let any link
(search results, aggregators, emails) resolve to the canonical posting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit


@dataclass(frozen=True)
class AtsRef:
    source: str
    slug: str
    job_id: str | None = None

    @property
    def board(self) -> str:
        return f"{self.source}:{self.slug}"


# (source, host regex, path regex). Named groups: slug, job. Host and path match case-insensitively.
_PATTERNS: list[tuple[str, str, str]] = [
    ("greenhouse", r"(job-)?boards(\.eu)?\.greenhouse\.io", r"^/(?P<slug>[\w-]+)(/jobs/(?P<job>\d+))?/?$"),
    ("greenhouse", r"boards-api\.greenhouse\.io", r"^/v1/boards/(?P<slug>[\w-]+)(/jobs(/(?P<job>\d+))?)?/?$"),
    ("lever", r"jobs\.lever\.co", r"^/(?P<slug>[\w.-]+)(/(?P<job>[0-9a-f-]{36}))?(/apply)?/?$"),
    ("lever-eu", r"jobs\.eu\.lever\.co", r"^/(?P<slug>[\w.-]+)(/(?P<job>[0-9a-f-]{36}))?(/apply)?/?$"),
    ("lever", r"api\.lever\.co", r"^/v0/postings/(?P<slug>[\w.-]+)(/(?P<job>[0-9a-f-]{36}))?/?$"),
    ("ashby", r"jobs\.ashbyhq\.com", r"^/(?P<slug>[^/]+)(/(?P<job>[0-9a-f-]{36}))?(/application)?/?$"),
    ("ashby", r"api\.ashbyhq\.com", r"^/posting-api/job-board/(?P<slug>[^/]+)/?$"),
    ("smartrecruiters", r"(jobs|careers)\.smartrecruiters\.com", r"^/(?P<slug>[\w-]+)(/(?P<job>\d+)[^/]*)?/?$"),
    ("smartrecruiters", r"api\.smartrecruiters\.com",
     r"^/v1/companies/(?P<slug>[\w-]+)/postings(/(?P<job>\d+))?/?$"),
    ("workable", r"apply\.workable\.com", r"^/(?!j/|api/)(?P<slug>[\w-]+)(/j/(?P<job>[0-9A-F]{6,}))?(/apply)?/?$"),
    ("workable", r"apply\.workable\.com", r"^/api/v\d/(widget/)?accounts/(?P<slug>[\w-]+)/?.*$"),
]

# Patterns whose slug is the host's first label: {slug}.recruitee.com, {slug}.jobs.personio.de
_SUBDOMAIN_PATTERNS: list[tuple[str, str, str | None]] = [
    ("recruitee", r"(?P<slug>[\w-]+)\.recruitee\.com", r"^/o/(?P<job>[\w-]+)"),
    ("personio", r"(?P<slug>[\w-]+)\.jobs\.personio\.(de|com)", r"^/job/(?P<job>\d+)"),
    ("workable", r"(?P<slug>(?!apply\b|www\b)[\w-]+)\.workable\.com", r"^/j/(?P<job>[0-9A-F]{6,})"),
    ("keka", r"(?P<slug>(?!www\b|app\b|cdn\b)[\w-]+)\.keka\.com", r"^/careers/jobdetails/(?P<job>\d+)"),
]


def _normalize(url: str) -> str:
    url = url.strip()
    return url if re.match(r"^https?://", url, re.I) else "https://" + url


def parse_ats_url(url: str) -> AtsRef | None:
    """Return the ATS board (and job id, when the URL names one), or None if unknown."""
    parts = urlsplit(_normalize(url))
    host, path = (parts.hostname or "").lower(), parts.path
    query = parse_qs(parts.query)

    # Greenhouse embeds: boards.greenhouse.io/embed/job_board?for=stripe  /embed/job_app?for=x&token=123
    if re.fullmatch(r"(job-)?boards(\.eu)?\.greenhouse\.io", host) and path.startswith("/embed/"):
        slug = (query.get("for") or [None])[0]
        job = (query.get("token") or [None])[0]
        return AtsRef("greenhouse", slug, job) if slug else None

    for source, host_re, job_re in _SUBDOMAIN_PATTERNS:
        if m := re.fullmatch(host_re, host):
            jm = re.match(job_re, path, re.I) if job_re else None
            return AtsRef(source, m.group("slug"), jm.group("job") if jm else None)

    for source, host_re, path_re in _PATTERNS:
        if not re.fullmatch(host_re, host):
            continue
        m = re.match(path_re, path, re.I)
        if not m or "slug" not in m.groupdict() or not m.group("slug"):
            continue
        slug = m.group("slug")
        if source == "lever-eu":
            source, slug = "lever", f"eu:{slug}"
        return AtsRef(source, slug, m.groupdict().get("job"))
    return None


# ---- apply-URL resolution (1.5-13) -----------------------------------------------------------

_APPLY_METHOD = {
    "greenhouse": "greenhouse_form", "lever": "lever_form", "ashby": "ashby_form",
    "smartrecruiters": "smartrecruiters_form", "recruitee": "recruitee_form",
    "workable": "workable_form", "personio": "personio_form", "keka": "keka_form",
}


@dataclass(frozen=True)
class ResolvedUrl:
    url: str
    apply_method: str  # ApplyMethod value
    ats: AtsRef | None = None
    job_key: str | None = None  # jobs.id when the posting is in the database
    note: str = ""


def _assisted_or_external(url: str) -> ResolvedUrl:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host.endswith("myworkdayjobs.com") or host.endswith("myworkdaysite.com") or ".wd" in host and "workday" in host:
        return ResolvedUrl(url, "workday_assisted", note="Workday: no public apply API; assisted mode only")
    if re.search(r"(^|\.)indeed\.[a-z.]+$", host):
        jk = (parse_qs(parts.query).get("jk") or parse_qs(parts.query).get("vjk") or [None])[0]
        return ResolvedUrl(url, "indeed_assisted",
                           note=f"Indeed job {jk}: if it links to a company ATS, resolve that link instead"
                           if jk else "Indeed: assisted mode only")
    if re.search(r"(^|\.)(linkedin|glassdoor)\.", host):
        return ResolvedUrl(url, "external", note="LinkedIn/Glassdoor are not automated (terms of service)")
    return ResolvedUrl(url, "external", note="unknown site: manual only")


def resolve_url(url: str, lookup=None) -> ResolvedUrl:
    """Map any job URL to a canonical ATS posting and how it can be applied to.

    `lookup(ats_ref_or_none, url)` may return a jobs.id from the database; it handles links that
    do not carry everything (Workable /j/{code}, company-site ?gh_jid=, Recruitee custom domains).
    """
    url = _normalize(url)
    ref = parse_ats_url(url)
    if ref is None:
        query = parse_qs(urlsplit(url).query)
        if gh_jid := (query.get("gh_jid") or [None])[0]:  # Greenhouse job on the company's own site
            ref = AtsRef("greenhouse", "", gh_jid)
        elif m := re.fullmatch(r"/j/([0-9A-F]{6,})/?(apply/?)?", urlsplit(url).path, re.I):
            if (urlsplit(url).hostname or "").lower() == "apply.workable.com":
                ref = AtsRef("workable", "", m.group(1))
    key = lookup(ref, url) if lookup else None
    if ref is None:
        if key:
            source = key.split(":", 1)[0]
            return ResolvedUrl(url, _APPLY_METHOD.get(source, "external"), None, key, "matched a stored posting")
        return _assisted_or_external(url)
    note = "" if ref.slug else "company not in the URL; matched by job id" if key else \
        "company not in the URL; run discover on the company's board to resolve it"
    return ResolvedUrl(url, _APPLY_METHOD[ref.source], ref, key, note)
