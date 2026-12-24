import copy
from pathlib import Path

import pytest
import yaml

from kestrel.config import MASTER_TEMPLATE
from kestrel.profile import validate_profile

VALID = yaml.safe_load((Path(__file__).parent / "fixtures" / "profiles" / "valid.yaml").read_text(encoding="utf-8"))


def test_valid_profile_passes():
    report = validate_profile(VALID)
    assert report.ok, report.errors
    assert set(report.profile.facts()) == {"exp1.f1", "exp1.f2", "exp2.f1"}
    # exp2.f1 has a number (14) -> no warning; every fact here has one
    assert not [w for w in report.warnings if "no number" in w]


def mutate(fn):
    p = copy.deepcopy(VALID)
    fn(p)
    return p


def _set(path, value):
    def fn(p):
        node = p
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
    return fn


INVALID = {
    "duplicate fact id": (_set(["experience", 1, "facts", 0, "id"], "exp1.f1"), "duplicate fact id 'exp1.f1'"),
    "duplicate experience id": (_set(["experience", 1, "id"], "exp1"), "duplicate experience id"),
    "dangling evidence": (_set(["skills", 0, "evidence"], ["exp9.f9"]), "'exp9.f9' is not a fact id"),
    "bad start date": (_set(["experience", 0, "start"], "March 2022"), "is not YYYY or YYYY-MM"),
    "bad end date": (_set(["experience", 1, "end"], "2022-13"), "is not YYYY, YYYY-MM or 'present'"),
    "end before start": (_set(["experience", 1, "end"], "2018-01"), "is before start"),
    "no facts": (_set(["experience", 1, "facts"], []), "needs at least one fact"),
    "empty fact text": (_set(["experience", 0, "facts", 0, "text"], ""), "text is empty"),
    "unknown key": (_set(["identity", "nmae"], "x"), "identity.nmae: unknown key"),
    "unknown preference": (_set(["preferences", "remote_regoins"], ["US"]), "remote_regoins: unknown key"),
    "missing name": (_set(["identity", "name"], ""), "identity.name is empty"),
    "missing company": (_set(["experience", 0, "company"], ""), "company is empty"),
    "fact without id": (_set(["experience", 0, "facts", 0], {"text": "x"}), "facts.0.id"),
}


@pytest.mark.parametrize("case", INVALID)
def test_invalid_profiles_fail_with_clear_message(case):
    fn, expected = INVALID[case]
    report = validate_profile(mutate(fn))
    assert not report.ok
    assert any(expected in e for e in report.errors), report.errors


def test_warnings_for_weak_facts():
    report = validate_profile(mutate(_set(["experience", 0, "facts", 0, "text"], "Improved data quality " * 12)))
    assert report.ok
    assert any("exp1.f1: no number" in w for w in report.warnings)
    assert any("exp1.f1:" in w and "characters" in w for w in report.warnings)


def test_fresh_template_parses_but_reports_what_to_fill_in():
    report = validate_profile(yaml.safe_load(MASTER_TEMPLATE))
    assert report.profile is not None  # schema matches the template
    assert "identity.name is empty" in report.errors


def test_yaml_numeric_and_date_values_are_accepted():
    p = mutate(_set(["experience", 1, "start"], 2019))
    p["experience"][0]["start"] = yaml.safe_load("d: 2022-03-01")["d"]  # a datetime.date
    report = validate_profile(p)
    assert report.ok, report.errors
    assert report.profile.experience[0].start == "2022-03"


def test_legacy_jobpilot_workspace_is_renamed(tmp_path, monkeypatch, capsys):
    from kestrel.config import load_workspace

    monkeypatch.delenv("KESTREL_HOME", raising=False)
    monkeypatch.delenv("JOBPILOT_HOME", raising=False)
    (tmp_path / "jobpilot.yaml").write_text("data_dir: data\n", encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "jobpilot.db").write_bytes(b"db")
    (tmp_path / "data" / "jobpilot.db-wal").write_bytes(b"wal")
    ws = load_workspace(tmp_path)
    assert ws.root == tmp_path
    assert (tmp_path / "kestrel.yaml").exists() and not (tmp_path / "jobpilot.yaml").exists()
    assert ws.db_path.read_bytes() == b"db"
    assert (tmp_path / "data" / "kestrel.db-wal").exists()
    assert "renamed old jobpilot files" in capsys.readouterr().err
    assert load_workspace(tmp_path).root == tmp_path  # second run: nothing left to move
