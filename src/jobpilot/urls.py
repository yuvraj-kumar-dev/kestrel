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
]


def parse_ats_url(url: str) -> AtsRef | None:
    """Return the ATS board (and job id, when the URL names one), or None if unknown."""
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parts = urlsplit(url)
    host, path = (parts.hostname or "").lower(), parts.path
    query = parse_qs(parts.query)

    # Greenhouse embeds: boards.greenhouse.io/embed/job_board?for=stripe  /embed/job_app?for=x&token=123
    if re.fullmatch(r"(job-)?boards(\.eu)?\.greenhouse\.io", host) and path.startswith("/embed/"):
        slug = (query.get("for") or [None])[0]
        job = (query.get("token") or [None])[0]
        return AtsRef("greenhouse", slug, job) if slug else None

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
