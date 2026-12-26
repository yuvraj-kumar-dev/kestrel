"""The non-interactive commands /kestrel-setup drives from chat: prefs, profile blocks/drop, watch starter."""

import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from kestrel import cli, cli_stage2  # noqa: F401 - registers the commands

FIXTURE = Path(__file__).parent / "fixtures" / "profiles" / "ml_junior.yaml"


def _ws(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KESTREL_HOME", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(cli.app, ["init"]).exit_code == 0
    (tmp_path / "data" / "profile" / "master.yaml").write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    return runner, tmp_path / "data" / "profile" / "master.yaml"


def test_prefs_set_parses_the_users_words(tmp_path, monkeypatch):
    runner, path = _ws(tmp_path, monkeypatch)
    res = runner.invoke(cli.app, ["prefs", "set", "title_include", "ml engineer, ai engineer",
                                  "remote_ok", "yes", "seniority_max", "Junior", "salary_floor", "12,00,000"])
    assert res.exit_code == 0, res.output
    prefs = yaml.safe_load(path.read_text(encoding="utf-8"))["preferences"]
    assert prefs["title_include"] == ["ml engineer", "ai engineer"]
    assert prefs["remote_ok"] is True and prefs["seniority_max"] == "junior" and prefs["salary_floor"] == 1200000
    rows = {r["key"]: r["value"] for r in json.loads(runner.invoke(cli.app, ["prefs", "--json"]).output)}
    assert rows["title_include"] == ["ml engineer", "ai engineer"]
    assert runner.invoke(cli.app, ["prefs", "set", "banana", "1"]).exit_code == 2
    assert runner.invoke(cli.app, ["prefs", "set", "remote_ok", "maybe"]).exit_code == 2
    assert runner.invoke(cli.app, ["prefs", "set", "seniority_max"]).exit_code == 2  # odd pair count
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["preferences"]["remote_ok"] is True  # nothing half-saved


def test_profile_drop_removes_a_block_and_keeps_a_backup(tmp_path, monkeypatch):
    runner, path = _ws(tmp_path, monkeypatch)
    blocks = json.loads(runner.invoke(cli.app, ["profile", "blocks", "--json"]).output)
    assert blocks and {"id", "kind", "name", "facts"} <= set(blocks[0])
    victim = blocks[-1]["id"]
    assert runner.invoke(cli.app, ["profile", "drop", "nope"]).exit_code == 2
    res = runner.invoke(cli.app, ["profile", "drop", victim])
    assert res.exit_code == 0, res.output
    left = [b["id"] for b in json.loads(runner.invoke(cli.app, ["profile", "blocks", "--json"]).output)]
    assert victim not in left and len(left) == len(blocks) - 1
    assert list(path.parent.glob("master.*.bak.yaml"))


def test_watch_starter_adds_boards_once(tmp_path, monkeypatch):
    from kestrel.starters import STARTERS

    runner, _ = _ws(tmp_path, monkeypatch)
    assert "india-tech" in runner.invoke(cli.app, ["watch", "starter"]).output
    assert runner.invoke(cli.app, ["watch", "starter", "nope"]).exit_code == 2
    n = len(STARTERS["india-tech"][1])
    assert f"added {n}" in runner.invoke(cli.app, ["watch", "starter", "india-tech", "--yes"]).output
    assert "added 0" in runner.invoke(cli.app, ["watch", "starter", "india-tech", "--yes"]).output
    assert all(":" in b for _, boards in STARTERS.values() for b in boards)
