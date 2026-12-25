"""Source adapter interface. A source turns a company board into normalized JobPostings."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from kestrel.http import RetryingClient
from kestrel.models import JobPosting


class BoardNotFound(Exception):
    """The company slug does not exist on this source."""


@dataclass
class BoardFetch:
    jobs: list[JobPosting] = field(default_factory=list)
    # False when the crawl stopped early (a job cap): jobs past the cut are not "missing",
    # so nothing may be closed from this fetch.
    complete: bool = True
    # The board answered 304 Not Modified to our validators: nothing changed, nothing closed.
    not_modified: bool = False
    etag: str | None = None
    last_modified: str | None = None


class Source(ABC):
    name: str
    # False when the ATS answers unknown companies like empty ones (200 + no jobs), so an
    # empty result proves nothing during company resolution.
    empty_board_exists: bool = True
    # True when the board list omits descriptions; hydrate() fetches them per job.
    needs_hydration: bool = False
    # The board URL answers If-None-Match / If-Modified-Since with 304 (verified per source).
    supports_conditional: bool = False

    @abstractmethod
    def board_url(self, slug: str) -> str: ...

    @abstractmethod
    def parse(self, slug: str, payload, lazy: bool = False) -> list[JobPosting]:
        """Board payload -> postings. lazy=True leaves descriptions unrendered (job.pending);
        call job.materialize() for the ones you keep."""

    def _emit(self, job: JobPosting, render, lazy: bool) -> JobPosting:
        job.change_key = self.change_key(job.raw)
        job.defer(render)
        return job if lazy else job.materialize()

    def count_jobs(self, client: RetryingClient, slug: str) -> int:
        """Open jobs on a board, for company resolution. Override when a lighter call exists."""
        return len(self.fetch_board(client, slug).jobs)

    def exists_url(self, slug: str) -> str | None:
        """A cheap URL that answers 404 for unknown slugs, or None to probe with a full fetch."""
        return None

    def change_key(self, raw: dict) -> str:
        """Fingerprint of one source item: equal keys mean nothing about the job changed, so it
        need not be sanitized, enriched or rewritten (PF2)."""
        return hashlib.sha1(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()

    @staticmethod
    def conditional_headers(validators: dict | None) -> dict:
        v = validators or {}
        h = {}
        if v.get("etag"):
            h["If-None-Match"] = v["etag"]
        if v.get("last_modified"):
            h["If-Modified-Since"] = v["last_modified"]
        return h

    def fetch_board(self, client: RetryingClient, slug: str, max_jobs: int | None = None,
                    validators: dict | None = None, lazy: bool = False) -> BoardFetch:
        """validators: {"etag", "last_modified"} from the last complete fetch, or None."""
        headers = self.conditional_headers(validators) if self.supports_conditional else {}
        resp = client.get(self.board_url(slug), headers=headers or None)
        if resp.status_code == 304:
            return BoardFetch(not_modified=True, etag=validators.get("etag"),
                              last_modified=validators.get("last_modified"))
        if resp.status_code == 404:
            raise BoardNotFound(f"{self.name}:{slug}")
        resp.raise_for_status()
        payload = self.decode(resp)
        # Lever answers unknown slugs with 200 + {"ok": false}
        if isinstance(payload, dict) and payload.get("ok") is False:
            raise BoardNotFound(f"{self.name}:{slug}")
        return BoardFetch(self.parse(slug, payload, lazy=lazy), etag=resp.headers.get("etag"),
                          last_modified=resp.headers.get("last-modified"))

    def decode(self, resp):
        return resp.json()

    def hydrate(self, client: RetryingClient, job: JobPosting) -> JobPosting:
        """Fill in the description for sources whose list omits it. Default: unchanged."""
        return job

    def hydrate_many(self, client: RetryingClient, jobs: list[JobPosting]) -> list[JobPosting]:
        """Full postings for stored light rows. Default: one fresh board fetch per company,
        matched by id (jobs no longer listed are skipped)."""
        out = []
        for slug in {j.company_slug for j in jobs}:
            want = {j.external_id for j in jobs if j.company_slug == slug}
            got = self.fetch_board(client, slug, lazy=True)
            out += [j.materialize() for j in got.jobs if j.external_id in want]
        return out


def prettify_slug(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()
