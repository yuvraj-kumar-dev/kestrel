"""1.5-15: tracker export and doctor checks."""

import csv
import io

import yaml
from typer.testing import CliRunner

from kestrel.export import to_csv, to_markdown
from kestrel.models import Stage
from kestrel.sources.greenhouse import GreenhouseSource
from kestrel.store import Store


def _store(tmp_path, fixture):
    store = Store(tmp_path / "data" / "kestrel.db")
    jobs = GreenhouseSource().parse("stripe", fixture("greenhouse_stripe.json"))
    store.upsert(jobs)
    store.update_signals()
    return store, jobs


def test_csv_round_trips_and_opens_in_excel(tmp_path, fixture):
    store, jobs = _store(tmp_path, fixture)
    rows = store.query(limit=None, open_only=False)
    text = to_csv(rows)
    assert text.startswith("\ufeff")  # BOM: Excel on Windows reads it as UTF-8
    parsed = list(csv.DictReader(io.StringIO(text[1:])))
    assert len(parsed) == len(jobs)
    assert {r["Id"] for r in parsed} == {j.id for j in jobs}
    assert all(r["Legitimacy"] in ("high", "medium", "low") for r in parsed)
    store.close()


def test_csv_neutralises_formulas_from_postings(tmp_path, fixture):
    store, jobs = _store(tmp_path, fixture)
    store.db.execute("UPDATE jobs SET title = '=HYPERLINK(\"http://evil\",\"x\")', company = '+cmd|calc'"
                     " WHERE id = ?", (jobs[0].id,))
    store.db.commit()
    row = next(r for r in csv.DictReader(io.StringIO(to_csv(store.query(limit=None))[1:])) if r["Id"] == jobs[0].id)
    assert row["Title"].startswith("'=") and row["Company"].startswith("'+")
    store.close()


def test_markdown_escapes_pipes_and_links_titles(tmp_path, fixture):
    store, jobs = _store(tmp_path, fixture)
    store.db.execute("UPDATE jobs SET title = 'Data | ML Engineer' WHERE id = ?", (jobs[0].id,))
    store.db.commit()
    md = to_markdown(store.query(limit=None))
    assert md.splitlines()[0].startswith("| # | Company | Title")
    assert "[Data \\| ML Engineer](" in md
    assert len(md.splitlines()) == len(jobs) + 2
    store.close()


def _workspace(tmp_path, monkeypatch, fixture, watchlist):
    from kestrel.config import init_workspace

    init_workspace(tmp_path)
    cfg = yaml.safe_load((tmp_path / "kestrel.yaml").read_text(encoding="utf-8"))
    cfg["sources"]["watchlist"] = watchlist
    (tmp_path / "kestrel.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KESTREL_HOME", raising=False)
    store, jobs = _store(tmp_path, fixture)
    return store, jobs


def test_cli_export(tmp_path, monkeypatch, fixture):
    from kestrel import cli

    store, jobs = _workspace(tmp_path, monkeypatch, fixture, ["greenhouse:stripe"])
    store.set_stage(jobs[0].id, Stage.SHORTLISTED)
    store.close()
    runner = CliRunner()
    res = runner.invoke(cli.app, ["export"])
    assert res.exit_code == 0, res.output
    files = list((tmp_path / "data" / "exports").glob("kestrel-*.csv"))
    assert len(files) == 1
    assert len(list(csv.DictReader(io.StringIO(files[0].read_text(encoding="utf-8-sig"))))) == 1  # shortlisted only

    res = runner.invoke(cli.app, ["export", "-f", "md", "-s", "all", "-o", "t.md"])
    assert res.exit_code == 0, res.output
    assert len((tmp_path / "t.md").read_text(encoding="utf-8").splitlines()) == len(jobs) + 2
    assert runner.invoke(cli.app, ["export", "-f", "xlsx"]).exit_code == 2


def test_doctor_matches_boards_by_source_and_slug(tmp_path, monkeypatch, fixture):
    from kestrel import cli

    store, _ = _workspace(tmp_path, monkeypatch, fixture, ["greenhouse:acme", "lever:acme"])
    store.record_board("greenhouse", "acme", job_count=5)
    store.close()
    res = CliRunner().invoke(cli.app, ["doctor"])
    assert "board greenhouse:acme: 5 jobs" in res.output
    assert "never fetched: lever:acme" in res.output  # was hidden when matching by slug alone
    assert "writable" in res.output
