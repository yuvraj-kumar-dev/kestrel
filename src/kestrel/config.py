"""Workspace layout, config file and master profile loading."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import ValidationError

from kestrel.models import Preferences

CONFIG_NAME = "kestrel.yaml"

DEFAULT_CONFIG = """\
# kestrel configuration. Personal data lives under data_dir (gitignored).
data_dir: data

sources:
  # Company boards to poll. Format: <source>:<slug>
  #   greenhouse:<board token>   e.g. https://job-boards.greenhouse.io/stripe  -> greenhouse:stripe
  #   lever:<company>            e.g. https://jobs.lever.co/palantir          -> lever:palantir
  #   lever:eu:<company>         for companies on Lever's EU instance
  #   ashby:<org>                e.g. https://jobs.ashbyhq.com/openai         -> ashby:openai
  # Lever and Ashby do not return the company name; add one with =Name, e.g. ashby:openai=OpenAI
  # Paged sources (SmartRecruiters) stop after this many jobs per board. A capped crawl
  # never closes jobs. A number, or per board: {default: 2000, smartrecruiters:BoschGroup: 5000}
  max_jobs_per_board: 2000
  watchlist:
    - greenhouse:stripe
    - lever:palantir
    - ashby:openai=OpenAI

dedupe:
  # The same role listed in another city: link (keep both, linked) or drop (treat as duplicate)
  other_city: link

llm:
  # Who does the AI work (switch with `kestrel use`): agent = the coding agent driving kestrel
  # (Claude Code, Codex, ...; no key, no cost); api = your key, ANTHROPIC_API_KEY or GEMINI_API_KEY
  # (environment only, never this file); auto = the agent when kestrel runs inside one, else a key.
  provider: auto            # auto | agent | api | anthropic | gemini
  # Models per tier. cheap: requirements and matching; strong: CV import and resume rewrite;
  # judge: the verifier. Uncomment to override the defaults shown by `kestrel llm check`.
  # models:
  #   anthropic: {cheap: claude-haiku-5-5, strong: claude-sonnet-5-5, judge: claude-haiku-5-5}
  #   gemini: {cheap: gemini-3.5-flash-lite, strong: gemini-3.6-flash, judge: gemini-3.5-flash-lite}
  max_usd_per_run: 0.50     # a run stops cleanly here
  max_usd_per_day: 2.00
  # prices: {my-model: [0.30, 2.50]}   # USD per million tokens (input, output), if a price changed

scoring:
  # weights: {must_have: 0.40, nice_to_have: 0.10, trajectory_fit: 0.15, domain_fit: 0.10,
  #           seniority_fit: 0.10, red_flags: 0.05, freshness: 0.05, legitimacy: 0.05}

notify:
  # Where `kestrel digest` sends new shortlisted jobs: console, desktop, ntfy, email.
  # ntfy and email send job titles, companies and links (never your profile) to that service.
  channels: [console, desktop]
  ntfy:
    server: https://ntfy.sh
    topic: ""          # pick a long random topic name; anyone who knows it can read it
    token_env: ""      # optional: name of an environment variable holding an access token
  email:
    smtp_host: ""
    smtp_port: 587
    username: ""
    password_env: KESTREL_SMTP_PASSWORD   # the password itself stays in the environment
    to: ""

apply:
  mode: assisted   # dry-run | assisted | auto
  daily_cap: 15
"""

MASTER_TEMPLATE = """\
# Master profile: the single source of truth for scoring and tailoring.
# Tailored resumes may only use facts written here. Give every fact a stable id.

identity:
  name: ""
  email: ""
  phone: ""
  location: ""
  links: { linkedin: "", github: "", portfolio: "" }
  work_authorization: ""      # e.g. "US citizen", "Needs H-1B sponsorship"

summary: ""

experience:
  - id: exp1
    company: ""
    title: ""
    start: ""                 # YYYY-MM
    end: ""                   # YYYY-MM or "present"
    location: ""
    facts:
      - id: exp1.f1
        text: ""              # one atomic, quantified achievement
        skills: []

skills:
  - name: ""
    years: 0
    evidence: []              # fact ids, e.g. [exp1.f1]

education:
  - school: ""
    degree: ""
    year: ""

certifications: []

preferences:
  title_include: []           # e.g. [data engineer, analytics engineer, data platform]
  title_exclude: [intern, junior]
  locations: []               # cities you can work in on-site/hybrid, e.g. [New York, London]
  home_country: null          # ISO-2 code, e.g. US
  remote_ok: true
  remote_only: false
  remote_regions: []          # where you can work remotely from, e.g. [US] or [EU, GB]
  remote_unknown_policy: pass # pass | fail: a remote job that names no region ("Remote")
  max_age_days: null         # e.g. 60 to drop older postings; null keeps all (newest are listed first)
  company_blocklist: []
  description_exclude: []     # e.g. ["security clearance required"]
  salary_floor: null          # annual minimum, e.g. 150000
  salary_currency: USD
  salary_unknown_policy: pass # pass | fail: what to do when a posting states no pay
  needs_sponsorship: false    # true drops postings that say they cannot sponsor
  exclude_clearance: true     # drop postings that require a security clearance
  seniority_min: null         # intern|junior|mid|senior|lead|staff|manager|principal|director|vp
  seniority_max: null
  max_per_company_per_week: null   # e.g. 2: once 2 applications to a company are approved this week, hide the rest
  company_cooldown_days: null      # e.g. 90: hide a company for 90 days after it rejects you (`kestrel outcome`)

answer_bank:
  # Reusable answers to common application questions.
  notice_period: ""
  sponsorship_required: ""
  salary_expectation: ""
  why_leaving: ""
  relocation: ""
"""


@dataclass
class Workspace:
    root: Path
    config: dict

    @property
    def data_dir(self) -> Path:
        return self.root / self.config.get("data_dir", "data")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "kestrel.db"

    @property
    def profile_path(self) -> Path:
        return self.data_dir / "profile" / "master.yaml"

    @property
    def board_caps(self) -> dict[str, int]:
        """Crawl caps: {"default": n, "smartrecruiters:BoschGroup": n}. Only paged sources use them."""
        src = self.config.get("sources") or {}
        caps = {k: int(v) for k, v in (src.get("max_jobs_per_board") or {}).items()} \
            if isinstance(src.get("max_jobs_per_board"), dict) else {}
        if isinstance(src.get("max_jobs_per_board"), int):
            caps["default"] = src["max_jobs_per_board"]
        return caps

    @property
    def watchlist(self) -> list[str]:
        return list((self.config.get("sources") or {}).get("watchlist") or [])

    def save_config(self):
        (self.root / CONFIG_NAME).write_text(
            yaml.safe_dump(self.config, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )

    def load_profile(self) -> dict:
        if not self.profile_path.exists():
            return {}
        return yaml.safe_load(self.profile_path.read_text(encoding="utf-8")) or {}

    def preferences(self) -> Preferences:
        raw = self.load_profile().get("preferences") or {}
        try:
            return Preferences(**{k: v for k, v in raw.items() if v is not None})
        except ValidationError as exc:
            raise ProfileError(f"{self.profile_path} preferences: " + _describe(exc)) from None


class ProfileError(Exception):
    """master.yaml is invalid. The message names every bad key."""


def _describe(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        key = ".".join(str(p) for p in err["loc"])
        if err["type"] == "extra_forbidden":
            parts.append(f"unknown key '{key}' (typo?)")
        else:
            parts.append(f"'{key}': {err['msg']}")
    return "; ".join(parts)


class NotInitialized(Exception):
    pass


# The tool was called jobpilot before it was renamed; workspaces made then are moved over on first use.
LEGACY_CONFIG_NAME = "jobpilot.yaml"
LEGACY_DB_NAME = "jobpilot.db"


def find_root(start: Path | None = None) -> Path:
    if env := os.environ.get("KESTREL_HOME") or os.environ.get("JOBPILOT_HOME"):
        return Path(env)
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        if (d / CONFIG_NAME).exists() or (d / LEGACY_CONFIG_NAME).exists():
            return d
    raise NotInitialized(f"No {CONFIG_NAME} found. Run `kestrel init` first.")


def migrate_legacy_names(root: Path) -> list[str]:
    """Rename jobpilot.yaml and data/jobpilot.db (with its -wal/-shm files) to the kestrel names."""
    moved = []
    old_cfg, new_cfg = root / LEGACY_CONFIG_NAME, root / CONFIG_NAME
    if old_cfg.exists() and not new_cfg.exists():
        old_cfg.rename(new_cfg)
        moved.append(f"{LEGACY_CONFIG_NAME} -> {CONFIG_NAME}")
    if new_cfg.exists():
        config = yaml.safe_load(new_cfg.read_text(encoding="utf-8")) or {}
        data_dir = root / config.get("data_dir", "data")
        old_db, new_db = data_dir / LEGACY_DB_NAME, data_dir / "kestrel.db"
        if old_db.exists() and not new_db.exists():
            for suffix in ("", "-wal", "-shm"):
                src = data_dir / (LEGACY_DB_NAME + suffix)
                if src.exists():
                    src.rename(data_dir / ("kestrel.db" + suffix))
            moved.append(f"{LEGACY_DB_NAME} -> kestrel.db")
    if moved:
        print(f"kestrel: renamed old jobpilot files in {root}: " + ", ".join(moved), file=sys.stderr)
    return moved


def load_workspace(start: Path | None = None) -> Workspace:
    root = find_root(start)
    migrate_legacy_names(root)
    config = yaml.safe_load((root / CONFIG_NAME).read_text(encoding="utf-8")) or {}
    return Workspace(root=root, config=config)


def init_workspace(root: Path) -> list[Path]:
    """Create config and profile template if missing. Returns files created."""
    created = []
    cfg = root / CONFIG_NAME
    if not cfg.exists():
        cfg.write_text(DEFAULT_CONFIG, encoding="utf-8")
        created.append(cfg)
    ws = load_workspace(root)
    if not ws.profile_path.exists():
        ws.profile_path.parent.mkdir(parents=True, exist_ok=True)
        ws.profile_path.write_text(MASTER_TEMPLATE, encoding="utf-8")
        created.append(ws.profile_path)
    return created
