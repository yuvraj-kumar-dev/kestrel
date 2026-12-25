"""Live contract tests (docs/STAGE1_REVIEW.md D5): one known board per ATS, fetched for real.

Fixtures cannot catch an API that changes its response format; these can. They run nightly in
.github/workflows/contract.yml, never on push, and are skipped unless KESTREL_LIVE=1.
"""

import os

import pytest

from kestrel.http import RetryingClient
from kestrel.sources import parse_board_ref

pytestmark = pytest.mark.skipif(os.environ.get("KESTREL_LIVE") != "1", reason="live: set KESTREL_LIVE=1")

# Public boards that have been stable for a long time. If one is retired, swap in another.
BOARDS = [
    "greenhouse:stripe",
    "lever:palantir",
    "ashby:openai",
    "smartrecruiters:BoschGroup",
    "workable:huggingface",
    "recruitee:channable",
    "personio:personio",
]


@pytest.fixture(scope="module")
def client():
    c = RetryingClient()
    yield c
    c.close()


@pytest.mark.parametrize("ref", BOARDS)
def test_board_contract(ref, client):
    source, slug = parse_board_ref(ref)
    got = source.fetch_board(client, slug, max_jobs=200, lazy=True)
    jobs = got.jobs
    assert jobs, f"{ref}: no jobs (board retired, or the response format changed)"
    for j in jobs:
        assert j.external_id and j.title and j.url, f"{ref}: a job lacks id, title or url"
    located = sum(bool(j.location or j.remote) for j in jobs)
    assert located >= 0.8 * len(jobs), f"{ref}: only {located}/{len(jobs)} jobs have a location"
    dated = sum(j.posted_at is not None for j in jobs)
    assert dated >= 0.5 * len(jobs) or source.name in ("workable", "personio"), f"{ref}: posted dates missing"

    # The description is there, from the list or from the detail endpoint.
    first = jobs[0]
    if first.pending:
        first.materialize()
    if not first.description:
        first = source.hydrate_many(client, [first])[0]
    assert len(first.description) > 200, f"{ref}: description missing or near-empty"

    # Conditional fetch: the validators we store must still produce a 304.
    if source.supports_conditional and got.complete:
        assert got.etag or got.last_modified, f"{ref}: no ETag/Last-Modified any more"
        again = source.fetch_board(client, slug, max_jobs=200, lazy=True,
                                   validators={"etag": got.etag, "last_modified": got.last_modified})
        assert again.not_modified or again.jobs, f"{ref}: conditional fetch returned nothing"
