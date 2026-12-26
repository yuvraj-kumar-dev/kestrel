"""Application answers (STAGE2_READINESS 5.6).

Each form question gets one answer `{value, source, confidence, needs_review}`, resolved in this
order, and the model is only the last resort:

1. EEO and demographic questions: the user's explicit `answer_bank` value, else "decline to
   self-identify". Never guessed.
2. The `answer_bank` (notice period, salary expectation, ...), matched on the normalized label.
3. The profile: name, contact, links, location, work authorization, current employer.
4. Questions only the user can answer (family at the company, prior applications, consents,
   salary with no configured figure) are flagged, never filled.
5. Job-specific free text ("Why this company?") is written by the strong model from cited facts
   and the posting, then checked like a resume bullet: numbers, tools, scope words, filler, and
   the fresh-context judge. A failed answer is left empty with the proposal shown for review.

Questions come from Greenhouse's question schema when the job is on Greenhouse, from a file the
user gives (`--questions`), or from a default set of common questions.
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from kestrel.draft import (
    GENERIC,
    TECH_LEXICON,
    YEARS_CLAIM,
    Checked,
    _common_checks,
    _judge,
    _unsupported_terms,
)
from kestrel.keywords import job_keywords
from kestrel.llm import Gateway, LLMError
from kestrel.profile import Profile
from kestrel.score import experience_years
from kestrel.textnum import ungrounded

MAX_ANSWER_CHARS = 1200
DECLINE = "Decline to self-identify"

# ---- questions ---------------------------------------------------------------------------------


@dataclass
class Question:
    id: str
    label: str
    kind: str = "text"  # text | textarea | select | multi | file
    required: bool = False
    options: list[str] = field(default_factory=list)


DEFAULT_QUESTIONS = [
    Question("q1", "Why do you want to work at {company}?", "textarea", True),
    Question("q2", "Why are you a good fit for this role?", "textarea", True),
    Question("q3", "Tell us about a project you are proud of.", "textarea"),
    Question("q4", "Are you legally authorized to work in the country of this job?", "select", True, ["Yes", "No"]),
    Question("q5", "Will you now or in the future require visa sponsorship?", "select", True, ["Yes", "No"]),
    Question("q6", "What is your notice period?", "text"),
    Question("q7", "What are your salary expectations?", "text"),
    Question("q8", "LinkedIn profile", "text"),
]

_GH_KIND = {"input_text": "text", "textarea": "textarea", "multi_value_single_select": "select",
            "multi_value_multi_select": "multi", "input_file": "file", "input_hidden": "hidden"}


def greenhouse_questions(payload: dict) -> list[Question]:
    """Questions from GET /v1/boards/{token}/jobs/{id}?questions=true."""
    out: list[Question] = []
    groups = [("q", payload.get("questions") or [])]
    groups += [("eeo", c.get("questions") or []) for c in payload.get("compliance") or []]
    for prefix, items in groups:
        for q in items:
            fields = q.get("fields") or [{}]
            kind = _GH_KIND.get(fields[0].get("type", "input_text"), "text")
            if kind == "hidden":
                continue
            options = [v.get("label", "") for f in fields for v in f.get("values") or [] if v.get("label")]
            out.append(Question(f"{prefix}{len(out) + 1}", (q.get("label") or "").strip(), kind,
                                bool(q.get("required")), options))
    return [q for q in out if q.label]


def fetch_greenhouse_questions(client, job: dict) -> list[Question] | None:
    from kestrel.sources.greenhouse import API

    if job.get("source") != "greenhouse":
        return None
    resp = client.get(f"{API}/{job['company_slug']}/jobs/{job['external_id']}?questions=true")
    if resp.status_code != 200:
        return None
    return greenhouse_questions(resp.json())


def load_questions(path: Path) -> list[Question]:
    """A .txt file (one question per line) or YAML: a list of labels or {label, kind, options, required}."""
    text = path.read_text(encoding="utf-8")
    items = yaml.safe_load(text) if path.suffix.lower() in (".yaml", ".yml", ".json") else \
        [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    out = []
    for i, it in enumerate(items or [], 1):
        if isinstance(it, str):
            out.append(Question(f"q{i}", it, "textarea" if _is_free_text(it) else "text"))
        else:
            out.append(Question(f"q{i}", str(it.get("label", "")), it.get("kind", "text"),
                                bool(it.get("required")), [str(o) for o in it.get("options") or []]))
    return out


# ---- answers ------------------------------------------------------------------------------------


@dataclass
class Answer:
    qid: str
    label: str
    value: str
    source: str  # bank | profile | generated | eeo | draft | none
    confidence: str  # high | medium | low
    needs_review: bool
    note: str = ""
    fact_ids: list[str] = field(default_factory=list)
    proposed: str = ""
    problems: list[str] = field(default_factory=list)
    kind: str = "text"
    required: bool = False
    options: list[str] = field(default_factory=list)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


EEO = re.compile(r"\b(gender|sex|race|racial|ethnic\w*|hispanic|latin[oax]|veteran|disabilit\w*|sexual orientation|"
                 r"pronoun\w*|transgender|lgbt\w*)\b", re.I)
USER_ONLY = re.compile(r"\b(family|relative|related to|previously (worked|applied|employed)|ever (worked|applied|been)"
                       r"|criminal|convicted|background check|non-?compete|acknowledge|consent|agree|privacy|"
                       r"certify|attest|referr\w*|who referred|how did you hear|come to know|know about \w+ before|"
                       r"heard (of|about)|one word|date month)\b", re.I)

# answer_bank key -> label pattern; other keys match by their own words
BANK_PATTERNS = {
    "notice_period": r"notice period|when can you (start|join)|earliest (start|joining)|availability to (start|join)|"
                     r"start date(?! (month|year))|join(ing)? date",
    "sponsorship_required": r"sponsor|visa",
    "current_salary": r"current (annual |fixed )?(salary|ctc|compensation|stipend)",  # before the expected one
    "salary_expectation": r"salary|compensation|\bctc\b|pay expectation|expected (pay|package)",
    "relocation": r"relocat",
    "why_leaving": r"why (are you|do you want to be) leaving|reason for (leaving|change|switch)",
    "total_experience": r"total (professional |work |relevant )?experience",
    "relevant_experience": r"relevant (professional |work )?experience",
    "edu_start_month": r"^start date month$",
    "edu_end_month": r"^end date month$",
    "graduation_year": r"graduation year|year of (graduation|passing)|passing year|^end date year$",
    "how_did_you_hear": r"how did you (hear|come to know|find|learn)|where did you (hear|find)|source of application",
    "preferred_locations": r"location preference|preferred (work )?(location|city|cities)",
    "current_location": r"current (location|city)|where are you (based|located)",
}

PROFILE_PATTERNS: list[tuple[str, str]] = [
    (r"\bfirst name\b", "first_name"), (r"\blast name\b|\bsurname\b|family name", "last_name"),
    (r"\b(full )?name\b", "name"), (r"e-?mail", "email"), (r"phone|mobile|contact number", "phone"),
    (r"linkedin", "linkedin"), (r"github", "github"), (r"portfolio|personal (website|site)|\bwebsite\b", "portfolio"),
    (r"authori[sz]ed to work|eligible to work|right to work|work (permit|authori[sz]ation)|legally (able|allowed)",
     "work_authorization"),
    (r"current (company|employer|organi[sz]ation)|most recent (employer|company)", "current_company"),
    (r"current (title|role|designation|position)", "current_title"),
    (r"years of (professional |relevant |work )?experience|how many years", "years"),
    (r"current location|where are you (based|located)|\bcity\b|\blocation\b", "location"),
    # education dates on a form's education block (Greenhouse: "Start date year", "End date year")
    (r"^start date year$|education start year|year of (joining|admission)", "edu_start_year"),
    (r"^end date year$|graduation year|year of (graduation|passing)|passing year", "edu_end_year"),
    (r"discipline|field of study|major|speciali[sz]ation|branch", "discipline"),
    (r"degree|highest (level of )?education", "degree"), (r"school|university|college", "school"),
]

MISSING = {
    "edu_start_year": "add your education's years to your profile (e.g. 2024 - 2028)",
    "edu_end_year": "your profile has no end year for your degree; write it yourself",
    "discipline": "write your field of study yourself (or add it to your degree, e.g. 'B.Tech, Computer Science')",
}

ONGOING = {"", "present", "current", "now", "ongoing", "till date", "to date"}


def _years_of(text: str) -> list[str]:
    return re.findall(r"\b(?:19|20)\d{2}\b", text or "")


def _is_free_text(label: str) -> bool:
    return bool(re.search(r"\b(why|describe|tell us|explain|what (excites|interests|motivates|makes)|share|"
                          r"how would you|walk us through|cover letter|anything else)\b", label, re.I))


def _choose(value: str, options: list[str]) -> str | None:
    """Map a value onto one of a select's options, or None."""
    if not options:
        return value
    v = _norm(value)
    for o in options:
        if _norm(o) == v:
            return o
    if v in ("yes", "no"):
        for o in options:
            if _norm(o).split()[:1] == [v]:
                return o
        return None
    best = difflib.get_close_matches(v, [_norm(o) for o in options], n=1, cutoff=0.75)
    return next((o for o in options if _norm(o) == best[0]), None) if best else None


def _decline_option(options: list[str]) -> str | None:
    for o in options:
        if re.search(r"decline|prefer not|don.?t wish|do not wish|not to (say|answer|disclose)", o, re.I):
            return o
    return None


def bank_match(label: str, bank: dict[str, str | None]) -> str | None:
    """The answer_bank key a question asks for, or None."""
    low = label.lower()
    for key, pat in BANK_PATTERNS.items():
        # the first pattern that matches decides, even with no entry yet: "Current CTC" must never
        # fall through to the expected CTC
        if re.search(pat, low):
            return key
    n = set(_norm(label).split())
    for key in bank:
        words = set(_norm(key.replace("_", " ")).split())
        if words and words <= n:
            return key
    best = difflib.get_close_matches(_norm(label), [_norm(k.replace("_", " ")) for k in bank], n=1, cutoff=0.8)
    return next((k for k in bank if _norm(k.replace("_", " ")) == best[0]), None) if best else None


def _profile_value(what: str, profile: Profile) -> str:
    me = profile.identity
    # the current role: the first one with no end date or "present" (a role that ended is not current)
    current = next((r for r in profile.experience if (r.end or "").strip().lower() in ONGOING), None)
    edu = profile.education[0] if profile.education else None
    edu_years = _years_of(str(edu.year) if edu else "")
    degree = edu.degree if edu else ""
    parts = me.name.split()
    return {
        "first_name": parts[0] if parts else "", "last_name": " ".join(parts[1:]), "name": me.name,
        "email": me.email, "phone": me.phone, "linkedin": me.links.linkedin, "github": me.links.github,
        "portfolio": me.links.portfolio or (me.links.other[0] if me.links.other else ""),
        "work_authorization": me.work_authorization, "location": me.location,
        "current_company": current.company if current else "",
        "current_title": current.title if current else "",
        "years": f"{experience_years(profile):g}" if profile.experience else "0",
        "degree": degree,
        "school": edu.school if edu else "",
        # "B.Tech, Computer Science (AI & ML)" -> "Computer Science (AI & ML)"; no comma, no discipline
        "discipline": degree.split(",", 1)[1].strip() if "," in degree else "",
        "edu_start_year": edu_years[0] if edu_years else "",
        # an ongoing degree ("2024 - present") has no end year to give
        "edu_end_year": edu_years[1] if len(edu_years) > 1 else "",
    }.get(what, "")


def _yes_no(question: Question, text: str) -> str:
    """A yes/no select answered from free text such as 'Indian citizen; no sponsorship needed'."""
    if not question.options or not text:
        return text
    if re.search(r"sponsor|visa", question.label, re.I):
        return "Yes" if re.search(r"\b(yes|need|require)\b", text, re.I) and not re.search(
            r"\bno\b|not|n't", text, re.I) else "No"
    if re.search(r"authori[sz]ed|eligible|right to work|legally", question.label, re.I):
        return "No" if re.search(r"\b(no|not)\b", text, re.I) else "Yes"
    return text


def resolve(question: Question, profile: Profile, resume_pdf: str = "") -> Answer | None:
    """Answer from the bank or profile; None means it needs the model (free text)."""
    q, bank = question, profile.answer_bank
    label = q.label

    def ans(value, source, conf="high", review=False, note=""):
        if q.options and value:
            picked = _choose(value, q.options)
            if picked is None:
                return Answer(q.id, label, "", source, "low", True, f"'{value}' is not one of the options")
            value = picked
        return Answer(q.id, label, value, source, conf, review or not value, note)

    if q.kind == "file":
        if re.search(r"resume|cv\b", label, re.I) and resume_pdf:
            return ans(resume_pdf, "draft", note="attach the verified resume PDF")
        return Answer(q.id, label, "", "none", "low", True, "attach a file yourself")
    if EEO.search(label):
        key = next((k for k in bank if k.startswith("eeo") and _norm(k.replace("_", " ")).split()[-1]
                    in _norm(label)), None)
        if key and bank.get(key):
            return ans(bank[key], "bank")
        picked = _decline_option(q.options) if q.options else DECLINE
        return Answer(q.id, label, picked or "", "eeo", "high" if picked else "low", picked is None,
                      "you chose not to self-identify (set answer_bank.eeo_* to change)")
    key = bank_match(label, bank)
    if key and not (bank.get(key) or "").strip() and key not in ("notice_period", "salary_expectation",
                                                                 "current_salary", "sponsorship_required"):
        key = None  # an empty entry: let the profile answer, else ask (`kestrel bank ask`)
    if key:
        value = (bank.get(key) or "").strip()
        if key == "sponsorship_required":
            value = _yes_no(q, value) if value else ("Yes" if profile.preferences.needs_sponsorship else "No")
        if not value and key in ("salary_expectation", "current_salary"):
            return Answer(q.id, label, "", "bank", "low", True,
                          f"set answer_bank.{key}; kestrel never invents a figure")
        return ans(value, "bank", note="" if value else f"fill answer_bank.{key}")
    if re.search(r"salary|compensation|\bctc\b", label, re.I):
        return Answer(q.id, label, "", "none", "low", True,
                      "set answer_bank.salary_expectation; kestrel never invents a figure")
    if re.search(r"sponsor|visa", label, re.I):
        return ans("Yes" if profile.preferences.needs_sponsorship else "No", "profile", "medium")
    if USER_ONLY.search(label):
        return Answer(q.id, label, "", "none", "low", True, "only you can answer this")
    if not _is_free_text(label) or q.kind in ("select", "multi"):
        for pat, what in PROFILE_PATTERNS:
            if re.search(pat, label, re.I):
                value = _profile_value(what, profile)
                if what == "work_authorization":
                    value = _yes_no(q, value)
                return ans(value, "profile", note="" if value else MISSING.get(what, f"add {what} to your profile"))
        if q.kind in ("select", "multi"):
            return Answer(q.id, label, "", "none", "low", True, "only you can answer this")
    return None


# ---- generated free text --------------------------------------------------------------------------


class Written(BaseModel):
    qid: str
    text: str
    fact_ids: list[str] = Field(default_factory=list)


class WrittenAnswers(BaseModel):
    answers: list[Written] = Field(default_factory=list)


def _limit(label: str) -> int:
    m = re.search(r"(\d{2,4})\s*(words|characters|chars)", label, re.I)
    if not m:
        return MAX_ANSWER_CHARS
    n = int(m.group(1))
    return n * 7 if m.group(2).lower() == "words" else n


def check_answer(w: Written, profile: Profile, lexicon: set[str], posting: str, label: str) -> list[str]:
    facts = profile.facts()
    if not w.text.strip():
        return ["no true answer from your facts"]
    if not w.fact_ids:
        return ["cites no fact"]
    problems = []
    if bad := [f for f in w.fact_ids if f not in facts]:
        problems.append(f"unknown fact ids {bad}")
    cited = [facts[f] for f in w.fact_ids if f in facts]
    source = " ".join(f.text for f in cited)
    titles = " ".join([profile.identity.headline, *[e.title for e in profile.experience]])
    # scope words and filler are judged on the facts; a number may also come from the posting
    common = _common_checks(w.text, source, cited, _limit(label))
    problems += [p for p in common if not p.startswith("numbers not in")]
    if missing := ungrounded(w.text, f"{source}\n{posting}"):
        problems.append(f"numbers not in the cited facts or the posting: {', '.join(missing)}")
    evidence = "\n".join([source, " ".join(profile.skill_names()), titles])
    if terms := _unsupported_terms(w.text, evidence, lexicon - GENERIC):
        problems.append(f"claims {', '.join(terms)}, which your profile does not show")
    if m := YEARS_CLAIM.search(w.text):
        problems.append(f"states years of experience ('{m.group(0)}')")
    return problems


def _posting_brief(job: dict, score: dict | None) -> tuple[str, str]:
    reqs = (score or {}).get("requirements") or {}
    lines = [r["text"] for r in reqs.get("requirements", [])][:12]
    resp = reqs.get("responsibilities", [])[:8]
    brief = "; ".join(lines + resp)
    return brief, (job.get("description") or "")[:6000]


def answers_packet(gw: Gateway, job: dict, score: dict | None, profile: Profile, todo: list[Question]):
    from kestrel.score import facts_block

    brief, desc = _posting_brief(job, score)
    qs = "\n".join(f'<question id="{q.id}">{q.label}</question>' for q in todo)
    return gw.packet("answers", WrittenAnswers, purpose="answers", job_id=job["id"], max_tokens=4000,
                     title=job["title"], company=job["company"], requirements=brief or "(not extracted)",
                     description=desc, facts=facts_block(profile), skills=", ".join(profile.skill_names()),
                     questions=qs)


def make_answers(gw: Gateway | None, job: dict, score: dict | None, profile: Profile, questions: list[Question],
                 drafts_dir: Path, resume_pdf: str = "", written: WrittenAnswers | None = None,
                 author: str = "", packet_only: bool = False) -> dict:
    questions = [Question(q.id, q.label.replace("{company}", job["company"]), q.kind, q.required, q.options)
                 for q in questions]
    out: dict[str, Answer] = {}
    todo: list[Question] = []
    for q in questions:
        a = resolve(q, profile, resume_pdf)
        if a is None:
            todo.append(q)
        else:
            out[q.id] = a
    if todo and packet_only:
        return {"packet": answers_packet(gw, job, score, profile, todo).to_dict()}
    if packet_only:
        return {"packet": None}
    model = author and f"agent:{author}"
    if todo:
        if written is None:
            if gw is None:
                raise LLMError("no model to write the free-text answers")
            packet = answers_packet(gw, job, score, profile, todo)
            written = gw.run(packet, WrittenAnswers)
            model = gw.model_for(packet)
        got = {w.qid: w for w in written.answers}
        keys = job_keywords((score or {}).get("requirements") or {})
        lexicon = TECH_LEXICON | {s.lower() for s in profile.skill_names()} | {k.lower() for k in keys}
        brief, desc = _posting_brief(job, score)
        facts = profile.facts()
        checked: list[tuple[Question, Written, Checked]] = []
        for q in todo:
            w = got.get(q.id) or Written(qid=q.id, text="")
            w = w.model_copy(update={"text": re.sub(r"[ \t]+", " ", w.text).strip()})
            c = Checked(q.id, w.text, list(w.fact_ids), "verified", check_answer(w, profile, lexicon, desc, q.label))
            checked.append((q, w, c))
        posting = f"- The job (from its posting): {job['title']} at {job['company']}. {brief}"
        _judge(gw, [(c, "\n".join(f"- {facts[f].text}" for f in c.fact_ids if f in facts) + "\n" + posting)
                    for _, _, c in checked if not c.problems], job["id"])
        for q, w, c in checked:
            if c.problems:
                out[q.id] = Answer(q.id, q.label, "", "generated", "low", True, "write this yourself",
                                   list(w.fact_ids), w.text, c.problems)
            else:
                out[q.id] = Answer(q.id, q.label, w.text, "generated", "medium", True,
                                   "verified against your facts; read it before you submit", list(w.fact_ids))
    ordered = []
    for q in questions:
        a = out[q.id]
        a.kind, a.required, a.options = q.kind, q.required, list(q.options)
        ordered.append(a)
    from kestrel.approval import job_dir

    folder = job_dir(drafts_dir, job)
    folder.mkdir(parents=True, exist_ok=True)
    report = {"job": {"num": job["num"], "company": job["company"], "title": job["title"]},
              "model": model or None, "answers": [asdict(a) for a in ordered]}
    (folder / "answers.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    (folder / "answers.md").write_text(to_markdown(report), encoding="utf-8")
    report["path"] = str(folder / "answers.md")
    return report


def save_edits(path: Path, edits: dict[str, str]) -> int:
    """Apply values the user typed in the review UI. An edited answer becomes source 'user' and
    needs no review. Returns how many changed. (Changing answers voids an earlier approval.)"""
    report = json.loads(path.read_text(encoding="utf-8"))
    changed = 0
    for a in report["answers"]:
        if a["qid"] not in edits:
            continue
        value = edits[a["qid"]].replace("\r\n", "\n").strip()
        if value == (a.get("value") or ""):
            continue
        a.update(value=value, source="user", confidence="high", needs_review=not value,
                 note="written by you" if value else "empty", problems=[])
        changed += 1
    if changed:
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        path.with_suffix(".md").write_text(to_markdown(report), encoding="utf-8")
    return changed


def form_questions(path: Path) -> list[Question]:
    """Questions saved by `kestrel form` (read from the hosted application form)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return [Question(f["id"], f["label"], f.get("kind", "text"), bool(f.get("required")), f.get("options") or [])
            for f in data.get("fields", []) if f.get("label")]


def to_markdown(report: dict) -> str:
    j = report["job"]
    lines = [f"# Answers: {j['title']} at {j['company']} (#{j['num']})", ""]
    for a in report["answers"]:
        flag = " **(review)**" if a["needs_review"] else ""
        lines += [f"## {a['label']}{flag}", "", a["value"] or "_(empty)_", ""]
        meta = [f"source: {a['source']}"] + ([a["note"]] if a["note"] else [])
        if a["fact_ids"]:
            meta.append("facts: " + ", ".join(a["fact_ids"]))
        lines += [f"<sub>{'; '.join(meta)}</sub>", ""]
        if a["proposed"]:
            lines += ["Proposed (failed the check: " + "; ".join(a["problems"]) + "):", "", f"> {a['proposed']}", ""]
    return "\n".join(lines)
