from datetime import UTC, datetime, timedelta

from jobpilot.filters import apply_filters
from jobpilot.models import JobPosting, Preferences, Stage
from jobpilot.store import Store

NOW = datetime(2026, 12, 24, tzinfo=UTC)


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

    assert store.get("1")["id"] == a.id  # lookup by row number


def test_close_keeps_stage_and_reopen_restores(tmp_path):
    store = Store(tmp_path / "t.db")
    a = job()
    store.upsert([a])
    store.set_stage(a.id, Stage.SCORED)

    assert store.close_missing("greenhouse", "acme", seen_ids=set()) == 1
    row = store.get(a.id)
    assert row["is_open"] == 0 and row["closed_at"] and row["stage"] == Stage.SCORED
    assert store.query(stages=None) == []  # closed jobs hidden by default
    assert len(store.query(stages=None, open_only=False)) == 1
    assert store.close_missing("greenhouse", "acme", seen_ids=set()) == 0  # already closed

    store.upsert([a])
    row = store.get(a.id)
    assert row["is_open"] == 1 and row["reopened_count"] == 1 and row["stage"] == Stage.SCORED
    assert not store.events(kind="alert")


def test_closing_an_approved_job_raises_alert(tmp_path):
    store = Store(tmp_path / "t.db")
    a = job()
    store.upsert([a])
    store.set_stage(a.id, Stage.APPROVED)
    store.close_missing("greenhouse", "acme", seen_ids=set())
    [alert] = store.events(kind="alert")
    assert alert["job_id"] == a.id and "approved" in alert["detail_json"]


def test_new_listing_matching_open_job_is_duplicate(tmp_path):
    store = Store(tmp_path / "t.db")
    store.upsert([job()])
    store.upsert([job(source="lever", external_id="2")])
    row = store.get("lever:acme:2")
    assert row["duplicate_of"] == "greenhouse:acme:1" and row["stage"] == Stage.FILTERED_OUT


def test_new_listing_matching_closed_job_is_repost(tmp_path):
    store = Store(tmp_path / "t.db")
    store.upsert([job()])
    store.close_missing("greenhouse", "acme", set())
    assert store.upsert([job(external_id="2")]) == {"new": 1, "updated": 0, "duplicate": 0}
    row = store.get("greenhouse:acme:2")
    assert row["repost_of"] == "greenhouse:acme:1" and row["repost_count"] == 1
    assert row["stage"] == Stage.DISCOVERED and row["duplicate_of"] is None
    # a second repost after that one closes counts up
    store.close_missing("greenhouse", "acme", set())
    store.upsert([job(external_id="3")])
    assert store.get("greenhouse:acme:3")["repost_count"] == 2


def test_new_listing_matching_submitted_job_is_flagged(tmp_path):
    store = Store(tmp_path / "t.db")
    store.upsert([job()])
    store.set_stage("greenhouse:acme:1", Stage.SUBMITTED)
    store.close_missing("greenhouse", "acme", set())  # even after the original closes
    store.upsert([job(external_id="2")])
    row = store.get("greenhouse:acme:2")
    assert row["already_applied"] == 1 and row["stage"] == Stage.FILTERED_OUT
    assert "already applied" in row["filter_reasons"]
