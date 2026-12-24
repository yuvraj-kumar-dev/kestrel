"""Master profile schema and validation.

The Stage 2 verifier trusts fact ids, so this module is strict: structure errors come from
Pydantic, cross-reference rules from `validate_profile`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from jobpilot.models import Preferences

FACT_MAX_CHARS = 220
_DATE = re.compile(r"^(\d{4})(?:-(0[1-9]|1[0-2]))?$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Links(_Strict):
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""
    other: list[str] = Field(default_factory=list)


class Identity(_Strict):
    name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    links: Links = Field(default_factory=Links)
    work_authorization: str = ""


class Fact(_Strict):
    id: str
    text: str = ""
    skills: list[str] = Field(default_factory=list)
    leadership: bool = False  # true if the fact supports led/managed/owned wording


class Experience(_Strict):
    id: str
    company: str = ""
    title: str = ""
    start: str = ""
    end: str = ""
    location: str = ""
    facts: list[Fact] = Field(default_factory=list)

    @field_validator("start", "end", mode="before")
    @classmethod
    def _date_text(cls, v):
        """YAML turns `2022` into an int and `2022-03-01` into a date; keep YYYY or YYYY-MM text."""
        if isinstance(v, date):
            return f"{v.year:04d}-{v.month:02d}"
        return "" if v is None else str(v)


class Skill(_Strict):
    name: str = ""
    years: float = 0
    evidence: list[str] = Field(default_factory=list)


class Education(_Strict):
    school: str = ""
    degree: str = ""
    year: str | int = ""


class Profile(_Strict):
    identity: Identity = Field(default_factory=Identity)
    summary: str = ""
    experience: list[Experience] = Field(default_factory=list)
    skills: list[Skill] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certifications: list[str | dict] = Field(default_factory=list)
    preferences: Preferences = Field(default_factory=Preferences)
    answer_bank: dict[str, str | None] = Field(default_factory=dict)
    writing_samples: list[str] = Field(default_factory=list)

    def facts(self) -> dict[str, Fact]:
        return {f.id: f for e in self.experience for f in e.facts}


@dataclass
class ProfileReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    profile: Profile | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


def _parse_date(value: str) -> tuple[int, int] | None:
    m = _DATE.match(str(value).strip())
    return (int(m.group(1)), int(m.group(2) or 1)) if m else None


def validate_profile(raw: dict) -> ProfileReport:
    report = ProfileReport()
    raw = {k: v for k, v in (raw or {}).items() if v is not None}
    if isinstance(raw.get("preferences"), dict):
        raw["preferences"] = {k: v for k, v in raw["preferences"].items() if v is not None}
    try:
        profile = Profile(**raw)
    except ValidationError as exc:
        for err in exc.errors():
            key = ".".join(str(p) for p in err["loc"])
            msg = "unknown key (typo?)" if err["type"] == "extra_forbidden" else err["msg"]
            report.errors.append(f"{key}: {msg}")
        return report
    report.profile = profile
    err, warn = report.errors.append, report.warnings.append

    if not profile.identity.name.strip():
        err("identity.name is empty")
    if not profile.identity.email.strip():
        warn("identity.email is empty")
    if not profile.experience:
        err("experience: add at least one role")

    seen_exp: set[str] = set()
    seen_fact: set[str] = set()
    for i, exp in enumerate(profile.experience):
        where = f"experience[{i}] ({exp.id})"
        if exp.id in seen_exp:
            err(f"{where}: duplicate experience id '{exp.id}'")
        seen_exp.add(exp.id)
        for name in ("company", "title", "start"):
            if not getattr(exp, name).strip():
                err(f"{where}: {name} is empty")

        start = _parse_date(exp.start) if exp.start else None
        if exp.start and not start:
            err(f"{where}: start '{exp.start}' is not YYYY or YYYY-MM")
        end = None
        if exp.end and exp.end.strip().lower() != "present":
            end = _parse_date(exp.end)
            if not end:
                err(f"{where}: end '{exp.end}' is not YYYY, YYYY-MM or 'present'")
        if start and end and end < start:
            err(f"{where}: end {exp.end} is before start {exp.start}")

        if not exp.facts:
            err(f"{where}: needs at least one fact")
        for fact in exp.facts:
            if fact.id in seen_fact:
                err(f"{where}: duplicate fact id '{fact.id}'")
            seen_fact.add(fact.id)
            text = fact.text.strip()
            if not text:
                err(f"fact {fact.id}: text is empty")
                continue
            if not re.search(r"\d", text):
                warn(f"fact {fact.id}: no number; add a metric if you have a real one")
            if len(text) > FACT_MAX_CHARS:
                warn(f"fact {fact.id}: {len(text)} characters; split it (max {FACT_MAX_CHARS})")

    for skill in profile.skills:
        if not skill.name.strip():
            if skill.evidence:
                err("skills: an entry has evidence but no name")
            continue
        for ref in skill.evidence:
            if ref not in seen_fact:
                err(f"skill '{skill.name}': evidence '{ref}' is not a fact id")

    return report
