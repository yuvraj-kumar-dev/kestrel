"""Gap interview (STAGE2_READINESS 5.4): turn missing skills into true facts, never fabrications.

`collect_gaps` reads the stored scores and counts, across the best-scored jobs, each requirement
the evidence matrix marked `none` or `unknown`. No model call: the matrix is already there.
`kestrel gaps --interview` asks about each gap; a "yes" needs the user's own sentence about what
they did, which becomes a new fact in master.yaml only after they confirm it. A "no" goes on the
upskill list and is not asked again.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from kestrel.keywords import canonical, supports
from kestrel.profile import Profile

FIXABLE = {"skill", "tool", "domain", "cert", "leadership", "other", "language"}
DECLINED_KEY = "gaps_declined"


@dataclass
class Gap:
    term: str
    jobs: list[int] = field(default_factory=list)  # job numbers
    must: int = 0
    examples: list[str] = field(default_factory=list)
    in_profile: bool = False  # the profile already mentions it; the model missed the evidence

    @property
    def count(self) -> int:
        return len(self.jobs)


def _key(req: dict) -> str:
    if req.get("skill"):
        return canonical(req["skill"].strip())
    return re.sub(r"\s+", " ", req.get("text", "")).strip()


def _profile_text(profile: Profile) -> str:
    parts = [f.text for f in profile.facts().values()] + profile.skill_names()
    return "\n".join(parts)


def collect_gaps(db, profile: Profile, top: int = 20, declined: set[str] | None = None) -> list[Gap]:
    """Gaps across the `top` best-scored jobs, most frequent (then most must-have) first."""
    rows = db.execute("SELECT s.data_json, j.num FROM scores s JOIN jobs j ON j.id = s.job_id "
                      "ORDER BY s.score DESC LIMIT ?", (top,)).fetchall()
    text = _profile_text(profile)
    declined = {d.lower() for d in declined or set()}
    gaps: dict[str, Gap] = {}
    for data_json, num in rows:
        data = json.loads(data_json)
        reqs = {r["id"]: r for r in (data.get("requirements") or {}).get("requirements", [])}
        seen: set[str] = set()
        for m in data.get("matrix", []):
            if m["status"] not in ("none", "unknown"):
                continue
            req = reqs.get(m["req_id"], {"text": m["text"], "kind": m["kind"], "category": "other"})
            if req.get("category") not in FIXABLE:
                continue
            term = _key(req)
            if not term or term.lower() in declined or term.lower() in seen:
                continue
            seen.add(term.lower())
            g = gaps.setdefault(term.lower(), Gap(term))
            g.jobs.append(num)
            g.must += m["kind"] == "must"
            if len(g.examples) < 2 and req["text"] not in g.examples:
                g.examples.append(req["text"])
    for g in gaps.values():
        g.in_profile = bool(re.match(r"^[\w+#./ -]{1,40}$", g.term)) and supports(text, g.term)
    return sorted(gaps.values(), key=lambda g: (-g.count, -g.must, g.term.lower()))


def blocks(data: dict) -> list[tuple[str, str]]:
    """(block id, label) for every role and project in raw master.yaml data, plus achievements."""
    out = [(e["id"], f"{e.get('title', '')}, {e.get('company', '')}") for e in data.get("experience") or []]
    out += [(p["id"], f"project: {p.get('name', '')}") for p in data.get("projects") or []]
    out.append(("achievements", "achievements"))
    return out


def _next_id(block_id: str, facts: list[dict], all_ids: set[str]) -> str:
    """Follow the block's own id style: exp1.f7 after exp1.f6, f23 after f22."""
    prefix = f"{block_id}.f" if block_id != "achievements" else "a"
    nums = []
    for f in facts:
        m = re.match(r"^(.*?)(\d+)$", str(f.get("id", "")))
        if m:
            prefix = m.group(1)
            nums.append(int(m.group(2)))
    n = max(nums, default=0) + 1
    while f"{prefix}{n}" in all_ids:
        n += 1
    return f"{prefix}{n}"


def add_fact(data: dict, block_id: str, text: str, skills: list[str]) -> str:
    """Append a fact to a role, project or achievements in raw profile data; returns its id."""
    all_ids = {str(f.get("id")) for b in [*(data.get("experience") or []), *(data.get("projects") or [])]
               for f in b.get("facts") or []} | {str(f.get("id")) for f in data.get("achievements") or []}
    if block_id == "achievements":
        facts = data.setdefault("achievements", [])
    else:
        block = next((b for b in [*(data.get("experience") or []), *(data.get("projects") or [])]
                      if b.get("id") == block_id), None)
        if block is None:
            raise KeyError(f"no role or project {block_id}")
        facts = block.setdefault("facts", [])
    fid = _next_id(block_id, facts, all_ids)
    facts.append({"id": fid, "text": text.strip(), "skills": skills})
    return fid
