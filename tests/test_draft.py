"""Draft quality, offline: job keywords and synonyms, the summary and bullet verifier, the skills
section, the template (fill, links, read-back) and the whole draft step with a fake model.
The profile is fictional (tests/fixtures/profiles/ml_junior.yaml)."""

import io
import json
import sqlite3
from pathlib import Path

import pytest
import yaml

from kestrel.draft import (
    TECH_LEXICON,
    Bullet,
    Checked,
    Rewrite,
    Summary,
    ats_check,
    compile_pdf,
    make_draft,
    page_fill,
    render_typst,
    select_facts,
    skills_section,
    verify,
)
from kestrel.keywords import canonical, job_keywords, mentions, split_supported
from kestrel.llm import FakeProvider, Gateway, LLMSettings
from kestrel.migrations import migrate
from kestrel.onboard import ProfileProposal, PSkill, _link_matches, ground, split_contact, to_profile
from kestrel.profile import validate_profile

FIXTURE = Path(__file__).parent / "fixtures" / "profiles" / "ml_junior.yaml"

REQS = {
    "requirements": [
        {"id": "r1", "text": "Experience building retrieval-augmented generation systems", "kind": "must",
         "category": "skill", "skill": "retrieval-augmented generation"},
        {"id": "r2", "text": "Strong Python", "kind": "must", "category": "skill", "skill": "Python"},
        {"id": "r3", "text": "Kubernetes in production", "kind": "must", "category": "tool", "skill": "Kubernetes"},
        {"id": "r4", "text": "Experience fine tuning transformer models", "kind": "nice", "category": "skill",
         "skill": "fine tuning"},
    ],
    "tech_stack": ["Python", "PyTorch", "Hugging Face", "AWS", "Docker"],
}
SCORE = {"matrix": [{"req_id": "r1", "kind": "must", "status": "strong", "fact_ids": ["exp1.f1"]}],
         "requirements": REQS}
JOB = {"id": "j1", "num": 7, "title": "Machine Learning Engineer", "company": "Contoso"}


@pytest.fixture
def neha():
    report = validate_profile(yaml.safe_load(FIXTURE.read_text(encoding="utf-8")))
    assert report.ok, report.errors
    return report.profile


def _gw(judge="yes", rewrite: dict | None = None):
    def respond(call):
        if "<bullet " in call["user"]:
            return {"verdicts": [{"id": f"b{i}", "entailed": judge, "unsupported": ""}
                                 for i in range(call["user"].count("<bullet "))]}
        return rewrite or {"summary": {"text": "", "fact_ids": []}, "bullets": []}
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    migrate(db)
    return Gateway(LLMSettings(), db, FakeProvider(respond))


def _lexicon(profile):
    return TECH_LEXICON | {s.lower() for s in profile.skill_names()} | {k.lower() for k in job_keywords(REQS)}


# ---- keywords ---------------------------------------------------------------------------------

def test_synonyms_and_case_sensitive_acronyms():
    assert mentions("Built a RAG assistant", "retrieval-augmented generation")
    assert mentions("fine-tuned DistilBERT", "fine tuning")
    assert mentions("Deployed on Postgres", "PostgreSQL")
    assert not mentions("Updated my cv weekly", "computer vision")  # "CV" only counts in capitals
    assert mentions("CV models for crops", "computer vision")
    assert not mentions("Ragas metrics", "RAG")  # whole words only
    assert canonical("Large Language Models") == "LLM"


def test_broader_terms_and_display():
    from kestrel.keywords import display, supports

    assert supports("Built an LLM assistant", "GenAI") and supports("ChromaDB index", "vector database")
    assert not supports("Built a GenAI demo", "LLM")  # never narrower from broader
    assert not supports("XGBoost forecasts", "deep learning")
    assert display("genai") == "GenAI" and display("langchain", ["LangChain"]) == "LangChain"
    assert display("huggingface") == "Hugging Face" and display("dspy") == "dspy"
    assert display("PostgreSQL") == "PostgreSQL"


def test_job_keywords_put_must_haves_first_once_each(neha):
    kw = job_keywords(REQS)
    assert kw[:3] == ["retrieval-augmented generation", "Python", "Kubernetes"]
    assert kw.count("Python") == 1
    supported, gaps = split_supported(kw, neha)
    assert gaps == ["Kubernetes", "AWS"]
    assert "fine tuning" in supported and "retrieval-augmented generation" in supported


# ---- selection -------------------------------------------------------------------------------

def test_selection_is_generous_and_keeps_every_role(neha):
    chosen = select_facts(neha, SCORE, 1, job_keywords(REQS))
    assert {"exp1", "exp2"} <= set(chosen)
    assert chosen["exp1"][0] == "exp1.f1"  # the strong must-have match leads
    assert len(chosen["exp1"]) == 6 and len(chosen["exp2"]) == 3
    assert sum(len(v) for v in chosen.values()) == 13  # under 2 years of work: every project fact


# ---- verifier --------------------------------------------------------------------------------

def test_bullet_may_use_the_jobs_spelling_of_a_supported_skill(neha):
    chosen = select_facts(neha, SCORE, 1)
    text = ("Built a retrieval augmented generation assistant with LangChain and FAISS over 12,000 support "
            "articles, answering 68% of tickets without escalation")
    out = verify(Rewrite(bullets=[Bullet(block_id="exp1", text=text, fact_ids=["exp1.f1"])]), neha, chosen,
                 _lexicon(neha), _gw())
    assert next(c for c in out if c.text == text).status == "verified"


@pytest.mark.parametrize("text,why", [
    ("Built a RAG assistant on Kubernetes over 12,000 support articles, answering 68% of tickets", "kubernetes"),
    ("Built a RAG assistant on AWS over 12,000 support articles, answering 68% of tickets", "aws"),
    ("Built a RAG assistant over 15,000 support articles, answering 68% of tickets", "numbers"),
])
def test_bullet_cannot_add_unsupported_keywords(neha, text, why):
    chosen = select_facts(neha, SCORE, 1)
    out = verify(Rewrite(bullets=[Bullet(block_id="exp1", text=text, fact_ids=["exp1.f1"])]), neha, chosen,
                 _lexicon(neha), _gw())
    c = next(c for c in out if "exp1.f1" in c.fact_ids)
    assert c.status == "fallback" and why in " ".join(c.problems).lower()


def test_field_words_need_the_role_to_show_the_field(neha):
    chosen = select_facts(neha, SCORE, 1)
    bad = "Built deep learning demand forecasts with XGBoost for 1,500 products, cutting MAPE from 24% to 17%"
    out = verify(Rewrite(bullets=[Bullet(block_id="exp2", text=bad, fact_ids=["exp2.f1"])]), neha, chosen,
                 _lexicon(neha), _gw())
    # XGBoost is machine learning, not deep learning
    assert next(c for c in out if "exp2.f1" in c.fact_ids).status == "fallback"
    ok = "Built machine learning demand forecasts with XGBoost for 1,500 products, cutting MAPE from 24% to 17%"
    out = verify(Rewrite(bullets=[Bullet(block_id="exp2", text=ok, fact_ids=["exp2.f1"])]), neha, chosen,
                 _lexicon(neha), _gw())
    assert next(c for c in out if c.text == ok).status == "verified"  # a broader term for what XGBoost shows
    ok1 = ("Fine-tuned a DistilBERT intent classifier for machine learning routing with PyTorch and Hugging Face "
           "Transformers, raising accuracy from 81% to 92%")
    out = verify(Rewrite(bullets=[Bullet(block_id="exp1", text=ok1, fact_ids=["exp1.f4"])]), neha, chosen,
                 _lexicon(neha), _gw())
    assert next(c for c in out if c.text == ok1).status == "verified"  # "Machine Learning Engineer Intern"


def test_summary_is_verified_or_replaced_by_the_profiles_own(neha):
    chosen = select_facts(neha, SCORE, 1)
    good = Summary(text="Machine Learning Engineer building retrieval-augmented generation (RAG) and LLM "
                        "evaluation systems in Python, with PyTorch fine-tuning and FastAPI deployment on GCP.",
                   fact_ids=["exp1.f1", "exp1.f2", "exp1.f4", "exp1.f5"])
    out = verify(Rewrite(summary=good), neha, chosen, _lexicon(neha), _gw())
    assert out[0].block_id == "summary" and out[0].status == "verified"
    for bad, why in [("Machine Learning Engineer with 3+ years building RAG systems in Python.", "years"),
                     ("Machine Learning Engineer building RAG systems on Kubernetes and AWS.", "kubernetes"),
                     ("I am a Machine Learning Engineer building RAG systems in Python.", "first person")]:
        out = verify(Rewrite(summary=Summary(text=bad, fact_ids=["exp1.f1"])), neha, chosen, _lexicon(neha), _gw())
        assert out[0].status == "fallback" and out[0].text == neha.summary
        assert why in " ".join(out[0].problems).lower()
    out = verify(Rewrite(summary=good), neha, chosen, _lexicon(neha), _gw(judge="partial"))
    assert out[0].status == "fallback"


# ---- skills section ----------------------------------------------------------------------------

def test_skills_use_the_jobs_wording_and_never_add_gaps(neha):
    kw = job_keywords(REQS)
    supported, _ = split_supported(kw, neha)
    groups = dict(skills_section(neha, kw, supported))
    flat = [s for names in groups.values() for s in names]
    assert "retrieval-augmented generation (RAG)" in groups["LLM & GenAI"]
    assert groups["LLM & GenAI"][0] == "retrieval-augmented generation (RAG)"  # job keywords first
    assert "Hugging Face" in flat and "Hugging Face Transformers" not in flat
    assert not any(mentions(s, "Kubernetes") or mentions(s, "AWS") for s in flat)
    assert list(groups)[0] == "Languages"  # the profile's own category order


# ---- template, fill and read-back ----------------------------------------------------------------

def _all_verbatim(profile, chosen):
    facts = profile.facts()
    out = [Checked(b, facts[f].text, [f], "fallback") for b, fs in chosen.items() for f in fs]
    return out + [Checked("achievements", f.text, [f.id], "verbatim") for f in profile.achievements]


def test_template_fills_one_page_with_clickable_links(neha):
    kw = job_keywords(REQS)
    supported, _ = split_supported(kw, neha)
    checked = _all_verbatim(neha, select_facts(neha, SCORE, 1, kw))
    src = render_typst(neha, checked, skills_section(neha, kw, supported), JOB, supported, density=0)
    page, fill = page_fill(src)
    assert page == 1 and 0.6 < fill <= 1.0
    pdf = compile_pdf(src)
    report = ats_check(pdf, neha, checked, 1, kw, supported, fill)
    assert report["ok"], report["problems"]
    assert report["keywords"]["supported_coverage"] == 1.0
    assert report["keywords"]["gaps"] == ["Kubernetes", "AWS"]
    from pypdf import PdfReader

    uris = {a.get_object()["/A"]["/URI"] for p in PdfReader(io.BytesIO(pdf)).pages
            for a in p.get("/Annots", []) if "/A" in a.get_object()}
    assert "mailto:neha.verma@example.com" in uris
    assert "https://github.com/neha-verma-example/docqa" in uris


def test_more_content_moves_to_a_denser_layout_not_a_second_page(neha):
    kw = job_keywords(REQS)
    checked = _all_verbatim(neha, select_facts(neha, SCORE, 1, kw))
    src0 = render_typst(neha, checked, skills_section(neha, kw, []), JOB, density=0)
    src3 = render_typst(neha, checked, skills_section(neha, kw, []), JOB, density=3)
    assert page_fill(src3)[1] < page_fill(src0)[1] or page_fill(src0)[0] > 1


# ---- the whole step ----------------------------------------------------------------------------

def test_make_draft_end_to_end_with_a_fake_model(neha, tmp_path):
    rewrite = {
        "summary": {"text": "Machine Learning Engineer building retrieval-augmented generation (RAG) and LLM "
                            "evaluation systems in Python, with PyTorch fine-tuning and Docker deployment.",
                    "fact_ids": ["exp1.f1", "exp1.f2", "exp1.f4", "exp1.f5"]},
        "bullets": [
            {"block_id": "exp1", "fact_ids": ["exp1.f1"],
             "text": "Shipped a retrieval-augmented generation assistant with LangChain and FAISS that answers 68% "
                     "of support tickets without escalation, grounded in 12,000 articles"},
            {"block_id": "exp1", "fact_ids": ["exp1.f3"],
             "text": "Cut LLM inference cost 45% on Kubernetes by routing simple queries to a smaller model"},
        ],
    }
    gw = _gw(rewrite=rewrite)
    report = make_draft(gw, gw.db, JOB, SCORE, neha, tmp_path)
    assert report["gate_passed"], report["ats"]["problems"]
    bullets = report["bullets"]
    assert bullets[0]["block"] == "summary" and bullets[0]["status"] == "verified"
    shipped = next(b for b in bullets if b["text"].startswith("Shipped"))
    assert shipped["status"] == "verified"
    k8s = next(b for b in bullets if "exp1.f3" in b["facts"])
    assert k8s["status"] == "fallback" and "Kubernetes" not in k8s["text"]
    assert report["ats"]["pages"] == 1 and report["ats"]["keywords"]["supported_coverage"] == 1.0
    assert report["tailoring"]["rewritten"] >= 1
    assert any("rewritten" in w for w in report["ats"]["warnings"])  # most bullets came back verbatim
    folder = Path(report["folder"])
    assert (folder / "resume.typ").exists() and Path(report["pdf"]).exists()
    assert json.loads((folder / "verify.json").read_text(encoding="utf-8"))["gate_passed"]


# ---- onboarding: categories, headline, project links ------------------------------------------------

def test_cv_links_attach_to_projects_by_name():
    assert _link_matches("https://github.com/someone/DryRunAI", "DryRunAI - code dry-run tutor")
    assert _link_matches("resu-mate.onrender.com", "ResuMate")
    assert not _link_matches("https://github.com/someone", "ResuMate")
    assert not _link_matches("https://example.com/ai", "Voice AI agent")  # too short to trust


def test_onboarding_keeps_categories_headline_and_project_urls():
    cv = ("Ravi Kumar\nAI/ML Engineer\nPython, PyTorch\nProjects: ResuMate resume builder (Python)\n"
          "https://resu-mate.onrender.com https://github.com/ravi/other-thing")
    prop = ProfileProposal(name="Ravi Kumar", headline="AI/ML Engineer",
                           skills=[PSkill(name="Python", category="Languages"), "PyTorch"],
                           projects=[{"name": "ResuMate resume builder", "skills": ["Python"]}])
    out, _ = ground(prop, cv)
    contact = split_contact(cv)[0]
    data = to_profile(out, contact)
    assert data["identity"]["headline"] == "AI/ML Engineer"
    assert data["skills"][0] == {"name": "Python", "evidence": [], "category": "Languages"}
    assert data["projects"][0]["url"] == "https://resu-mate.onrender.com"
    assert data["identity"]["links"]["other"] == ["https://github.com/ravi/other-thing"]  # a repo, kept whole
    assert data["identity"]["links"]["portfolio"] == ""


def test_a_word_from_the_fact_is_not_filler(neha):
    from kestrel.draft import _common_checks

    fact = neha.facts()["exp1.f1"]
    assert _common_checks("Raised utilization of the cache", "utilization rose", [fact], 220) == []
    assert "filler" in _common_checks("Utilized a cache", "a cache", [fact], 220)[0]


def test_agent_mode_uses_the_given_rewrite_and_still_judges_it(neha, tmp_path):
    gw = _gw(judge="partial")  # the judge model, not the agent, decides
    packet = make_draft(gw, gw.db, JOB, SCORE, neha, tmp_path, packet_only=True)["packet"]
    assert packet["prompt_name"] == "draft_rewrite" and "<blocks>" in packet["user"]
    given = Rewrite(bullets=[Bullet(block_id="exp1", fact_ids=["exp1.f3"], text="Cut LLM inference cost by 45% by "
                                    "routing simple queries to a smaller model and caching repeated answers in Redis")])
    report = make_draft(gw, gw.db, JOB, SCORE, neha, tmp_path, rewrite=given, author="claude-code")
    assert report["model"] == "agent:claude-code"
    b = next(b for b in report["bullets"] if b["facts"] == ["exp1.f3"])
    assert b["status"] == "fallback" and "judge: partial" in " ".join(b["problems"])


def test_internal_fact_tags_do_not_become_skills(neha):
    neha.experience[0].facts[0].skills.append("monetization")
    flat = [s for _, names in skills_section(neha, [], []) for s in names]
    assert "monetization" not in flat and "LangChain" in flat
