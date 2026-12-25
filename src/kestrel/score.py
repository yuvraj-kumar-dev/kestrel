"""Scoring: JD extraction, an evidence matrix, and a deterministic aggregate (STAGE2_READINESS 5.2, 5.3).

The model never gives the score. It extracts requirements (cached on jd_hash) and labels each one
strong / partial / none / unknown, citing fact ids. Code checks every citation, computes the
dimensions, applies the caps and the weights, and decides the tier. `kestrel why <#>` prints it all.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from datetime import UTC, date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from kestrel.llm import Gateway
from kestrel.profile import Profile

WEIGHTS_VERSION = 1
DEFAULT_WEIGHTS = {
    "must_have": 0.40, "nice_to_have": 0.10, "trajectory_fit": 0.15, "domain_fit": 0.10,
    "seniority_fit": 0.10, "red_flags": 0.05, "freshness": 0.05, "legitimacy": 0.05,
}
TIER_APPLY, TIER_MAYBE = 75, 60


# ---- schemas the model fills --------------------------------------------------------------

class Requirement(BaseModel):
    id: str
    text: str
    kind: Literal["must", "nice"]
    category: Literal["skill", "years", "degree", "domain", "cert", "language", "tool", "leadership",
                      "location", "clearance", "other"]
    skill: str | None = None
    years: int | None = None


class JobRequirements(BaseModel):
    requirements: list[Requirement] = Field(default_factory=list)
    seniority: Literal["intern", "junior", "mid", "senior", "lead", "staff", "principal", "manager",
                       "director", "unknown"] = "unknown"
    years_min: int | None = None
    tech_stack: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    sponsorship: Literal["yes", "no", "unknown"] = "unknown"


class Match(BaseModel):
    req_id: str
    status: Literal["strong", "partial", "none", "unknown"]
    fact_ids: list[str] = Field(default_factory=list)
    quote: str = ""


class Judgment(BaseModel):
    score: int | None = Field(default=None, ge=0, le=5)
    reason: str = ""


class MatchResult(BaseModel):
    matches: list[Match] = Field(default_factory=list)
    trajectory_fit: Judgment = Field(default_factory=Judgment)
    domain_fit: Judgment = Field(default_factory=Judgment)
    red_flags: Judgment = Field(default_factory=Judgment)


# ---- profile context ------------------------------------------------------------------------

def profile_hash(profile: Profile) -> str:
    return hashlib.sha256(profile.model_dump_json(exclude={"preferences", "answer_bank"}).encode()).hexdigest()[:16]


def facts_block(profile: Profile) -> str:
    """Facts as the model sees them: id, where, text. No contact details."""
    lines = []
    for e in profile.experience:
        for f in e.facts:
            lines.append(f"[{f.id}] ({e.title}, {e.company}, {e.start} to {e.end or 'present'}) {f.text}")
    for p in profile.projects:
        for f in p.facts:
            stack = f"; stack: {', '.join(p.skills)}" if p.skills else ""
            lines.append(f"[{f.id}] (project: {p.name}{stack}) {f.text}")
    for f in profile.achievements:
        lines.append(f"[{f.id}] (achievement) {f.text}")
    for ed in profile.education:
        lines.append(f"[education] {ed.degree}, {ed.school} {ed.year}".strip())
    return "\n".join(lines)


def _months(start: str, end: str, today: date) -> int:
    def parse(v):
        m = re.match(r"^(\d{4})(?:-(\d{2}))?$", (v or "").strip())
        return (int(m.group(1)), int(m.group(2) or 1)) if m else None
    s = parse(start)
    e = (today.year, today.month) if (end or "").strip().lower() in ("", "present") else parse(end)
    if not s or not e:
        return 0
    return max(0, (e[0] - s[0]) * 12 + e[1] - s[1] + 1)


def experience_years(profile: Profile, today: date | None = None) -> float:
    """Years of work experience (internships count), overlaps not double counted."""
    today = today or date.today()
    months = set()
    for e in profile.experience:
        n = _months(e.start, e.end, today)
        m = re.match(r"^(\d{4})(?:-(\d{2}))?$", e.start.strip())
        if not m:
            continue
        y, mo = int(m.group(1)), int(m.group(2) or 1)
        for i in range(n):
            months.add((y + (mo - 1 + i) // 12, (mo - 1 + i) % 12))
    return round(len(months) / 12, 1)


# ---- cheap prefilter (no LLM): rank the shortlist, score only the top K ---------------------

_TOKEN = re.compile(r"[a-z][a-z0-9+#.]*[a-z0-9+#]|[a-z]")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall((text or "").lower())


def rank(rows: list, profile: Profile) -> list[tuple[float, object]]:
    """BM25 of each posting against the profile's skills and fact words; best first."""
    query = Counter()
    for s in profile.skill_names():
        for t in _tokens(s):
            query[t] += 2
    for f in profile.facts().values():
        for t in _tokens(f.text):
            if len(t) > 3:
                query[t] += 1
    docs = [_tokens(f"{r['title']} {r['title']} {r['description']}") for r in rows]
    if not docs:
        return []
    n, avg = len(docs), sum(len(d) for d in docs) / len(docs) or 1
    df = Counter(t for d in docs for t in set(d))
    out = []
    for r, d in zip(rows, docs, strict=True):
        tf = Counter(d)
        s = 0.0
        for t, w in query.items():
            if t in tf:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += min(w, 3) * idf * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * len(d) / avg))
        out.append((round(s, 2), r))
    return sorted(out, key=lambda x: -x[0])


# ---- the aggregate (all code) ---------------------------------------------------------------

def check_matches(result: MatchResult, reqs: JobRequirements, profile: Profile) -> tuple[list[dict], list[str]]:
    """Validate the model's citations. Invalid fact ids are removed; strong/partial with no valid
    fact becomes none. Missing requirements become unknown. Returns (matrix, notes)."""
    known = profile.facts()
    by_id = {m.req_id: m for m in result.matches}
    matrix, notes = [], []
    have = experience_years(profile)
    for r in reqs.requirements:
        if r.years is not None and r.category == "years":
            # years are counted from the experience dates, not judged by the model
            status = "strong" if have >= r.years else "partial" if have >= r.years / 2 else "none"
            matrix.append({"req_id": r.id, "text": r.text, "kind": r.kind, "status": status, "fact_ids": [],
                           "quote": f"{have} years of experience (from your role dates)", "by": "code"})
            continue
        m = by_id.get(r.id)
        if m is None:
            matrix.append({"req_id": r.id, "text": r.text, "kind": r.kind, "status": "unknown",
                           "fact_ids": [], "quote": ""})
            notes.append(f"{r.id}: not evaluated by the model, counted unknown")
            continue
        facts = [f for f in m.fact_ids if f in known]
        bad = [f for f in m.fact_ids if f not in known]
        status = m.status
        if bad:
            notes.append(f"{r.id}: cited unknown fact(s) {', '.join(bad)}; removed")
        if status in ("strong", "partial") and not facts:
            notes.append(f"{r.id}: '{status}' without a valid fact; downgraded to none")
            status = "none"
        matrix.append({"req_id": r.id, "text": r.text, "kind": r.kind, "status": status,
                       "fact_ids": facts if status in ("strong", "partial") else [], "quote": m.quote[:200]})
    return matrix, notes


def _coverage(matrix: list[dict], kind: str) -> tuple[float | None, int]:
    rows = [m for m in matrix if m["kind"] == kind and m["status"] != "unknown"]
    total = len([m for m in matrix if m["kind"] == kind])
    if not rows:
        return None, total
    value = sum(1.0 if m["status"] == "strong" else 0.5 if m["status"] == "partial" else 0.0 for m in rows)
    return value / len(rows), total


def aggregate(matrix: list[dict], judgment: MatchResult, reqs: JobRequirements, job: dict, profile: Profile,
              weights: dict[str, float] | None = None) -> dict:
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    prefs = profile.preferences
    dims: dict[str, float | None] = {}
    why: dict[str, str] = {}

    must, must_n = _coverage(matrix, "must")
    nice, nice_n = _coverage(matrix, "nice")
    dims["must_have"], dims["nice_to_have"] = must, nice
    why["must_have"] = f"{must_n} must-haves" + ("" if must is not None else "; none could be judged")
    why["nice_to_have"] = f"{nice_n} nice-to-haves"

    for name in ("trajectory_fit", "domain_fit", "red_flags"):
        j: Judgment = getattr(judgment, name)
        dims[name] = None if j.score is None else j.score / 5
        why[name] = j.reason

    years = experience_years(profile)
    enrich = json.loads(job["enrich_json"]) if job.get("enrich_json") else {}
    det_years = ((enrich.get("seniority") or {}).get("years_min"))
    years_min = det_years if det_years is not None else reqs.years_min  # deterministic wins
    if years_min is None:
        dims["seniority_fit"] = None
        why["seniority_fit"] = f"no years stated; you have {years}"
    else:
        gap = years_min - years
        dims["seniority_fit"] = 1.0 if gap <= 0 else max(0.0, 1 - gap / 4)
        why["seniority_fit"] = f"asks {years_min}+ years; you have {years}"

    sig = json.loads(job["signals_json"]) if job.get("signals_json") else {}
    days = sig.get("days_listed")
    dims["freshness"] = None if days is None else (1.0 if days <= 14 else 0.8 if days <= 30 else
                                                   0.6 if days <= 60 else 0.4)
    why["freshness"] = "unknown age" if days is None else f"listed {days} days"
    legit = job.get("legitimacy") or sig.get("legitimacy")
    dims["legitimacy"] = {"high": 1.0, "medium": 0.6, "low": 0.2}.get(legit)
    why["legitimacy"] = legit or "unknown"

    known = {k: v for k, v in dims.items() if v is not None}
    wsum = sum(weights[k] for k in known) or 1
    raw = 100 * sum(weights[k] * v for k, v in known.items()) / wsum

    caps = []
    if must is not None and must < 0.6:
        caps.append((60, f"must-have coverage {must:.0%} is under 60%"))
    if years_min is not None and years_min - years >= 3:
        caps.append((45, f"asks {years_min}+ years, {years_min - years:.1f} more than you have"))
    comp = enrich.get("comp")
    if prefs.salary_floor and comp and comp.get("currency") == prefs.salary_currency \
            and (comp.get("annual_max") or 0) < prefs.salary_floor:
        caps.append((50, f"pay tops out below your floor of {prefs.salary_floor:,}"))
    if prefs.needs_sponsorship and reqs.sponsorship == "no":
        caps.append((0, "says it cannot sponsor, and you need sponsorship"))
    score = raw
    for cap, _ in caps:
        score = min(score, cap)
    score = int(round(score))

    unknown_share = 1 - sum(weights[k] for k in known) / sum(weights.values())
    judged = [m for m in matrix if m["status"] != "unknown"]
    unk_reqs = 1 - (len(judged) / len(matrix)) if matrix else 1
    confidence = "high" if unknown_share < 0.15 and unk_reqs < 0.25 else \
        "medium" if unknown_share < 0.35 and unk_reqs < 0.5 else "low"
    tier = "apply" if score >= TIER_APPLY else "maybe" if score >= TIER_MAYBE else "skip"
    return {"score": score, "raw": round(raw, 1), "tier": tier, "confidence": confidence,
            "dims": dims, "why": why, "caps": [c[1] for c in caps], "weights": weights,
            "weights_version": WEIGHTS_VERSION, "years": years, "years_min": years_min}


# ---- the pipeline step ----------------------------------------------------------------------

def extract_requirements(gw: Gateway, db, job: dict) -> JobRequirements:
    jd = job["jd_hash"]
    if jd:
        row = db.execute("SELECT data_json FROM jd_requirements WHERE jd_hash = ?", (jd,)).fetchone()
        if row:
            return JobRequirements.model_validate_json(row[0])
    packet = gw.packet("jd_extract", JobRequirements, purpose="extract", job_id=job["id"],
                       title=job["title"], company=job["company"], location=job["location"] or "",
                       description=job["description"][:20000])
    reqs = gw.run(packet, JobRequirements)
    # stable ids, whatever the model used
    reqs = reqs.model_copy(update={"requirements": [r.model_copy(update={"id": f"r{i}"})
                                                    for i, r in enumerate(reqs.requirements, 1)]})
    if jd:
        db.execute("INSERT OR REPLACE INTO jd_requirements (jd_hash, data_json, model, prompt_version, created_at)"
                   " VALUES (?, ?, ?, ?, ?)", (jd, reqs.model_dump_json(), gw.model_for(packet), packet.prompt_version,
                                               datetime.now(UTC).isoformat(timespec="seconds")))
        db.commit()
    return reqs


def score_job(gw: Gateway, db, job: dict, profile: Profile, weights: dict | None = None) -> dict:
    reqs = extract_requirements(gw, db, job)
    req_lines = "\n".join(f"{r.id} [{r.kind}] {r.text}" for r in reqs.requirements) or "(none stated)"
    targets = ", ".join(profile.preferences.title_include) or "not stated"
    if profile.preferences.seniority_max:
        targets += f"; level up to {profile.preferences.seniority_max}"
    packet = gw.packet("match", MatchResult, purpose="match", job_id=job["id"], facts=facts_block(profile),
                       skills=", ".join(profile.skill_names()), requirements=req_lines, title=job["title"],
                       company=job["company"], description=job["description"][:12000], targets=targets)
    result = gw.run(packet, MatchResult)
    matrix, notes = check_matches(result, reqs, profile)
    out = aggregate(matrix, result, reqs, job, profile, weights)
    out.update({"matrix": matrix, "notes": notes, "requirements": reqs.model_dump(),
                "model": gw.model_for(packet), "prompt_version": packet.prompt_version,
                "injection_flags": json.loads(job.get("injection_flags") or "[]")})
    return out


def save_score(db, job_id: str, data: dict, profile: Profile):
    db.execute(
        "INSERT OR REPLACE INTO scores (job_id, score, tier, confidence, data_json, profile_hash, model,"
        " prompt_version, weights_version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (job_id, data["score"], data["tier"], data["confidence"], json.dumps(data, ensure_ascii=False),
         profile_hash(profile), data.get("model"), data.get("prompt_version"), data["weights_version"],
         datetime.now(UTC).isoformat(timespec="seconds")))
    db.commit()
