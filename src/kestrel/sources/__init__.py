"""Source registry and the watchlist fetcher."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import httpx

from kestrel.http import RetryingClient
from kestrel.models import JobPosting
from kestrel.sources.ashby import AshbySource
from kestrel.sources.base import BoardFetch as BoardFetch  # noqa: F401  (re-export)
from kestrel.sources.base import BoardNotFound, Source
from kestrel.sources.greenhouse import GreenhouseSource
from kestrel.sources.keka import KekaSource
from kestrel.sources.lever import LeverSource
from kestrel.sources.personio import PersonioSource
from kestrel.sources.recruitee import RecruiteeSource
from kestrel.sources.smartrecruiters import SmartRecruitersSource
from kestrel.sources.workable import WorkableSource

SOURCES: dict[str, Source] = {s.name: s for s in (
    GreenhouseSource(), LeverSource(), AshbySource(),
    SmartRecruitersSource(), RecruiteeSource(), WorkableSource(), PersonioSource(), KekaSource(),
)}


def board_name(ref: str) -> str | None:
    """Display name from 'ashby:openai=OpenAI', else None."""
    _, _, name = ref.partition("=")
    return name.strip() or None


def parse_board_ref(ref: str) -> tuple[Source, str]:
    """'greenhouse:stripe' -> (GreenhouseSource, 'stripe'). Lever EU: 'lever:eu:acme'.
    An optional '=Display Name' suffix is ignored here (see board_name)."""
    ref = ref.partition("=")[0].strip()
    name, _, slug = ref.partition(":")
    if name not in SOURCES or not slug:
        raise ValueError(f"Bad board reference {ref!r}; expected one of {list(SOURCES)} like 'greenhouse:stripe'")
    return SOURCES[name], slug


@dataclass
class FetchReport:
    jobs: list[JobPosting] = field(default_factory=list)
    per_board: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    incomplete: set[str] = field(default_factory=set)  # boards cut short by a job cap


@dataclass
class BoardResult:
    ref: str
    fetch: BoardFetch | None = None  # None when the fetch failed
    error: str | None = None


def iter_watchlist(refs: list[str], client: RetryingClient, workers: int = 16, caps: dict[str, int] | None = None,
                   validators: dict[str, dict] | None = None, lazy: bool = False) -> Iterator[BoardResult]:
    """Fetch boards concurrently (at most 4 requests per host, with retries) and yield each one
    as it finishes. validators: {"source:slug": {"etag", "last_modified"}} for conditional fetch."""
    caps, validators = caps or {}, validators or {}

    def one(ref: str) -> BoardFetch:
        source, slug = parse_board_ref(ref)
        base = ref.partition("=")[0]
        got = source.fetch_board(client, slug, caps.get(base) or caps.get("default"),
                                 validators.get(f"{source.name}:{slug}"), lazy=lazy)
        if name := board_name(ref):
            for job in got.jobs:
                job.company = name
        return got

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(one, ref): ref for ref in refs}
        for fut in as_completed(futures):
            ref = futures[fut]
            try:
                yield BoardResult(ref, fut.result())
            except BoardNotFound:
                yield BoardResult(ref, error="board not found (check the slug)")
            except (httpx.HTTPError, ValueError) as exc:
                yield BoardResult(ref, error=f"{type(exc).__name__}: {exc}")


def fetch_watchlist(refs: list[str], client: httpx.Client | RetryingClient | None = None,
                    workers: int = 16, caps: dict[str, int] | None = None) -> FetchReport:
    """Fetch every board, descriptions rendered, and collect the results."""
    report = FetchReport()
    own_client = not isinstance(client, RetryingClient)
    client = client if isinstance(client, RetryingClient) else RetryingClient(client)
    try:
        for res in iter_watchlist(refs, client, workers, caps):
            if res.error:
                report.errors[res.ref] = res.error
                continue
            report.jobs.extend(res.fetch.jobs)
            report.per_board[res.ref] = len(res.fetch.jobs)
            if not res.fetch.complete:
                report.incomplete.add(res.ref)
    finally:
        if own_client:
            client.close()
    return report
