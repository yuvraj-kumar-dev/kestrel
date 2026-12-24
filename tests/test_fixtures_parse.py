"""Parsers against trimmed real public postings (tests/fixtures)."""

import pytest

from jobpilot.sources.ashby import AshbySource
from jobpilot.sources.greenhouse import GreenhouseSource
from jobpilot.sources.lever import LeverSource

CASES = [
    (GreenhouseSource(), "stripe", "greenhouse_stripe.json"),
    (LeverSource(), "palantir", "lever_palantir.json"),
    (AshbySource(), "openai", "ashby_openai.json"),
]


@pytest.mark.parametrize(("source", "slug", "name"), CASES)
def test_real_payloads_parse_completely(source, slug, name, fixture):
    jobs = source.parse(slug, fixture(name))
    assert len(jobs) >= 5
    for job in jobs:
        assert job.title and job.external_id and job.apply_url.startswith("https://")
        assert len(job.description) > 200, "description should survive HTML conversion"
        assert "<" not in job.description[:500], "no raw HTML in plain text"
        assert job.posted_at is not None
