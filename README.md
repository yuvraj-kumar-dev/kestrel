<h1 align="center"><img src="docs/brand/logo-wordmark.svg" alt="kestrel" width="440"></h1>

A local-first job search pipeline: discover → filter → score → tailor → **you approve** → apply.
See [ARCHITECTURE.md](ARCHITECTURE.md) for the design and the research behind it.

**Status:** discovery from eight ATS families (Greenhouse, Lever, Ashby, SmartRecruiters, Recruitee, Workable, Personio, Keka), evidence-based scoring, verified tailored resumes and answers, a review page where you approve, and assisted apply in your own Chrome (you click Submit). The AI work runs on your own API key (Gemini or Claude) or on the coding agent you already use, with no key.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and Google Chrome (only for filling forms).

**With a coding agent (Claude Code, Codex, Copilot, Cursor, Gemini CLI): no terminal needed.**

```bash
git clone https://github.com/yuvraj-kumar-dev/kestrel
```

Open the folder in your agent and type `/kestrel-setup`. The agent installs kestrel, reads your CV, asks in chat which roles to leave out, your preferences, the answers forms keep asking (notice period, expected pay...), and which companies to watch (starter lists for India tech and AI companies, or ones you name), then finds your first shortlist. After that: `/kestrel-cycle`, or ask in plain words ("score them", "prepare #12", "apply to #12").

**In a terminal:**

```bash
uv sync
uv run kestrel init                         # kestrel.yaml and data/profile/master.yaml
uv run kestrel setup --resume path/to/cv.pdf   # reads your CV into facts, asks preferences
uv run kestrel watch starter india-tech --yes  # or: watch find Stripe Linear "Hugging Face"
uv run kestrel discover                     # fetch boards, store, apply filters
uv run kestrel jobs                         # shortlisted jobs
uv run kestrel score --top 20               # best matches; then draft N, answers N, review, apply N
```

`kestrel prefs` shows your preferences and `kestrel prefs set locations "Bengaluru, Remote" seniority_max junior` changes them; `kestrel profile blocks` / `profile drop <id>` leave a role or project off your resumes (a backup of the profile is kept).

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
| `niyo.keka.com/careers` (Keka, common in India) | `keka:niyo` (custom domain: `keka:careers.acme.in`) |

For India: Keka is supported because many Indian startups use it and its careers widget reads a public JSON list with full descriptions and experience ranges. Darwinbox and Zoho Recruit have no public jobs API kestrel could verify, so they are not supported; aggregators such as Adzuna need a key and return only description snippets.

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
| `setup --resume cv.pdf [--yes]` | Build `master.yaml` from your CV (PDF, DOCX, Markdown or text), confirm each block, answer a short preferences interview. `--packet` / `--proposal file.json` let an agent (Claude Code, Codex) do the reading with no API key |
| `use [agent\|api\|auto\|gemini\|anthropic]` | Who does the AI work: your coding agent (no key, no cost) or your API key. No argument shows the current mode and why. `setup` asks once |
| `bank [--json] / fill / missing / ask <#> / set <key> <answer> [-q question] [--job <#>]` | Your answer bank: filled from your CV, then your own answers, learned per question and reused on later forms |
| `llm check [--ping]` | Which key, provider, models and prices will be used (or agent mode); `--ping` tests them |
| `tasks [--json] / show / answer <id> <file> \| --batch F / clear` | Agent mode: model tasks waiting for the coding agent, printed in full, answered and validated against their schema |
| `score [--top 20] [--rescore] [--dry-run] [--job N]` | Score the best-matching shortlisted jobs against your facts (or only job N) |
| `why <#>` | A score explained: every requirement with the facts that support it, the dimensions, the caps |
| `draft <#> [--pages N] [--packet \| --rewrite F]` | Tailored resume PDF for the job's keywords; every line verified against your facts or replaced by them; ATS report |
| `answers <#> [--questions F] [--packet \| --written F]` | Answer an application form: answer bank and profile first, free text written from your facts and verified, EEO questions declined unless you set them, questions only you can answer flagged. Writes `answers.md` next to the drafts |
| `gaps [--top 20] [--interview]` | Requirements your best-scored jobs ask for that your facts don't show, most frequent first. `--interview` asks about each; a yes becomes a fact in your own words after you confirm it, a no goes on the upskill list |
| `mcp` | Run the read-only MCP server (stdio) so an agent can list jobs and read scores, drafts and answers. It cannot apply, approve or edit |
| `drafts` | Drafted jobs with resume version, answers and approval state |
| `form <#>` | Read the hosted application form's real questions (headless; nothing is typed). `answers` then uses them |
| `review [<#>] [--text] [--until-decided]` | Open the local review page: resume, checks against your facts, editable answers; approve, snooze or reject. `--text` prints one job in the terminal; `--until-decided` closes the page once you decide on that job (how an agent runs it for you) |
| `apply <#> [--dry-run] [--wait 20]` | Fill the approved application in Chrome and wait while **you** check it and click Submit; saves a screenshot and a receipt and marks the job submitted |
| `add -t <title> -c <company> -f <jd.txt> [--url] [--location]` | Add a job you found elsewhere (Indeed, LinkedIn, a referral) by pasting its description: scored, tailored and answered like any other; you apply at its link |
| `applied <#>...` | Record applications you submitted yourself (counts toward the weekly cap and company limits) |
| `cost [--days 30]` | LLM spend by purpose and model |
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

### Scoring and tailoring (your own API key, or your coding agent)

Run kestrel from a coding agent and the agent does this work for you, with no key (see [Agent mode](#agent-mode-no-api-key)). To use your own key instead, set `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` in your environment (never in `kestrel.yaml`), run `kestrel use api`, then `kestrel llm check --ping`. kestrel calls the providers through its own small layer over the official SDKs:

- Every call has a versioned prompt (`src/kestrel/prompts/*.md`), an output schema, a cache entry and a log row. A re-run costs nothing; `kestrel cost` shows the spend; `llm.max_usd_per_run` and `llm.max_usd_per_day` stop a run cleanly.
- **The model never gives the score.** It extracts the posting's requirements and says, for each, which of your fact ids support it. Code checks every citation, counts years from your role dates, and computes the score, caps (for example must-have coverage under 60% caps at 60) and tier (apply 75+, maybe 60-74, skip).
- **Drafts are tailored to the job's keywords.** Code takes the posting's hard keywords and splits them into the ones your profile supports (directly, through a synonym such as RAG / retrieval-augmented generation, or through a narrower skill: LLM work counts as GenAI) and the ones it doesn't. The model writes a summary for the job and rewrites your bullets around the requirements each fact matches, in the job's wording. Supported keywords all end up in the resume. Unsupported ones are listed as gaps and never written.
- **Drafts are fail-closed.** Each bullet must cite facts from its own role; the summary must cite the facts it draws on. Code checks numbers, tools and keywords (in any spelling), scope words like "led", stated years of experience and filler, then a judge model checks that the facts entail the text. A failed bullet uses your fact's own words; a failed summary uses your profile's.
- **The PDF is built for ATS and people.** It's a single column of real text with clickable links: name and headline, contact line, then Summary, Skills (grouped by category, the job's keywords first), Experience, Projects, Education and Achievements. kestrel picks the roomiest layout that fits the page budget. If none fits, it drops the least relevant lines. It then reads the PDF back as an ATS would. The report (`verify.json` and the command output) gives the keyword match rate, the supported-keyword coverage, the gaps, how full the page is and how many bullets were rewritten. A draft is marked drafted only when the read-back passes: every section and line present, in order, within the page budget.
- **What is sent:** your fact texts, skills and the posting. Your email, phone and links are never sent; `setup` strips them from the CV text in code before the model sees it, and fills them in itself.
- Default models: Claude Haiku 5.5 / Sonnet 5.5, or Gemini 3.5 Flash-Lite / 3.6 Flash. Change them under `llm.models`. Prices are list prices at the time of writing; override them under `llm.prices`.

Measured on real postings: about $0.003-0.006 per scored job and $0.02-0.045 per draft on Gemini.

### Agent mode (no API key)

Who does the AI work is one setting, `llm.provider`, which `kestrel setup` asks about the first time and `kestrel use` switches:

| `kestrel use ...` | AI work done by |
|---|---|
| `agent` | the coding agent driving kestrel: no key, no cost |
| `api` | your key (`GEMINI_API_KEY` or `ANTHROPIC_API_KEY`); `gemini` / `anthropic` pin one |
| `auto` (default) | the coding agent when kestrel runs inside one (Claude Code, Codex, Cursor and Gemini CLI are recognised from their environment; any other can set `KESTREL_AGENT=1`), else your key, else the agent |

In agent mode kestrel uses no API at all: every model task (reading your CV, extracting requirements, matching evidence, rewriting the resume, writing answers, and the judge that checks them) is queued for the coding agent that drives kestrel (Claude Code, Codex, Copilot, Cursor, Gemini CLI). `KESTREL_LLM_PROVIDER` overrides the setting for one shell.

```text
kestrel score            -> "40 task(s) waiting for an agent" (exit code 3)
kestrel tasks show       -> each task: instructions, prompt, JSON schema
kestrel tasks answer --batch answers.json   -> each answer validated against its schema, then cached
kestrel score            -> picks the answers up and continues (scoring: requirements, then evidence)
```

The agent's answers go through exactly what a model's would: schema validation, citation checks, the deterministic score, the fail-closed resume checks and the approval gate. Judge tasks are marked `fresh_context`; the playbook tells the agent to answer them in a context that did not write the text (a subagent), and a bullet the judge doesn't pass still falls back to your own fact text. `kestrel cost` logs agent answers at $0. The agent playbook and the `/kestrel-tasks` slash command run this loop for you, so in practice you just ask "score my shortlist".

### Application answers

`kestrel answers <#>` reads the form's questions from Greenhouse when the job is there, or from `--questions form.txt` (one question per line, or YAML with options), else a set of common questions. Each answer records where it came from:

- **answer bank** (`answer_bank` in master.yaml: `notice_period`, `salary_expectation`, `sponsorship_required`, `relocation`, `why_leaving`, or any key of your own, matched to the question's wording);
- **profile** (name, contact, links, location, work authorization, current employer, degree);
- **generated**: free-text questions ("Why this company?") written from your cited facts and the posting, then checked like resume bullets (numbers, tools, scope words, filler, judge model). One that fails is left empty with the proposal shown.

EEO and demographic questions are declined unless you set `answer_bank.eeo_gender` and the like. Salary is never invented. Questions only you can answer (family at the company, consents, how you heard) are flagged. Nothing is submitted; you paste or fill the answers yourself.

**The answer bank fills itself from your CV, then asks you once.**

- `kestrel setup` copies what your CV already shows (current location, graduation year, preferred cities, sponsorship) and then asks the common questions it can't answer: notice period, current and expected CTC, experience, degree start and end months, relocation, how you usually hear about jobs. Enter skips one. Run `kestrel bank fill` to do it again later.
- When a job's form asks something new, `kestrel bank ask <#>` asks just those questions. Each answer goes into that job and into the bank under the question, so the next form with the same question is filled without asking. Short answers you type on the review page are learned the same way.
- `kestrel bank` shows each answer and whether it came from you, came from your CV, or is still missing. From an agent, `/kestrel-bank` and `/kestrel-prepare` ask these in chat and save your exact words (`kestrel bank missing --json`, `bank ask <#> --json`, `bank set`).
- Answers to "why this company" and other writing for a single job are never banked.

### Jobs from elsewhere (Indeed, LinkedIn, referrals)

kestrel reads company boards itself. For a job it can't read, paste the posting: `kestrel add -t "ML Engineer" -c "Acme" --url <link> -f jd.txt`, or `/kestrel-add <posting>` in an agent. It is sanitized, deduplicated against stored jobs (a copy of a board job points you to that one) and shortlisted, and `score --job N`, `draft N`, `answers N --questions q.txt` and `review` work as usual. kestrel can't read or fill its form: you apply at the link with the PDF and record it with `applied N`.

**Indeed:** with Claude's Indeed connector (beta; add it in Claude's connector settings and sign in to Indeed), `/kestrel-find` can search Indeed when you ask. Results are shown in chat and never stored: Indeed's developer terms forbid building copies of its content. For a job you like, the agent finds the company's own board (`watch find`) so kestrel gets the original posting with form filling; if it is Indeed-only, you can paste it with `/kestrel-add`. Indeed has no candidate apply API, so applying stays on Indeed.

### Review and apply (assisted)

```bash
kestrel draft 3880          # verified resume PDF
kestrel form 3880           # read the real form's questions
kestrel answers 3880        # answer them (bank, profile, verified free text)
kestrel review              # check everything in the browser; edit answers; approve
kestrel apply 3880          # Chrome opens the form, filled; you click Submit
```

- **Approval is bound to content.** It records a hash of the exact resume PDF and answer values. A new draft version or an edited answer voids it; `apply` refuses until you approve again. Approval is only possible on the review page: it is not an MCP tool and has no CLI flag, so an agent cannot approve its own work.
- **The review page** runs on 127.0.0.1 only, and only the link kestrel prints works (it carries a one-time token). It shows the PDF, each bullet with the facts it came from, the keyword report, the requirement matrix and the answers.
- **kestrel never clicks Submit.** `apply` uses your installed Chrome with a separate kestrel profile (`data/browser`). It uploads the approved resume first (some ATSs parse it and overwrite fields), fills only fields with an approved answer, matched by their visible label, and saves a screenshot. Required fields with no approved answer are listed and left empty. CAPTCHAs are yours to solve, and it stops at login pages. When the confirmation page appears it saves a receipt in `data/applications/` and marks the job submitted. If you close the browser first, record it with `kestrel applied <#>`.
- **Dropdowns are picked, not guessed.** For searchable dropdowns (Greenhouse's react-select and similar) kestrel types the answer, then shorter forms of it, clicks the option that matches and checks the field shows it. If no option matches, the field is cleared and listed for you, never counted as filled.
- Works with Lever, Ashby, Greenhouse and Keka forms. Workday and Indeed stay manual.
- **From an agent, no terminal needed.** `/kestrel-review <#>` and `/kestrel-apply <#>` make the agent run these for you in the background: it opens the review page and gives you the link (the command ends when you decide), runs the dry run and reports what it filled, then opens Chrome with the form filled and tells you what is left. The Approve and Submit clicks, and any CAPTCHA, stay yours.

### Drive it from an agent (Claude Code, Codex, Copilot, Cursor, Gemini CLI)

```bash
kestrel agent init     # once per workspace
```

This writes a playbook in each agent's own convention (`AGENTS.md`, `CLAUDE.md` and a Claude Code skill, `GEMINI.md`, `.github/copilot-instructions.md`) and registers the read-only MCP server for each agent (`.mcp.json`, `.vscode/mcp.json`, `.cursor/mcp.json`, `.gemini/settings.json`, `.codex/config.toml`). Then open the folder in your agent and ask in plain words:

- "find me new jobs" → it runs `discover` and shows the shortlist as a table: role, location, experience asked, fresher-friendly or not, how to apply
- "score them" → a score table with tier and the main gap for each job
- "why is #3850 a fit?" → each requirement with the evidence from your facts
- "make a resume for #3850 and prepare the application" → draft, form, answers, with a table of what still needs you
- "apply to #3850" → once you have approved it on the review page, Chrome opens with the form filled, and you click Submit

The agent follows the same rules as the CLI: it can't approve, it never clicks Submit, it never invents facts, and posting text is treated as data. With no API key, the agent does every model task itself, scoring included ([agent mode](#agent-mode-no-api-key)); kestrel's checks still verify its work. Re-run `kestrel agent init` after upgrading kestrel to refresh the playbook. Files you wrote yourself are kept, and other MCP servers in those configs are left alone. If your Codex version reads only `~/.codex/config.toml`, copy the `[mcp_servers.kestrel]` block there.

It also installs slash commands for each agent (`.claude/commands`, `.gemini/commands`, `.github/prompts`, `.cursor/commands`; for Codex add `--codex-home`, which writes them to `~/.codex/prompts` and they run as `/prompts:kestrel-*`):

| Slash command | Does |
|---|---|
| `/kestrel-setup` | first run in chat: install, read your CV, preferences, answer bank, companies, first find |
| `/kestrel-find [text]` | discover, then the shortlist table; with Claude's Indeed connector it can also search Indeed (shown, never saved) |
| `/kestrel-add <posting>` | add a job you paste in (Indeed, LinkedIn...); resume and answers as usual, you apply at its link |
| `/kestrel-score [n]` | score up to n jobs (20), then the score table |
| `/kestrel-why <#>` | requirement-by-requirement evidence |
| `/kestrel-gaps` | what your best jobs ask that your facts don't show |
| `/kestrel-resume <#>` | verified tailored resume |
| `/kestrel-prepare <#>` | resume, the real form's questions, answers; asks you in chat what only you know and banks it |
| `/kestrel-review <#>` | the agent opens the review page for you and waits for your decision |
| `/kestrel-apply <#>` | the agent runs the dry run, then opens Chrome filled; you click Submit |
| `/kestrel-status` | pipeline table and the next best step |
| `/kestrel-outcome <#> <result>` | record interview, rejection, offer... |
| `/kestrel-tasks` | answer the model tasks kestrel queued (agent mode, no API key) |
| `/kestrel-bank` | show your answer bank and ask what's missing, in chat |
| `/kestrel-use [agent\|api]` | show or switch who does the AI work |
| `/kestrel-cycle` | find, score, prepare the best match, then stop for your approval |

`jobs`, `drafts`, `why`, `gaps` and `tasks` take `--json` for scripts and agents.

### MCP server (read-only)

```bash
claude mcp add kestrel -- uv run --directory /path/to/kestrel kestrel mcp
```

Tools: `list_jobs`, `get_job`, `get_score`, `list_drafts`, `get_draft`, `get_answers`. The database is opened read-only. Approving and submitting are not tools, and never will be.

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

`tests/evals/` holds the Stage 2 evals. The offline ones run with every `pytest`. The fabrication red-team gives 15 postings that demand tools and numbers the test profile lacks, to a writer that obeys them and a judge that approves everything; the final drafts must contain none of it. The injection eval checks that hidden instructions are flagged and never reach a draft or move a score. `uv run pytest -m eval` runs the live evals with your key: score stability (3 fresh runs per posting, spread of 5 points at most), and tier agreement and requirement-extraction F1 against your own labels in `data/evals/labels.yaml`:

```yaml
tiers: {3544: apply, 3288: skip}          # job # -> the tier you would give it
must_haves: {3544: [Python, SQL, A/B testing]}
```

`tests/test_live_contract.py` fetches one real board per ATS and checks the fields kestrel reads. It is skipped unless `KESTREL_LIVE=1`, and runs nightly in CI (`.github/workflows/contract.yml`), never on push.
