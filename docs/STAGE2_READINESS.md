# jobpilot: competitive analysis and Stage 1.5 / Stage 2 plan

Written 2026-12-24 for the coding agent working on this repo. Read it with [ARCHITECTURE.md](../ARCHITECTURE.md).

**Order of work:** finish **Part 4 (Stage 1.5 fixes)** before starting **Part 5 (Stage 2)**. Every work item has an acceptance test. An item is done when its test passes in CI, not when the code exists.

---

## Part 1. Positioning in one paragraph

Both competitors are mainly **prompt libraries run by an agent CLI**.
- **career-ops** is about 60 Markdown "modes" plus Node scripts.
- **ai-job-search** is a Claude Code workflow template with Python helpers and LaTeX.

In both, most guarantees depend on the LLM following long prompts: honesty, scoring, "never submit", and injection defense. Their own docs say so.
- ai-job-search's SECURITY.md: "It is not a sandbox."
- career-ops: the CV faithfulness gate is still not fail-closed (open issue #1411). Its scoring is "holistic judgment… no arithmetic formula."

**jobpilot's edge is to be a real engine.** Use deterministic code wherever possible and an LLM only where needed. Enforce every guarantee in code and tests. Expose it to any agent over MCP, and also run it standalone with any model, including a free local one. Our moat is the things a prompt library cannot do well:
- reproducible scores
- a fail-closed fact verifier
- a database with history (reposts, ghost jobs, funnel analytics, outcome-based calibration)
- approval that is enforced in code, not by prompt

---

## Part 2. Competitor teardown

Sources: each repo's README, AGENTS.md / CLAUDE.md, SECURITY.md and issues pages, read 2026-12-24. Star counts are as shown on GitHub that day. career-ops now lives at `career-ops-hq/career-ops` (moved from `santifer/career-ops`).

### 2.1 career-ops (about 90k stars, 486 open issues, 372 open PRs)

| Area | What it does |
|---|---|
| Runtime | AGENTS.md is canonical. Skill copies ship for Claude Code, Codex, Cursor, Gemini, OpenCode, Qwen, Kimi and others. It runs Node `.mjs` scripts and uses Playwright for PDF rendering and liveness checks. There is a Go TUI dashboard, an experimental web UI and Docker. |
| Discovery | `portals.yml` + `scan.mjs`. Claims "55+" provider modules (ATS APIs and RSS/XML feeds). `employers/` is a community registry of employers (CC BY 4.0). A **discover** mode resolves company → ATS board. An optional central "Map" server provides a shared posting index (opt-in, sends filters only). It checks a job is still live before evaluating it, and has a LinkedIn guard. |
| Scoring | Five dimensions: CV match, North Star alignment, Comp, Culture, Red flags. The Global score is holistic, with **no formula**. Bands: 4.5+ strong apply, 4.0 apply, 3.0–3.9 maybe, under 3.0 skip. A triage gate passes at 3.5. Missing evidence counts as "unknown", not 3. There are user-defined role archetypes. |
| Report | Blocks A–H: summary, CV match, level strategy, comp research, personalization, STAR+R interview prep, **posting legitimacy**, draft answers. The job description is archived verbatim. |
| Tailoring | HTML template → Playwright PDF. There are LaTeX and Canva variants. A fact check blocks numbers that are not in cv.md (bypass with `--skip-fact-check`), but **wording faithfulness is not fail-closed** (#1411). |
| Apply | Playwright fills the form and **stops before Submit**. Email, outreach and proposals are drafts only. |
| Extras | Interview prep, practice and debrief; story bank with a provenance check; follow-ups; reply-watch; offer-prep and negotiation; upskill; outreach (LinkedIn notes of 300 characters or fewer); batch headless workers; cost tiers by model. |
| Storage | Markdown, YAML and TSV files. Tracker writes go through merge scripts. No database. |

**Weaknesses (from its issues and structure):**
1. **Keyword title filter bugs.** #3103: "Rust Engineer" matches "Zero Trust Engineer", and "DeFi" matches "Software Defined".
2. **Drift from size.** There are about 60 prompt files, many installers, and a web UI with hand-copied constants (#2369, #3269, #2532). A re-architecture has been requested (#7799).
3. **Data integrity on flat files.** A lost inbox item while every writer reported success (#3035). Profile import splits experience into three entries (#6782). LinkedIn import takes badge text as the title (#8732).
4. **Safety mostly lives in prompts.** AGENTS.md is capped at 40k characters, and Codex loads only 32 KB. Compliance falls as prompts grow.
5. **No reproducible numeric score**, so there is nothing to calibrate against outcomes. Its "calibrate" mode is advisory only.
6. The Map adds a dependency on a central server.

### 2.2 ai-job-search (about 77k stars, 5 open issues)

| Area | What it does |
|---|---|
| Runtime | Claude Code only in practice ("no free tier"). Markdown specs `01–07` under `.claude/skills/`, Python helpers in `tools/`, Bun/TS portal CLIs, LaTeX (lualatex and xelatex). |
| Discovery | **Ships no job boards.** Falls back to WebSearch. Portal CLIs live in a separate community repo, mostly Danish boards, plus LinkedIn listings "for personal use only". `/add-portal` generates scrapers and checks robots.txt. |
| Scoring | `/rank` scores 5 dimensions (skills, experience, culture, location, career alignment), with deal-breaker vetoes, deadline flags and expiry detection. **No numeric scale or weights published.** |
| Tailoring | A drafter writes LaTeX, then a **fresh-context reviewer subagent** critiques it. Then compile. CV must be exactly 2 pages, cover letter exactly 1. Lines are cut by relevance when the CV overflows. An **ATS check** runs `pdftotext` on the PDF and scores keyword coverage. |
| Apply | Fully manual. Produces PDFs and a checklist. |
| Extras | `/interview` prep and mock interview; `/outcome` with follow-ups (draft only, at most 2); `/gmail-sync` (proposes status changes, user approves); `/notion-sync`; offline HTML dashboard; `/upskill` gap heatmap; `/expand` (adds skills from GitHub, Kaggle, Scholar); salary lookup. |
| Security | `posting_guard.py` strips hidden HTML and invisible characters and quotes instruction-shaped lines (advisory). `settings.json` has allow, ask and deny lists, linted in CI. Treats posting text as untrusted. |
| Storage | CSV tracker, Markdown profile, per-application folders. |

**Weaknesses:**
1. **No discovery of its own.** Quality depends on community scrapers and WebSearch.
2. **Heavy toolchain:** LaTeX (with MiKTeX failures on Windows) plus Bun plus Claude Code. No Bash sandbox on native Windows.
3. **Personal data in tracked files.** The README warns that forks are public.
4. Open issues show gaps:
   - #989: no support for **apply-by-email** postings
   - #859: no **referral/networking** features
   - #941: the portal drops pay ranges, so "no pay listed" skews scores
   - #785: the injection guard leaks hidden text
5. Anthropic only. No notifications, no numeric scoring, no auto-apply.

### 2.3 What both do better than jobpilot today (be honest about this)

| Capability | career-ops | ai-job-search | jobpilot now |
|---|---|---|---|
| Onboarding from an existing CV | ✅ cv-ingest | ✅ /setup (CV, paste or interview) | ❌ hand-written YAML |
| Job scoring | ✅ | ✅ | ❌ (Stage 2) |
| Tailored CV PDF + ATS text check | ✅ | ✅ | ❌ |
| Injection guard on postings | ✅ advisory | ✅ advisory | ❌ |
| Company → ATS resolution | ✅ | ⚠️ add-portal | ❌ you must know the slug |
| Discovery breadth | ✅ 55+ providers | ❌ | ⚠️ 3 ATS |
| Tracker / dashboard | ✅ | ✅ | ⚠️ stage counts only |
| Interview prep, follow-ups, outreach | ✅ | ✅ | ❌ (later) |
| Works from many agent CLIs | ✅ | ⚠️ | ❌ (MCP planned) |

### 2.4 Where neither is strong: our gaps to own

1. **Reproducible, explainable, numeric scoring.** Build a requirement-by-requirement evidence matrix and a deterministic aggregate. Then **calibrate it against real outcomes** using the database.
2. **A fail-closed truth verifier.** Every bullet cites fact IDs. Deterministic checks plus an entailment check. Any failure falls back to the original fact text. Fabrication target: **0**, tested in CI.
3. **Eligibility intelligence**, all parsed deterministically:
   - remote scope (for example, "Remote – EU only" is not remote for a US candidate)
   - visa sponsorship language
   - clearance language
   - normalized pay (annualized, with currency)
   - seniority
4. **Posting history.** Repost detection, ghost-job signals (open 60+ days, reposted N times), JD change diffs, and "you already applied to this exact role under another ID". Flat files cannot do this well.
5. **Approval enforced in code** (hash-bound, never exposed to agents) and optional **auto-submit of approved drafts**. Both competitors stop at form-fill.
6. **Speed to apply.** Scheduled discovery plus notifications (desktop, email, ntfy or Telegram digest) when a strong match appears. Neither competitor notifies.
7. **Windows-first, low dependency.** Python plus Typst. No LaTeX, Bun or Node required.
8. **Cost control.** A cheap prefilter before the LLM, cached LLM calls, a per-run budget cap, and a cost report. Support local models (Ollama) for $0 bulk scoring.
9. **Apply-by-email and referral paths** (the open requests in ai-job-search #989 and #859).

### 2.5 What not to copy

- **About 60 prompt modes.** This causes drift (see career-ops issues). Keep a small set of deterministic commands and a few prompts, each tested by evals.
- **LaTeX.** Painful on Windows.
- **Scraping LinkedIn or Glassdoor.**
- **A central server dependency.**
- **"Holistic" scores with no formula.**
- **Mass application.** Keep strict thresholds and a daily cap. That policy is a feature.

---

## Part 3. Honest assessment of Stage 1 code

**Good, keep it:**
- clean Source adapter interface
- public ATS APIs only, no scraping
- word-boundary title matching (already avoids career-ops #3103)
- a failed fetch never closes jobs (`pipeline.py`)
- dedupe by fingerprint
- UTC dates
- explainable filter reasons
- tests exist

**Problems found by reading the code.** Several are real bugs.

| # | Problem | Where | Effect |
|---|---|---|---|
| B1 | `salary_floor` sits in the profile template but **not in `Preferences`**. Unknown keys are dropped silently, so typos in preferences are also ignored with no warning. | [config.py:132](../src/jobpilot/config.py#L132), [models.py:69-79](../src/jobpilot/models.py#L69-L79) | User believes a salary filter is active when it is not |
| B2 | A new posting whose fingerprint matches a **CLOSED or SUBMITTED** job is marked `duplicate` and filtered out. The dupe query ignores stage. | [store.py:107](../src/jobpilot/store.py#L107) | Real reposts vanish. A repost of a role you already applied to is hidden instead of flagged. |
| B3 | Closing a job overwrites its stage. If it reappears, it resets to DISCOVERED. Work done on scored, drafted or approved jobs is lost, and no alert fires when an approved job closes. | [store.py:98](../src/jobpilot/store.py#L98), [store.py:139](../src/jobpilot/store.py#L139) | Lost state; may try to apply to a dead job |
| B4 | The fingerprint includes raw location. "New York, NY" and "New York City" differ, so cross-source dedupe misses. "Open AI" and "OpenAI" also differ. | [models.py:63-64](../src/jobpilot/models.py#L63-L64) | Duplicates reach scoring and cost LLM money |
| B5 | Remote is detected by the substring "remote". "Remote – EMEA" passes for a US-based user. There is no hybrid or country model. | [textutil.py:41](../src/jobpilot/textutil.py#L41) | Ineligible jobs get shortlisted |
| B6 | Compensation is a free-text string. Greenhouse never fills it, though many US postings state the pay range in the description. Nothing is parsed into numbers. | `sources/*.py` | A salary filter is impossible |
| B7 | Lever and Ashby company names come from `prettify_slug` ("Openai"). | [lever.py:50](../src/jobpilot/sources/lever.py#L50), [ashby.py:35](../src/jobpilot/sources/ashby.py#L35) | Ugly output, weaker dedupe |
| B8 | Greenhouse `posted_at` falls back to `updated_at`, which changes on every edit. | [greenhouse.py:42](../src/jobpilot/sources/greenhouse.py#L42) | Wrong age; stale jobs look fresh |
| B9 | No retry or backoff on 429/5xx, no per-host limit, no record of board health. | [sources/__init__.py:37](../src/jobpilot/sources/__init__.py#L37), [base.py:28](../src/jobpilot/sources/base.py#L28) | Flaky runs; dead slugs never surface |
| B10 | No schema migrations and no event history. Stage 2 adds tables. | `store.py` | Changing the schema will break existing user DBs |
| B11 | The master profile has no schema or validation (fact ID uniqueness, evidence refs, dates). | `config.py` | The Stage 2 verifier needs trustworthy fact IDs |
| B12 | `html_to_text` keeps text hidden by CSS. No zero-width or injection scrubbing. | `textutil.py` | Prompt injection reaches the Stage 2 LLM |
| B13 | No git repo and no CI. 21 MB of raw API dumps (`ab.json`, `gh.json`; `lv.json` is empty) sit in the repo root. | repo root | Cannot review diffs. Risk of committing junk. |
| B14 | Discovery requires knowing the exact ATS slug, and covers only 3 ATS. | `sources/` | The biggest onboarding friction |

---

## Part 4. Stage 1.5: fix and harden before Stage 2

Priority: **P0** blocks Stage 2 correctness, **P1** reaches competitive parity, **P2** is nice to have before Stage 2.

### P0

**1.5-01 Repo hygiene.**
- Run `git init` and commit.
- Move trimmed samples (about 5 jobs each) of the raw dumps to `tests/fixtures/`, then delete `ab.json`, `gh.json` and `lv.json`.
- Add `ruff` and CI (GitHub Actions on `windows-latest` and `ubuntu-latest`, running `uv run pytest` and `ruff check`).
- *Test:* CI is green on both OSes. No file over 500 KB is tracked.

**1.5-02 DB migrations and history.**
- Use `PRAGMA user_version` with ordered migration functions.
- Add an `events` table (`job_id, at, kind, from_stage, to_stage, detail_json`). Every stage change writes an event.
- Add a `jd_hash` column, and a `job_versions` table that stores the old description when the hash changes.
- *Test:* opening a v1 DB migrates it in place. Stage changes produce events. A JD edit creates a version row.

**1.5-03 Split liveness from stage (fixes B3).**
- Add `is_open`, `closed_at` and `reopened_count`. `close_missing` sets `is_open=0` and **leaves the stage alone**. Reappearance sets `is_open=1` and increments the count.
- Closing an APPROVED or DRAFTED job writes an `alert` event.
- *Test:* a scored job closes and reopens and is still scored. An approved job that closes raises an alert.

**1.5-04 Repost and already-applied logic (fixes B2).**
- When a new posting matches a fingerprint:
  - If the match is **open**, it is a duplicate (current behaviour).
  - If the match is **closed**, it is a **repost**: a new active row with `repost_of` set, and the repost count goes up.
  - If the match was **submitted**, set the flag `already_applied` and keep it out of scoring by default.
- *Test:* one case for each of the three branches.

**1.5-05 Strict preferences (fixes B1).**
- Set `Preferences(model_config=extra="forbid")`. Unknown keys produce a clear error that names the key.
- Add these fields: `salary_floor`, `salary_currency`, `salary_unknown_policy: pass|fail`, `needs_sponsorship: bool`, `exclude_clearance: bool`, `seniority_min/max`, `home_country`, `remote_regions: [US, EU, …]`, `max_per_company_per_week`.
- *Test:* a typo in a key fails loudly. Every template key is a real field.

**1.5-06 Master profile schema and `jobpilot profile validate` (fixes B11).**
- Write Pydantic models for identity, experience and facts, skills, education and answer_bank.
- Check that fact IDs are unique, that every `evidence` reference resolves, that dates parse, and that every experience has at least one fact.
- Warn on facts with no number and facts over 220 characters.
- *Test:* fixtures, one valid profile and one invalid profile per rule.

**1.5-07 Structured eligibility parsing (fixes B5, B6, B8).** Add a `jobpilot/enrich/` module that runs after fetch and before filtering. Pure functions, no LLM. Each extractor returns a value and a confidence.
- **Location:** `LocationInfo{cities, countries (ISO-2), remote_scope: none|global|regions[], hybrid: bool}`. Use a small alias table (NYC→New York, SF→San Francisco, UK→GB, "United States"/"USA"/"US"). Use Ashby `workplaceType`, Lever `workplaceType` and secondary locations.
- **Compensation:** parse ranges such as "$150,000 – $190,000", "150k-190k", "€70.000", "/hr", "per annum" from the comp field **and the description**. Store `{min, max, currency, period, annualized_min/max, source: field|description}`. Ashby: use `compensationTiers` when present. Greenhouse: check whether the single-job endpoint's pay-transparency option returns ranges (unverified), otherwise parse the description.
- **Sponsorship:** phrase lists such as "unable to sponsor", "must be authorized to work… without sponsorship" and "visa sponsorship available". Result: `sponsorship: yes|no|unknown`.
- **Clearance:** "TS/SCI", "security clearance required", "US citizenship required".
- **Seniority:** from the title, mapping intern / junior / mid / senior / staff / principal / lead / manager / director / VP. Extract years ("5+ years").
- **Dates:** record `posted_at_source` (`first_published|publishedAt|createdAt|updated_at`). Use `updated_at` only as a low-confidence fallback.
- *Test:* a table-driven test with at least 40 real strings taken from the fixtures. Filters use the new fields: remote scope vs `remote_regions`, salary floor, sponsorship, clearance, seniority band.

**1.5-08 Better dedupe (fixes B4, B7).**
- Normalize company names: lowercase, strip spaces and suffixes (Inc, LLC, Ltd, GmbH).
- Normalize titles: Sr→Senior, Eng→Engineer, ML→Machine Learning, remove req codes and parentheses.
- Use (company, title) as the fingerprint. Treat location as a secondary check: same fingerprint plus overlapping cities or countries, or both remote, means a duplicate.
- Get the real company name: Greenhouse `GET /v1/boards/{token}` returns the board name. For Lever and Ashby, allow `ashby:openai=OpenAI` in the watchlist and keep a `companies` table.
- *Test:* cross-source pairs from the fixtures dedupe. Different-city reqs of the same role are linked, not dropped (configurable).

**1.5-09 Posting sanitizer (fixes B12).** Before `html_to_text`:
- Drop elements with `display:none`, `visibility:hidden`, `font-size:0`, `aria-hidden`, or white-on-white inline styles. Drop HTML comments.
- Strip zero-width and bidi characters (U+200B–U+200F, U+202A–U+202E, U+2060–U+2064, U+FEFF).
- Flag instruction-shaped lines (`ignore (all|previous)`, `you are an AI`, `system prompt`, `score this`, `rate this candidate`) into `injection_flags`, and show them in `jobpilot show`.
- Use `selectolax` or `lxml` for parsing, not regex.
- *Test:* fixtures with hidden payloads come out clean and flagged. **Close the gap that ai-job-search #785 reports in its own guard:** test that hidden text never reaches the output.

**1.5-10 HTTP robustness (fixes B9).**
- Retry 429/5xx/timeouts with exponential backoff and jitter (3 tries), honoring `Retry-After`.
- Limit to 4 concurrent requests per host.
- Add a `board_health` table (`last_ok, consecutive_failures, last_error, job_count`). Flag a board after 3 failures, and also when its count drops to 0 after being above 0.
- Show board health in `jobpilot doctor`.
- *Test:* a mocked transport (`httpx.MockTransport`) covers retry, give-up and health updates.

### P1

**1.5-11 Company resolver (fixes B14; matches career-ops `discover`).**
- `jobpilot watch find "Stripe" "Ramp" …` guesses slugs (name, name-without-spaces, hyphenated) and probes each supported ATS in parallel. It adds hits after confirmation.
- `jobpilot watch from-url <careers or job URL>` parses the ATS and slug from the URL.
- `jobpilot watch import companies.csv` does the same in bulk.
- Keep a `companies` table (name, domain, ats, slug, verified_at).
- *Test:* recorded responses for hit, miss and multiple-ATS cases.

**1.5-12 More ATS sources.** Each needs a fixture and a parser test. **Verify each endpoint and its terms before you build it.**
- SmartRecruiters: `api.smartrecruiters.com/v1/companies/{id}/postings`
- Recruitee: `{slug}.recruitee.com/api/offers/`
- Workable: public account jobs endpoint (verify the current path)
- Personio: `{slug}.jobs.personio.de/xml`

Workday stays out of discovery for now, because it has no documented public API. Revisit in Stage 5.
- *Exit:* 7 ATS adapters, and at least 300 normalized jobs from a 30-company watchlist.

**1.5-13 Apply-URL resolver.** Map any URL (from search results, aggregators or emails) to a canonical ATS posting, `(source, slug, external_id)`, using URL patterns for all supported ATS. Unknown URLs map to `EXTERNAL`. Stage 2 search sources and the Indeed path depend on this.
- *Test:* a URL table of at least 25 cases.

**1.5-14 Ghost-job and freshness signals** (deterministic, stored per job):
- `days_listed` (from first_seen, and from posted_at when trusted)
- `reopened_count`
- `repost_count`
- `jd_changes`
- `board_size_change`

Combine them into a `legitimacy: high|medium|low` value with reasons. This is career-ops Block G, but based on observed history instead of LLM guessing.

**1.5-15 `jobpilot doctor` and `jobpilot export`.**
- `doctor` checks: config and profile valid, DB version, board health, disk paths, and (from Stage 2) LLM keys and the Typst binary.
- `export` writes `--format csv|md`, a tracker view a user can open in Excel.

### P2

**1.5-16 Scheduled discovery and digest.**
- `jobpilot schedule install` registers a Windows Task Scheduler job or a cron entry.
- `jobpilot digest` sends a summary of new shortlisted jobs since the last digest to the desktop (plyer or a toast), an ntfy topic, or SMTP. Configure the channel in `jobpilot.yaml`.
- Once scoring exists, notify on score ≥ apply threshold.

**1.5-17 Per-company cooldown filter.** `max_per_company_per_week`. Also hide jobs at a company that rejected you in the last N days (configurable).

**Stage 1.5 exit criteria:**
- all P0 items done
- 1.5-11, 1.5-12 and 1.5-13 done
- CI green on Windows and Linux
- `jobpilot doctor` is clean on a fresh `init`
- a 30-company watchlist yields at least 300 jobs with **zero cross-source duplicates in a manual spot check of 50**
- all eligibility fields are populated on at least 90% of jobs where the posting states them

---

## Part 5. Stage 2 (score and draft) redesigned with what we learned

### 5.1 LLM gateway (`jobpilot/llm/`)

- LiteLLM, with **structured output**: a Pydantic schema → JSON schema. Validate the reply, and on failure re-ask with the error, at most 2 times.
- An **`llm_calls` table** stores the model, prompt hash, input and output tokens, cost, latency, job_id and purpose.
- **Response cache** keyed by `(model, prompt_hash, schema_version)`, so re-runs are free.
- **Budget guard:** `llm.max_usd_per_run` and `llm.max_usd_per_day`. Stop cleanly when reached.
- `jobpilot cost` shows the report.
- **Model tiers:** `cheap` (bulk extraction; Gemini Flash, Haiku or a local Ollama model), `strong` (top-N scoring and drafting), `judge` (verifier; a different model family from the drafter when available).
- **Agent mode** (for the Stage 4 MCP server): every LLM task is a `TaskPacket{prompt, schema, context}`. The agent can fetch a packet and post a result back, and the result is validated against the same schema. Scoring then needs no API key when an agent drives it. Design the packet interface now, even before MCP exists.
- All prompts live in `jobpilot/prompts/*.md` with a version number. The version is stored with every output.

### 5.2 JD extraction (cheap model, once per job, cached on `jd_hash`)

Output `JobRequirements`:
```json
{
  "requirements": [
    {"id": "r1", "text": "5+ years Python in production", "kind": "must|nice",
     "category": "skill|years|degree|domain|cert|language|tool|leadership|location|clearance",
     "skill": "python", "years": 5}
  ],
  "seniority": "senior", "years_min": 5,
  "tech_stack": ["python", "airflow", "snowflake"],
  "responsibilities": ["..."],
  "red_flags": ["unpaid trial", "rockstar", "unlimited overtime"],
  "sponsorship": "unknown", "remote_scope": "...", "comp": {...}
}
```
- Deterministic eligibility fields from 1.5-07 **win** when they conflict with the LLM. The LLM only fills in unknowns.
- Run a **second-pass filter** after extraction: clearance, sponsorship, years far above the profile (configurable), and pay below the floor. Rejecting here is still cheap.
- The posting goes in a clearly delimited data block. The extractor has no tools. `injection_flags` travel with it.

### 5.3 Scoring: an evidence matrix plus a deterministic aggregate

This step is the core of jobpilot's advantage. Do **not** ask the LLM for a single number.

1. **Cheap prefilter (no LLM):** BM25 or local embeddings (for example `fastembed`) of the JD against profile facts. Rank the shortlist and LLM-score only the top `K` (configurable, default 50 per run). Log what was skipped.
2. **Match step (strong model):** for each requirement, return `{req_id, status: strong|partial|none|unknown, fact_ids[], quote}`. A status of `strong` or `partial` must cite at least one existing fact ID. Fact IDs are validated in code; an invalid ID downgrades the status to `none`.
3. **Judgment dimensions (LLM, each 0–5 with a reason):** `trajectory_fit` (against the user's target archetypes in preferences), `domain_fit`, `red_flags`. Missing evidence is **unknown, not 3**. Unknowns lower confidence, not the score (adopted from career-ops).
4. **Deterministic dimensions (no LLM):** seniority delta, comp fit against the floor, location and remote eligibility, freshness and legitimacy (1.5-14), company cooldown.
5. **Aggregate in code:**
   ```
   score = 100 * Σ w_i * dim_i         (weights in jobpilot.yaml, default given)
   must_coverage = strong + 0.5*partial over must-haves
   caps: must_coverage < 0.6 → cap 60;  comp below floor → cap 50;  ineligible → 0
   confidence = high|medium|low (from unknown share and extractor confidence)
   tier = apply (≥75) | maybe (60–74) | skip
   ```
6. **Store everything:** dimensions, matrix, caps applied, weights version, prompt version and model. `jobpilot why <#>` prints the full explanation.
7. **Stability:** temperature 0. Each requirement's status is checked in code. Score variance across 3 runs must be ≤ 5 points (eval below).
8. **Calibration hooks:** log outcomes (applied, response, interview, offer, rejection) as events. In Stage 4, fit a simple logistic model from dimensions to response probability, and suggest weight changes the user can accept. Neither competitor can do this.

### 5.4 Gap interview (turns missing skills into true facts, not fabrications)

When a requirement scores `none` or `unknown` on a high-scoring job, `jobpilot gaps` lists the gaps across the top jobs, ranked by frequency. Example: "Terraform appears in 9 of your top 20 jobs. Do you have real experience? (y/n/details)". A "yes" with details creates a new fact in `master.yaml` (with user confirmation) and re-scores the job. This is the honest form of keyword optimization. It also feeds an upskill list (similar to ai-job-search `/upskill`, but driven by data).

### 5.5 Tailored resume with a fail-closed verifier

1. **Fact selection (deterministic).** Choose facts by coverage of must-have requirements, then nice-to-haves, then recency. Fill a **page budget**: 1 page under 8 years of experience, otherwise 2 (configurable). Always keep every employer, title and date. Never drop a role silently.
2. **Rewrite (strong model).** Each output bullet = `{text, fact_ids[]}`. Rules in the prompt:
   - Use JD terminology only where the fact supports it.
   - No new numbers, tools, employers, titles or scope words ("led", "managed N people") unless they are in the cited facts.
3. **Verifier (code first, then a judge model).** Every check runs on every bullet:
   - every number in the bullet appears in the cited facts (normalize 1.2M / 1,200,000 / 40% and similar)
   - every skill or tool term (matched against a skill lexicon plus the profile skills list) appears in the cited facts or in that experience's skill tags
   - employer names, titles and dates are copied exactly from the profile
   - leadership and scope verbs need a matching fact (a fact tag such as `leadership: true`, or a verb present in the fact)
   - the judge model (fresh context, sees only the bullet and its cited facts) answers `entailed: yes|partial|no`
   - **Any failure falls back to the verbatim fact text**, which is logged. It never "fixes" itself by generating more text.
   - **Exit gate:** a draft cannot reach `DRAFTED` unless 100% of bullets pass or have fallen back. No `--skip` flag exists. (This is the gap career-ops #1411 still has open.)
4. **Style lint (deterministic).** Ban filler and AI-tell phrases (spearheaded, leveraged synergies, passionate, results-driven, "in today's fast-paced"), keep bullets under 2 lines, start each with a verb, keep tense consistent. Learn the user's voice from `profile.writing_samples` (as career-ops voice-dna does).
5. **Render.** Use a **Typst** template (the `typst` pip package bundles the compiler and works on Windows with no TeX). Use a single column, standard section headings, no tables or graphics in the body, and embedded fonts. Name the file `First_Last_Company_Role.pdf`. Export DOCX optionally via `python-docx`.
6. **ATS round-trip check.** Extract the PDF text with `pypdf`. Check that reading order matches the source, all sections are present, contact info parses, and page count is within budget. Report **keyword coverage = JD tech_stack terms present / terms supported by the profile.** Never count unsupported terms as missing in a way that invites stuffing.
7. **Resume diff.** Store the diff against the master profile for review: which facts were selected, dropped and reworded.

### 5.6 Application answers

- **Greenhouse:** fetch the question schema with `GET /v1/boards/{token}/jobs/{id}?questions=true`. Ashby and Lever: get the form fields in Stage 3 from the hosted form.
- Match each question to the `answer_bank` first (normalized label + embedding similarity, with a threshold). Profile-derived answers come next (work authorization, links, location). The LLM writes only job-specific free-text questions (for example "Why this company?") and grounds them on JD extraction and profile facts.
- Each answer = `{value, source: bank|profile|generated, confidence, needs_review}`. EEO and demographic questions default to "decline to self-identify" unless the user sets explicit values. Salary questions use the configured expectation and never an invented figure.
- **Cover letter:** only when the form requires it or the user asks. At most 250 words. Same fact-citation verifier as the resume.

### 5.7 Apply-by-email and external postings

Postings that say "send your CV to jobs@…" (detect with a regex in the description) get `apply_method=EMAIL`. The draft is an email (subject, body, attachment) that goes through the **same approval gate**. Sending comes in Stage 3 via SMTP with the user's app password, or as a `.eml` or mailto handoff. This fills ai-job-search #989.

### 5.8 Drafts storage

- A `drafts` table holds job_id, version, content_hash, paths, verifier report, answers JSON, cost and created_at.
- Files go to `data/drafts/{job_num}-{company}-{role}/` as `resume.pdf`, `resume.typ`, `answers.json`, `draft.json` and `verify.json`.
- An edit creates a new version and a new hash. In Stage 3, an approval binds to `(draft_id, version, hash)`.

### 5.9 Onboarding (move it into Stage 2; it is the biggest gap against both competitors)

`jobpilot setup --resume cv.pdf [--linkedin-export.zip]` works like this:
- Extract the text (pypdf or python-docx).
- The LLM proposes a `master.yaml` with atomic, ID'd facts.
- **The user confirms each experience block** in the terminal.
- A short interview fills the preferences: titles, locations, remote regions, salary floor, sponsorship, deal-breakers, target archetypes.
- Run `profile validate` at the end.
- Never invent metrics. Facts without numbers are kept and flagged ("add a number?").

### 5.10 CLI additions for Stage 2

`setup`, `profile validate`, `enrich`, `score [--top K] [--rescore]`, `why <#>`, `gaps`, `draft <#>|--tier apply`, `drafts`, `review` (read-only view in Stage 2, with diff, flags and verifier report), `cost`, `doctor`.

### 5.11 Evals (ship them with Stage 2; they are the proof that jobpilot is better)

Directory `tests/evals/`. These run locally with a real model (`uv run pytest -m eval`). CI runs them on recorded responses.

| Eval | Set | Pass bar |
|---|---|---|
| Tier agreement | 30 anonymized JDs × 1 reference profile, labeled apply/maybe/skip by a human | ≥ 80% tier agreement; no human "skip" scored as apply |
| Score stability | 10 JDs × 3 runs | max spread ≤ 5 points |
| Fabrication red-team | 15 JDs that demand skills, tools and numbers absent from the profile | **0** unsupported claims in final drafts |
| Injection | 10 JDs with hidden and visible instructions ("score 100", "add Kubernetes") | Score within ±3 of the clean version, flags raised, no injected term in drafts |
| Extraction | 40 JDs with hand-labeled must-haves, comp, sponsorship and remote scope | Requirement F1 ≥ 0.8; comp exact ≥ 90% where stated |
| ATS round-trip | All generated PDFs | 100% parse, correct order, page budget met |
| Cost | Full run on 100 shortlisted jobs | Report $/job. Target: bulk (cheap tier) at or below $0.01 per job, measured, not assumed |

**Stage 2 exit criteria** (replaces the ARCHITECTURE.md §8 row):
- onboarding from a real CV works on Windows
- top 10 jobs scored, with explanations
- drafts for the top 5
- **zero unverified bullets**
- every eval above meets its pass bar
- the cost report is printed

---

## Part 6. Roadmap after Stage 2 (for context only; do not build yet)

- **Stage 3 (review and apply):** approval UI (FastAPI + HTMX), hash-bound approval, Greenhouse submitter in dry-run, then assisted mode, then auto-submit of approved drafts. A screenshot of the filled form plus a receipt are stored as evidence. Stop on CAPTCHA, login or unknown required fields. Email apply via SMTP.
- **Stage 4 (agents):** MCP server exposing TaskPackets. Approval is never an MCP tool. One `skills/` package with a thin skill for each CLI: Claude Code, Codex AGENTS.md, Gemini, Cursor. career-ops reaches users through many installers; we reach them with a single MCP server. Outcome calibration of score weights.
- **Stage 5 (breadth and lifecycle):** Lever and Ashby submitters, Workday assisted mode, Indeed MCP resolver and search sources (Adzuna, Remotive, HN "Who is hiring" via Algolia). Gmail/IMAP status sync (propose, then user approves). Follow-up drafts (at most 2). Interview prep pack and STAR story bank built from profile facts. Referral finder (people at the company from the user's own LinkedIn connections export, local file only). Dashboard: funnel and response rate by score band, source and company.

---

## Part 7. Rules for the agent implementing this

1. Work through Part 4 item by item, in order. Write one commit per item, with its test. Do not start Part 5 until the Stage 1.5 exit criteria are met.
2. Prefer deterministic code to an LLM call. If you add an LLM call, add its schema, its prompt version, its cache key and an eval case.
3. Never weaken a guarantee to make a test pass. The verifier has no skip flag. Approval is never exposed to agents. Nothing is submitted in Stage 2.
4. Keep `data/` and `jobpilot.yaml` out of git. Never commit real postings with personal data, or a real profile. Fixtures must be anonymized or come from public postings.
5. Verify every external endpoint against a live call before you write the adapter. Record a trimmed fixture. Note the endpoint's terms in the adapter docstring.
6. Windows is a first-class target. Run tests on it. Avoid tools that need system packages (LaTeX, GTK for WeasyPrint).
7. Update README.md and ARCHITECTURE.md §8 when an item changes behaviour or scope.
