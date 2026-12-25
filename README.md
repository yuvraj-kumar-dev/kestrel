# kestrel

A local-first job search pipeline: discover → filter → score → tailor → **you approve** → apply.
See [ARCHITECTURE.md](ARCHITECTURE.md) for the design and the research behind it.

**Status: Stage 1.5 (hardening) complete.** Discovery from Greenhouse, Lever, Ashby, SmartRecruiters, Recruitee, Workable and Personio; a company-name resolver; any job link resolved to its canonical posting; deterministic parsing of location, remote scope, pay, visa sponsorship, clearance and seniority; hard filters; dedupe across sources; a sanitizer that strips hidden text and flags prompt-injection lines; a migrating SQLite database with history. Scoring, tailoring, review and applying come next (see [docs/STAGE2_READINESS.md](docs/STAGE2_READINESS.md)).

## Quick start

```bash
uv sync
uv run kestrel init                 # creates kestrel.yaml and data/profile/master.yaml
# edit data/profile/master.yaml -> preferences (titles, locations, ...)
uv run kestrel watch find Stripe Linear "Hugging Face"   # find each company's ATS board
uv run kestrel watch add greenhouse:airbnb lever:palantir ashby:ramp
uv run kestrel discover             # fetch boards, store, apply filters
uv run kestrel jobs                 # shortlisted jobs
uv run kestrel show 42              # full posting
uv run kestrel stats                # counts and top filter reasons
```

### Finding a company's board

The easy way: `watch find <company...>` probes every supported ATS and adds the board with the most jobs (`--yes` skips the prompt). `watch from-url <careers link>` adds the board behind a link; `watch import companies.txt` does a whole list (one company or URL per line).

By hand:

| Careers URL looks like | Watchlist entry |
|---|---|
| `job-boards.greenhouse.io/stripe` or `boards.greenhouse.io/stripe` | `greenhouse:stripe` |
| `jobs.lever.co/palantir` | `lever:palantir` |
| `jobs.eu.lever.co/acme` | `lever:eu:acme` |
| `jobs.ashbyhq.com/openai` | `ashby:openai` |
| `jobs.smartrecruiters.com/BoschGroup` | `smartrecruiters:BoschGroup` |
| `channable.recruitee.com` | `recruitee:channable` |
| `apply.workable.com/huggingface` | `workable:huggingface` |
| `acme.jobs.personio.de` | `personio:acme` |

> Renamed from `jobpilot`. Old workspaces keep working: `jobpilot.yaml` and `data/jobpilot.db` are renamed to `kestrel.yaml` and `data/kestrel.db` the first time you run a command, and `JOBPILOT_HOME` is still read.

## Commands

| Command | What it does |
|---|---|
| `init [path]` | Create the config and profile template |
| `profile validate` | Check master.yaml: schema, unique fact ids, evidence links, dates |
| `watch list / add / remove` | Manage watched company boards (`ashby:openai=OpenAI` sets a display name). `add` probes each board once and warns when it is empty (`--no-check` to skip) |
| `watch find / from-url / import` | Find boards from company names, careers links or a file |
| `resolve <url...>` | Map any job link (search result, email, aggregator) to its ATS posting, apply method and stored job. Workday and Indeed links are assisted only; LinkedIn, Glassdoor and unknown sites are external (manual) |
| `discover [-b board]` | Fetch every board (conditionally, see below), sanitize, parse eligibility, dedupe, track closures, filter. Prints each board as it finishes. Fetches full descriptions only for shortlisted jobs |
| `filter [--all]` | Re-run filters (`--all` after editing preferences; newly matching jobs get their descriptions fetched) |
| `enrich [--force]` | Re-run eligibility parsing on stored jobs |
| `jobs [-s stage] [-c company] [-q text] [--include-closed] [--wide]` | List jobs (`-s all` for every stage). Compact by default; `--wide` shows every column |
| `show <#>` | Full job detail, parsed fields, legitimacy reasons and sanitizer flags |
| `stats` | Stage counts (open/closed), filter reasons, alerts |
| `export [-f csv\|md] [-s stage] [-o file]` | Tracker of shortlisted and later jobs; CSV opens in Excel (default `data/exports/kestrel-<date>.csv`) |
| `outcome <#> rejected\|interview\|offer\|withdrawn\|ghosted` | Record what happened. A rejection starts the company cooldown |
| `digest [--dry-run] [--all]` | Send jobs shortlisted since the last digest to the `notify.channels` in `kestrel.yaml` |
| `schedule install [--every 6h] [--dry-run] / show / remove` | Run `discover --digest` on a schedule (Windows Task Scheduler, or cron) |
| `doctor [--fix]` | Config, profile, database integrity, data folder and disk space, board health. `--fix` compacts and vacuums the database |

### Preferences

Set them in the `preferences` block of `data/profile/master.yaml`. Unknown keys are an error, so a typo can't silently turn a filter off. Besides titles and locations, you can set `home_country`, `remote_regions` (e.g. `[US]` or `[EU, GB]`), `salary_floor` with `salary_currency` and `salary_unknown_policy`, `needs_sponsorship`, `exclude_clearance`, a `seniority_min`/`seniority_max` band, `company_cooldown_days` (hide a company for N days after it rejects you) and `max_per_company_per_week` (counts applications approved or submitted, across all of a company's boards). Every rejected job records the reason (`kestrel show <#>`).

How the filters decide:

- **Titles:** matched on whole words, and also after normalizing both sides, so `machine learning engineer` matches "Senior ML Engineer".
- **Location:** a posting for a whole country ("United States") passes when your preferred cities are in it. A posting with no usable location is treated as unknown, not as a mismatch.
- **Remote:** a bare "Remote" names no region. It passes unless you set `remote_unknown_policy: fail`.
- **Pay:** the salary floor rejects only confident pay. That means a range, or a figure whose period is stated or can only be yearly. A single guessed number never drops a job.
- **Age:** `max_age_days` is off by default, and jobs are listed newest first.

### How dedupe works

A role's fingerprint is its normalized company and title. The same role in an overlapping place is a **duplicate**. In another city, it is a **sibling** (kept and linked; set `dedupe.other_city: drop` in `kestrel.yaml` to drop it instead). A closed role that reappears under a new ID is a **repost**. A role you already submitted is flagged **already applied**.

### How discovery stays fast

kestrel doesn't download and re-process every job on every run:

- **Conditional fetch.** Greenhouse, Lever, Ashby and Personio return an ETag. kestrel sends it back, and an unchanged board answers `304 Not Modified` with no body. Nothing is closed or rewritten for that board.
- **Per-job change keys.** On a board that did change, jobs whose content is the same as last time only get `last_seen` updated. They are not sanitized, enriched or written again.
- **Light rows.** A job that fails a filter needing no description (title, location, age, company) is stored without its description, and with only the raw fields enrichment reads. If it passes later, for example after `filter --all` with looser preferences, its description is fetched then.
- **Greenhouse light list.** The Greenhouse list is fetched without descriptions. Only shortlisted jobs are fetched one by one (or the full list, when more than 25 are needed).
- Boards are fetched in parallel and printed as each one finishes. The database uses WAL, so `kestrel jobs` works while `discover` runs.

`sources.max_jobs_per_board` in `kestrel.yaml` (default 2000) caps a board's crawl. A capped crawl closes nothing, because jobs past the cap are not missing.

On a 15-company watchlist (4,500 jobs) the first run takes about 30 s and the database is under 10 MB. A run where nothing changed is a few seconds, mostly Python start-up. When boards change, the time is set by the slowest ATS server; kestrel's own processing is about 2 s.

### Notifications and scheduling

`kestrel digest` lists jobs shortlisted since the last digest, ordered high legitimacy first. Channels are set under `notify` in `kestrel.yaml`:

- **console** and **desktop** stay on your machine. Desktop uses a Windows toast, macOS Notification Center or `notify-send`, with nothing extra to install.
- **ntfy** posts to an [ntfy](https://ntfy.sh) topic (phone push). Pick a long random topic name: anyone who knows it can read it.
- **email** uses SMTP. The password is read from an environment variable (`KESTREL_SMTP_PASSWORD` by default), never from the config file.

ntfy and email send job titles, companies and links, never your profile. One failing channel doesn't stop the others.

`kestrel schedule install --every 6h` registers one task per workspace. It runs `discover --digest` and appends output to `data/logs/schedule.log`. Run `--dry-run` first to see exactly what gets registered.

### Ghost-job signals

Every job gets a **legitimacy** of high, medium or low, worked out from what kestrel has observed, not guessed from the text:

- **Low:** a talent-pool or general-application posting (not a real opening), reposted twice or more, or any two of the signals below.
- **Medium:** one of these signals:
  - listed **very long**: over 240 days and over twice the company's own median listing age
  - reposted once
  - closed and reopened twice or more
  - description changed 3+ times
  - the company's board has shrunk to half its peak
- A **long** listing (over 90 days and twice the company's median) is a note. It counts only next to another signal, because big companies keep roles open for months. Age alone never makes a job low.

A red **!** in `jobs` (and a warning in `show` and the digest) marks postings with text aimed at AI tools, such as a hidden instruction or a canary phrase. Some employers plant these to catch AI-written applications. kestrel never follows instructions in a posting.

Age comes from the ATS publish date where it is trustworthy (Greenhouse `updated_at` is not), otherwise from when kestrel first saw the job. Legitimacy does not filter anything yet; Stage 2 scoring uses it. `kestrel show <#>` lists the reasons.

Personal data (`data/`, `kestrel.yaml`) is gitignored.

## Tests

```bash
uv run pytest
```

`tests/test_live_contract.py` fetches one real board per ATS and checks the fields kestrel reads. It is skipped unless `KESTREL_LIVE=1`, and runs nightly in CI (`.github/workflows/contract.yml`), never on push.
