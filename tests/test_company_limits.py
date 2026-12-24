"""1.5-17: per-company cooldown after a rejection, and applications per week."""

from datetime import UTC, datetime, timedelta

import pytest
import yaml
from typer.testing import CliRunner

from kestrel.filters import company_reason
from kestrel.models import Preferences, Stage
from kestrel.sources.greenhouse import GreenhouseSource
from kestrel.store import Store

NOW = datetime(2026, 12, 24, tzinfo=UTC)


def test_cooldown_reason():
    prefs = Preferences(company_cooldown_days=90)
    rejected = {"stripe": NOW - timedelta(days=10)}
    assert "rejected you 10 days ago" in company_reason("Stripe, Inc.", prefs, rejected, {}, NOW)
    assert company_reason("Stripe", prefs, {"stripe": NOW - timedelta(days=91)}, {}, NOW) is None
    assert company_reason("Stripe", Preferences(), rejected, {}, NOW) is None  # not configured
    assert company_reason("Ramp", prefs, rejected, {}, NOW) is None


def test_weekly_cap_reason():
    prefs = Preferences(max_per_company_per_week=2)
    assert "already 2 application(s)" in company_reason("Stripe", prefs, {}, {"stripe": 2}, NOW)
    assert company_reason("Stripe", prefs, {}, {"stripe": 1}, NOW) is None


def test_limits_must_be_positive():
    with pytest.raises(ValueError):
        Preferences(company_cooldown_days=0)


@pytest.fixture
def store(tmp_path, fixture):
    s = Store(tmp_path / "data" / "kestrel.db")
    s.upsert(GreenhouseSource().parse("stripe", fixture("greenhouse_stripe.json")))
    yield s
    s.close()


def test_company_history(store):
    a, b = [r["id"] for r in store.db.execute("SELECT id FROM jobs ORDER BY num LIMIT 2")]
    store.record_outcome(a, "rejected", "form email")
    store.record_outcome(b, "interview")
    store.set_stage(b, Stage.APPROVED)
    rejected, applied = store.company_history()
    company = store.get(a)["company"]
    from kestrel.normalize import normalize_company

    key = normalize_company(company)
    assert set(rejected) == {key} and applied == {key: 1}
    _, later = store.company_history(now=datetime.now(UTC) + timedelta(days=8))
    assert later == {}  # the approval is older than a week by then
    with pytest.raises(ValueError):
        store.record_outcome(a, "hired?")


def test_cli_outcome_hides_company(tmp_path, monkeypatch, fixture):
    from kestrel import cli
    from kestrel.config import init_workspace

    init_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KESTREL_HOME", raising=False)
    master = tmp_path / "data" / "profile" / "master.yaml"
    data = yaml.safe_load(master.read_text(encoding="utf-8"))
    data["preferences"]["company_cooldown_days"] = 90
    master.write_text(yaml.safe_dump(data), encoding="utf-8")

    s = Store(tmp_path / "data" / "kestrel.db")
    s.upsert(GreenhouseSource().parse("stripe", fixture("greenhouse_stripe.json")))
    ids = [r["id"] for r in s.db.execute("SELECT id FROM jobs ORDER BY num")]
    s.set_stages([(i, Stage.SHORTLISTED, None) for i in ids])
    num = s.get(ids[0])["num"]
    s.close()

    res = CliRunner().invoke(cli.app, ["outcome", str(num), "rejected"])
    assert res.exit_code == 0, res.output
    assert f"{len(ids)} shortlisted job(s) there hidden" in res.output
    s = Store(tmp_path / "data" / "kestrel.db")
    assert s.stage_counts().get("shortlisted") is None
    assert "cooldown 90 days" in s.get(ids[1])["filter_reasons"]
    s.close()
    assert CliRunner().invoke(cli.app, ["outcome", str(num), "hired"]).exit_code == 2
