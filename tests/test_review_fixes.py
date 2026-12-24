"""Regression tests for docs/STAGE1_REVIEW.md §6 (B1-B12), built from the review's own cases."""

from datetime import UTC, datetime, timedelta

import httpx

from kestrel.enrich import enrich
from kestrel.enrich.comp import parse_comp_text
from kestrel.enrich.eligibility import extract_seniority
from kestrel.enrich.location import parse_location
from kestrel.filters import apply_filters
from kestrel.http import RetryingClient
from kestrel.models import JobPosting, Preferences, Stage
from kestrel.sources.smartrecruiters import SmartRecruitersSource
from kestrel.store import Store

NOW = datetime(2026, 12, 24, tzinfo=UTC)


def job(**kw) -> JobPosting:
    base = dict(source="greenhouse", company_slug="acme", external_id="1", company="Acme",
                title="Senior Data Engineer", location="New York, NY", url="u", apply_url="a",
                posted_at=NOW - timedelta(days=3), description="We use SQL.")
    return JobPosting(**{**base, **kw})


# ---- B1: a duplicate whose original closes is promoted -------------------------------------

def test_b1_duplicate_promoted_when_original_closes(tmp_path):
    store = Store(tmp_path / "t.db")
    original = job()
    copy = job(source="lever", company_slug="acme", external_id="2")
    third = job(source="ashby", company_slug="acme", external_id="3")
    store.upsert([original])
    store.upsert([copy])
    store.upsert([third])
    assert store.get(copy.id)["duplicate_of"] == original.id

    store.close_missing("greenhouse", "acme", seen_ids=set())  # the Greenhouse original closes
    c, t = store.get(copy.id), store.get(third.id)
    assert c["duplicate_of"] is None and c["stage"] == Stage.DISCOVERED.value  # filtered on its own next
    assert t["duplicate_of"] == copy.id  # re-pointed at the new canonical row
    assert store.events(copy.id, kind="promoted")
    store.close()


def test_b1_sibling_root_promoted(tmp_path):
    store = Store(tmp_path / "t.db")
    ny, sf, sea = (job(external_id=str(i), location=loc) for i, loc in
                   ((1, "New York, NY"), (2, "San Francisco, CA"), (3, "Seattle, WA")))
    for j in (ny, sf, sea):
        store.upsert([j])
    assert store.get(sf.id)["sibling_of"] == ny.id
    store.close_missing("greenhouse", "acme", seen_ids={sf.id, sea.id})
    assert store.get(sf.id)["sibling_of"] is None and store.get(sea.id)["sibling_of"] == sf.id
    store.close()


# ---- B2: remote scope ----------------------------------------------------------------------

def test_b2_remote_scope_not_global():
    us = parse_location("Remote in the US")
    assert (us.remote_scope, us.remote_regions) == ("regions", ["US"])
    eu = parse_location("Europe", "remote")  # Ashby location="Europe" + workplaceType=remote
    assert (eu.remote_scope, eu.remote_regions, eu.unresolved) == ("regions", ["EUROPE"], [])
    anywhere_us = parse_location("Anywhere in the US")
    assert anywhere_us.remote and anywhere_us.remote_regions == ["US"]
    bare = parse_location("Remote")
    assert bare.remote_scope == "unknown" and bare.confidence < 0.5
    assert parse_location("Remote - Worldwide").remote_scope == "global"


def test_b2_non_us_user_no_longer_passes_us_only():
    prefs = Preferences(remote_regions=["GB"], home_country="GB")
    for loc, wt in (("Remote in the US", ""), ("Anywhere in the US", ""), ("Europe", "remote")):
        res = apply_filters(job(location=loc, workplace_type=wt, remote=True), prefs, NOW)
        assert res.passed == (loc == "Europe"), (loc, res.reasons)  # GB is in Europe


def test_b2_remote_unknown_policy():
    j = job(location="Remote", remote=True)
    assert apply_filters(j, Preferences(remote_regions=["US"]), NOW).passed
    res = apply_filters(j, Preferences(remote_regions=["US"], remote_unknown_policy="fail"), NOW)
    assert not res.passed and "names no region" in res.reasons[0]


# ---- B3 / B4 / B9: pay -----------------------------------------------------------------------

def test_b3_period_after_amount():
    c = parse_comp_text("Salary: $10,500 per month")
    assert (c.period, c.annual_max, c.period_source) == ("month", 126_000, "explicit")
    assert parse_comp_text("The base salary range is $40/hr").period == "hour"


def test_b4_low_confidence_pay_never_rejects():
    prefs = Preferences(salary_floor=150_000)
    single = job(description="Compensation: $120k")  # one number, confidence 0.5
    assert apply_filters(single, prefs, NOW).passed
    ranged = job(description="The salary range for this role is $100,000 - $120,000 per year.")
    assert not apply_filters(ranged, prefs, NOW).passed


def test_b9_more_pay_formats():
    cases = {
        "Salary: 80.000 - 95.000 EUR per year": ("EUR", 80_000, 95_000),
        "Salary 60.000 €": ("EUR", 60_000, 60_000),
        "Salary: EUR 80k": ("EUR", 80_000, 80_000),
        "CTC: 12-18 LPA": ("INR", 1_200_000, 1_800_000),
        "Salary 25 lakhs per annum": ("INR", 2_500_000, 2_500_000),
        "Salary up to 1.2 crore": ("INR", 12_000_000, 12_000_000),
    }
    for text, want in cases.items():
        c = parse_comp_text(text)
        assert (c.currency, c.annual_min, c.annual_max) == want, text
    assert parse_comp_text("We serve 1 lakh users every day") is None


# ---- B5: hybrid is never remote ------------------------------------------------------------

def test_b5_remote_column_follows_enrichment(tmp_path):
    store = Store(tmp_path / "t.db")
    hybrid = job(source="ashby", company_slug="openai", external_id="h", location="San Francisco",
                 workplace_type="hybrid", remote=True)  # Ashby: isRemote=true + workplaceType=hybrid
    store.upsert([hybrid])
    assert store.get(hybrid.id)["remote"] == 0
    store.close()


# ---- B6: empty boards ----------------------------------------------------------------------

def test_b6_first_fetch_with_zero_jobs_is_empty(tmp_path):
    store = Store(tmp_path / "t.db")
    store.record_board("lever", "spotify", job_count=0)
    assert store.board_health()[0]["status"] == "empty"
    store.close()


# ---- B7: a capped crawl closes nothing -----------------------------------------------------

def test_b7_capped_crawl_is_incomplete(fixture):
    page = fixture("smartrecruiters_boschgroup.json")

    def handler(request):
        return httpx.Response(200, json={"totalFound": 5000, "content": page["content"]})

    client = RetryingClient(httpx.Client(transport=httpx.MockTransport(handler)))
    got = SmartRecruitersSource().fetch_board(client, "BoschGroup", max_jobs=200)
    assert not got.complete


def test_b7_pipeline_skips_close_for_incomplete(tmp_path, monkeypatch):
    from kestrel import pipeline
    from kestrel.config import init_workspace, load_workspace
    from kestrel.sources import FetchReport

    init_workspace(tmp_path)
    ws = load_workspace(tmp_path)
    store = Store(ws.db_path)
    live = job(source="smartrecruiters", company_slug="BoschGroup", external_id="past-the-cap")
    store.upsert([live])
    monkeypatch.setattr(pipeline, "fetch_watchlist", lambda refs, **kw: FetchReport(
        jobs=[], per_board={"smartrecruiters:BoschGroup": 2000}, incomplete={"smartrecruiters:BoschGroup"}))
    res = pipeline.discover(ws, store, ["smartrecruiters:BoschGroup"])
    assert res.closed == 0 and store.get(live.id)["is_open"] == 1
    store.close()


# ---- B8 / B11: synonyms and normalized companies -------------------------------------------

def test_b8_title_synonyms():
    prefs = Preferences(title_include=["machine learning engineer"])
    assert apply_filters(job(title="Senior ML Engineer"), prefs, NOW).passed
    assert apply_filters(job(title="Machine Learning Engineer"), Preferences(title_include=["ML engineer"]), NOW).passed
    assert not apply_filters(job(title="Sr. Data Eng"), Preferences(title_exclude=["senior"]), NOW).passed
    assert not apply_filters(job(title="Trust Engineer"), Preferences(title_include=["rust"]), NOW).passed


def test_b11_blocklist_normalized():
    prefs = Preferences(company_blocklist=["Meta"])
    assert not apply_filters(job(company="Meta Platforms, Inc."), prefs, NOW).passed
    assert apply_filters(job(company="Metabase"), prefs, NOW).passed


# ---- B10: work-mode words are not places ---------------------------------------------------

def test_b10_workmode_words_not_unresolved():
    for text in ("Hybrid", "San Francisco, CA (In-Office)", "New York - Travel Required", "Hybrid: Austin, TX"):
        assert parse_location(text).unresolved == [], text


# ---- B12: every years mention is kept ------------------------------------------------------

def test_b12_years_mentions():
    s = extract_seniority("", "We have 15+ years in business. You have 5+ years of experience with Python.")
    assert [(m.years, m.requirement) for m in s.years_mentions] == [(15, False), (5, True)]
    assert s.years_min == 5
    assert "15+ years in business" in s.years_mentions[0].text


def test_enrich_version_bumped():
    assert enrich(job()).version >= 5


# ---- found in the live re-check -------------------------------------------------------------

def test_country_wide_posting_covers_preferred_cities():
    prefs = Preferences(locations=["San Francisco", "Seattle"])
    assert apply_filters(job(location="United States"), prefs, NOW).passed
    assert not apply_filters(job(location="Canada"), prefs, NOW).passed
    assert not apply_filters(job(location="Austin, TX"), prefs, NOW).passed  # a named city elsewhere


def test_unknown_location_is_not_a_mismatch():
    assert apply_filters(job(location="N/A"), Preferences(locations=["Seattle"]), NOW).passed


def test_greenhouse_na_location_uses_offices():
    from kestrel.sources.greenhouse import _location

    assert _location({"location": {"name": "N/A"}, "offices": [{"name": "US", "location": None}]})[0] == "US"
