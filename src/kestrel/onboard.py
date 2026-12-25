"""`kestrel setup --resume`: CV -> master.yaml (docs/STAGE2_READINESS.md 5.9).

1. Extract the CV text (PDF, DOCX, Markdown or plain text).
2. Contact details (email, phone, links) are read by code and removed from the text sent to the
   model. The model never needs them.
3. The model proposes roles, projects and atomic facts (`ProfileProposal`). Or an agent supplies
   the same JSON (`--proposal file.json`), and no API key is needed.
4. Code grounds the proposal in the CV: a fact with a number the CV does not contain is dropped,
   and skill tags the CV never mentions are removed. Code assigns every id.
5. The user confirms each block; the CLI then asks for preferences and runs `profile validate`.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from kestrel.textnum import ungrounded


class PFact(BaseModel):
    text: str
    skills: list[str] = Field(default_factory=list)
    leadership: bool = False


class PRole(BaseModel):
    company: str
    title: str
    start: str
    end: str
    location: str = ""
    facts: list[PFact] = Field(default_factory=list)


class PProject(BaseModel):
    name: str
    start: str = ""
    end: str = ""
    skills: list[str] = Field(default_factory=list)
    facts: list[PFact] = Field(default_factory=list)


class PSkill(BaseModel):
    name: str
    category: str = ""  # e.g. Languages, ML & Deep Learning, LLM & GenAI, Data, Backend & Cloud


class PEducation(BaseModel):
    school: str
    degree: str
    year: str = ""


class ProfileProposal(BaseModel):
    name: str
    headline: str = ""
    location: str = ""
    summary: str = ""
    experience: list[PRole] = Field(default_factory=list)
    projects: list[PProject] = Field(default_factory=list)
    achievements: list[PFact] = Field(default_factory=list)
    skills: list[PSkill] = Field(default_factory=list)
    education: list[PEducation] = Field(default_factory=list)

    @field_validator("skills", mode="before")
    @classmethod
    def _plain_names(cls, v):
        """Older proposals list skills as plain names."""
        return [{"name": x} if isinstance(x, str) else x for x in (v or [])]


# ---- text extraction ----------------------------------------------------------------------

def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    if suffix == ".docx":
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", "replace")
        xml = re.sub(r"</w:p>", "\n", xml)
        return re.sub(r"<[^>]+>", "", xml)
    if suffix in (".md", ".txt", ""):
        return path.read_text(encoding="utf-8")
    raise ValueError(f"{path.name}: use a .pdf, .docx, .md or .txt resume")


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\w)\+?\d[\d ()-]{8,}\d(?!\w)")
_URL = re.compile(r"(?:https?://)?(?:www\.)?(?:linkedin\.com/in/[\w-]+|github\.com/[\w-]+(?:/[\w.-]+)*|"
                  r"[\w-]+(?:\.[\w-]+)*\.(?:com|dev|io|app|me|ai|in|org|net|site)(?:/[\w./-]*)?)", re.I)
_MD_LINK = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")


@dataclass
class Contact:
    email: str = ""
    phone: str = ""
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""
    other: list[str] = field(default_factory=list)


def split_contact(text: str) -> tuple[Contact, str]:
    """(contact details found by code, the text with them removed)."""
    c = Contact()
    urls = [u for _, u in _MD_LINK.findall(text)]
    text = _MD_LINK.sub(lambda m: m.group(1) if not _URL.fullmatch(m.group(1).strip()) else "", text)
    if m := _EMAIL.search(text):
        c.email = m.group(0)
    if m := _PHONE.search(text):
        c.phone = m.group(0).strip()
    text = _EMAIL.sub("", text)
    text = _PHONE.sub("", text)
    urls += _URL.findall(text)
    for u in urls:
        u = u.strip().rstrip("/.")
        if not u or "@" in u:
            continue
        low = u.lower()
        if "linkedin.com/in/" in low and not c.linkedin:
            c.linkedin = u
        elif re.search(r"github\.com/[\w-]+/?$", low) and not c.github:
            c.github = u
        elif not c.portfolio and not any(k in low for k in ("linkedin", "github")):
            c.portfolio = u
        elif u not in c.other and u not in (c.linkedin, c.github, c.portfolio):
            c.other.append(u)
    text = _URL.sub("", text)
    text = re.sub(r"[ \t]*\|[ \t]*(?=\||$)", "", text, flags=re.M)  # leftover separators
    return c, text


# ---- grounding ------------------------------------------------------------------------------

@dataclass
class Grounding:
    dropped: list[str] = field(default_factory=list)  # "fact text -> why"
    untagged: list[str] = field(default_factory=list)  # skill tags removed
    warnings: list[str] = field(default_factory=list)


def _mentions(text: str, term: str) -> bool:
    t = re.escape(term.lower().strip())
    return bool(t) and re.search(rf"(?<![a-z0-9]){t}(?![a-z0-9])", text.lower()) is not None


def _clean_facts(facts: list[PFact], cv: str, g: Grounding) -> list[PFact]:
    out = []
    for f in facts:
        text = re.sub(r"\s+", " ", f.text).strip()
        if not text:
            continue
        missing = ungrounded(text, cv)
        if missing:
            g.dropped.append(f"{text[:90]} -> numbers not in the CV: {', '.join(missing)}")
            continue
        keep = [s for s in f.skills if _mentions(cv, s)]
        g.untagged += [s for s in f.skills if s not in keep]
        out.append(PFact(text=text, skills=keep, leadership=f.leadership))
    return out


def ground(p: ProfileProposal, cv: str) -> tuple[ProfileProposal, Grounding]:
    g = Grounding()
    roles = []
    for r in p.experience:
        for name, value in (("company", r.company), ("title", r.title)):
            if value and not _mentions(cv, value.split("(")[0].strip()):
                g.warnings.append(f"{name} '{value}' is not written that way in the CV; check it")
        roles.append(r.model_copy(update={"facts": _clean_facts(r.facts, cv, g)}))
    projects = [pr.model_copy(update={"facts": _clean_facts(pr.facts, cv, g),
                                      "skills": [s for s in pr.skills if _mentions(cv, s)]}) for pr in p.projects]
    if p.headline and ungrounded(p.headline, cv):
        p = p.model_copy(update={"headline": ""})
    achievements = _clean_facts(p.achievements, cv, g)
    skills = []
    for s in p.skills:
        if _mentions(cv, s.name):
            skills.append(s)
        else:
            g.untagged.append(s.name)
    out = p.model_copy(update={"experience": roles, "projects": projects, "achievements": achievements,
                               "skills": skills, "summary": "" if ungrounded(p.summary, cv) else p.summary})
    return out, g


# ---- proposal -> master.yaml dict --------------------------------------------------------------

def _date(v: str) -> str:
    v = (v or "").strip()
    if v.lower() in ("present", "current", "now", "ongoing"):
        return "present"
    if m := re.match(r"^(\d{1,2})[/-](\d{4})$", v):
        return f"{m.group(2)}-{int(m.group(1)):02d}"
    return v


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _link_matches(url: str, project_name: str) -> bool:
    """Does the URL name the project? github.com/me/DryRunAI or dryrunai.onrender.com -> "DryRunAI"."""
    bare = re.sub(r"^(https?://)?(www\.)?", "", url.strip()).rstrip("/")
    parts = bare.split("/")
    host = parts[0].split(".")[0]
    candidates = [parts[-1]] if len(parts) > 1 else []
    if host not in ("github", "gitlab", "huggingface", "kaggle", "linkedin", "medium"):
        candidates.append(host)
    name = _squash(project_name)
    return any(len(_squash(c)) >= 4 and _squash(c) in name for c in candidates)


def to_profile(p: ProfileProposal, contact: Contact, existing: dict | None = None) -> dict:
    """The master.yaml content. Preferences, answer bank and writing samples are kept from an
    existing profile."""
    existing = existing or {}
    fact_ids_by_skill: dict[str, list[str]] = {}

    def facts(prefix: str, items: list[PFact]) -> list[dict]:
        out = []
        for i, f in enumerate(items, 1):
            fid = f"{prefix}.f{i}"
            for s in f.skills:
                fact_ids_by_skill.setdefault(s.lower(), []).append(fid)
            d = {"id": fid, "text": f.text, "skills": f.skills}
            if f.leadership:
                d["leadership"] = True
            out.append(d)
        return out

    experience = [{"id": f"exp{i}", "company": r.company, "title": r.title, "start": _date(r.start),
                   "end": _date(r.end), "location": r.location, "facts": facts(f"exp{i}", r.facts)}
                  for i, r in enumerate(p.experience, 1)]
    projects = [{"id": f"proj{i}", "name": pr.name, "start": _date(pr.start), "end": _date(pr.end),
                 "skills": pr.skills, "facts": facts(f"proj{i}", pr.facts)}
                for i, pr in enumerate(p.projects, 1)]
    achievements = facts("ach", p.achievements)
    # a skill's evidence: facts tagged with it, or whose text names it
    all_facts = [f for e in experience + projects for f in e["facts"]] + achievements
    skills = []
    for s in p.skills:
        ev = list(dict.fromkeys(fact_ids_by_skill.get(s.name.lower(), []) +
                                [f["id"] for f in all_facts if _mentions(f["text"], s.name)]))
        d = {"name": s.name, "evidence": ev}
        if s.category:
            d["category"] = s.category
        skills.append(d)
    other = list(contact.other)
    portfolio = contact.portfolio
    for pr in projects:  # a link in the CV whose name matches a project is that project's link
        url = next((u for u in [portfolio, *other] if u and _link_matches(u, pr["name"])), "")
        if url == portfolio:
            portfolio = ""
        elif url:
            other.remove(url)
        if url:
            pr["url"] = url
    links = {"linkedin": contact.linkedin, "github": contact.github, "portfolio": portfolio}
    if other:
        links["other"] = other
    out = {
        "identity": {"name": p.name, "headline": p.headline, "email": contact.email, "phone": contact.phone,
                     "location": p.location,
                     "links": links,
                     "work_authorization": (existing.get("identity") or {}).get("work_authorization", "")},
        "summary": p.summary,
        "experience": experience,
        "projects": projects,
        "achievements": achievements,
        "skills": skills,
        "education": [{"school": e.school, "degree": e.degree, "year": e.year} for e in p.education],
        "certifications": existing.get("certifications") or [],
    }
    for key in ("preferences", "answer_bank", "writing_samples"):
        if existing.get(key):
            out[key] = existing[key]
    return out
