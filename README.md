# jobpilot

A local-first job search pipeline: discover → filter → score → tailor → **you approve** → apply.
See [ARCHITECTURE.md](ARCHITECTURE.md) for the design and the research behind it.

**Status: Stage 1.5 (hardening), P0 complete.** Discovery from Greenhouse, Lever and Ashby; deterministic parsing of location, remote scope, pay, visa sponsorship, clearance and seniority; hard filters; dedupe across sources; a sanitizer that strips hidden text and flags prompt-injection lines; a migrating SQLite database with history. Scoring, tailoring, review and applying come next (see [docs/STAGE2_READINESS.md](docs/STAGE2_READINESS.md)).

## Quick start

```bash
uv sync
uv run jobpilot init                 # creates jobpilot.yaml and data/profile/master.yaml
# edit data/profile/master.yaml -> preferences (titles, locations, ...)
uv run jobpilot watch add greenhouse:airbnb lever:palantir ashby:ramp
uv run jobpilot discover             # fetch boards, store, apply filters
uv run jobpilot jobs                 # shortlisted jobs
uv run jobpilot show 42              # full posting
uv run jobpilot stats                # counts and top filter reasons
```

### Finding a company's board slug

| Careers URL looks like | Watchlist entry |
|---|---|
| `job-boards.greenhouse.io/stripe` or `boards.greenhouse.io/stripe` | `greenhouse:stripe` |
| `jobs.lever.co/palantir` | `lever:palantir` |
| `jobs.eu.lever.co/acme` | `lever:eu:acme` |
| `jobs.ashbyhq.com/openai` | `ashby:openai` |

## Commands

| Command | What it does |
|---|---|
| `init [path]` | Create the config and profile template |
| `profile validate` | Check master.yaml: schema, unique fact ids, evidence links, dates |
| `watch list / add / remove` | Manage watched company boards (`ashby:openai=OpenAI` sets a display name) |
| `discover [-b board]` | Fetch (with retries), sanitize, parse eligibility, dedupe, track closures, filter |
| `filter [--all]` | Re-run filters (`--all` after editing preferences) |
| `enrich [--force]` | Re-run eligibility parsing on stored jobs |
| `jobs [-s stage] [-c company] [-q text] [--include-closed]` | List jobs (`-s all` for every stage) |
| `show <#>` | Full job detail, parsed fields and sanitizer flags |
| `stats` | Stage counts (open/closed), filter reasons, alerts |
| `doctor` | Config, profile, database and board health checks |

### Preferences

Set them in the `preferences` block of `data/profile/master.yaml`. Unknown keys are an error, so a typo can't silently turn a filter off. Besides titles and locations, you can set `home_country`, `remote_regions` (e.g. `[US]` or `[EU, GB]`), `salary_floor` with `salary_currency` and `salary_unknown_policy`, `needs_sponsorship`, `exclude_clearance`, and a `seniority_min`/`seniority_max` band. Every rejected job records the reason (`jobpilot show <#>`).

### How dedupe works

A role's fingerprint is its normalized company and title. The same role in an overlapping place is a **duplicate**. In another city, it is a **sibling** (kept and linked; set `dedupe.other_city: drop` in `jobpilot.yaml` to drop it instead). A closed role that reappears under a new ID is a **repost**. A role you already submitted is flagged **already applied**.

Personal data (`data/`, `jobpilot.yaml`) is gitignored.

## Tests

```bash
uv run pytest
```
