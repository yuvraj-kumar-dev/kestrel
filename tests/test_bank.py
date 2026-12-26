"""The answer bank: filled from the CV first, then the user's own answers, learned per question and
reused on later forms. Nothing in it is written by a model."""

import json
from pathlib import Path

import yaml

from kestrel import answers as A
from kestrel import bank as B
from kestrel.profile import validate_profile

FIXTURE = Path(__file__).parent / "fixtures" / "profiles" / "ml_junior.yaml"


def _profile_file(tmp_path, **changes) -> Path:
    raw = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    raw["education"][0]["year"] = "2023 - 2027"
    raw.setdefault("preferences", {})["needs_sponsorship"] = False
    raw["answer_bank"] = {"notice_period": "", "salary_expectation": ""}
    raw.update(changes)
    path = tmp_path / "master.yaml"
    path.write_text("# Written by `kestrel setup`.\n" + yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def test_the_cv_fills_what_it_can_and_the_rest_is_asked(tmp_path):
    path = _profile_file(tmp_path)
    got = B.fill_derived(path)
    assert got["graduation_year"] == "2027" and got["sponsorship_required"] == "No"
    assert got["current_location"]
    left = [q.key for q in B.missing(B.load(path))]
    assert "notice_period" in left and "salary_expectation" in left and "graduation_year" not in left
    assert B.load(path)["answer_bank"]["graduation_year"] == "2027"
    assert path.read_text(encoding="utf-8").startswith("# Written by")  # the header survives
    B.set_values(path, {"graduation_year": "2028"})  # the user's word wins over the CV
    assert B.fill_derived(path) == {} and B.load(path)["answer_bank"]["graduation_year"] == "2028"


def test_form_questions_are_learned_once_and_reused(tmp_path):
    path = _profile_file(tmp_path)
    learned = B.learn(path, [
        ("How did you come to know about Sigmoid?", "Company website"),
        ("Did you know about Sigmoid before our reach-out?", "No"),
        ("Current CTC (In Lakhs - INR)", "0"),
        ("Notice Period (In Days)", "0"),
        ("Why do you want to work at Sigmoid?", "Because ..."),  # writing for one job: not learned
        ("Portfolio notes", "x" * 300),  # too long to be a reusable answer
    ])
    assert learned == {"how_did_you_hear": "Company website",
                       "did_you_know_about_sigmoid_before_our_reach_out": "No",
                       "current_salary": "0", "notice_period": "0"}
    p = validate_profile(B.load(path)).profile

    def ans(label):
        return A.resolve(A.Question("q", label, "text"), p)

    assert ans("How did you hear about us?").value == "Company website"  # another company's form
    assert ans("Current CTC").value == "0" and ans("Notice period").value == "0"
    assert ans("Did you know about Sigmoid before our reach-out?").value == "No"
    assert ans("Did you know about Contoso before?").value == ""  # company-specific: not reused elsewhere


def test_current_ctc_never_takes_the_expected_figure(tmp_path):
    path = _profile_file(tmp_path, answer_bank={"salary_expectation": "8 LPA"})
    p = validate_profile(B.load(path)).profile
    a = A.resolve(A.Question("q", "Current CTC (In Lakhs - INR)", "text"), p)
    assert a.value == "" and "current_salary" in a.note
    assert A.resolve(A.Question("q", "Expected CTC (In Lakhs - INR)", "text"), p).value == "8 LPA"


def test_bank_commands_for_an_agent(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from kestrel import cli, cli_stage2
    from kestrel.config import init_workspace, load_workspace

    init_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KESTREL_HOME", raising=False)
    ws = load_workspace(tmp_path)
    runner = CliRunner()
    asked = json.loads(runner.invoke(cli.app, ["bank", "missing", "--json"]).output)
    assert {"notice_period", "salary_expectation"} <= {q["key"] for q in asked}
    assert runner.invoke(cli.app, ["bank", "set", "notice_period", "30"]).exit_code == 0
    res = runner.invoke(cli.app, ["bank", "set", "-q", "How did you hear about us?", "LinkedIn"])
    assert res.exit_code == 0 and "how_did_you_hear" in res.output
    bank = B.load(ws.profile_path)["answer_bank"]
    assert bank["notice_period"] == "30" and bank["how_did_you_hear"] == "LinkedIn"
    rows = {r["key"]: r for r in json.loads(runner.invoke(cli.app, ["bank", "--json"]).output)}
    assert rows["notice_period"]["source"] == "you" and rows["salary_expectation"]["source"] == "missing"

    # a job's answers: what is still needed, then the user's answer goes into the job and the bank
    answers = tmp_path / "answers.json"
    def row(qid, label, value, source, review, kind):
        return {"qid": qid, "label": label, "value": value, "source": source, "needs_review": review, "kind": kind,
                "note": "", "fact_ids": [], "proposed": "", "problems": []}

    answers.write_text(json.dumps({"job": {"num": 7, "company": "Contoso", "title": "ML Engineer"}, "answers": [
        row("q1", "Start date month", "", "none", True, "combobox"),
        row("q2", "Why Contoso?", "", "generated", True, "textarea"),
        row("q3", "Email", "a@b.c", "profile", False, "text")]}), encoding="utf-8")
    assert [p["label"] for p in cli_stage2._pending(answers)] == ["Start date month"]  # writing is for review
    assert cli_stage2._apply_to_job(ws, answers, [("Start date month", "August")]) == 1
    saved = {a["qid"]: a for a in json.loads(answers.read_text(encoding="utf-8"))["answers"]}
    assert saved["q1"]["value"] == "August" and saved["q1"]["source"] == "user"
    assert B.load(ws.profile_path)["answer_bank"]["edu_start_month"] == "August"
