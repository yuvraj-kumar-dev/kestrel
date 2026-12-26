"""Core data models shared by every stage of the pipeline."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from kestrel.enrich import Enrichment
from kestrel.normalize import fingerprint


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
    SMARTRECRUITERS_FORM = "smartrecruiters_form"
    RECRUITEE_FORM = "recruitee_form"
    WORKABLE_FORM = "workable_form"
    PERSONIO_FORM = "personio_form"
    KEKA_FORM = "keka_form"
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
    posted_at_source: str = ""  # which source field posted_at came from
    raw: dict = Field(default_factory=dict, exclude=True)
    enrichment: Enrichment | None = None
    injection_flags: list[str] = Field(default_factory=list)  # hidden text removed, instruction-shaped lines
    # Sanitizing is the costly part of parsing. Adapters attach the work here and the pipeline
    # runs it only for jobs it keeps (PF2): render() -> Sanitized(text, flags).
    _render: object = PrivateAttr(default=None)
    # The source's fingerprint of this item (Source.change_key): unchanged means skip (PF2).
    change_key: str = Field(default="", exclude=True)

    def defer(self, render) -> JobPosting:
        self._render = render
        return self

    @property
    def pending(self) -> bool:
        """True while the description has not been rendered yet."""
        return self._render is not None

    def materialize(self) -> JobPosting:
        if self._render is not None:
            clean = self._render()
            self.description, self.injection_flags = clean.text, list(clean.flags)
            self._render = None
        return self

    @property
    def id(self) -> str:
        return f"{self.source}:{self.company_slug}:{self.external_id}"

    @property
    def fingerprint(self) -> str:
        """Source-independent role identity: normalized (company, title). Location is a
        secondary check done by the store, so one role in two cities is linked, not merged."""
        return fingerprint(self.company, self.title)


Seniority = Literal["intern", "junior", "mid", "senior", "lead", "staff", "manager",
                    "principal", "director", "vp"]

# One ordinal scale across IC and management tracks, used for seniority bands.
SENIORITY_RANK: dict[str, int] = {
    "intern": 0, "junior": 1, "mid": 2, "senior": 3, "lead": 4, "staff": 4, "manager": 4,
    "principal": 5, "director": 5, "vp": 6,
}


class Preferences(BaseModel):
    """Hard-filter rules, read from the `preferences` block of master.yaml.
    Unknown keys are an error, so a typo can never silently disable a filter."""

    model_config = ConfigDict(extra="forbid")

    title_include: list[str] = Field(default_factory=list)
    title_exclude: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    home_country: str | None = None  # ISO-2, e.g. US, GB, IN
    remote_ok: bool = True
    remote_only: bool = False
    remote_regions: list[str] = Field(default_factory=list)  # regions you can work remotely from: [US, EU, ...]
    remote_unknown_policy: Literal["pass", "fail"] = "pass"  # a remote job that names no geography
    max_age_days: int | None = None  # None: no age cut; age is a ranking signal (newest first)
    company_blocklist: list[str] = Field(default_factory=list)
    description_exclude: list[str] = Field(default_factory=list)
    salary_floor: int | None = None  # annual, in salary_currency
    salary_currency: str = "USD"
    salary_unknown_policy: Literal["pass", "fail"] = "pass"
    needs_sponsorship: bool = False
    exclude_clearance: bool = True
    seniority_min: Seniority | None = None
    seniority_max: Seniority | None = None
    max_per_company_per_week: int | None = Field(default=None, ge=1)
    company_cooldown_days: int | None = Field(default=None, ge=1)

    @field_validator("home_country", "salary_currency")
    @classmethod
    def _upper(cls, v):
        return v.upper() if isinstance(v, str) else v

    @field_validator("remote_regions")
    @classmethod
    def _upper_list(cls, v):
        return [x.upper() for x in v]


class FilterResult(BaseModel):
    passed: bool
    reasons: list[str] = Field(default_factory=list)
