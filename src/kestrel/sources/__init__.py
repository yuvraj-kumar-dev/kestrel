"""Source registry and the watchlist fetcher."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx

from kestrel.http import RetryingClient
from kestrel.models import JobPosting
from kestrel.sources.ashby import AshbySource
from kestrel.sources.base import BoardFetch as BoardFetch  # noqa: F401  (re-export)
from kestrel.sources.base import BoardNotFound, Source
from kestrel.sources.greenhouse import GreenhouseSource
from kestrel.sources.lever import LeverSource
from kestrel.sources.personio import PersonioSource
from kestrel.sources.recruitee import RecruiteeSource
from kestrel.sources.smartrecruiters import SmartRecruitersSource
from kestrel.sources.workable import WorkableSource

SOURCES: dict[str, Source] = {s.name: s for s in (
    GreenhouseSource(), LeverSource(), AshbySource(),
    SmartRecruitersSource(), RecruiteeSource(), WorkableSource(), PersonioSource(),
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


def fetch_watchlist(refs: list[str], client: httpx.Client | RetryingClient | None = None,
                    workers: int = 8, caps: dict[str, int] | None = None) -> FetchReport:
    """Fetch boards concurrently (at most 4 requests per host at a time, with retries)."""
    report = FetchReport()
    own_client = not isinstance(client, RetryingClient)
    client = client if isinstance(client, RetryingClient) else RetryingClient(client)

    def one(ref: str):
        source, slug = parse_board_ref(ref)
        base = ref.partition("=")[0]
        got = source.fetch_board(client, slug, (caps or {}).get(base) or (caps or {}).get("default"))
        if name := board_name(ref):
            for job in got.jobs:
                job.company = name
        return ref, got

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(one, ref): ref for ref in refs}
            for fut, ref in futures.items():
                try:
                    _, got = fut.result()
                    report.jobs.extend(got.jobs)
                    report.per_board[ref] = len(got.jobs)
                    if not got.complete:
                        report.incomplete.add(ref)
                except BoardNotFound:
                    report.errors[ref] = "board not found (check the slug)"
                except (httpx.HTTPError, ValueError) as exc:
                    report.errors[ref] = f"{type(exc).__name__}: {exc}"
    finally:
        if own_client:
            client.close()
    return report
