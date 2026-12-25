from datetime import UTC, datetime, timedelta

from kestrel.filters import apply_filters
from kestrel.models import JobPosting, Preferences, Stage
from kestrel.store import Store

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
    assert store.upsert([a, same_job_other_source]) == {"new": 1, "updated": 0, "duplicate": 1, "unchanged": 0}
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
    assert store.upsert([job(external_id="2")]) == {"new": 1, "updated": 0, "duplicate": 0, "unchanged": 0}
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


# ---- filters on enriched fields (1.5-07) ------------------------------------

def test_remote_scope_vs_remote_regions():
    emea = job(location="Remote, EMEA")
    us = job(location="US - Remote")
    prefs = Preferences(remote_only=True, remote_regions=["US"])
    assert not apply_filters(emea, prefs, NOW).passed
    assert "remote only within EMEA" in apply_filters(emea, prefs, NOW).reasons[0]
    assert apply_filters(us, prefs, NOW).passed
    # home_country stands in for remote_regions; an on-site option at home also passes
    assert not apply_filters(emea, Preferences(home_country="US"), NOW).passed
    assert apply_filters(job(location="New York / Remote (EU)"), Preferences(home_country="US"), NOW).passed
    assert not apply_filters(job(location="London, UK"), Preferences(home_country="US"), NOW).passed


def test_preferred_city_aliases():
    assert apply_filters(job(location="New York City"), Preferences(locations=["NYC"]), NOW).passed
    assert apply_filters(job(location="San Francisco, CA"), Preferences(locations=["United States"]), NOW).passed


def test_salary_floor():
    paid = job(description="The salary range for this role is $120,000 - $140,000.")
    assert not apply_filters(paid, Preferences(salary_floor=150000), NOW).passed
    assert apply_filters(paid, Preferences(salary_floor=130000), NOW).passed
    unknown = job(description="Great benefits.")
    assert apply_filters(unknown, Preferences(salary_floor=150000), NOW).passed
    assert not apply_filters(unknown, Preferences(salary_floor=150000, salary_unknown_policy="fail"), NOW).passed
    eur = job(description="Salary range €90,000 - €110,000.")
    assert apply_filters(eur, Preferences(salary_floor=150000), NOW).passed  # other currency counts as unknown


def test_sponsorship_and_clearance():
    no_visa = job(description="We are unable to sponsor visas for this role.")
    assert not apply_filters(no_visa, Preferences(needs_sponsorship=True), NOW).passed
    assert apply_filters(no_visa, Preferences(), NOW).passed
    cleared = job(description="Active TS/SCI with polygraph.")
    assert not apply_filters(cleared, Preferences(), NOW).passed  # exclude_clearance defaults to true
    assert apply_filters(cleared, Preferences(exclude_clearance=False), NOW).passed
    nice = job(description="Security clearance is a plus.")
    assert apply_filters(nice, Preferences(), NOW).passed


def test_seniority_band():
    prefs = Preferences(seniority_min="senior", seniority_max="staff")
    assert apply_filters(job(title="Senior Data Engineer"), prefs, NOW).passed
    assert apply_filters(job(title="Staff Data Engineer"), prefs, NOW).passed
    assert not apply_filters(job(title="Data Engineer II"), prefs, NOW).passed
    assert not apply_filters(job(title="Director of Data Engineering"), prefs, NOW).passed
    assert apply_filters(job(title="Data Engineer"), prefs, NOW).passed  # unknown level passes


def test_enrichment_is_stored_and_reloaded(tmp_path):
    store = Store(tmp_path / "t.db")
    store.upsert([job(location="US - Remote", description="Salary range $100,000 - $120,000.")])
    from kestrel.store import row_to_posting
    loaded = row_to_posting(store.get("1"))
    assert loaded.enrichment.location.remote_regions == ["US"]
    assert loaded.enrichment.comp.annual_max == 120000
    store.db.execute("UPDATE jobs SET enrich_json = NULL")
    assert store.reenrich() == 1 and store.reenrich() == 0


# ---- dedupe (1.5-08) ----------------------------------------------------------

def test_cross_source_same_role_same_city_is_duplicate(tmp_path):
    store = Store(tmp_path / "t.db")
    gh = job(company="Acme, Inc.", title="Sr. Data Eng (R12345)", location="New York, NY")
    lv = job(source="lever", external_id="x", company="ACME", title="Senior Data Engineer",
             location="New York City")
    store.upsert([gh, lv])
    assert store.get(lv.id)["duplicate_of"] == gh.id


def test_same_role_other_city_is_linked_not_dropped(tmp_path):
    store = Store(tmp_path / "t.db")
    ny = job(location="New York, NY")
    ldn = job(external_id="2", location="London, UK")
    sf = job(external_id="3", location="San Francisco, CA")
    store.upsert([ny, ldn, sf])
    for other in (ldn, sf):
        row = store.get(other.id)
        assert row["duplicate_of"] is None and row["sibling_of"] == ny.id and row["stage"] == Stage.DISCOVERED


def test_other_city_drop_policy(tmp_path):
    store = Store(tmp_path / "t.db", other_city="drop")
    store.upsert([job(location="New York, NY"), job(external_id="2", location="London, UK")])
    assert store.get("greenhouse:acme:2")["duplicate_of"] == "greenhouse:acme:1"


def test_remote_listings_of_same_role_are_duplicates(tmp_path):
    store = Store(tmp_path / "t.db")
    store.upsert([job(location="US - Remote"), job(source="ashby", external_id="9", location="Remote (US)")])
    assert store.get("ashby:acme:9")["duplicate_of"] == "greenhouse:acme:1"


def test_relink_existing_rows(tmp_path):
    store = Store(tmp_path / "t.db")
    store.upsert([job(location="New York, NY"), job(external_id="2", location="New York City"),
                  job(external_id="3", location="London, UK")])
    # simulate rows stored before linking existed
    store.db.execute("UPDATE jobs SET duplicate_of = NULL, sibling_of = NULL, stage = 'shortlisted'")
    store.db.commit()
    assert store.relink() == {"duplicate": 1, "sibling": 1}
    assert store.get("greenhouse:acme:2")["duplicate_of"] == "greenhouse:acme:1"
    assert store.get("greenhouse:acme:3")["sibling_of"] == "greenhouse:acme:1"
    assert store.relink() == {"duplicate": 0, "sibling": 0}  # idempotent
