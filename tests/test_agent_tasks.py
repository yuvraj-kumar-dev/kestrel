"""Agent mode, offline: with no API key (or llm.provider: agent) every model task is queued for the
coding agent, answered with `kestrel tasks`, validated, cached, and picked up on the next run.
Scoring and drafting (writer and judge) complete with no provider at all."""

import json
import sqlite3
from pathlib import Path

import pytest
import yaml

from kestrel.draft import make_draft
from kestrel.llm import Gateway, LLMSettings, NeedsAgent, TaskPacket, output_schema
from kestrel.llm import tasks as T
from kestrel.migrations import migrate
from kestrel.profile import validate_profile
from kestrel.score import score_job

FIXTURE = Path(__file__).parent / "fixtures" / "profiles" / "ml_junior.yaml"
JOB = {"id": "j1", "num": 7, "title": "Machine Learning Engineer", "company": "Contoso", "location": "Remote",
       "description": "We build RAG systems in Python. 0-1 years of experience. Kubernetes is a plus.",
       "jd_hash": "h1", "injection_flags": "[]"}


@pytest.fixture
def neha():
    report = validate_profile(yaml.safe_load(FIXTURE.read_text(encoding="utf-8")))
    assert report.ok, report.errors
    return report.profile


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    migrate(conn)
    yield conn
    conn.close()


def _agent(db) -> Gateway:
    return Gateway(LLMSettings(provider="agent"), db)


def _answer_all(db, respond) -> list[dict]:
    shown = T.show(db)
    for task in shown:
        ok, msg = T.answer(db, task["id"], json.dumps(respond(task)))
        assert ok, msg
    return shown


def test_no_key_means_agent_and_env_can_force_it(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "KESTREL_LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    assert LLMSettings().resolve_provider() == "agent"
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    assert LLMSettings.from_config({}).resolve_provider() == "gemini"
    monkeypatch.setenv("KESTREL_LLM_PROVIDER", "agent")  # a key with no quota left: use the agent anyway
    assert LLMSettings.from_config({"llm": {"provider": "gemini"}}).resolve_provider() == "agent"


def test_task_is_queued_validated_cached_and_logged_at_zero_cost(db):
    from kestrel.draft import Verdicts

    gw = _agent(db)
    pk = TaskPacket("verify", "judge_entailment", 2, "judge", "sys", "<bullet id=\"b0\">x</bullet>", "Verdicts",
                    output_schema(Verdicts))
    with pytest.raises(NeedsAgent) as err:
        gw.run(pk, Verdicts)
    tid = err.value.task_id
    assert gw.waiting == [tid] and gw.calls == 0
    [task] = T.show(db)
    assert task["fresh_context"] and "fresh context" in task["instructions"] and task["schema_name"] == "Verdicts"

    ok, msg = T.answer(db, tid, '{"verdicts": [{"id": "b0", "entailed": "maybe"}]}')
    assert not ok and "does not match" in msg
    assert T.pending(db)[0]["error"]  # still waiting, with the reason

    ok, _ = T.answer(db, tid[:6], {"verdicts": [{"id": "b0", "entailed": "yes", "unsupported": ""}]})
    assert ok and T.pending(db) == []
    again = _agent(db)
    assert again.run(pk, Verdicts).verdicts[0].entailed == "yes" and again.cache_hits == 1
    row = db.execute("SELECT provider, model, cost_usd FROM llm_calls WHERE cached = 0").fetchone()
    assert tuple(row) == ("agent", "agent", 0)


def test_scoring_runs_on_agent_answers_alone(db, neha):
    gw = _agent(db)
    with pytest.raises(NeedsAgent):
        score_job(gw, db, JOB, neha)
    [extract] = _answer_all(db, lambda t: {
        "requirements": [{"id": "x", "text": "RAG systems in Python", "kind": "must", "category": "skill",
                          "skill": "retrieval-augmented generation"},
                         {"id": "y", "text": "Kubernetes", "kind": "nice", "category": "tool", "skill": "Kubernetes"}],
        "seniority": "junior", "years_min": 0})
    assert extract["purpose"] == "extract" and "We build RAG systems" in extract["user"]
    with pytest.raises(NeedsAgent):
        score_job(_agent(db), db, JOB, neha)
    [match] = _answer_all(db, lambda t: {
        "matches": [{"req_id": "r1", "status": "strong", "fact_ids": ["exp1.f1"]},
                    {"req_id": "r2", "status": "none", "fact_ids": []}],
        "trajectory_fit": {"score": 4, "reason": "ML"}, "domain_fit": {"score": 3, "reason": ""},
        "red_flags": {"score": 5, "reason": ""}})
    assert match["purpose"] == "match" and not match["fresh_context"]
    data = score_job(_agent(db), db, JOB, neha)
    assert data["model"] == "agent" and data["score"] > 0
    assert [m["status"] for m in data["matrix"]] == ["strong", "none"]


def test_draft_needs_a_writer_task_then_a_judge_task(db, neha, tmp_path):
    score = {"matrix": [{"req_id": "r1", "kind": "must", "status": "strong", "fact_ids": ["exp1.f1"]}],
             "requirements": {"requirements": [{"id": "r1", "text": "RAG in Python", "kind": "must",
                                                "category": "skill", "skill": "retrieval-augmented generation"}],
                              "tech_stack": ["Python"]}}
    with pytest.raises(NeedsAgent):
        make_draft(_agent(db), db, JOB, score, neha, tmp_path)
    [writer] = _answer_all(db, lambda t: {
        "summary": {"text": "", "fact_ids": []},
        "bullets": [{"block_id": "exp1", "fact_ids": ["exp1.f1"],
                     "text": "Shipped a retrieval-augmented generation assistant with LangChain and FAISS that "
                             "answers 68% of support tickets without escalation, grounded in 12,000 articles"}]})
    assert writer["purpose"] == "draft"
    with pytest.raises(NeedsAgent):  # the writer's text now needs the judge
        make_draft(_agent(db), db, JOB, score, neha, tmp_path)
    [judge] = _answer_all(db, lambda t: {"verdicts": [{"id": f"b{i}", "entailed": "yes", "unsupported": ""}
                                                       for i in range(t["user"].count("<bullet "))]})
    assert judge["purpose"] == "verify" and judge["fresh_context"]
    report = make_draft(_agent(db), db, JOB, score, neha, tmp_path)
    shipped = next(b for b in report["bullets"] if b["text"].startswith("Shipped"))
    assert shipped["status"] == "verified" and report["gate_passed"]


def test_judge_rejection_from_the_agent_still_falls_back(db, neha, tmp_path):
    score = {"matrix": [], "requirements": {"requirements": [], "tech_stack": []}}
    with pytest.raises(NeedsAgent):
        make_draft(_agent(db), db, JOB, score, neha, tmp_path)
    _answer_all(db, lambda t: {"summary": {"text": "", "fact_ids": []},
                               "bullets": [{"block_id": "exp1", "fact_ids": ["exp1.f1"],
                                            "text": "Shipped a retrieval-augmented generation assistant with "
                                                    "LangChain and FAISS that answers 68% of support tickets "
                                                    "without escalation, grounded in 12,000 articles"}]})
    with pytest.raises(NeedsAgent):
        make_draft(_agent(db), db, JOB, score, neha, tmp_path)
    _answer_all(db, lambda t: {"verdicts": [{"id": f"b{i}", "entailed": "partial", "unsupported": "68%"}
                                            for i in range(t["user"].count("<bullet "))]})
    report = make_draft(_agent(db), db, JOB, score, neha, tmp_path)
    b = next(b for b in report["bullets"] if b["facts"] == ["exp1.f1"])
    assert b["status"] == "fallback" and "judge: partial" in " ".join(b["problems"])


def test_tasks_cli_lists_shows_and_answers(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from kestrel import cli, cli_stage2  # noqa: F401 - registers the commands
    from kestrel.draft import Verdicts
    from kestrel.store import Store

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KESTREL_HOME", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(cli.app, ["init"]).exit_code == 0
    store = Store(tmp_path / "data" / "kestrel.db")
    gw = Gateway(LLMSettings(provider="agent"), store.db)
    pk = TaskPacket("verify", "judge_entailment", 2, "judge", "sys", "u", "Verdicts", output_schema(Verdicts))
    with pytest.raises(NeedsAgent) as err:
        gw.run(pk, Verdicts)
    store.close()
    tid = err.value.task_id

    res = runner.invoke(cli.app, ["tasks", "--json"])
    assert res.exit_code == 0 and json.loads(res.output)[0]["id"] == tid
    shown = json.loads(runner.invoke(cli.app, ["tasks", "show"]).output)
    assert shown[0]["schema"]["type"] == "object"
    (tmp_path / "a.json").write_text(json.dumps({tid: {"verdicts": []}}), encoding="utf-8")
    res = runner.invoke(cli.app, ["tasks", "answer", "--batch", str(tmp_path / "a.json")])
    assert res.exit_code == 0 and "1 accepted" in res.output
    assert "No tasks waiting" in runner.invoke(cli.app, ["tasks"]).output
