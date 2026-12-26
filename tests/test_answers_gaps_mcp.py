"""Application answers, gap interview and the read-only MCP server. Offline: FakeProvider and the
fictional profile in tests/fixtures/profiles/ml_junior.yaml."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path

import pytest
import yaml

from kestrel import answers as A
from kestrel.gaps import add_fact, collect_gaps
from kestrel.llm import FakeProvider, Gateway, LLMSettings
from kestrel.mcp_server import Server
from kestrel.migrations import migrate
from kestrel.profile import validate_profile

FIXTURE = Path(__file__).parent / "fixtures" / "profiles" / "ml_junior.yaml"
JOB = {"id": "j1", "num": 7, "title": "Machine Learning Engineer", "company": "Contoso", "source": "lever",
       "description": "Contoso builds retrieval tools for 2,000 support teams. You will ship RAG features in Python."}
SCORE = {"requirements": {"requirements": [
    {"id": "r1", "text": "Experience building RAG systems", "kind": "must", "category": "skill", "skill": "RAG"},
    {"id": "r2", "text": "Kubernetes in production", "kind": "must", "category": "tool", "skill": "Kubernetes"},
    {"id": "r3", "text": "3+ years of experience", "kind": "must", "category": "years", "years": 3}],
    "responsibilities": ["Ship RAG features"]}}


def _raw():
    return yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def neha():
    report = validate_profile(_raw())
    assert report.ok, report.errors
    return report.profile


def _gw(written: dict, judge="yes"):
    def respond(call):
        if "<bullet " in call["user"]:
            return {"verdicts": [{"id": f"b{i}", "entailed": judge, "unsupported": ""}
                                 for i in range(call["user"].count("<bullet "))]}
        return written
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    migrate(db)
    return Gateway(LLMSettings(), db, FakeProvider(respond))


# ---- answers ------------------------------------------------------------------------------------

def test_bank_profile_eeo_and_user_only_questions(neha):
    neha = neha.model_copy(update={"answer_bank": {"notice_period": "Immediately", "salary_expectation": "",
                                                   "sponsorship_required": ""}})
    q = A.Question
    cases = {
        "When can you start?": ("Immediately", "bank", False),
        "What is your expected CTC?": ("", "bank", True),  # no figure configured: never invented
        "First Name": ("Neha", "profile", False),
        "LinkedIn Profile": ("https://linkedin.com/in/neha-verma-example", "profile", False),
        "Do you have a family member working at Contoso?": ("", "none", True),
    }
    for label, (value, source, review) in cases.items():
        a = A.resolve(q("x", label), neha)
        assert (a.value, a.source, a.needs_review) == (value, source, review), label
    gender = A.resolve(q("g", "Gender", "select", options=["Male", "Female", "Decline To Self Identify"]), neha)
    assert gender.value == "Decline To Self Identify" and gender.source == "eeo" and not gender.needs_review
    sponsor = A.resolve(q("s", "Will you require visa sponsorship?", "select", options=["Yes", "No"]), neha)
    assert sponsor.value == "No"
    auth = A.resolve(q("w", "Are you legally authorized to work in India?", "select", options=["Yes", "No"]), neha)
    assert auth.value == "Yes" and auth.source == "profile"
    assert A.resolve(q("f", "Why do you want to join Contoso?", "textarea"), neha) is None  # for the model


def test_greenhouse_question_schema():
    payload = {"questions": [
        {"label": "Resume/CV", "required": True, "fields": [{"name": "resume", "type": "input_file"}]},
        {"label": "Why Contoso?", "required": True, "fields": [{"name": "q1", "type": "textarea"}]},
        {"label": "Hidden", "fields": [{"type": "input_hidden"}]}],
        "compliance": [{"type": "eeoc", "questions": [{"label": "Veteran status", "fields": [
            {"type": "multi_value_single_select", "values": [{"label": "I am not a veteran", "value": 1},
                                                             {"label": "I don't wish to answer", "value": 2}]}]}]}]}
    qs = A.greenhouse_questions(payload)
    assert [(x.label, x.kind) for x in qs] == [("Resume/CV", "file"), ("Why Contoso?", "textarea"),
                                               ("Veteran status", "select")]
    vet = A.resolve(qs[2], validate_profile(_raw()).profile)
    assert vet.value == "I don't wish to answer"


def test_generated_answers_are_verified_and_failures_left_empty(neha, tmp_path):
    written = {"answers": [
        {"qid": "q1", "text": "I built a RAG assistant over 12,000 support articles with LangChain and FAISS, and "
                              "Contoso ships RAG features for 2,000 support teams.", "fact_ids": ["exp1.f1"]},
        {"qid": "q2", "text": "I ran Kubernetes clusters for 5 years and led a team of 8.", "fact_ids": ["exp1.f5"]},
    ]}
    qs = [A.Question("q1", "Why do you want to work at {company}?", "textarea"),
          A.Question("q2", "Why are you a good fit?", "textarea"), A.Question("q3", "Email", "text")]
    rep = A.make_answers(_gw(written), JOB, SCORE, neha, qs, tmp_path)
    by = {a["qid"]: a for a in rep["answers"]}
    assert by["q1"]["value"].startswith("I built a RAG assistant") and by["q1"]["source"] == "generated"
    assert by["q1"]["label"] == "Why do you want to work at Contoso?"
    assert by["q2"]["value"] == "" and by["q2"]["proposed"]  # fail closed
    probs = " ".join(by["q2"]["problems"])
    assert "kubernetes" in probs and "years" in probs and "led" in probs
    assert by["q3"]["value"] == "neha.verma@example.com"
    folder = tmp_path / "7-Contoso-Machine_Learning_Engineer"
    assert json.loads((folder / "answers.json").read_text(encoding="utf-8"))["answers"][0]["qid"] == "q1"
    assert "(review)" in (folder / "answers.md").read_text(encoding="utf-8")


def test_judge_rejection_and_agent_mode(neha, tmp_path):
    written = {"answers": [{"qid": "q1", "text": "I built a RAG assistant with LangChain and FAISS.",
                            "fact_ids": ["exp1.f1"]}]}
    qs = [A.Question("q1", "Tell us about a project you are proud of.", "textarea")]
    rep = A.make_answers(_gw({}, judge="partial"), JOB, SCORE, neha, qs, tmp_path,
                         written=A.WrittenAnswers.model_validate(written), author="claude-code")
    a = rep["answers"][0]
    assert a["value"] == "" and "judge: partial" in a["problems"] and rep["model"] == "agent:claude-code"
    pk = A.make_answers(_gw({}), JOB, SCORE, neha, qs, tmp_path, packet_only=True)["packet"]
    assert pk["prompt_name"] == "answers" and "Tell us about a project" in pk["user"]
    assert "neha.verma@example.com" not in pk["user"]  # contact details never reach the model


def test_load_questions_txt_and_yaml(tmp_path):
    t = tmp_path / "q.txt"
    t.write_text("# Contoso form\nWhy Contoso?\nNotice period\n", encoding="utf-8")
    assert [(q.label, q.kind) for q in A.load_questions(t)] == [("Why Contoso?", "textarea"),
                                                                ("Notice period", "text")]
    y = tmp_path / "q.yaml"
    y.write_text("- label: Gender\n  kind: select\n  options: [Male, Female, Prefer not to say]\n", encoding="utf-8")
    assert A.load_questions(y)[0].options == ["Male", "Female", "Prefer not to say"]


# ---- gaps ---------------------------------------------------------------------------------------

def _scored_db(db_path: Path):
    from kestrel.store import Store

    store = Store(db_path)
    for i, (jid, statuses) in enumerate([("a", ["strong", "none", "none"]), ("b", ["strong", "unknown", "strong"])]):
        store.db.execute("INSERT INTO jobs (id, source, company_slug, external_id, company, title, fingerprint, "
                         "stage, first_seen, last_seen) VALUES (?, 'lever', 'c', ?, 'C', 'ML', ?, 'scored', 'x', 'x')",
                         (jid, jid, jid))
        matrix = [{"req_id": f"r{k + 1}", "text": SCORE["requirements"]["requirements"][k]["text"],
                   "kind": "must", "status": s} for k, s in enumerate(statuses)]
        data = {"matrix": matrix, "requirements": SCORE["requirements"]}
        store.db.execute("INSERT INTO scores (job_id, score, tier, confidence, data_json, profile_hash, "
                         "weights_version, created_at) VALUES (?, ?, 'maybe', 'high', ?, 'h', 1, 'x')",
                         (jid, 70 - i, json.dumps(data)))
    store.db.commit()
    return store


def test_gaps_are_counted_and_years_are_not_fixable(neha, tmp_path):
    store = _scored_db(tmp_path / "k.db")
    found = collect_gaps(store.db, neha)
    assert [(g.term, g.count, g.must) for g in found] == [("Kubernetes", 2, 2)]  # years are not a gap to fix
    assert collect_gaps(store.db, neha, declined={"kubernetes"}) == []
    store.close()


def test_gaps_flag_what_the_profile_already_shows(neha, tmp_path):
    store = _scored_db(tmp_path / "k.db")
    store.db.execute("UPDATE scores SET data_json = replace(data_json, '\"strong\"', '\"none\"')")
    found = {g.term: g for g in collect_gaps(store.db, neha)}
    assert found["RAG"].in_profile and not found["Kubernetes"].in_profile
    store.close()


def test_add_fact_follows_the_block_id_style():
    data = _raw()
    fid = add_fact(data, "exp1", "Deployed the RAG service on a Kubernetes cluster with Helm", ["Kubernetes"])
    assert fid == "exp1.f7" and data["experience"][0]["facts"][-1]["skills"] == ["Kubernetes"]
    assert validate_profile(data).ok
    with pytest.raises(KeyError):
        add_fact(data, "nope", "x", [])


def test_gaps_interview_cli_writes_a_confirmed_fact(tmp_path, monkeypatch, neha):
    from typer.testing import CliRunner

    from kestrel.cli import app

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["init", "."]).exit_code == 0
    (tmp_path / "data" / "profile" / "master.yaml").write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    _scored_db(tmp_path / "data" / "kestrel.db").close()
    res = runner.invoke(app, ["gaps", "--interview"],
                        input="y\n1\nDeployed the RAG service on Kubernetes with Helm charts\ny\n")
    assert res.exit_code == 0, res.output
    saved = yaml.safe_load((tmp_path / "data" / "profile" / "master.yaml").read_text(encoding="utf-8"))
    assert saved["experience"][0]["facts"][-1]["text"].startswith("Deployed the RAG service on Kubernetes")
    assert list((tmp_path / "data" / "profile").glob("master.*.bak.yaml"))


# ---- mcp ----------------------------------------------------------------------------------------

def test_mcp_server_is_read_only_and_speaks_json_rpc(tmp_path):
    store = _scored_db(tmp_path / "k.db")
    store.close()
    (tmp_path / "drafts" / "1-C-ML").mkdir(parents=True)
    (tmp_path / "drafts" / "1-C-ML" / "answers.json").write_text('{"answers": []}', encoding="utf-8")
    server = Server(tmp_path / "k.db", tmp_path / "drafts")
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_jobs", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_score",
                                                                       "arguments": {"ref": "1"}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_answers",
                                                                       "arguments": {"ref": "1"}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "get_draft",
                                                                       "arguments": {"ref": "1"}}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "approve", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 8, "method": "nope"},
    ]
    out = io.StringIO()
    server.serve(io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\nnot json\n"), out)
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    by = {r["id"]: r for r in replies}
    assert len(replies) == 9  # the notification gets no reply; the bad line gets a parse error
    assert by[1]["result"]["capabilities"] == {"tools": {"listChanged": False}}
    names = {t["name"] for t in by[2]["result"]["tools"]}
    assert names == {"list_jobs", "get_job", "get_score", "list_drafts", "get_draft", "get_answers"}
    jobs = json.loads(by[3]["result"]["content"][0]["text"])
    assert [j["score"] for j in jobs] == [70, 69]
    assert [m["status"] for m in json.loads(by[4]["result"]["content"][0]["text"])["matrix"]] == \
        ["strong", "none", "none"]
    assert json.loads(by[5]["result"]["content"][0]["text"]) == {"answers": []}
    assert by[6]["result"]["isError"]  # no draft yet: a tool error, not a crash
    assert by[7]["error"]["code"] == -32602 and by[8]["error"]["code"] == -32601
    assert by[None]["error"]["code"] == -32700
    with pytest.raises(sqlite3.OperationalError):
        server.db.execute("DELETE FROM jobs")


def test_education_block_and_current_role_come_from_the_profile():
    raw = _raw()
    raw["education"] = [{"school": "City Engineering College", "degree": "B.E., Computer Science and Engineering",
                         "year": "2023 - present"}]
    raw["experience"][0]["end"] = "Present"  # any case; an ongoing role is the current one
    p = validate_profile(raw).profile

    def ans(label):
        return A.resolve(A.Question("q", label, "text"), p)

    assert ans("Start date year").value == "2023" and ans("Start date year").source == "profile"
    assert ans("End date year").value == "" and ans("End date year").needs_review  # ongoing degree: no end year
    assert ans("Discipline").value == "Computer Science and Engineering"
    assert ans("Current Designation").value == raw["experience"][0]["title"]
    assert ans("Current Company").value == raw["experience"][0]["company"]
    assert ans("Start date month").source != "bank"  # not the notice period any more
    assert A.bank_match("When is your earliest start date?", {"notice_period": "30 days"}) == "notice_period"

    raw["experience"][0]["end"] = "2025-01"  # nothing ongoing: no current company is claimed
    p2 = validate_profile(raw).profile
    assert A.resolve(A.Question("q", "Current Company", "text"), p2).value == ""
