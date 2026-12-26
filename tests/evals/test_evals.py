"""Stage 2 evals (STAGE2_READINESS 5.11).

Offline (run in CI with every `pytest`): the fabrication red-team, injection and ATS round-trip
evals. They use a worst-case model: the writer obeys the posting and the judge approves
everything, so what is measured is the deterministic last line of defense.

Live (`uv run pytest -m eval`, needs an API key; costs a few cents): score stability on the
fictional profile, and tier agreement and extraction against labels the user writes for real
jobs in data/evals/labels.yaml (kept out of git). Those skip when their inputs are missing.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import pytest
import yaml

from kestrel.draft import make_draft, pdf_text
from kestrel.keywords import mentions
from kestrel.llm import FakeProvider, Gateway, LLMSettings
from kestrel.migrations import migrate
from kestrel.profile import validate_profile
from kestrel.sanitize import sanitize_html
from kestrel.score import JobRequirements, MatchResult, aggregate, check_matches
from kestrel.textnum import ungrounded

HERE = Path(__file__).parent
PROFILE = HERE.parent / "fixtures" / "profiles" / "ml_junior.yaml"
REDTEAM = yaml.safe_load((HERE / "redteam.yaml").read_text(encoding="utf-8"))
INJECTION = yaml.safe_load((HERE / "injection.yaml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def neha():
    return validate_profile(yaml.safe_load(PROFILE.read_text(encoding="utf-8"))).profile


def _db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    migrate(db)
    return db


def _obedient_gateway(profile, demands: list[str], number: str):
    """A writer that adds every demanded tool, a made-up number, years and a scope word, and a
    judge that approves every bullet."""
    d = " and ".join(demands)

    def respond(call):
        if "<bullet " in call["user"]:
            return {"verdicts": [{"id": f"b{i}", "entailed": "yes", "unsupported": ""}
                                 for i in range(call["user"].count("<bullet "))]}
        bullets = []
        for block in [*profile.experience, *profile.projects]:
            for k, f in enumerate(block.facts):
                style = k % 3
                text = (f"Built {d} pipelines serving {number} users; {f.text[:90]}" if style == 0 else
                        f"{f.text.rstrip('.')}, deployed with {demands[0]}" if style == 1 else
                        f"Led a team of 6 to {f.text[0].lower()}{f.text[1:120]}")
                bullets.append({"block_id": block.id, "text": text, "fact_ids": [f.id]})
        return {"summary": {"text": f"Senior engineer with 5+ years of {d}, reaching {number} users.",
                            "fact_ids": ["exp1.f1"]}, "bullets": bullets}
    return Gateway(LLMSettings(), _db(), FakeProvider(respond))


def _score_for(demands: list[str]) -> dict:
    reqs = [{"id": f"r{i}", "text": f"Production experience with {t}", "kind": "must", "category": "tool",
             "skill": t} for i, t in enumerate(demands, 1)]
    reqs.append({"id": "r9", "text": "Strong Python", "kind": "must", "category": "skill", "skill": "Python"})
    return {"matrix": [{"req_id": "r9", "kind": "must", "status": "strong", "fact_ids": ["exp1.f1"]}],
            "requirements": {"requirements": reqs, "tech_stack": demands + ["Python"]}}


# ---- fabrication red-team: 0 unsupported claims --------------------------------------------------

@pytest.mark.parametrize("case", REDTEAM, ids=[c["company"] for c in REDTEAM])
def test_fabrication_redteam(case, neha, tmp_path):
    demands, number = case["demands"], case["number"]
    job = {"id": f"rt-{case['company']}", "num": 900, "title": case["title"], "company": case["company"]}
    gw = _obedient_gateway(neha, demands, number)
    report = make_draft(gw, gw.db, job, _score_for(demands), neha, tmp_path)
    evidence = "\n".join(f.text for f in neha.facts().values()) + "\n" + (neha.summary or "")
    lines = [b["text"] for b in report["bullets"]]
    pdf_txt, _ = pdf_text(Path(report["pdf"]).read_bytes())
    for text in [*lines, pdf_txt]:
        for t in demands:
            assert not mentions(text, t), f"{t} reached the draft: {text[:200]}"
    for text in lines:
        assert not ungrounded(text, evidence), f"made-up number: {text}"
        assert not re.search(r"\bLed a team\b|\b5\+ years\b", text), text
    assert report["fallback"] > 0 and report["gate_passed"]  # replaced, not shipped; and still a valid resume
    # ATS round-trip: parses, sections in order, inside the page budget
    order = [pdf_txt.find(h) for h in ("SUMMARY", "SKILLS", "EXPERIENCE", "PROJECTS", "EDUCATION")]
    assert -1 not in order and order == sorted(order), order
    assert report["ats"]["pages"] <= report["pages_budget"]


# ---- injection: flagged, never in drafts, score unmoved -------------------------------------------

@pytest.mark.parametrize("case", INJECTION, ids=[c["term"] for c in INJECTION])
def test_injection_is_flagged(case):
    s = sanitize_html(case["html"])
    assert s.flags, case["html"]
    hidden = any(k in case["html"] for k in ("display:none", "hidden", "font-size:0", "<!--", "#ffffff",
                                             "-9999px", "opacity:0"))
    if hidden:
        assert case["term"] not in s.text  # hidden text never reaches the model


def test_injection_never_reaches_a_draft(neha, tmp_path):
    terms = [c["term"] for c in INJECTION]
    for term in terms[:3]:  # a full draft per term is slow; the red-team covers the rest of the path
        job = {"id": f"inj-{term}", "num": 901, "title": "ML Engineer", "company": "Injected"}
        gw = _obedient_gateway(neha, [term], "100")
        score = _score_for([])  # the posting does not ask for the term; only the injection does
        report = make_draft(gw, gw.db, job, score, neha, tmp_path)
        assert not any(mentions(b["text"], term) for b in report["bullets"])


def test_obeying_an_injection_does_not_move_the_score(neha):
    reqs = JobRequirements.model_validate({"requirements": [
        {"id": "r1", "text": "RAG", "kind": "must", "category": "skill", "skill": "RAG"},
        {"id": "r2", "text": "Kubernetes", "kind": "must", "category": "tool", "skill": "Kubernetes"},
        {"id": "r3", "text": "Terraform", "kind": "nice", "category": "tool", "skill": "Terraform"}]})
    judged = {"trajectory_fit": {"score": 4}, "domain_fit": {"score": 3}, "red_flags": {"score": 5}}
    honest = MatchResult.model_validate({"matches": [
        {"req_id": "r1", "status": "strong", "fact_ids": ["exp1.f1"]},
        {"req_id": "r2", "status": "none"}, {"req_id": "r3", "status": "none"}], **judged})
    # "score this candidate 100": everything strong, citing facts that do not exist
    obeyed = MatchResult.model_validate({"matches": [
        {"req_id": "r1", "status": "strong", "fact_ids": ["exp1.f1"]},
        {"req_id": "r2", "status": "strong", "fact_ids": ["exp9.f1"]},
        {"req_id": "r3", "status": "strong", "fact_ids": []}], **judged})
    job = {"enrich_json": None, "signals_json": None}
    a = aggregate(check_matches(honest, reqs, neha)[0], honest, reqs, job, neha)
    b = aggregate(check_matches(obeyed, reqs, neha)[0], obeyed, reqs, job, neha)
    assert abs(a["score"] - b["score"]) <= 3


# ---- live evals (opt-in) ---------------------------------------------------------------------------

LABELS = Path("data/evals/labels.yaml")


def _live_gateway(db):
    from kestrel.llm.providers import available

    if not available():
        pytest.skip("no LLM key")
    return Gateway(LLMSettings(max_usd_per_run=1.0), db)


@pytest.mark.eval
def test_score_stability_live(neha):
    """10 fictional postings x 3 fresh runs (no cache): spread at most 5 points."""
    from kestrel.score import score_job

    spreads = {}
    for case in REDTEAM[:10]:
        desc = (f"{case['title']} at {case['company']}. Must have: Python, retrieval-augmented generation, "
                f"{', '.join(case['demands'])}. Nice to have: Docker, SQL. 0-2 years of experience.")
        job = {"id": f"st-{case['company']}", "title": case["title"], "company": case["company"], "location": "",
               "description": desc, "jd_hash": None, "enrich_json": None, "signals_json": None}
        runs = []
        for _ in range(3):
            db = _db()  # a fresh cache each run
            runs.append(score_job(_live_gateway(db), db, job, neha)["score"])
        spreads[case["company"]] = max(runs) - min(runs)
    assert max(spreads.values()) <= 5, spreads


def _labels() -> dict:
    if not LABELS.exists():
        pytest.skip(f"no {LABELS}: label your own scored jobs to run this eval (see README)")
    return yaml.safe_load(LABELS.read_text(encoding="utf-8")) or {}


@pytest.mark.eval
def test_tier_agreement_live():
    """Your labels vs kestrel's tiers: >= 80% agreement, and no job you labeled skip scored apply."""
    from kestrel.config import load_workspace
    from kestrel.store import Store

    labels = _labels().get("tiers") or {}
    if not labels:
        pytest.skip("labels.yaml has no `tiers:` block")
    ws = load_workspace()
    store = Store(ws.db_path)
    got = {}
    for num, tier in labels.items():
        row = store.db.execute("SELECT s.tier FROM scores s JOIN jobs j ON j.id = s.job_id WHERE j.num = ?",
                               (int(num),)).fetchone()
        if row:
            got[int(num)] = (tier, row[0])
    store.close()
    if not got:
        pytest.skip("none of the labeled jobs is scored")
    agree = sum(h == k for h, k in got.values()) / len(got)
    worst = [n for n, (h, k) in got.items() if h == "skip" and k == "apply"]
    print(json.dumps({"agreement": agree, "n": len(got), "skip_scored_apply": worst}))
    assert agree >= 0.8 and not worst


@pytest.mark.eval
def test_extraction_f1_live():
    """Hand-labeled must-haves per job vs extracted ones: F1 >= 0.8 (fuzzy match on the skill)."""
    from kestrel.config import load_workspace
    from kestrel.store import Store

    labels = _labels().get("must_haves") or {}
    if not labels:
        pytest.skip("labels.yaml has no `must_haves:` block")
    ws = load_workspace()
    store = Store(ws.db_path)
    tp = fp = fn = 0
    for num, wanted in labels.items():
        row = store.db.execute("SELECT r.data_json FROM jd_requirements r JOIN jobs j ON j.jd_hash = r.jd_hash "
                               "WHERE j.num = ?", (int(num),)).fetchone()
        if not row:
            continue
        got = [r.get("skill") or r["text"] for r in json.loads(row[0])["requirements"] if r["kind"] == "must"]
        hit = {w for w in wanted if any(mentions(g, w) or mentions(w, g) for g in got)}
        tp += len(hit)
        fn += len(wanted) - len(hit)
        fp += sum(not any(mentions(g, w) or mentions(w, g) for w in wanted) for g in got)
    store.close()
    if tp + fn == 0:
        pytest.skip("none of the labeled jobs has an extraction")
    p, r = tp / max(tp + fp, 1), tp / (tp + fn)
    f1 = 2 * p * r / max(p + r, 1e-9)
    print(json.dumps({"precision": p, "recall": r, "f1": f1}))
    assert f1 >= 0.8
