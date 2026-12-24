import httpx
import pytest

from jobpilot.models import ApplyMethod
from jobpilot.sources import fetch_watchlist, parse_board_ref
from jobpilot.sources.ashby import AshbySource
from jobpilot.sources.greenhouse import GreenhouseSource
from jobpilot.sources.lever import LeverSource

GH = {"jobs": [{
    "id": 123, "title": " Data Engineer ", "company_name": "Stripe",
    "location": {"name": "Remote - US"}, "departments": [{"name": "Data"}],
    "content": "&lt;p&gt;Build &amp;amp; ship&lt;/p&gt;&lt;ul&gt;&lt;li&gt;SQL&lt;/li&gt;&lt;/ul&gt;",
    "absolute_url": "https://stripe.com/jobs/search?gh_jid=123",
    "first_published": "2026-12-01T10:00:00-05:00",
}]}

LEVER = [{
    "id": "abc", "text": "Analytics Engineer",
    "categories": {"location": "London", "team": "Data", "commitment": "Full-time"},
    "workplaceType": "hybrid", "descriptionPlain": "Intro",
    "lists": [{"text": "Requirements", "content": "<li>dbt</li>"}], "additionalPlain": "Benefits",
    "hostedUrl": "https://jobs.lever.co/acme/abc", "applyUrl": "https://jobs.lever.co/acme/abc/apply",
    "createdAt": 1764590400000,
    "salaryRange": {"min": 90000, "max": 120000, "currency": "GBP", "interval": "per-year-salary"},
}]

ASHBY = {"jobs": [
    {"id": "x1", "title": "ML Engineer", "location": "SF", "secondaryLocations": [{"location": "NYC"}],
     "isRemote": False, "workplaceType": "Hybrid", "isListed": True, "descriptionPlain": "Desc",
     "jobUrl": "https://jobs.ashbyhq.com/acme/x1", "applyUrl": "https://jobs.ashbyhq.com/acme/x1/application",
     "publishedAt": "2026-12-02T00:00:00.000+00:00",
     "compensation": {"compensationTierSummary": "$200K - $250K"}},
    {"id": "hidden", "title": "Unlisted", "isListed": False},
]}


def test_greenhouse_parse():
    [job] = GreenhouseSource().parse("stripe", GH)
    assert job.id == "greenhouse:stripe:123"
    assert job.title == "Data Engineer"
    assert job.remote
    assert job.description == "Build & ship\n\n- SQL"
    assert job.apply_url == "https://job-boards.greenhouse.io/stripe/jobs/123"
    assert job.apply_method == ApplyMethod.GREENHOUSE_FORM
    assert job.posted_at.year == 2026


def test_lever_parse():
    [job] = LeverSource().parse("acme", LEVER)
    assert job.company == "Acme"
    assert job.workplace_type == "hybrid" and not job.remote
    assert "Requirements\n- dbt" in job.description and "Benefits" in job.description
    assert job.compensation == "GBP 90,000 - 120,000 per year salary"
    assert job.posted_at is not None


def test_lever_eu_url():
    assert LeverSource().board_url("eu:acme") == "https://api.eu.lever.co/v0/postings/acme?mode=json"


def test_ashby_parse_skips_unlisted():
    jobs = AshbySource().parse("acme", ASHBY)
    assert [j.external_id for j in jobs] == ["x1"]
    assert jobs[0].location == "SF / NYC"
    assert jobs[0].compensation == "$200K - $250K"


def test_parse_board_ref():
    src, slug = parse_board_ref("lever:eu:acme")
    assert src.name == "lever" and slug == "eu:acme"
    with pytest.raises(ValueError):
        parse_board_ref("workday:acme")


def test_fetch_watchlist_reports_errors():
    def handler(request: httpx.Request):
        if "greenhouse" in request.url.host:
            return httpx.Response(200, json=GH)
        if "lever" in request.url.host:
            return httpx.Response(200, json={"ok": False, "error": "Document not found"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = fetch_watchlist(["greenhouse:stripe", "lever:nope", "ashby:nope"], client=client)
    assert report.per_board == {"greenhouse:stripe": 1}
    assert set(report.errors) == {"lever:nope", "ashby:nope"}


def test_watchlist_display_name():
    def handler(request: httpx.Request):
        return httpx.Response(200, json=LEVER)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = fetch_watchlist(["lever:acme=ACME Robotics"], client=client)
    assert report.jobs[0].company == "ACME Robotics"
    assert parse_board_ref("lever:eu:acme=Acme EU")[1] == "eu:acme"


def test_greenhouse_mode_only_location_uses_offices():
    payload = {"jobs": [{**GH["jobs"][0], "id": 9, "location": {"name": "Hybrid"},
                         "offices": [{"name": "Austin", "location": "Austin, TX, United States"},
                                     {"name": "London", "location": "London, United Kingdom"}]}]}
    [job] = GreenhouseSource().parse("cloudflare", payload)
    assert job.location == "Hybrid: Austin, TX, United States / London, United Kingdom"
    assert job.workplace_type == "hybrid" and not job.remote
    from jobpilot.enrich import enrich
    assert enrich(job).location.countries == ["US", "GB"]
    [dist] = GreenhouseSource().parse("cloudflare", {"jobs": [{**GH["jobs"][0], "location": {"name": "Distributed"}}]})
    assert dist.remote
