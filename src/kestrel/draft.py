"""Tailored resume with a fail-closed verifier (docs/STAGE2_READINESS.md 5.5, 5.8).

1. Keywords (code): the job's hard keywords, split into those the profile supports and those it
   does not (keywords.py). Supported ones must all end up in the resume; unsupported ones are
   reported as gaps and never written.
2. Select facts (code): every role keeps its facts by relevance (requirement matches, then keyword
   hits, then position); projects by relevance. Generous on purpose: an overflowing page is
   trimmed from the least relevant end after rendering.
3. Rewrite (model): a summary for this job and bullets = {block_id, text, fact_ids}, in the job's
   wording where the facts support it.
4. Verify everything (code first, then a judge model in a fresh context). A failed bullet is
   replaced by its cited facts' own text, verbatim; a failed summary by the profile's own. The
   verifier never asks the model to "fix" text. There is no skip flag.
5. Render with Typst (bundled fonts, single column, real text, clickable links), read the PDF
   back (pypdf) as an ATS would, measure page fill, report keyword match and tailoring.
6. Files under data/drafts/<num>-<company>-<role>/v<n>/; a `drafts` row with a content hash.
"""

from __future__ import annotations

import difflib
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from kestrel.keywords import canonical, display, forms, job_keywords, mentions, split_supported, supports
from kestrel.llm import Gateway, LLMError
from kestrel.profile import Experience, Profile, Project
from kestrel.textnum import ungrounded

# Tools and techniques a bullet may only name if its cited facts (or their tags) do, in any
# spelling. The profile's skills and the job's keywords are added at check time.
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
    "mlops", "guardrails", "agents", "tool calling", "speech-to-text", "text-to-speech", "a/b testing",
}
# Field words a bullet may use when its block (facts, tags or the role title) shows the field.
GENERIC = {"ml", "ai", "machine learning", "artificial intelligence", "deep learning", "dl", "genai",
           "generative ai", "data science"}
SCOPE_WORDS = re.compile(r"\b(led|lead|leading|managed|manage|managing|mentored|mentoring|supervised|directed|"
                         r"headed|owned|ownership|spearheaded|architected|oversaw)\b", re.I)
BANNED = re.compile(r"\b(spearhead\w*|leverag\w*|synerg\w*|passionate|results-driven|cutting-edge|"
                    r"fast-paced|world-class|rockstar|ninja|guru|dynamic|seamless\w*|robust|utiliz\w*)\b", re.I)
YEARS_CLAIM = re.compile(r"\b\d+\+?\s*(?:years?|yrs?)\b", re.I)
MAX_BULLET_CHARS = 220
MAX_SUMMARY_CHARS = 360
SELECT_BUDGET = {1: 22, 2: 34}  # deliberately more than fits; rendering trims the least relevant
MIN_FILL = 0.80


class Bullet(BaseModel):
    block_id: str
    text: str
    fact_ids: list[str] = Field(default_factory=list)


class Summary(BaseModel):
    text: str = ""
    fact_ids: list[str] = Field(default_factory=list)


class Rewrite(BaseModel):
    summary: Summary = Field(default_factory=Summary)
    bullets: list[Bullet] = Field(default_factory=list)


class Verdict(BaseModel):
    id: str
    entailed: Literal["yes", "partial", "no"]
    unsupported: str = ""


class Verdicts(BaseModel):
    verdicts: list[Verdict] = Field(default_factory=list)


@dataclass
class Checked:
    block_id: str  # a role or project id, "summary" or "achievements"
    text: str
    fact_ids: list[str]
    status: str  # verified | fallback | verbatim
    problems: list[str] = field(default_factory=list)
    proposed: str = ""


def _blocks(profile: Profile) -> list[Experience | Project]:
    return [*profile.experience, *profile.projects]


def page_budget(years: float, configured: int | None = None) -> int:
    return configured or (1 if years < 8 else 2)


# ---- 1-2. keywords and selection --------------------------------------------------------------

def _fact_hits(text: str, tags: list[str], keywords: list[str]) -> int:
    blob = text + "\n" + "\n".join(tags)
    return sum(1 for k in keywords if mentions(blob, k))


def fact_ranking(profile: Profile, score: dict, keywords: list[str]) -> list[tuple[float, str, str]]:
    """[(relevance, block id, fact id)], most relevant first."""
    weight: dict[str, float] = {}
    for m in score.get("matrix", []):
        w = (3.0 if m["kind"] == "must" else 1.0) * (1.0 if m["status"] == "strong" else 0.5)
        for fid in m.get("fact_ids", []):
            weight[fid] = weight.get(fid, 0) + w
    ranked = []
    for bi, b in enumerate(_blocks(profile)):
        tags = list(getattr(b, "skills", []))
        for pos, f in enumerate(b.facts):
            hits = _fact_hits(f.text, [*f.skills, *tags], keywords)
            ranked.append((weight.get(f.id, 0) + 0.6 * hits - 0.05 * bi - 0.05 * pos, b.id, f.id))
    ranked.sort(key=lambda x: -x[0])
    return ranked


def select_facts(profile: Profile, score: dict, pages: int = 1, keywords: list[str] | None = None
                 ) -> dict[str, list[str]]:
    """{block id: [fact ids]}, each block's facts most relevant first.

    Roles keep up to 6 facts (the most recent role first in line); projects up to 3, and only if
    relevant or the person has under 2 years of work. Achievements are added at render time.
    """
    if keywords is None:
        keywords = job_keywords(score.get("requirements") or {})
    from kestrel.score import experience_years

    ranked = fact_ranking(profile, score, keywords)
    budget = SELECT_BUDGET.get(pages, 22)
    few_roles = experience_years(profile) < 2  # for students and juniors, projects are the evidence
    chosen: dict[str, list[str]] = {}
    used = 0
    for e in profile.experience:  # never drop a role
        best = next((x for x in ranked if x[1] == e.id), None)
        if best:
            chosen[e.id] = [best[2]]
            used += 1
    for value, bid, fid in ranked:
        if used >= budget:
            break
        is_role = bid.startswith("exp")
        cap = (8 if len(profile.experience) == 1 else 6) if is_role else 3  # one role: it carries the page
        if fid in chosen.get(bid, []) or len(chosen.get(bid, [])) >= cap:
            continue
        if not is_role and value <= 0 and not few_roles:
            continue  # an unrelated project is better left out than padded in
        chosen.setdefault(bid, []).append(fid)
        used += 1
    rank_of = {fid: i for i, (_, _, fid) in enumerate(ranked)}
    return {b.id: sorted(chosen[b.id], key=rank_of.get) for b in _blocks(profile) if b.id in chosen}


# ---- 4. verification ----------------------------------------------------------------------------

def _named(text: str, lexicon: set[str]) -> set[str]:
    """Lexicon terms the text names, one per skill (canonical, lower case)."""
    return {canonical(t).lower() for t in lexicon if mentions(text, t)}


def _supported(term: str, evidence: str) -> bool:
    return supports(evidence, term) or any(mentions(evidence, f) for f in forms(term))


def _unsupported_terms(text: str, evidence: str, lexicon: set[str]) -> list[str]:
    out = []
    for term in sorted(_named(text, lexicon)):
        if not _supported(term, evidence):
            out.append(term)
    return out


def _common_checks(text: str, source: str, cited, limit: int) -> list[str]:
    problems = []
    if missing := ungrounded(text, source):
        problems.append(f"numbers not in the cited facts: {', '.join(missing)}")
    scope = {m.lower() for m in SCOPE_WORDS.findall(text)}
    if scope and not any(f.leadership for f in cited) and not all(mentions(source, w, literal=True) for w in scope):
        problems.append(f"scope word(s) {', '.join(sorted(scope))} without a leadership fact")
    filler = [w for w in BANNED.findall(text) if not mentions(source, w, literal=True)]
    if filler:  # a word the fact itself uses (e.g. a metric called "utilization") is not filler
        problems.append(f"filler word '{filler[0]}'")
    if len(text) > limit:
        problems.append(f"{len(text)} characters (max {limit})")
    return problems


def check_bullet(b: Bullet, profile: Profile, lexicon: set[str]) -> list[str]:
    """Deterministic checks on one bullet. Returns the problems (empty = passed)."""
    facts = profile.facts()
    if not b.fact_ids:
        return ["cites no fact"]
    problems = []
    if bad := [f for f in b.fact_ids if f not in facts]:
        problems.append(f"unknown fact ids {bad}")
    block = next((x for x in _blocks(profile) if x.id == b.block_id), None)
    if block is None:
        return problems + [f"unknown block {b.block_id}"]
    if foreign := [f for f in b.fact_ids if f in facts and profile.owner(f) is not block]:
        problems.append(f"cites facts of another block: {foreign}")
    cited = [facts[f] for f in b.fact_ids if f in facts and profile.owner(f) is block]
    source = " ".join(f.text for f in cited)
    tags = " ".join([*getattr(block, "skills", []), *[k for f in cited for k in f.skills]])
    title = getattr(block, "title", "") or getattr(block, "name", "")
    problems += _common_checks(b.text, source, cited, MAX_BULLET_CHARS)
    if terms := _unsupported_terms(b.text, f"{source}\n{tags}", lexicon - GENERIC):
        problems.append(f"names {', '.join(terms)}, which the cited facts do not")
    if terms := _unsupported_terms(b.text, f"{source}\n{tags}\n{title}", GENERIC):
        problems.append(f"names {', '.join(terms)}, which this role does not show")
    if not re.match(r"^[A-Z][a-z]+", b.text.strip()):
        problems.append("does not start with a verb")
    return problems


def check_summary(s: Summary, profile: Profile, lexicon: set[str]) -> list[str]:
    """The summary may cite facts of any block; tools may also come from the profile's skill list."""
    facts = profile.facts()
    if not s.text.strip():
        return ["empty summary"]
    if not s.fact_ids:
        return ["cites no fact"]
    problems = []
    if bad := [f for f in s.fact_ids if f not in facts]:
        problems.append(f"unknown fact ids {bad}")
    cited = [facts[f] for f in s.fact_ids if f in facts]
    source = " ".join(f.text for f in cited)
    me = profile.identity
    titles = " ".join([me.headline, *[e.title for e in profile.experience]])
    evidence = "\n".join([source, " ".join(profile.skill_names()), titles, *[e.degree for e in profile.education]])
    problems += _common_checks(s.text, source, cited, MAX_SUMMARY_CHARS)
    if terms := _unsupported_terms(s.text, evidence, lexicon):
        problems.append(f"names {', '.join(terms)}, which the profile does not")
    if m := YEARS_CLAIM.search(s.text):
        problems.append(f"states years of experience ('{m.group(0)}')")
    if re.search(r"\b(I|my|me)\b", s.text):
        problems.append("first person")
    return problems


def _judge(gw: Gateway | None, items: list[tuple[Checked, str]], job_id: str | None) -> None:
    """Fresh-context entailment check; appends problems to items that are not fully entailed."""
    if not items:
        return
    if gw is None:
        for c, _ in items:
            c.problems.append("no judge model")
        return
    body = "\n\n".join(f'<bullet id="b{i}">{c.text}</bullet>\n<facts>\n{facts}\n</facts>'
                       for i, (c, facts) in enumerate(items))
    packet = gw.packet("judge_entailment", Verdicts, purpose="verify", job_id=job_id, items=body)
    try:
        verdicts = {v.id: v for v in gw.run(packet, Verdicts).verdicts}
    except LLMError as exc:
        for c, _ in items:
            c.problems.append(f"judge unavailable: {exc}")
        return
    for i, (c, _) in enumerate(items):
        v = verdicts.get(f"b{i}")
        if v is None:
            c.problems.append("judge gave no verdict")
        elif v.entailed != "yes":
            c.problems.append(f"judge: {v.entailed}" + (f" ({v.unsupported})" if v.unsupported else ""))


def verify(rewrite: Rewrite, profile: Profile, chosen: dict[str, list[str]], lexicon: set[str],
           gw: Gateway | None, job_id: str | None = None) -> list[Checked]:
    """The summary (block "summary", first, if any) and every bullet, verified or replaced."""
    facts = profile.facts()
    clean = lambda t: re.sub(r"\s+", " ", t).strip().rstrip(";")  # noqa: E731
    checked: list[Checked] = []
    for b in rewrite.bullets:
        b = b.model_copy(update={"text": clean(b.text)})
        checked.append(Checked(b.block_id, b.text, list(b.fact_ids), "verified", check_bullet(b, profile, lexicon)))
    summary = None
    s = rewrite.summary.model_copy(update={"text": clean(rewrite.summary.text)})
    if s.text:
        summary = Checked("summary", s.text, list(s.fact_ids), "verified", check_summary(s, profile, lexicon))
    # the judge sees only each text and its own evidence
    todo = [(c, "\n".join(f"- {facts[f].text}" for f in c.fact_ids if f in facts)) for c in checked if not c.problems]
    if summary and not summary.problems:
        me = profile.identity
        evidence = "\n".join(f"- {facts[f].text}" for f in summary.fact_ids if f in facts)
        evidence += (f"\n- Headline: {me.headline or (profile.experience[0].title if profile.experience else '')}"
                     f"\n- Listed skills: {', '.join(profile.skill_names())}")
        todo.append((summary, evidence))
    _judge(gw, todo, job_id)

    out: list[Checked] = []
    if summary and not summary.problems:
        out.append(summary)
    elif profile.summary.strip():
        out.append(Checked("summary", profile.summary.strip(), [], "fallback",
                           summary.problems if summary else ["no summary written"], summary.text if summary else ""))
    used: set[str] = set()
    for c in checked:
        if not c.problems:
            out.append(c)
            used.update(c.fact_ids)
            continue
        for fid in c.fact_ids:  # fail closed: the cited facts' own words, one bullet each
            owner = profile.owner(fid) if fid in facts else None
            if owner is not None and owner.id == c.block_id and fid not in used:
                out.append(Checked(c.block_id, facts[fid].text, [fid], "fallback", c.problems, c.text))
                used.add(fid)
    for bid, fids in chosen.items():  # a chosen fact the rewrite left out is still included, verbatim
        for fid in fids:
            if fid not in used:
                out.append(Checked(bid, facts[fid].text, [fid], "fallback", ["not covered by the rewrite"]))
                used.add(fid)
    order = {b.id: i for i, b in enumerate(_blocks(profile))}
    order["summary"] = -1
    rank = {fid: i for fids in chosen.values() for i, fid in enumerate(fids)}
    out.sort(key=lambda c: (order.get(c.block_id, 99), min((rank.get(f, 99) for f in c.fact_ids), default=0)))
    return out


# ---- skills section --------------------------------------------------------------------------

CATEGORY_HINTS = {
    "Languages": {"python", "java", "javascript", "typescript", "golang", "go", "rust", "c++", "c#", "c", "scala",
                  "kotlin", "sql", "r", "bash", "html", "css"},
    "LLM & GenAI": {"llm", "rag", "langchain", "langgraph", "langsmith", "llamaindex", "openai", "claude", "gemini",
                    "llama", "mistral", "prompt engineering", "llm evaluation", "ragas", "guardrails", "agents",
                    "tool calling", "genai", "embeddings", "vector database", "lora", "rlhf", "gpt", "crewai",
                    "autogen", "mcp"},
    "ML & Deep Learning": {"ml", "pytorch", "tensorflow", "keras", "jax", "scikit-learn", "xgboost", "lightgbm",
                           "catboost", "hugging face", "nlp", "cv", "dl", "fine-tuning", "bert", "cnn", "rnn",
                           "lstm", "transformers", "opencv", "speech-to-text", "text-to-speech", "whisper"},
    "Data & Retrieval": {"pandas", "numpy", "spark", "pyspark", "airflow", "dagster", "dbt", "etl", "snowflake",
                         "bigquery", "redshift", "databricks", "postgresql", "mysql", "mongodb", "redis",
                         "elasticsearch", "faiss", "chromadb", "pinecone", "weaviate", "qdrant", "kafka", "tableau",
                         "power bi", "looker", "excel", "matplotlib"},
    "Backend, Cloud & MLOps": {"fastapi", "flask", "django", "rest api", "graphql", "grpc", "docker", "kubernetes",
                               "aws", "gcp", "azure", "ci/cd", "mlops", "mlflow", "kubeflow", "sagemaker",
                               "vertex ai", "terraform", "linux", "git", "streamlit", "websockets", "node.js",
                               "react", "next.js"},
}
_CATEGORY_ORDER = list(CATEGORY_HINTS)


def _category_of(term: str) -> str:
    key = canonical(term).lower()
    for cat, terms in CATEGORY_HINTS.items():
        if key in terms or term.lower() in terms:
            return cat
    return ""


def skills_section(profile: Profile, keywords: list[str], supported: list[str], limit: int = 44
                   ) -> list[tuple[str, list[str]]]:
    """[(category, [skills])], the job's keywords first in each group, spelled the job's way.

    Every supported job keyword that is a known skill is listed, even when the profile names it
    only inside a fact. Unsupported keywords are never added.
    """
    entries: list[tuple[str, str, str]] = []  # (category, display name, canonical key)
    seen: set[str] = set()
    known = profile.skill_names()
    jd_form = {canonical(k).lower(): display(k, known) for k in keywords}

    def add(name: str, category: str = ""):
        key = canonical(name).lower()
        if not name.strip() or key in seen:
            return
        seen.add(key)
        shown = jd_form.get(key, name)
        if shown.lower() != name.lower():  # the job's wording, with the acronym an ATS may also search for
            acronym = next((x for x in (name, shown) if x.isupper() and len(x) <= 6), "")
            longer = shown if acronym != shown else name
            shown = f"{longer} ({acronym})" if acronym else shown
        entries.append((category or _category_of(name) or "Tools", shown, key))

    for s in profile.skills:
        add(s.name, s.category)
    for k in supported:
        if _category_of(k) or k.lower() in {n.lower() for n in profile.skill_names()}:
            add(k)
    for n in profile.skill_names():  # tags on facts and projects: only real, recognisable skills
        if _category_of(n):
            add(n)
    want = {canonical(k).lower() for k in keywords}
    key_of = {shown: key for _, shown, key in entries}
    groups: dict[str, list[str]] = {}
    for cat, shown, _ in entries:
        groups.setdefault(cat, []).append(shown)
    own_order = [s.category for s in profile.skills if s.category]
    cats = list(dict.fromkeys([*own_order, *_CATEGORY_ORDER, *groups]))
    out = []
    for cat in cats:
        names = groups.get(cat)
        if not names:
            continue
        names = sorted(names, key=lambda n, names=names: (key_of[n] not in want, names.index(n)))
        out.append((cat, names))
    # cap the length: drop the skills with the least evidence first (not job keywords, then not
    # named by any fact, then listed last), so the tools your work shows always stay
    blob = " ".join([*(f.text + " " + " ".join(f.skills) for f in profile.facts().values()),
                     *(" ".join(getattr(b, "skills", [])) for b in _blocks(profile))])
    uses = {shown: sum(1 for f in profile.facts().values() if mentions(f.text + " " + " ".join(f.skills), shown))
            + (1 if mentions(blob, shown) else 0) for _, names in out for shown in names}
    total = sum(len(n) for _, n in out)
    while total > limit:
        pool = [(cat, n) for cat, names in out for n in names if key_of[n] not in want]
        if not pool:
            break
        size = {c: len(names) for c, names in out}
        order = [n for _, names in out for n in names]
        # long groups give way first, then the skills with the least evidence, then the last listed
        cat, drop = min(pool, key=lambda x: (size[x[0]] <= 11, uses.get(x[1], 0), -order.index(x[1])))
        next(names for c, names in out if c == cat).remove(drop)
        total -= 1
    return [(c, n) for c, n in out if n]


# ---- 5. render --------------------------------------------------------------------------------

_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _when(v: str) -> str:
    v = (v or "").strip()
    if not v:
        return ""
    if v.lower() == "present":
        return "Present"
    m = re.match(r"^(\d{4})-(\d{2})$", v)
    return f"{_MONTHS[int(m.group(2)) - 1]} {m.group(1)}" if m else v


def _span(start: str, end: str) -> str:
    a, b = _when(start), _when(end)
    return f"{a} – {b or 'Present'}" if a else b


def _s(text: str) -> str:
    """A Typst string literal: content passed as strings is never parsed as markup."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def _url(u: str) -> str:
    u = u.strip()
    if not u or u.startswith(("http://", "https://", "mailto:", "tel:")):
        return u
    return "https://" + u


def _bare(u: str) -> str:
    return re.sub(r"^(https?://)?(www\.)?", "", u.strip()).rstrip("/")


# Typesetting densities, roomiest first; the first one that fits the page budget is used.
DENSITIES = [
    {"size": 11.0, "lead": 0.58, "gap": 1.15},
    {"size": 10.6, "lead": 0.54, "gap": 1.0},
    {"size": 10.2, "lead": 0.5, "gap": 0.88},
    {"size": 9.8, "lead": 0.46, "gap": 0.78},
]

_PREAMBLE = """#set document(title: {title}, author: {author}, keywords: {keywords})
#set page(paper: "a4", margin: (x: 1.6cm, top: 1.3cm, bottom: 1.3cm))
#set text(font: "Libertinus Serif", size: {size}pt, lang: "en", hyphenate: false)
#set smartquote(enabled: false)
#set par(leading: {lead}em, spacing: {lead}em, justify: false)
#set list(indent: 0.4em, body-indent: 0.45em, spacing: {lead}em, marker: [•])
#show link: set text(fill: rgb("#1f3a93"))
#let section(name) = block(above: {gap}em, below: 0.55em, width: 100%, inset: (bottom: 2.2pt),
  stroke: (bottom: 0.5pt + rgb("#444444")))[#text(size: 1.05em, weight: "bold", tracking: 0.6pt)[#upper(name)]]
#let entry(left, mid, right) = block(above: {entry}em, below: 0.4em, width: 100%)[
  #text(weight: "bold")[#left]#if mid != "" [ #text(fill: rgb("#333333"))[| #mid]] #h(1fr) #right]
"""


def render_typst(profile: Profile, checked: list[Checked], skills: list[tuple[str, list[str]]], job: dict,
                 keywords: list[str] | None = None, density: int = 1) -> str:
    me = profile.identity
    d = DENSITIES[min(density, len(DENSITIES) - 1)]
    out = [_PREAMBLE.format(title=_s(f"{me.name} - {job['title']}"), author=_s(me.name),
                            keywords=_s(", ".join(keywords or [])), size=d["size"], lead=d["lead"],
                            gap=d["gap"], entry=round(d["gap"] * 0.62, 2))]
    out.append(f"#align(center)[#text(size: 19pt, weight: \"bold\")[#{_s(me.name)}]]")
    headline = me.headline or (profile.experience[0].title if profile.experience else "")
    if headline:
        out.append(f"#align(center)[#v(-0.25em)#text(size: 11pt)[#{_s(headline)}]]")
    contact = []
    if me.location:
        contact.append(f"#{_s(me.location)}")
    if me.phone:
        contact.append(f"#{_s(me.phone)}")
    if me.email:
        contact.append(f"#box(link({_s('mailto:' + me.email)})[#{_s(me.email)}])")
    for u in (me.links.linkedin, me.links.github, me.links.portfolio):
        if u:
            contact.append(f"#box(link({_s(_url(u))})[#{_s(_bare(u))}])")
    if contact:
        out.append("#align(center)[#text(size: 0.9em)[" + " #h(0.35em)|#h(0.35em) ".join(contact) + "]]")

    by_block: dict[str, list[str]] = {}
    for c in checked:
        by_block.setdefault(c.block_id, []).append(c.text)
    summary = by_block.get("summary") or ([profile.summary.strip()] if profile.summary.strip() else [])
    if summary:
        out.append(f"#section(\"Summary\")\n#{_s(summary[0])}")
    if skills:
        out.append('#section("Skills")')
        lines = [f"#text(weight: \"bold\")[#{_s(cat + ':')}] #{_s(', '.join(names))}" for cat, names in skills]
        out.append("#block(spacing: 0.4em)[" + " \\\n".join(lines) + "]")
    if profile.experience:
        out.append('#section("Experience")')
        for e in profile.experience:
            where = ", ".join(x for x in (e.company, e.location) if x)
            out.append(f"#entry({_s(e.title)}, {_s(where)}, {_s(_span(e.start, e.end))})")
            if items := by_block.get(e.id):
                out.append("#list(" + ", ".join(_s(t) for t in items) + ")")
    projects = [p for p in profile.projects if p.id in by_block]
    if projects:
        out.append('#section("Projects")')
        for p in projects:
            right = (f"[#box(text(size: 0.88em)[#link({_s(_url(p.url))})[#{_s(_bare(p.url))}]])]" if p.url
                     else _s(_span(p.start, p.end)))
            out.append(f"#entry({_s(p.name)}, {_s(', '.join(p.skills[:4]))}, {right})")
            out.append("#list(" + ", ".join(_s(t) for t in by_block[p.id]) + ")")
    if profile.education:
        out.append('#section("Education")')
        for ed in profile.education:
            out.append(f"#entry({_s(ed.degree)}, {_s(ed.school)}, {_s(str(ed.year))})")
    ach = by_block.get("achievements", [])
    if ach:
        out.append('#section("Achievements")\n#list(' + ", ".join(_s(t) for t in ach) + ")")
    out.append("#context [#metadata(here().position()) <kestrel-end>]")
    return "\n".join(out) + "\n"


def compile_pdf(source: str) -> bytes:
    import typst

    return typst.compile(source.encode("utf-8"), ignore_system_fonts=True)


_PAGE_H, _MARGIN_TOP, _MARGIN_BOTTOM = 841.89, 36.85, 36.85  # A4 and the margins above, in pt


def page_fill(source: str) -> tuple[int, float]:
    """(page the content ends on, how full that page is, 0-1)."""
    import typst

    try:
        pos = json.loads(typst.query(source.encode("utf-8"), "<kestrel-end>", field="value",
                                     ignore_system_fonts=True))[0]
    except Exception:  # noqa: BLE001 - a measurement, never a reason to fail the draft
        return 0, 0.0
    y = float(str(pos["y"]).removesuffix("pt"))
    usable = _PAGE_H - _MARGIN_TOP - _MARGIN_BOTTOM
    return int(pos["page"]), round(min(1.0, max(0.0, (y - _MARGIN_TOP) / usable)), 2)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def pdf_text(pdf: bytes) -> tuple[str, int]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf))
    return "\n".join(p.extract_text() or "" for p in reader.pages), len(reader.pages)


def ats_check(pdf: bytes, profile: Profile, checked: list[Checked], pages: int, keywords: list[str],
              supported: list[str] | None = None, fill: float | None = None) -> dict:
    """Read the PDF back as an ATS would: everything present, in order, within the page budget;
    then the job-keyword match."""
    text, n_pages = pdf_text(pdf)
    flat = _norm(text)
    problems, warnings = [], []
    if _norm(profile.identity.name) not in flat:
        problems.append("name not found in the PDF text")
    if profile.identity.email and _norm(profile.identity.email) not in flat:
        problems.append("email not found in the PDF text")
    heads = [h for h in ("SUMMARY", "SKILLS", "EXPERIENCE", "PROJECTS", "EDUCATION", "ACHIEVEMENTS") if h in text]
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
            problems.append(f"text not readable: {c.text[:50]}")
        else:
            last = at
    if n_pages > pages:
        problems.append(f"{n_pages} pages, budget {pages}")
    if supported is None:
        supported, _ = split_supported(keywords, profile)
    present = [k for k in keywords if mentions(text, k)]
    exact = [k for k in keywords if mentions(text, k, literal=True)]
    missing_supported = [k for k in supported if k not in present]
    gaps = [k for k in keywords if k not in supported]
    if missing_supported:
        warnings.append(f"supported keywords not in the resume: {', '.join(missing_supported)}")
    if fill is not None and n_pages <= pages and fill < MIN_FILL and n_pages == pages:
        warnings.append(f"last page is only {int(fill * 100)}% full")
    return {
        "ok": not problems, "problems": problems, "warnings": warnings, "pages": n_pages, "fill": fill,
        "keywords": {
            "job": keywords, "present": present, "exact": exact, "supported": supported,
            "missing_supported": missing_supported, "gaps": gaps,
            "match_rate": round(len(present) / len(keywords), 2) if keywords else None,
            "supported_coverage": round((len(supported) - len(missing_supported)) / len(supported), 2)
            if supported else None,
        },
    }


def tailoring(checked: list[Checked], profile: Profile) -> dict:
    """How much of the text is rewritten for the job rather than copied from the facts."""
    facts = profile.facts()
    bullets = [c for c in checked if c.block_id not in ("summary", "achievements")]
    rewritten = 0
    for c in bullets:
        src = " ".join(facts[f].text for f in c.fact_ids if f in facts)
        if c.status == "verified" and difflib.SequenceMatcher(None, c.text.lower(), src.lower()).ratio() < 0.9:
            rewritten += 1
    return {"bullets": len(bullets), "rewritten": rewritten,
            "share": round(rewritten / len(bullets), 2) if bullets else 0.0,
            "summary": next((c.status for c in checked if c.block_id == "summary"), "none")}


# ---- the pipeline step ----------------------------------------------------------------------

def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")[:40]


def _drop_one(checked: list[Checked], rank: dict[str, int]) -> bool:
    """Remove the least relevant droppable line: an achievement, then a bullet that is not its
    role's only one (the most recent role keeps two)."""
    counts: dict[str, int] = {}
    for c in checked:
        counts[c.block_id] = counts.get(c.block_id, 0) + 1
    ach = [c for c in checked if c.block_id == "achievements"]
    if len(ach) > 1:
        checked.remove(ach[-1])
        return True
    first_role = next((c.block_id for c in checked if c.block_id.startswith("exp")), None)

    def droppable(c: Checked) -> bool:
        if c.block_id in ("summary", "achievements"):
            return False
        keep = 2 if c.block_id == first_role else 1
        return c.block_id.startswith("proj") or counts[c.block_id] > keep

    pool = [c for c in checked if droppable(c)]
    if not pool:
        return False
    worst = max(pool, key=lambda c: min((rank.get(f, 999) for f in c.fact_ids), default=999))
    checked.remove(worst)
    return True


def make_draft(gw: Gateway, db, job: dict, score: dict, profile: Profile, drafts_dir: Path,
               pages: int | None = None, rewrite: Rewrite | None = None, author: str = "",
               packet_only: bool = False) -> dict:
    """Draft, verify, render and save. Agent mode: `packet_only` returns the rewrite task for an
    agent (Claude Code, Codex...) to answer; `rewrite` is that answer, used instead of calling the
    strong model. Verification is unchanged and the judge is still the configured model, never
    the agent that wrote the text."""
    from kestrel.score import experience_years

    pages = page_budget(experience_years(profile), pages)
    reqs = score.get("requirements") or {}
    keywords = job_keywords(reqs)
    supported, gaps = split_supported(keywords, profile)
    chosen = select_facts(profile, score, pages, keywords)
    facts = profile.facts()
    req_text = {r["id"]: r["text"] for r in reqs.get("requirements", [])}
    asks: dict[str, list[str]] = {}  # fact id -> the job requirements it was matched to
    for m in score.get("matrix", []):
        if m["status"] in ("strong", "partial") and m["req_id"] in req_text:
            for fid in m.get("fact_ids", []):
                asks.setdefault(fid, []).append(req_text[m["req_id"]][:140])

    def fact_line(fid: str) -> str:
        line = f"[{fid}] {facts[fid].text}"
        hits = [k for k in supported if supports(facts[fid].text + " " + " ".join(facts[fid].skills), k)]
        if asks.get(fid):
            line += "\n    matches the job's: " + " / ".join(asks[fid])
        if hits:
            line += "\n    job keywords this fact supports: " + ", ".join(hits)
        return line

    blocks = []
    for b in _blocks(profile):
        if b.id not in chosen:
            continue
        head = f"{b.title}, {b.company}" if isinstance(b, Experience) else f"project {b.name}"
        stack = f" stack=\"{', '.join(b.skills)}\"" if isinstance(b, Project) and b.skills else ""
        blocks.append(f"<block id=\"{b.id}\" name=\"{head}\"{stack}>\n" +
                      "\n".join(fact_line(fid) for fid in chosen[b.id]) + "\n</block>")
    req_lines = "\n".join(f"[{r['kind']}] {r['text']}" for r in reqs.get("requirements", []))
    me = profile.identity
    packet = gw.packet("draft_rewrite", Rewrite, purpose="draft", job_id=job["id"], requirements=req_lines,
                       title=job["title"], company=job["company"], blocks="\n\n".join(blocks),
                       keywords=", ".join(display(k, profile.skill_names()) for k in supported) or "(none)",
                       headline=me.headline or (profile.experience[0].title if profile.experience else ""),
                       skills=", ".join(profile.skill_names()), max_tokens=6000)
    if packet_only:
        return {"packet": packet.to_dict()}
    if rewrite is None:
        rewrite = gw.run(packet, Rewrite)
        author = gw.model_for(packet)
    else:
        author = f"agent:{author or 'unknown'}"
    lexicon = TECH_LEXICON | {s.lower() for s in profile.skill_names()} | {k.lower() for k in keywords}
    checked = verify(rewrite, profile, chosen, lexicon, gw, job["id"])
    for f in profile.achievements[:3]:  # kept verbatim
        checked.append(Checked("achievements", f.text, [f.id], "verbatim"))
    skills = skills_section(profile, keywords, supported)
    rank = {fid: i for i, (_, _, fid) in enumerate(fact_ranking(profile, score, keywords))}

    def build():
        """The roomiest density that fits the page budget (or the densest, if none does)."""
        for density in range(len(DENSITIES)):
            src = render_typst(profile, checked, skills, job, supported, density)
            end_page, fill_ = page_fill(src)
            if end_page and end_page <= pages:
                break
        pdf_ = compile_pdf(src)
        return src, pdf_, ats_check(pdf_, profile, checked, pages, keywords, supported, fill_)

    source, pdf, ats = build()
    while any(p.endswith(f"budget {pages}") for p in ats["problems"]) and _drop_one(checked, rank):
        source, pdf, ats = build()

    tailor = tailoring(checked, profile)
    lines = [c.text for c in checked if c.block_id not in ("summary", "achievements")]
    stuffed = [k for k in supported if sum(mentions(t, k) for t in lines) > 3]
    if stuffed:
        ats["warnings"].append(f"keyword(s) repeated in more than 3 bullets: {', '.join(stuffed)}")
    if tailor["bullets"] and tailor["share"] < 0.5 and len(supported) >= 4:
        ats["warnings"].append(f"only {tailor['rewritten']}/{tailor['bullets']} bullets are rewritten for this job")
    fallbacks = [c for c in checked if c.status == "fallback" and c.block_id != "summary"]
    if fallbacks:
        ats["warnings"].append(f"{len(fallbacks)} bullet(s) use your fact text because the rewrite failed a check")
    gate = ats["ok"]
    report = {
        "job_id": job["id"], "gate_passed": gate, "pages_budget": pages, "ats": ats, "tailoring": tailor,
        "bullets": [{"block": c.block_id, "text": c.text, "facts": c.fact_ids, "status": c.status,
                     "problems": c.problems, "proposed": c.proposed} for c in checked],
        "verified": sum(c.status == "verified" for c in checked if c.block_id != "summary"),
        "fallback": len(fallbacks),
        "selected": chosen,
        "dropped_facts": [f for f in facts if all(f not in c.fact_ids for c in checked)],
        "model": author, "prompt_version": packet.prompt_version,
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
