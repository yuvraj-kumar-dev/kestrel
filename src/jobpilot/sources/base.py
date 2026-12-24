"""Source adapter interface. A source turns a company board into normalized JobPostings."""

from __future__ import annotations

from abc import ABC, abstractmethod

from jobpilot.http import RetryingClient
from jobpilot.models import JobPosting


class BoardNotFound(Exception):
    """The company slug does not exist on this source."""


class Source(ABC):
    name: str
    # False when the ATS answers unknown companies like empty ones (200 + no jobs), so an
    # empty result proves nothing during company resolution.
    empty_board_exists: bool = True
    # True when the board list omits descriptions; hydrate() fetches them per job.
    needs_hydration: bool = False

    @abstractmethod
    def board_url(self, slug: str) -> str: ...

    @abstractmethod
    def parse(self, slug: str, payload) -> list[JobPosting]: ...

    def count_jobs(self, client: RetryingClient, slug: str) -> int:
        """Open jobs on a board, for company resolution. Override when a lighter call exists."""
        return len(self.fetch_board(client, slug))

    def exists_url(self, slug: str) -> str | None:
        """A cheap URL that answers 404 for unknown slugs, or None to probe with a full fetch."""
        return None

    def fetch_board(self, client: RetryingClient, slug: str) -> list[JobPosting]:
        resp = client.get(self.board_url(slug))
        if resp.status_code == 404:
            raise BoardNotFound(f"{self.name}:{slug}")
        resp.raise_for_status()
        payload = self.decode(resp)
        # Lever answers unknown slugs with 200 + {"ok": false}
        if isinstance(payload, dict) and payload.get("ok") is False:
            raise BoardNotFound(f"{self.name}:{slug}")
        return self.parse(slug, payload)

    def decode(self, resp):
        return resp.json()

    def hydrate(self, client: RetryingClient, job: JobPosting) -> JobPosting:
        """Fill in the description for sources whose list omits it. Default: unchanged."""
        return job


def prettify_slug(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()
