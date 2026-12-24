"""Company name -> ATS board, by guessing slugs and probing every supported ATS in parallel."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx

from jobpilot.http import RetryingClient
from jobpilot.normalize import _COMPANY_SUFFIX
from jobpilot.sources import SOURCES
from jobpilot.sources.base import BoardNotFound, Source


@dataclass
class ProbeHit:
    source: str
    slug: str
    job_count: int
    name: str | None = None  # name reported by the ATS, if any

    @property
    def board(self) -> str:
        return f"{self.source}:{self.slug}"


def slug_candidates(company: str) -> list[str]:
    """'Hugging Face, Inc.' -> ['huggingface', 'hugging-face']."""
    s = company.strip()
    while (new := _COMPANY_SUFFIX.sub("", s)) != s:
        s = new
    words = re.findall(r"[a-z0-9]+", s.lower().replace("&", " and "))
    if not words:
        return []
    out = ["".join(words), "-".join(words)]
    if "and" in words:
        short = [w for w in words if w != "and"]
        out += ["".join(short), "-".join(short)]
    return list(dict.fromkeys(c for c in out if c))


def _probe(client: RetryingClient, source: Source, slug: str) -> ProbeHit | None:
    url = source.exists_url(slug)
    try:
        if url:
            resp = client.get(url)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("ok") is False:
                return None
        count = source.count_jobs(client, slug)
    except (BoardNotFound, httpx.HTTPError, ValueError):
        return None
    if not count and not source.empty_board_exists:
        return None  # the ATS cannot tell "no such company" from "no openings"
    name = payload.get("name") if url and isinstance(payload, dict) else None
    return ProbeHit(source.name, slug, count, name)


def find_companies(names: list[str], workers: int = 4) -> dict[str, list[ProbeHit]]:
    """Resolve several companies at once (one shared client, so per-host limits hold)."""
    client = RetryingClient(attempts=2)
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = pool.map(lambda n: find_company(n, client=client), names)
            return dict(zip(names, results, strict=True))
    finally:
        client.close()


def find_company(name: str, client: RetryingClient | None = None, sources: list[str] | None = None,
                 workers: int = 12) -> list[ProbeHit]:
    """All boards that exist for this company, most open jobs first."""
    own = client is None
    client = client or RetryingClient(attempts=2)
    pairs = [(SOURCES[s], slug) for s in (sources or SOURCES) for slug in slug_candidates(name)]
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            hits = [h for h in pool.map(lambda p: _probe(client, *p), pairs) if h]
    finally:
        if own:
            client.close()
    # the same board can match two slug guesses (e.g. case-insensitive ATSs)
    unique = {(h.source, h.slug.lower()): h for h in hits}
    return sorted(unique.values(), key=lambda h: (-h.job_count, h.source, h.slug))
