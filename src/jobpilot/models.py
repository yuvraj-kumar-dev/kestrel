"""Core data models shared by every stage of the pipeline."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Stage(StrEnum):
    DISCOVERED = "discovered"
    FILTERED_OUT = "filtered_out"
    SHORTLISTED = "shortlisted"  # passed hard filters, waiting for scoring
    SCORED = "scored"
    DRAFTED = "drafted"
    APPROVED = "approved"
    SUBMITTED = "submitted"
    # Whether a job is still listed is tracked separately (jobs.is_open), not as a stage.


class ApplyMethod(StrEnum):
    """How an application for this job can be submitted."""

    GREENHOUSE_FORM = "greenhouse_form"
    LEVER_FORM = "lever_form"
    ASHBY_FORM = "ashby_form"
    WORKDAY_ASSISTED = "workday_assisted"
    INDEED_ASSISTED = "indeed_assisted"
    EXTERNAL = "external"  # unknown site, manual only


class JobPosting(BaseModel):
    """One job, normalized across all sources."""

    source: str  # greenhouse | lever | ashby | indeed ...
    company_slug: str  # board token / org slug at the source
    external_id: str
    company: str
    title: str
    location: str = ""
    remote: bool = False
    workplace_type: str = ""  # remote | hybrid | onsite | ""
    department: str = ""
    employment_type: str = ""
    description: str = ""  # plain text
    compensation: str = ""
    url: str  # human-facing posting URL
    apply_url: str
    apply_method: ApplyMethod = ApplyMethod.EXTERNAL
    posted_at: datetime | None = None
    raw: dict = Field(default_factory=dict, exclude=True)

    @property
    def id(self) -> str:
        return f"{self.source}:{self.company_slug}:{self.external_id}"

    @property
    def fingerprint(self) -> str:
        """Source-independent identity, used to catch the same job listed twice."""
        norm = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()  # noqa: E731
        key = "|".join([norm(self.company), norm(self.title), norm(self.location)])
        return hashlib.sha1(key.encode()).hexdigest()[:16]


class Preferences(BaseModel):
    """Hard-filter rules, read from the `preferences` block of master.yaml."""

    title_include: list[str] = Field(default_factory=list)
    title_exclude: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    remote_ok: bool = True
    remote_only: bool = False
    max_age_days: int | None = 30
    company_blocklist: list[str] = Field(default_factory=list)
    description_exclude: list[str] = Field(default_factory=list)


class FilterResult(BaseModel):
    passed: bool
    reasons: list[str] = Field(default_factory=list)
