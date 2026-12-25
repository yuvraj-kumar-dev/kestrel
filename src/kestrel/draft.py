"""Tailored resume with a fail-closed verifier (docs/STAGE2_READINESS.md 5.5, 5.8).

1. Select facts (code): by the must-haves and nice-to-haves they cover, then skill overlap with
   the job, then recency. Every role is kept; a page budget caps the rest.
2. Rewrite (model): bullets = {block_id, text, fact_ids}.
3. Verify every bullet (code first, then a judge model). Any failure -> the cited facts' own text
   is used, verbatim. The verifier never asks the model to "fix" a bullet. There is no skip flag.
4. Style lint, render with Typst (bundled fonts, single column, no tables), read the PDF back
   (pypdf) to check order, sections and page budget.
5. Files under data/drafts/<num>-<company>-<role>/; a `drafts` row with a content hash.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from kestrel.llm import Gateway, LLMError
from kestrel.profile import Experience, Profile, Project
from kestrel.textnum import ungrounded

# Tools and techniques a bullet may only name if its cited facts do. The profile's own skills and
# the job's tech stack are added at check time.
TECH_LEXICON = {
    "python", "java", "javascript", "typescript", "golang", "rust", "c++", "c#", "scala", "kotlin",
    "sql", "nosql", "bash", "spark", "pyspark", "hadoop", "kafka", "flink", "airflow", "dagster", "dbt",
    "snowflake", "bigquery", "redshift", "databricks", "postgres", "postgresql", "mysql", "mongodb", "redis",
    "elasticsearch", "aws", "gcp", "azure", "docker", "kubernetes", "k8s", "terraform", "linux", "git",
    "pytorch", "tensorflow", "keras", "jax", "scikit-learn", "sklearn", "xgboost", "lightgbm", "catboost",
    "pandas", "numpy", "hugging face", "huggingface", "transformers", "langchain", "langgraph", "langsmith",
    "llamaindex", "openai", "claude", "gemini", "llama", "mistral", "rag", "llm", "llms", "nlp", "computer vision",
    "cnn", "rnn", "lstm", "bert", "gpt", "fine-tuning", "fine-tuned", "lora", "rlhf", "embeddings",
    "vector database", "faiss", "chromadb", "pinecone", "weaviate", "mlflow", "kubeflow", "sagemaker",
    "vertex ai", "fastapi", "flask", "django", "react", "next.js", "node.js", "graphql", "grpc",
    "ci/cd", "playwright", "selenium", "tableau", "power bi", "looker", "excel", "ragas", "streamlit",
}
SCOPE_WORDS = re.compile(r"\b(led|lead|leading|managed|manage|managing|mentored|mentoring|supervised|directed|"
                         r"headed|owned|ownership|spearheaded|architected|oversaw)\b", re.I)
BANNED = re.compile(r"\b(spearhead\w*|leverag\w*|synerg\w*|passionate|results-driven|cutting-edge|"
                    r"fast-paced|world-class|rockstar|ninja|guru|dynamic|seamless\w*|robust)\b", re.I)
MAX_BULLET_CHARS = 220
PAGE_BULLETS = {1: 14, 2: 24}


class Bullet(BaseModel):
    block_id: str
    text: str
    fact_ids: list[str] = Field(default_factory=list)


class Rewrite(BaseModel):
    bullets: list[Bullet] = Field(default_factory=list)


class Verdict(BaseModel):
    id: str
    entailed: Literal["yes", "partial", "no"]
    unsupported: str = ""


class Verdicts(BaseModel):
    verdicts: list[Verdict] = Field(default_factory=list)


@dataclass
class Checked:
    block_id: str
    text: str
    fact_ids: list[str]
    status: str  # verified | fallback
    problems: list[str] = field(default_factory=list)
    proposed: str = ""


# ---- 1. selection -----------------------------------------------------------------------------

def _blocks(profile: Profile) -> list[Experience | Project]:
    return [*profile.experience, *profile.projects]


def page_budget(years: float, configured: int | None = None) -> int:
    return configured or (1 if years < 8 else 2)


def select_facts(profile: Profile, score: dict, pages: int = 1) -> dict[str, list[str]]:
    """{block id: [fact ids]}, most relevant first. Each role keeps at least one fact."""
    matrix = score.get("matrix", [])
    stack = {s.lower() for s in (score.get("requirements") or {}).get("tech_stack", [])}
    weight = {}
    for m in matrix:
        w = (3.0 if m["kind"] == "must" else 1.0) * (1.0 if m["status"] == "strong" else 0.5)
        for fid in m.get("fact_ids", []):
            weight[fid] = weight.get(fid, 0) + w
    order = {b.id: i for i, b in enumerate(_blocks(profile))}
    ranked = []
    for b in _blocks(profile):
        tags = {s.lower() for s in getattr(b, "skills", [])}
        for pos, f in enumerate(b.facts):
            overlap = len(({s.lower() for s in f.skills} | tags) & stack)
            text_hits = sum(1 for s in stack if re.search(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", f.text.lower()))
            value = weight.get(f.id, 0) + 0.5 * (overlap + text_hits) - 0.1 * order[b.id] - 0.05 * pos
            ranked.append((value, b.id, f.id))
    ranked.sort(key=lambda x: -x[0])
    budget = PAGE_BULLETS.get(pages, 14)
    chosen: dict[str, list[str]] = {}
    for b in profile.experience:  # never drop a role
        best = next((x for x in ranked if x[1] == b.id), None)
        if best:
            chosen.setdefault(b.id, []).append(best[2])
    used = sum(len(v) for v in chosen.values())
    for value, bid, fid in ranked:
        if used >= budget:
            break
        cap = 5 if bid.startswith("exp") else 2
        if fid in chosen.get(bid, []) or len(chosen.get(bid, [])) >= cap:
            continue
        if value <= 0 and bid.startswith("proj"):
            continue  # an unrelated project is better left out than padded in
        chosen.setdefault(bid, []).append(fid)
        used += 1
    # keep the profile's block order and each block's fact order by relevance
    rank_of = {fid: i for i, (_, _, fid) in enumerate(ranked)}
    return {b.id: sorted(chosen[b.id], key=rank_of.get) for b in _blocks(profile) if b.id in chosen}


# ---- 3. verification ----------------------------------------------------------------------------

def _has(text: str, term: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])", text.lower()) is not None


def check_bullet(b: Bullet, profile: Profile, chosen: dict[str, list[str]], lexicon: set[str]) -> list[str]:
    """Deterministic checks. Returns the problems (empty = passed)."""
    facts = profile.facts()
    problems = []
    if not b.fact_ids:
        return ["cites no fact"]
    bad = [f for f in b.fact_ids if f not in facts]
    if bad:
        problems.append(f"unknown fact ids {bad}")
    block = next((x for x in _blocks(profile) if x.id == b.block_id), None)
    if block is None:
        return problems + [f"unknown block {b.block_id}"]
    foreign = [f for f in b.fact_ids if f in facts and profile.owner(f) is not block]
    if foreign:
        problems.append(f"cites facts of another block: {foreign}")
    cited = [facts[f] for f in b.fact_ids if f in facts]
    source = " ".join(f.text for f in cited)
    tags = " ".join([*getattr(block, "skills", []), *[k for f in cited for k in f.skills]])
    if missing := ungrounded(b.text, source):
        problems.append(f"numbers not in the cited facts: {', '.join(missing)}")
    terms = [t for t in lexicon if _has(b.text, t) and not _has(source, t) and not _has(tags, t)]
    if terms:
        problems.append(f"names {', '.join(sorted(terms))}, which the cited facts do not")
    scope = {m.lower() for m in SCOPE_WORDS.findall(b.text)}
    if scope and not any(f.leadership for f in cited) and not all(_has(source, w) for w in scope):
        problems.append(f"scope word(s) {', '.join(sorted(scope))} without a leadership fact")
    if m := BANNED.search(b.text):
        problems.append(f"filler word '{m.group(0)}'")
    if len(b.text) > MAX_BULLET_CHARS:
        problems.append(f"{len(b.text)} characters (max {MAX_BULLET_CHARS})")
    if not re.match(r"^[A-Z][a-z]+", b.text.strip()):
        problems.append("does not start with a verb")
    return problems


def verify(rewrite: Rewrite, profile: Profile, chosen: dict[str, list[str]], lexicon: set[str],
           gw: Gateway | None, job_id: str | None = None) -> list[Checked]:
    facts = profile.facts()
    checked: list[Checked] = []
    for b in rewrite.bullets:
        b = b.model_copy(update={"text": re.sub(r"\s+", " ", b.text).strip().rstrip(";")})
        checked.append(Checked(b.block_id, b.text, b.fact_ids, "verified", check_bullet(b, profile, chosen, lexicon)))
    # the judge sees only each bullet and its cited facts, in a fresh context
    todo = [c for c in checked if not c.problems]
    if todo and gw is not None:
        items = "\n\n".join(
            f"<bullet id=\"b{i}\">{c.text}</bullet>\n<facts>\n" +
            "\n".join(f"- {facts[f].text}" for f in c.fact_ids if f in facts) + "\n</facts>"
            for i, c in enumerate(todo))
        packet = gw.packet("judge_entailment", Verdicts, purpose="verify", job_id=job_id, items=items)
        try:
            verdicts = {v.id: v for v in gw.run(packet, Verdicts).verdicts}
        except LLMError as exc:
            verdicts = {}
            for c in todo:
                c.problems.append(f"judge unavailable: {exc}")
        for i, c in enumerate(todo):
            v = verdicts.get(f"b{i}")
            if v is None and not c.problems:
                c.problems.append("judge gave no verdict")
            elif v is not None and v.entailed != "yes":
                c.problems.append(f"judge: {v.entailed}" + (f" ({v.unsupported})" if v.unsupported else ""))
    elif todo:
        for c in todo:
            c.problems.append("no judge model")
    out: list[Checked] = []
    used: set[str] = set()
    for c in checked:
        if not c.problems:
            out.append(c)
            used.update(c.fact_ids)
            continue
        # fail closed: the cited facts' own words, one bullet each
        for fid in c.fact_ids:
            if fid in facts and fid not in used and profile.owner(fid) is not None \
                    and profile.owner(fid).id == c.block_id:
                out.append(Checked(c.block_id, facts[fid].text, [fid], "fallback", c.problems, c.text))
                used.add(fid)
    # a chosen fact the rewrite left out is still included, verbatim
    for bid, fids in chosen.items():
        for fid in fids:
            if fid not in used:
                out.append(Checked(bid, facts[fid].text, [fid], "fallback", ["not covered by the rewrite"]))
                used.add(fid)
    order = {b.id: i for i, b in enumerate(_blocks(profile))}
    rank = {fid: i for fids in chosen.values() for i, fid in enumerate(fids)}
    out.sort(key=lambda c: (order.get(c.block_id, 99), min(rank.get(f, 99) for f in c.fact_ids)))
    return out


# ---- 4. render --------------------------------------------------------------------------------

_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _when(v: str) -> str:
    v = (v or "").strip()
    if v.lower() == "present" or not v:
        return "Present" if v else ""
    m = re.match(r"^(\d{4})-(\d{2})$", v)
    return f"{_MONTHS[int(m.group(2)) - 1]} {m.group(1)}" if m else v


def _s(text: str) -> str:
    """A Typst string literal: content passed as strings is never parsed as markup."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


_PREAMBLE = """#set document(title: {title}, author: {author})
#set page(paper: "a4", margin: (x: 1.7cm, y: 1.5cm))
#set text(font: "Libertinus Serif", size: 10.5pt, lang: "en")
#set smartquote(enabled: false)
#set par(leading: 0.55em, spacing: 0.6em)
#set list(indent: 0.6em, body-indent: 0.5em, spacing: 0.45em)
#let section(name) = block(above: 1.0em, below: 0.5em, width: 100%, inset: (bottom: 2.5pt),
  stroke: (bottom: 0.4pt))[#text(size: 11pt, weight: "bold")[#upper(name)]]
#let entry(left, right, sub) = block(above: 0.7em, below: 0.35em)[
  #text(weight: "bold")[#left] #h(1fr) #right #if sub != "" [ \\ #emph(sub)]]
"""


def render_typst(profile: Profile, checked: list[Checked], skills: list[str], job: dict) -> str:
    me = profile.identity
    contact = [x for x in (me.location, me.email, me.phone, me.links.linkedin, me.links.github,
                           me.links.portfolio) if x]
    out = [_PREAMBLE.format(title=_s(f"{me.name} - {job['title']}"), author=_s(me.name))]
    out.append(f"#align(center)[#text(size: 18pt, weight: \"bold\")[#{_s(me.name)}]]")
    out.append(f"#align(center)[#{_s('  |  '.join(contact))}]")
    if profile.summary.strip():
        out.append(f"#section(\"Summary\")\n#{_s(profile.summary.strip())}")
    by_block: dict[str, list[str]] = {}
    for c in checked:
        by_block.setdefault(c.block_id, []).append(c.text)
    if profile.experience:
        out.append('#section("Experience")')
        for e in profile.experience:
            dates = f"{_when(e.start)} - {_when(e.end) or 'Present'}"
            out.append(f"#entry({_s(e.title + ', ' + e.company)}, {_s(dates)}, {_s(e.location)})")
            items = by_block.get(e.id, [])
            if items:
                out.append("#list(" + ", ".join(_s(t) for t in items) + ")")
    projects = [p for p in profile.projects if p.id in by_block]
    if projects:
        out.append('#section("Projects")')
        for p in projects:
            out.append(f"#entry({_s(p.name)}, {_s(', '.join(p.skills[:6]))}, \"\")")
            out.append("#list(" + ", ".join(_s(t) for t in by_block[p.id]) + ")")
    if profile.education:
        out.append('#section("Education")')
        for ed in profile.education:
            out.append(f"#entry({_s(ed.degree)}, {_s(str(ed.year))}, {_s(ed.school)})")
    if skills:
        out.append(f"#section(\"Skills\")\n#{_s(', '.join(skills))}")
    ach = [c.text for c in checked if c.block_id == "achievements"]
    if ach:
        out.append('#section("Achievements")\n#list(' + ", ".join(_s(t) for t in ach) + ")")
    return "\n".join(out) + "\n"


def compile_pdf(source: str) -> bytes:
    import typst

    return typst.compile(source.encode("utf-8"), ignore_system_fonts=True)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def ats_check(pdf: bytes, profile: Profile, checked: list[Checked], pages: int, stack: list[str]) -> dict:
    """Read the PDF back as an ATS would: everything present, in order, within the page budget."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf))
    text = "\n".join(p.extract_text() or "" for p in reader.pages)
    flat = _norm(text)
    problems = []
    if _norm(profile.identity.name) not in flat:
        problems.append("name not found in the PDF text")
    if profile.identity.email and _norm(profile.identity.email) not in flat:
        problems.append("email not found in the PDF text")
    heads = [h for h in ("SUMMARY", "EXPERIENCE", "PROJECTS", "EDUCATION", "SKILLS") if h in text]
    positions = [text.find(h) for h in heads]
    if positions != sorted(positions):
        problems.append("section order is wrong")
    if "EXPERIENCE" not in heads and profile.experience:
        problems.append("experience section missing")
    last = -1
    for c in checked:
        key = _norm(c.text)[:40]
        at = flat.find(key, last + 1)
        if at < 0:
            problems.append(f"bullet not readable: {c.text[:50]}")
        else:
            last = at
    if len(reader.pages) > pages:
        problems.append(f"{len(reader.pages)} pages, budget {pages}")
    supported = [t for t in stack if _has(" ".join(profile.skill_names()) + " " +
                                          " ".join(f.text for f in profile.facts().values()), t)]
    present = [t for t in supported if _has(text, t)]
    return {"ok": not problems, "problems": problems, "pages": len(reader.pages),
            "keyword_coverage": {"present": present, "supported": supported,
                                 "ratio": round(len(present) / len(supported), 2) if supported else None}}


# ---- the pipeline step ----------------------------------------------------------------------

def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")[:40]


def relevant_skills(profile: Profile, stack: list[str]) -> list[str]:
    names = [s.name for s in profile.skills if s.name.strip()] or profile.skill_names()
    want = {s.lower() for s in stack}
    return sorted(names, key=lambda n: (n.lower() not in want, names.index(n)))[:28]


def make_draft(gw: Gateway, db, job: dict, score: dict, profile: Profile, drafts_dir: Path,
               pages: int | None = None) -> dict:
    from kestrel.score import experience_years

    pages = page_budget(experience_years(profile), pages)
    chosen = select_facts(profile, score, pages)
    facts = profile.facts()
    reqs = score.get("requirements") or {}
    stack = reqs.get("tech_stack", [])
    blocks = []
    for b in _blocks(profile):
        if b.id not in chosen:
            continue
        head = f"{b.title}, {b.company}" if isinstance(b, Experience) else f"project {b.name}"
        blocks.append(f"<block id=\"{b.id}\" name=\"{head}\">\n" +
                      "\n".join(f"[{fid}] {facts[fid].text}" for fid in chosen[b.id]) + "\n</block>")
    req_lines = "\n".join(f"[{r['kind']}] {r['text']}" for r in reqs.get("requirements", []))
    packet = gw.packet("draft_rewrite", Rewrite, purpose="draft", job_id=job["id"], requirements=req_lines,
                       title=job["title"], company=job["company"], blocks="\n\n".join(blocks))
    rewrite = gw.run(packet, Rewrite)
    lexicon = TECH_LEXICON | {s.lower() for s in profile.skill_names()} | {s.lower() for s in stack}
    checked = verify(rewrite, profile, chosen, lexicon, gw, job["id"])
    # achievements are kept verbatim
    for f in profile.achievements[:3]:
        checked.append(Checked("achievements", f.text, [f.id], "verbatim"))
    skills = relevant_skills(profile, stack)
    source = render_typst(profile, checked, skills, job)
    pdf = compile_pdf(source)
    ats = ats_check(pdf, profile, checked, pages, stack)
    while not ats["ok"] and any("pages" in p for p in ats["problems"]):
        # over budget: drop the least relevant bullet that is not a role's only one
        counts: dict[str, int] = {}
        for c in checked:
            counts[c.block_id] = counts.get(c.block_id, 0) + 1
        drop = next((c for c in reversed(checked) if counts[c.block_id] > 1 or c.block_id.startswith("proj")
                     or c.block_id == "achievements"), None)
        if drop is None:
            break
        checked.remove(drop)
        source = render_typst(profile, checked, skills, job)
        pdf = compile_pdf(source)
        ats = ats_check(pdf, profile, checked, pages, stack)

    gate = all(c.status in ("verified", "fallback", "verbatim") for c in checked) and ats["ok"]
    report = {
        "job_id": job["id"], "gate_passed": gate, "pages_budget": pages, "ats": ats,
        "bullets": [{"block": c.block_id, "text": c.text, "facts": c.fact_ids, "status": c.status,
                     "problems": c.problems, "proposed": c.proposed} for c in checked],
        "verified": sum(c.status == "verified" for c in checked),
        "fallback": sum(c.status == "fallback" for c in checked),
        "selected": chosen,
        "dropped_facts": [f for f in facts if all(f not in c.fact_ids for c in checked)],
        "model": gw.model_for(packet), "prompt_version": packet.prompt_version,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    content = json.dumps({"typst": source, "bullets": report["bullets"]}, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(content.encode()).hexdigest()
    version = (db.execute("SELECT max(version) FROM drafts WHERE job_id = ?", (job["id"],)).fetchone()[0] or 0) + 1
    folder = drafts_dir / f"{job['num']}-{_slug(job['company'])}-{_slug(job['title'])}" / f"v{version}"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{_slug(profile.identity.name)}_{_slug(job['company'])}_{_slug(job['title'])}.pdf"
    (folder / "resume.typ").write_text(source, encoding="utf-8")
    (folder / name).write_bytes(pdf)
    (folder / "verify.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    report.update({"version": version, "hash": digest, "pdf": str(folder / name), "folder": str(folder)})
    db.execute("INSERT INTO drafts (job_id, version, content_hash, path, status, verify_json, cost_usd, created_at)"
               " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
               (job["id"], version, digest, str(folder / name), "drafted" if gate else "failed",
                json.dumps(report, ensure_ascii=False), gw.spent, report["created_at"]))
    db.commit()
    return report
