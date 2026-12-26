"""Visa sponsorship, security clearance, seniority and years-of-experience extraction.

Patterns are matched sentence by sentence, and only where the sentence has visa/work context:
"sponsor" in job postings is mostly business language ("executive sponsor", "BIN sponsorship").
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

# Split after sentence punctuation, but not after capitals ("U.S. citizen", "D.C. office").
_SENTENCE = re.compile(r"(?<=[a-z0-9)\]][.!?;])\s+|\n+")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.split(text or "") if s.strip()]


# ---- sponsorship -------------------------------------------------------------

_WORK_CONTEXT = re.compile(
    r"visa|immigration|work permit|work authori[sz]ation|authori[sz]ed to work|right to work|h-?1b|"
    r"employment authori[sz]ation|legally|green card|permanent resident", re.I)
_SPONSOR_NO = [re.compile(p, re.I) for p in (
    r"\b(unable|not able|cannot|can ?not|will not|won't|do not|does not|don't|doesn't|is not able|are not able)"
    r"\b[^.]{0,40}\bsponsor",
    r"\bno\b[^.]{0,25}\bsponsorship\b",
    r"\bsponsorship\b[^.]{0,30}\b(is|are|will)\s+not\s+(be\s+)?(available|offered|provided|possible)",
    r"\bwithout\b[^.]{0,60}\bsponsorship\b",
    r"\bnot\s+(be\s+)?eligible\s+for\b[^.]{0,30}\bsponsorship\b",
    r"\bnot\s+(currently\s+)?(offer|offering|provide|providing)\b[^.]{0,20}\bsponsorship\b",
)]
_SPONSOR_YES = [re.compile(p, re.I) for p in (
    r"\b(visa|immigration|h-?1b)\s+sponsorship\s+(is\s+)?(available|offered|provided|possible|supported)",
    r"\b(can|will|do|are able to|is able to|happy to|offer|offers|provide|provides)\s+"
    r"(visa\s+|h-?1b\s+|immigration\s+)?"
    r"sponsor(ship)?\b",
    r"\bsponsorship\s+(is\s+)?available\b",
    r"\bopen\s+to\s+sponsoring\b",
    r"\b(we|will)\s+sponsor\s+(visas?|h-?1b)",
)]


class Sponsorship(BaseModel):
    status: Literal["yes", "no", "unknown"] = "unknown"
    evidence: str = ""
    confidence: float = 0.0


def extract_sponsorship(text: str) -> Sponsorship:
    for sent in sentences(text):
        low = sent.lower()
        if "sponsor" not in low or not _WORK_CONTEXT.search(sent):
            continue
        if any(p.search(sent) for p in _SPONSOR_NO):
            return Sponsorship(status="no", evidence=sent[:300], confidence=0.9)
        if any(p.search(sent) for p in _SPONSOR_YES):
            return Sponsorship(status="yes", evidence=sent[:300], confidence=0.8)
    return Sponsorship()


# ---- clearance ---------------------------------------------------------------

_CLEARANCE = re.compile(
    r"\b(ts\s*/\s*sci|top[\s-]secret|secret\s+clearance|security\s+clearance|active\s+clearance|"
    r"(dv|sc|nv1|nv2|baseline|public\s+trust)\s+clearance|polygraph|"
    r"obtain\s+(a|an|one)?\s*clearance|clearance\s+(is\s+)?required)\b", re.I)
_CITIZEN = re.compile(
    r"\b(must\s+be\s+a\s+(u\.?s\.?|us|united\s+states)\s+citizen|"
    r"(u\.?s\.?|us|united\s+states)\s+citizenship\s+(is\s+)?(required|a\s+requirement|mandatory)|"
    r"requires?\s+(u\.?s\.?|us|united\s+states)\s+citizenship)", re.I)
_PREFERRED = re.compile(
    r"\b(not\s+(necessary|required|needed|mandatory)|beneficial|a\s+plus|nice\s+to\s+have|preferred|"
    r"bonus|desired|desirable|advantage(ous)?|helpful)\b", re.I)
_NEGATED = re.compile(r"\b(no|not|does\s+not|doesn't)\s+(\w+\s+){0,3}(security\s+)?clearance", re.I)


class Clearance(BaseModel):
    status: Literal["required", "preferred", "none"] = "none"
    kind: Literal["clearance", "citizenship", None] = None
    evidence: str = ""
    confidence: float = 0.0


def extract_clearance(text: str) -> Clearance:
    best = Clearance()
    for sent in sentences(text):
        is_clr, is_cit = bool(_CLEARANCE.search(sent)), bool(_CITIZEN.search(sent))
        if not (is_clr or is_cit):
            continue
        if _PREFERRED.search(sent):
            if best.status == "none":
                best = Clearance(status="preferred", kind="clearance" if is_clr else "citizenship",
                                 evidence=sent[:300], confidence=0.8)
            continue
        if is_clr and _NEGATED.search(sent) and not is_cit:
            continue  # "no clearance required"
        return Clearance(status="required", kind="citizenship" if is_cit and not is_clr else "clearance",
                         evidence=sent[:300], confidence=0.85)
    return best


# ---- seniority and years -----------------------------------------------------


class YearsMention(BaseModel):
    years: int
    text: str  # the sentence it came from
    requirement: bool  # reads as asked of the candidate, not company boilerplate

_PEOPLE_MANAGER = (r"\b(engineering|data|analytics|science|software|platform|infrastructure|security|"
                   r"machine learning|ml|ai|research|people|team)\s+manager\b|^manager\b|\bmanager of\b")
_LEVELS: list[tuple[str, str]] = [
    ("vp", r"\b(vp|svp|evp|vice\s+president|chief\s+\w+\s+officer|cto|cdo|ceo|cfo|coo)\b"),
    ("director", r"\b(director|head\s+of)\b"),
    ("principal", r"\b(principal|distinguished|fellow)\b"),
    ("staff", r"\bstaff\b"),
    ("manager", _PEOPLE_MANAGER),
    ("lead", r"\b(lead|tech\s+lead|team\s+lead)\b"),
    ("senior", r"\b(senior|sr|iii)\b"),
    ("intern", r"\b(intern|internship|co-?op|apprentice)\b"),
    ("junior", r"\b(junior|jr|entry[\s-]level|graduate|new\s+grad|associate|i)\b(?!\s*/)"),
    ("mid", r"\b(ii|mid[\s-]level|intermediate)\b"),
]


class Seniority(BaseModel):
    level: str | None = None
    years_min: int | None = None
    years_mentions: list[YearsMention] = Field(default_factory=list)
    evidence: str = ""
    confidence: float = 0.0


_YEARS = re.compile(
    r"(?:(?P<least>at\s+least|minimum\s+(?:of\s+)?|min\.?)\s*)?"
    r"(?P<lo>\d{1,2})\s*(?P<plus>\+|plus)?\s*(?:(?:-|–|to)\s*(?P<hi>\d{1,2})\s*\+?\s*)?years?\b"
    r"(?P<after>[^.\n]{0,60})", re.I)


_ASKED = re.compile(r"\b(experience|you|your|have|having|bring|requires?d?|minimum|at least|need)\b", re.I)
_ABOUT_US = re.compile(r"\b(we|our|in business|founded|been around)\b", re.I)


def _is_requirement(sentence: str) -> bool:
    return bool(_ASKED.search(sentence)) and not _ABOUT_US.search(sentence)


def extract_seniority(title: str, description: str) -> Seniority:
    out = Seniority()
    for level, pat in _LEVELS:
        if re.search(pat, title or "", re.I):
            out.level, out.evidence, out.confidence = level, title, 0.85
            break
    text = description or ""
    for m in _YEARS.finditer(text):
        after = m.group("after").lower()
        if re.match(r"\s*(old|ago)\b", after):
            continue
        if m.group("plus") or m.group("least") or "experience" in after or re.match(r"\s*(of|in)\b", after):
            n = int(m.group("lo"))
            if 0 < n <= 20 or n == 0 and m.group("hi"):  # "0-1 years": open to freshers
                start = max(text.rfind(".", 0, m.start()), text.rfind("\n", 0, m.start())) + 1
                end = min(x for x in (text.find(".", m.end()), text.find("\n", m.end()), len(text)) if x >= 0)
                sentence = text[start:end].strip()
                out.years_mentions.append(YearsMention(years=n, text=sentence[:200],
                                                       requirement=_is_requirement(sentence)))
    # Every mention is kept (company boilerplate like "20 years in business" included); Stage 2's
    # extractor decides which apply to the role. years_min is the smallest experience requirement.
    exp = [y.years for y in out.years_mentions if y.requirement]
    if exp:
        out.years_min = min(exp)
        out.confidence = max(out.confidence, 0.7)
    return out
