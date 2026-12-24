from datetime import datetime, timedelta, timezone

from jobpilot.filters import apply_filters
from jobpilot.models import JobPosting, Preferences, Stage
from jobpilot.store import Store

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)


def job(**kw) -> JobPosting:
    base = dict(source="greenhouse", company_slug="acme", external_id="1", company="Acme",
                title="Senior Data Engineer", location="New York, NY", url="u", apply_url="a",
                posted_at=NOW - timedelta(days=3), description="We use SQL.")
    return JobPosting(**{**base, **kw})


def test_passes_matching_job():
    prefs = Preferences(title_include=["data engineer"], locations=["New York"])
    assert apply_filters(job(), prefs, NOW).passed


def test_title_include_uses_word_boundaries():
    prefs = Preferences(title_include=["data"])
    assert not apply_filters(job(title="Database Administrator"), prefs, NOW).passed


def test_exclusions_and_age():
    prefs = Preferences(title_exclude=["senior"], max_age_days=1, description_exclude=["sql"])
    res = apply_filters(job(), prefs, NOW)
    assert not res.passed and len(res.reasons) == 3


def test_location_remote_rules():
    prefs = Preferences(locations=["London"])
    assert not apply_filters(job(), prefs, NOW).passed
    assert apply_filters(job(remote=True), prefs, NOW).passed
    assert not apply_filters(job(remote=True), Preferences(locations=["London"], remote_ok=False), NOW).passed
    assert not apply_filters(job(), Preferences(remote_only=True), NOW).passed


def test_blocklist():
    assert not apply_filters(job(), Preferences(company_blocklist=["acme"]), NOW).passed


def test_store_upsert_dedupe_and_close(tmp_path):
    store = Store(tmp_path / "t.db")
    a = job()
    same_job_other_source = job(source="lever", external_id="zz")
    assert store.upsert([a, same_job_other_source]) == {"new": 1, "updated": 0, "duplicate": 1}
    assert store.upsert([a])["updated"] == 1

    dup = store.get("lever:acme:zz")
    assert dup["stage"] == Stage.FILTERED_OUT and dup["duplicate_of"] == a.id

    # board answered but no longer lists the job -> closed; reappearing reopens it
    assert store.close_missing("greenhouse", "acme", seen_ids=set()) == 1
    assert store.get(a.id)["stage"] == Stage.CLOSED
    store.upsert([a])
    assert store.get(a.id)["stage"] == Stage.DISCOVERED
    assert store.get("1")["id"] == a.id  # lookup by row number
