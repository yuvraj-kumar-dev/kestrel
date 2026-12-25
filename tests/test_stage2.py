"""Stage 2 thin slice, offline: the LLM gateway, onboarding grounding, scoring and the draft
verifier. The model is a FakeProvider; the profile is synthetic."""

import json
import sqlite3

import pytest
from pydantic import BaseModel

from kestrel.draft import TECH_LEXICON, Bullet, Rewrite, ats_check, compile_pdf, render_typst, select_facts, verify
from kestrel.keywords import job_keywords
from kestrel.llm import BudgetExceeded, FakeProvider, Gateway, LLMError, LLMSettings, TaskPacket, output_schema
from kestrel.llm.prompts import all_prompts
from kestrel.onboard import PFact, PProject, ProfileProposal, PRole, ground, split_contact, to_profile
from kestrel.profile import validate_profile
from kestrel.score import JobRequirements, Match, MatchResult, aggregate, check_matches, experience_years, rank
from kestrel.store import Store
from kestrel.textnum import ungrounded

PROFILE = {
    "identity": {"name": "Asha Rao", "email": "asha@example.com", "location": "Bengaluru, India",
                 "links": {"github": "github.com/asha-example"}},
    "summary": "ML engineer building retrieval and evaluation systems.",
    "experience": [{
        "id": "exp1", "company": "Acme AI", "title": "ML Engineer Intern", "start": "2025-06", "end": "present",
        "location": "Remote",
        "facts": [
            {"id": "exp1.f1", "text": "Built a RAG pipeline over 10-K filings with 0.94 context recall",
             "skills": ["RAG", "Python"]},
            {"id": "exp1.f2", "text": "Cut evaluation cost by 40% with a cached LLM judge", "skills": ["LLM"]},
            {"id": "exp1.f3", "text": "Wrote data pipelines in SQL and dbt", "skills": ["SQL", "dbt"]},
        ]}],
    "projects": [{"id": "proj1", "name": "VoiceBot", "skills": ["FastAPI", "Python"],
                  "facts": [{"id": "proj1.f1", "text": "Built a voice interview app with FastAPI and Deepgram"}]}],
    "achievements": [{"id": "ach.f1", "text": "Hackathon finalist, 2024"}],
    "skills": [{"name": "Python", "evidence": ["exp1.f1"]}, {"name": "RAG"}, {"name": "SQL"}],
    "education": [{"school": "State University", "degree": "B.Tech, Computer Science", "year": "2027"}],
    "preferences": {"title_include": ["machine learning engineer"], "seniority_max": "junior"},
}


@pytest.fixture
def profile():
    report = validate_profile(PROFILE)
    assert report.ok, report.errors
    return report.profile


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "t.db")
    yield store.db
    store.close()


class Out(BaseModel):
    answer: str
    n: int


def packet(user="q") -> TaskPacket:
    return TaskPacket("test", "t", 1, "cheap", "sys", user, "Out", output_schema(Out))


# ---- gateway ----------------------------------------------------------------------------------

def test_gateway_caches_and_logs(db):
    fake = FakeProvider(lambda call: {"answer": "x", "n": 1})
    gw = Gateway(LLMSettings(), db, fake)
    assert gw.run(packet(), Out).n == 1
    assert gw.run(packet(), Out).n == 1  # cached
    assert len(fake.calls) == 1 and gw.cache_hits == 1
    rows = db.execute("SELECT cached, ok FROM llm_calls ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [(0, 1), (1, 1)]


def test_gateway_reasks_with_the_error_then_fails(db):
    replies = iter(['{"answer": "x"}', {"answer": "y", "n": 2}])
    fake = FakeProvider(lambda call: next(replies))
    gw = Gateway(LLMSettings(), db, fake)
    assert gw.run(packet(), Out).n == 2
    assert "did not match the required JSON schema" in fake.calls[1]["user"]
    always_bad = FakeProvider(lambda call: "not json")
    with pytest.raises(LLMError):
        Gateway(LLMSettings(), db, always_bad).run(packet("other"), Out)
    assert len(always_bad.calls) == 3  # first try + 2 re-asks


def test_gateway_budget_stops_cleanly(db):
    settings = LLMSettings(max_usd_per_run=0.000001, prices={"fake-cheap": [1000.0, 1000.0]})
    gw = Gateway(settings, db, FakeProvider(lambda call: {"answer": "x", "n": 1}))
    gw.run(packet("a"), Out)
    with pytest.raises(BudgetExceeded):
        gw.run(packet("b"), Out)


def test_output_schema_is_closed_and_inlined():
    schema = output_schema(MatchResult)
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text
    assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])


def test_every_prompt_loads_with_a_version():
    prompts = all_prompts()
    assert {p.name for p in prompts} >= {"onboard_cv", "jd_extract", "match", "draft_rewrite", "judge_entailment"}
    assert all(p.version >= 1 and p.tier in ("cheap", "strong", "judge") for p in prompts)


# ---- numbers and onboarding ------------------------------------------------------------------

def test_ungrounded_numbers():
    assert ungrounded("Cut cost by 40%", "cost fell 40 percent") == []
    assert ungrounded("Served 1.2M users", "served 1,200,000 users") == []
    assert ungrounded("Grew revenue 3x to $5M", "grew revenue") == ["3", "5M"]


def test_split_contact_keeps_details_local():
    cv = ("# Asha Rao\nasha@example.com | +91 98765 43210 | [github.com/asha-example](https://github.com/asha-example)"
          " | [linkedin.com/in/asha](https://linkedin.com/in/asha)\n## Experience\nBuilt things in 2024")
    contact, text = split_contact(cv)
    assert contact.email == "asha@example.com" and contact.phone.startswith("+91")
    assert "github.com/asha-example" in contact.github and "linkedin.com/in/asha" in contact.linkedin
    assert "asha@example.com" not in text and "98765" not in text and "github.com" not in text
    assert "Built things in 2024" in text


def test_grounding_drops_invented_numbers_and_tags():
    cv = "Acme AI, ML Engineer Intern. Built a RAG pipeline with Python. Raised recall to 0.94."
    prop = ProfileProposal(name="Asha", experience=[PRole(company="Acme AI", title="ML Engineer Intern",
                           start="2025-06", end="present", facts=[
                               PFact(text="Built a RAG pipeline with Python", skills=["RAG", "Python", "Kubernetes"]),
                               PFact(text="Raised recall to 0.94 for 3M queries"),  # 3M is invented
                           ])], projects=[PProject(name="X", facts=[PFact(text="Raised recall to 0.94")])],
                           skills=["Python", "Terraform"])
    out, g = ground(prop, cv)
    assert [f.text for f in out.experience[0].facts] == ["Built a RAG pipeline with Python"]
    assert out.experience[0].facts[0].skills == ["RAG", "Python"]
    assert [x.name for x in out.skills] == ["Python"] and "Kubernetes" in g.untagged and "Terraform" in g.untagged
    assert g.dropped and "3M" in g.dropped[0]
    data = to_profile(out, split_contact("a@b.co")[0])
    assert data["experience"][0]["facts"][0]["id"] == "exp1.f1" and data["projects"][0]["facts"][0]["id"] == "proj1.f1"
    assert validate_profile(data).ok


# ---- scoring ---------------------------------------------------------------------------------

REQS = JobRequirements.model_validate({
    "requirements": [
        {"id": "r1", "text": "Experience with RAG", "kind": "must", "category": "skill", "skill": "rag"},
        {"id": "r2", "text": "Python", "kind": "must", "category": "skill", "skill": "python"},
        {"id": "r3", "text": "Kubernetes", "kind": "must", "category": "tool", "skill": "kubernetes"},
        {"id": "r4", "text": "Team player", "kind": "nice", "category": "other"},
    ],
    "tech_stack": ["python", "rag", "kubernetes", "sql"],
})


def test_invalid_citations_are_downgraded(profile):
    result = MatchResult(matches=[
        Match(req_id="r1", status="strong", fact_ids=["exp1.f1"]),
        Match(req_id="r2", status="strong", fact_ids=["exp9.f9"]),  # invented fact id
        Match(req_id="r3", status="partial", fact_ids=[]),  # no evidence
    ])
    matrix, notes = check_matches(result, REQS, profile)
    status = {m["req_id"]: m["status"] for m in matrix}
    assert status == {"r1": "strong", "r2": "none", "r3": "none", "r4": "unknown"}
    assert any("exp9.f9" in n for n in notes)


def test_aggregate_is_code_and_caps_apply(profile):
    result = MatchResult.model_validate({
        "matches": [{"req_id": "r1", "status": "strong", "fact_ids": ["exp1.f1"]},
                    {"req_id": "r2", "status": "strong", "fact_ids": ["exp1.f1"]},
                    {"req_id": "r3", "status": "none"}, {"req_id": "r4", "status": "unknown"}],
        "trajectory_fit": {"score": 5, "reason": "ok"}, "domain_fit": {"score": 4, "reason": "ok"},
        "red_flags": {"score": 5, "reason": "none"}})
    matrix, _ = check_matches(result, REQS, profile)
    job = {"enrich_json": json.dumps({"seniority": {"years_min": 5}}), "signals_json": json.dumps(
        {"days_listed": 3, "legitimacy": "high"}), "legitimacy": "high"}
    out = aggregate(matrix, result, REQS, job, profile)
    assert out["dims"]["must_have"] == pytest.approx(2 / 3)
    assert any("years" in c for c in out["caps"]) and out["score"] <= 45 and out["tier"] == "skip"
    job["enrich_json"] = json.dumps({"seniority": {"years_min": None}})
    out2 = aggregate(matrix, result, REQS, job, profile)
    assert out2["dims"]["seniority_fit"] is None and out2["score"] > out["score"]
    assert aggregate(matrix, result, REQS, job, profile) == out2  # deterministic


def test_experience_years_counts_months(profile):
    from datetime import date

    assert experience_years(profile, date(2026, 5, 1)) == pytest.approx(1.0)


def test_rank_prefers_matching_postings(profile):
    rows = [{"title": "Sales Manager", "description": "quota, CRM, territory"},
            {"title": "ML Engineer", "description": "RAG pipelines in Python, LLM evaluation"}]
    assert rank(rows, profile)[0][1]["title"] == "ML Engineer"


# ---- draft verifier ----------------------------------------------------------------------------

SCORE = {"matrix": [{"req_id": "r1", "kind": "must", "status": "strong", "fact_ids": ["exp1.f1"]},
                    {"req_id": "r2", "kind": "must", "status": "partial", "fact_ids": ["exp1.f2"]}],
         "requirements": REQS.model_dump()}


def _verify(profile, bullets, judge="yes"):
    chosen = select_facts(profile, SCORE)
    lexicon = TECH_LEXICON | {s.lower() for s in profile.skill_names()} | set(REQS.tech_stack)
    fake = FakeProvider(lambda call: {"verdicts": [{"id": f"b{i}", "entailed": judge, "unsupported": ""}
                                                   for i in range(call["user"].count("<bullet "))]})
    gw = Gateway(LLMSettings(), sqlite3.connect(":memory:"), fake)
    from kestrel.migrations import migrate
    migrate(gw.db)
    return verify(Rewrite(bullets=bullets), profile, chosen, lexicon, gw), chosen


def test_verifier_passes_supported_bullet(profile):
    out, _ = _verify(profile, [Bullet(block_id="exp1", text="Built a RAG pipeline over 10-K filings reaching "
                                                         "0.94 context recall", fact_ids=["exp1.f1"])])
    first = next(c for c in out if "RAG" in c.text)
    assert first.status == "verified"


@pytest.mark.parametrize("text,why", [
    ("Built a RAG pipeline on Kubernetes with 0.94 context recall", "kubernetes"),
    ("Built a RAG pipeline over 10-K filings with 0.97 context recall", "numbers"),
    ("Led a team building a RAG pipeline with 0.94 context recall", "scope"),
    ("Spearheaded a RAG pipeline with 0.94 context recall", "filler"),
])
def test_verifier_falls_back_to_fact_text(profile, text, why):
    out, _ = _verify(profile, [Bullet(block_id="exp1", text=text, fact_ids=["exp1.f1"])])
    c = next(c for c in out if "exp1.f1" in c.fact_ids)
    assert c.status == "fallback" and c.text == profile.facts()["exp1.f1"].text
    assert why in " ".join(c.problems).lower()


def test_verifier_rejects_cross_block_and_judge_partial(profile):
    out, _ = _verify(profile, [Bullet(block_id="exp1", text="Built a voice interview app", fact_ids=["proj1.f1"])])
    assert all(c.status == "fallback" for c in out)
    out, _ = _verify(profile, [Bullet(block_id="exp1", text="Built a RAG pipeline over 10-K filings with 0.94 "
                                                         "context recall", fact_ids=["exp1.f1"])], judge="partial")
    assert next(c for c in out if "exp1.f1" in c.fact_ids).status == "fallback"


def test_every_chosen_fact_appears_and_pdf_reads_back(profile):
    out, chosen = _verify(profile, [])  # the model wrote nothing: all facts verbatim
    assert {f for c in out for f in c.fact_ids} == {f for fids in chosen.values() for f in fids}
    job = {"title": "ML Engineer", "company": "Beta"}
    pdf = compile_pdf(render_typst(profile, out, [("Languages", ["Python"]), ("LLM", ["RAG"])], job))
    report = ats_check(pdf, profile, out, 1, job_keywords(REQS.model_dump()))
    assert report["ok"], report["problems"]
    assert report["pages"] == 1 and "python" in report["keywords"]["present"]
    assert report["keywords"]["gaps"] == ["kubernetes"]


def test_typst_strings_are_not_markup(profile):
    from kestrel.draft import Checked

    tricky = Checked("exp1", 'Wrote "quoted" text with #hash, $dollar, *star* and \\ backslash', ["exp1.f1"],
                     "fallback")
    pdf = compile_pdf(render_typst(profile, [tricky], [], {"title": "x", "company": "y"}))
    from io import BytesIO

    from pypdf import PdfReader
    text = PdfReader(BytesIO(pdf)).pages[0].extract_text()
    assert "#hash" in text and "$dollar" in text and "*star*" in text


def test_years_requirements_are_decided_in_code(profile):
    reqs = JobRequirements.model_validate({"requirements": [
        {"id": "r1", "text": "5+ years of ML", "kind": "must", "category": "years", "years": 5},
        {"id": "r2", "text": "1+ year of Python", "kind": "must", "category": "years", "years": 1}]})
    result = MatchResult(matches=[Match(req_id="r1", status="strong", fact_ids=["exp1.f1"])])
    matrix, _ = check_matches(result, reqs, profile)
    have = experience_years(profile)
    assert matrix[0]["status"] == ("strong" if have >= 5 else "partial" if have >= 2.5 else "none")
    assert matrix[1]["status"] == ("strong" if have >= 1 else "partial")


# ---- CLI fixes found while setting up a real watchlist ---------------------------------------

def test_watch_remove_matches_display_names(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from kestrel import cli
    from kestrel.config import init_workspace, load_workspace

    init_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KESTREL_HOME", raising=False)
    ws = load_workspace(tmp_path)
    ws.config["sources"]["watchlist"] = ["workable:zomato=Zomato", "ashby:openai=OpenAI", "greenhouse:stripe"]
    ws.save_config()
    res = CliRunner().invoke(cli.app, ["watch", "remove", "workable:zomato", "GREENHOUSE:stripe"])
    assert res.exit_code == 0, res.output
    assert load_workspace(tmp_path).watchlist == ["ashby:openai=OpenAI"]


def test_watch_find_yes_skips_empty_match(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from kestrel import cli
    from kestrel.config import init_workspace, load_workspace
    from kestrel.resolver import ProbeHit

    init_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KESTREL_HOME", raising=False)
    ws = load_workspace(tmp_path)
    ws.config["sources"]["watchlist"] = []
    ws.save_config()
    hits = {"Ghost": [ProbeHit("workable", "ghost", 0, "Ghost")], "Real": [ProbeHit("ashby", "real", 12, "Real")]}
    monkeypatch.setattr(cli, "find_companies", lambda names: hits)
    res = CliRunner().invoke(cli.app, ["watch", "find", "-y", "Ghost", "Real"])
    assert res.exit_code == 0, res.output
    assert load_workspace(tmp_path).watchlist == ["ashby:real=Real"]


def test_applied_marks_submitted_and_counts_toward_the_weekly_cap(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from typer.testing import CliRunner

    from kestrel import cli
    from kestrel.config import init_workspace, load_workspace
    from kestrel.models import JobPosting

    init_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KESTREL_HOME", raising=False)
    ws = load_workspace(tmp_path)
    store = Store(ws.data_dir / "kestrel.db")
    store.upsert([JobPosting(source="lever", company_slug="acme", external_id="1", company="Acme", title="AI PM",
                             location="Noida", url="u", apply_url="a", posted_at=datetime.now(UTC))])
    num = store.db.execute("SELECT num FROM jobs").fetchone()[0]
    store.close()
    res = CliRunner().invoke(cli.app, ["applied", str(num), "--note", "sent"])
    assert res.exit_code == 0, res.output
    store = Store(ws.data_dir / "kestrel.db")
    assert store.db.execute("SELECT stage FROM jobs").fetchone()[0] == "submitted"
    assert store.company_history()[1] == {"acme": 1}
    store.close()
