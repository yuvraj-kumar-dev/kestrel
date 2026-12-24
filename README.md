# jobpilot

A local-first job search pipeline: discover → filter → score → tailor → **you approve** → apply.
See [ARCHITECTURE.md](ARCHITECTURE.md) for the design and the research behind it.

**Status: phase 1.** Job discovery from Greenhouse, Lever and Ashby, hard filters, a local database and a CLI. Scoring, tailoring, review and applying are next.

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
| `watch list / add / remove` | Manage watched company boards |
| `discover [-b board]` | Fetch, dedupe, close removed jobs, filter |
| `filter [--all]` | Re-run filters (`--all` after editing preferences) |
| `jobs [-s stage] [-c company] [-q text]` | List jobs (`-s all` for every stage) |
| `show <#>` | Full job detail |
| `stats` | Stage counts and filter reasons |

Personal data (`data/`, `jobpilot.yaml`) is gitignored.

## Tests

```bash
uv run pytest
```
