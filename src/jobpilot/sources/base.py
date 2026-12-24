"""Source adapter interface. A source turns a company board into normalized JobPostings."""

from __future__ import annotations

from abc import ABC, abstractmethod

import httpx

from jobpilot.models import JobPosting

USER_AGENT = "jobpilot/0.1 (personal job search tool)"


class BoardNotFound(Exception):
    """The company slug does not exist on this source."""


class Source(ABC):
    name: str

    @abstractmethod
    def board_url(self, slug: str) -> str: ...

    @abstractmethod
    def parse(self, slug: str, payload) -> list[JobPosting]: ...

    def fetch_board(self, client: httpx.Client, slug: str) -> list[JobPosting]:
        resp = client.get(self.board_url(slug), headers={"User-Agent": USER_AGENT})
        if resp.status_code == 404:
            raise BoardNotFound(f"{self.name}:{slug}")
        resp.raise_for_status()
        payload = resp.json()
        # Lever answers unknown slugs with 200 + {"ok": false}
        if isinstance(payload, dict) and payload.get("ok") is False:
            raise BoardNotFound(f"{self.name}:{slug}")
        return self.parse(slug, payload)


def prettify_slug(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()
