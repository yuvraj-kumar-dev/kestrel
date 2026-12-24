import sqlite3

import pytest

from jobpilot import migrations
from jobpilot.models import Stage
from jobpilot.store import Store
from tests.test_filters_store import job


def make_stage1_db(path):
    """A database exactly as Stage 1 left it: v1 tables, user_version 0."""
    db = sqlite3.connect(path)
    migrations._v1_jobs(db)
    db.execute(
        "INSERT INTO jobs (id, source, company_slug, external_id, company, title, description, fingerprint,"
        " stage, first_seen, last_seen) VALUES ('greenhouse:acme:1', 'greenhouse', 'acme', '1', 'Acme',"
        " 'Data Engineer', 'Old text', 'fp', 'shortlisted', '2026-12-01', '2026-12-01')"
    )
    db.commit()
    db.close()


def test_stage1_db_migrates_in_place(tmp_path):
    path = tmp_path / "old.db"
    make_stage1_db(path)
    store = Store(path)
    assert (store.migrated_from, store.version) == (0, migrations.LATEST)
    row = store.get("greenhouse:acme:1")
    assert row["stage"] == "shortlisted" and row["jd_hash"] == migrations.jd_hash("Old text")
    # reopening is a no-op
    store.close()
    again = Store(path)
    assert again.migrated_from == migrations.LATEST


def test_v3_restores_stage_of_closed_rows(tmp_path):
    path = tmp_path / "v2.db"
    db = sqlite3.connect(path)
    for m in migrations.MIGRATIONS[:2]:
        m(db)
    db.execute("PRAGMA user_version = 2")
    db.execute(
        "INSERT INTO jobs (id, source, company_slug, external_id, company, title, fingerprint, stage,"
        " first_seen, last_seen) VALUES ('j1', 'lever', 'a', '1', 'A', 'T', 'fp', 'closed', 'x', '2026-12-20')"
    )
    db.execute("INSERT INTO events (job_id, at, kind, from_stage, to_stage)"
               " VALUES ('j1', 'x', 'stage', 'scored', 'closed')")
    db.commit()
    db.close()
    row = Store(path).get("j1")
    assert (row["stage"], row["is_open"], row["closed_at"]) == ("scored", 0, "2026-12-20")


def test_newer_db_is_refused(tmp_path):
    path = tmp_path / "future.db"
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version = {migrations.LATEST + 1}")
    db.close()
    with pytest.raises(RuntimeError, match="newer"):
        Store(path)


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    def broken(db):
        db.execute("CREATE TABLE half_done (x)")
        raise ValueError("boom")

    monkeypatch.setattr(migrations, "MIGRATIONS", [migrations._v1_jobs, broken])
    monkeypatch.setattr(migrations, "LATEST", 2)
    path = tmp_path / "t.db"
    with pytest.raises(ValueError):
        Store(path)
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    assert not db.execute("SELECT name FROM sqlite_master WHERE name = 'half_done'").fetchone()


def test_stage_changes_write_events(tmp_path):
    store = Store(tmp_path / "t.db")
    a = job()
    store.upsert([a])
    store.set_stage(a.id, Stage.SHORTLISTED)
    store.set_stage(a.id, Stage.SHORTLISTED)  # no change -> no event
    kinds = [(e["kind"], e["from_stage"], e["to_stage"]) for e in store.events(a.id)]
    assert kinds == [("discovered", None, "discovered"), ("stage", "discovered", "shortlisted")]


def test_jd_edit_creates_version(tmp_path):
    store = Store(tmp_path / "t.db")
    store.upsert([job(description="Version one")])
    store.upsert([job(description="Version  one")])  # whitespace only: same hash
    assert store.versions("greenhouse:acme:1") == []
    store.upsert([job(description="Version two")])
    [v] = store.versions("greenhouse:acme:1")
    assert v["description"] == "Version  one"  # the text as last stored
    assert store.events("greenhouse:acme:1", kind="jd_changed")


def test_upgrade_to_v6_enriches_before_relinking(tmp_path):
    """Regression: relinking unenriched rows treated every city as the same place."""
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    migrations._v1_jobs(db)
    for i, loc in enumerate(["New York, NY", "London, UK"], start=1):
        db.execute(
            "INSERT INTO jobs (id, source, company_slug, external_id, company, title, location, raw, fingerprint,"
            f" stage, first_seen, last_seen) VALUES ('gh:a:{i}', 'greenhouse', 'a', '{i}', 'Acme', 'Data Engineer',"
            f" '{loc}', '{{}}', 'old{i}', 'shortlisted', 'x', 'x')"
        )
    db.commit()
    db.close()
    store = Store(path)
    assert store.get("gh:a:2")["duplicate_of"] is None
    assert store.get("gh:a:2")["sibling_of"] == "gh:a:1"
