"""1.5-14: ghost-job and freshness signals from observed history."""

from datetime import UTC, datetime

from kestrel.signals import compute
from kestrel.sources.greenhouse import GreenhouseSource
from kestrel.store import Store

NOW = datetime(2026, 12, 24, tzinfo=UTC)


def job(**kw):
    base = {"title": "Backend Engineer", "first_seen": "2026-12-20T00:00:00+00:00", "posted_at": None,
            "posted_at_source": "", "is_open": 1, "closed_at": None, "reopened_count": 0, "repost_count": 0}
    return base | kw


def test_fresh_job_is_high():
    s = compute(job(), now=NOW)
    assert (s.legitimacy, s.days_listed, s.days_listed_from, s.reasons) == ("high", 4, "first_seen", [])


def test_trusted_posted_at_beats_first_seen():
    s = compute(job(posted_at="2026-09-01T00:00:00Z", posted_at_source="first_published"), now=NOW)
    assert (s.days_listed, s.days_listed_from, s.legitimacy) == (114, "posted_at", "high")  # long: a note only


def test_untrusted_posted_at_is_ignored():
    # Greenhouse updated_at moves on every edit; it says nothing about age
    s = compute(job(posted_at="2025-01-01T00:00:00Z", posted_at_source="updated_at"), now=NOW)
    assert s.days_listed_from == "first_seen" and s.legitimacy == "high"


def test_age_alone_is_never_low():
    # STAGE1_REVIEW D1: big companies keep roles open for months
    s = compute(job(posted_at="2026-01-01T00:00:00Z", posted_at_source="createdAt"), now=NOW)
    assert s.legitimacy == "medium" and s.reasons == ["listed 357 days (very long)"]


def test_age_is_relative_to_the_company():
    old = job(posted_at="2026-08-01T00:00:00Z", posted_at_source="createdAt")  # 145 days
    s = compute(old, board={"median_days": 30}, now=NOW)  # long (> 2x median, > 90) but not very long
    assert s.legitimacy == "high" and s.reasons == ["listed 145 days (long; this company's typical listing is 30 days)"]
    assert compute(old.copy() | {"repost_count": 1}, board={"median_days": 30}, now=NOW).legitimacy == "low"
    s = compute(old, board={"median_days": 100}, now=NOW)  # this company keeps roles open ~100 days
    assert s.legitimacy == "high" and s.board_median_days == 100
    assert compute(job(posted_at="2026-10-01T00:00:00Z", posted_at_source="createdAt"),
                   board={"median_days": 10}, now=NOW).legitimacy == "high"  # 84 days: under the 90-day floor


def test_closed_job_age_stops_at_close():
    s = compute(job(first_seen="2026-10-01T00:00:00+00:00", is_open=0, closed_at="2026-10-11T00:00:00+00:00"),
                now=NOW)
    assert s.days_listed == 10


def test_reposts():
    assert compute(job(repost_count=1), now=NOW).legitimacy == "medium"
    s = compute(job(repost_count=2), now=NOW)
    assert s.legitimacy == "low" and "reposted 2 times" in s.reasons


def test_two_independent_signals_make_low():
    assert compute(job(reopened_count=2), now=NOW).legitimacy == "medium"
    s = compute(job(reopened_count=2), jd_changes=3, now=NOW)
    assert s.legitimacy == "low" and len(s.reasons) == 2


def test_three_medium_signals_make_low():
    s = compute(job(reopened_count=2, repost_count=1), jd_changes=4, now=NOW)
    assert s.legitimacy == "low"


def test_board_shrink():
    s = compute(job(), board={"job_count": 30, "peak_job_count": 100}, now=NOW)
    assert s.board_size_change == -0.7 and s.legitimacy == "medium"
    assert compute(job(), board={"job_count": 1, "peak_job_count": 4}, now=NOW).board_size_change is None  # tiny
    assert compute(job(), board={"job_count": 90, "peak_job_count": 100}, now=NOW).legitimacy == "high"


def test_evergreen_titles():
    for t in ("Talent Pool - Engineering", "General Application", "Future Opportunities at Acme",
              "Don't see the role you're looking for?"):
        assert compute(job(title=t), now=NOW).legitimacy == "low", t
    assert compute(job(title="Talent Acquisition Partner"), now=NOW).legitimacy == "high"


def test_store_updates_signals_and_peak(tmp_path, fixture):
    store = Store(tmp_path / "t.db")
    jobs = GreenhouseSource().parse("stripe", fixture("greenhouse_stripe.json"))
    store.upsert(jobs)
    store.record_board("greenhouse", "stripe", job_count=40)
    store.record_board("greenhouse", "stripe", job_count=12)
    assert store.board_health()[0]["peak_job_count"] == 40
    counts = store.update_signals()
    assert sum(counts.values()) == len(jobs)
    row = store.db.execute("SELECT legitimacy, signals_json FROM jobs LIMIT 1").fetchone()
    assert row["legitimacy"] in ("medium", "low") and "board shrank 70%" in row["signals_json"]
    store.close()
