# Job Apply Tool: Architecture (v0.1 draft)

Working name: **kestrel**. A local-first tool that turns a profile and resume into ranked jobs, tailored drafts, and approved submissions. You can drive it from any agent (Claude Code, Codex, Gemini CLI) or run it on its own with your own LLM key.

---

## 1. What the research found (read this first)

The brief assumes job portals let candidates apply through an MCP server or a one-time API token. **That is mostly not true.**

| Platform | Read jobs (candidate side) | Submit application via API (candidate side) |
|---|---|---|
| Greenhouse | Public, no auth (`boards-api.greenhouse.io/v1/boards/{token}/jobs?questions=true`) | **No.** The POST needs the *employer's* Job Board API key |
| Lever | Public (`api.lever.co/v0/postings/{company}?mode=json`) | **No.** The apply endpoint needs the employer's key |
| Ashby | Public (`api.ashbyhq.com/posting-api/job-board/{org}`) | **No.** `applicationForm.submit` needs an employer key with `candidatesWrite` |
| SmartRecruiters / Workable / Recruitee | Public posting APIs | No |
| Workday | No public API; each tenant has its own site | No. Each tenant needs its own candidate account |
| Indeed (official MCP, beta) | `search_jobs`, `get_job_details` | **No.** Returns apply URLs only |
| LinkedIn / Glassdoor | No sanctioned API | No. Automation breaks their ToS |

**What this means for the design:**
- **Discovery** can be clean and reliable: public ATS JSON APIs plus the Indeed MCP and aggregator APIs.
- **Submission** has to happen through the **hosted application form** (`job-boards.greenhouse.io/...`, `jobs.lever.co/.../apply`, `jobs.ashbyhq.com/.../application`). Playwright fills it and submits it only after you approve. career-ops works the same way. These forms are standardized for each ATS, so one adapter covers thousands of companies.
- The Greenhouse and Ashby APIs return the **exact question schema** for each job. We can draft every answer before opening a browser, so the form step is mechanical.
- Workday is **assisted only**: we fill what we can, then hand it to you. It is not reliable enough to automate end to end.
- Hard rules: no CAPTCHA solving, no LinkedIn or Glassdoor automation, no fabricated experience.

### Indeed

Indeed is included for **search, scoring and tailoring**. Applying depends on the job type:

| Indeed job type | How we apply |
|---|---|
| Company-site apply: the link leads to Greenhouse, Lever, Ashby or Workday | Follow the link to the real application form, then apply through that submitter (fully automated, or assisted for Workday) |
| Indeed Apply: the application stays on indeed.com | **Assisted only.** We prepare the resume and answers and open the page; you click submit. We never automate indeed.com (ToS, bot detection, and the risk to your account) |

Once the Indeed source is built, measure the split between the two types on real search results.

---

## 2. Design principles

1. **Local-first.** Profile, resumes, and the database stay on your machine. Keys live in the OS keychain or `.env`.
2. **One core, two front doors.** The same engine runs as a **CLI** (standalone, uses your LLM key) and as an **MCP server** (any agent drives it, with the agent's own model doing the reasoning).
3. **Nothing is submitted without an approval bound to the exact draft.** If the draft changes after approval, the approval is void.
4. **Truth-bounded tailoring.** Tailored resumes are rewritten *only* from facts in the master profile. Every bullet traces to a source fact.
5. **Adapters everywhere.** Job sources, submitters, and LLM providers are plugins behind small interfaces.

---

## 3. System overview

```
             +-------------------------------------------------------+
  Agents --> |  MCP server (stdio/http)    |   CLI / local review UI  | <-- You
 (Claude     +-------------------------------------------------------+
  Code,      |                     Core engine                        |
  Codex,     |  setup -> discover -> filter -> score -> draft ->      |
  Gemini)    |  review -> apply -> track      (pipeline state machine)|
             +-----------+--------------+--------------+--------------+
             | Sources   | LLM gateway  | Submitters   | Storage      |
             | greenhouse| LiteLLM:     | greenhouse   | SQLite       |
             | lever     | claude,      | lever        | ./data/      |
             | ashby     | gemini,      | ashby        |  profile/    |
             | indeed-mcp| openai,      | workday*     |  drafts/     |
             | adzuna... | ollama       | email        |  evidence/   |
             +-----------+--------------+--------------+--------------+
                                              * assisted mode
```

**Stack:** Python 3.12, Pydantic models, Typer CLI, official `mcp` Python SDK, LiteLLM, Playwright, SQLite (SQLModel), WeasyPrint or Typst for resume PDFs, and a small local web UI (FastAPI + HTMX) for review.

---

## 4. Pipeline stages

### 4.1 Setup (one time, editable)
- **Input:** resume (PDF/DOCX), optional LinkedIn export, and a short interview (goals, locations, salary floor, visa, remote preference, deal-breakers).
- **Output:** `profile/master.yaml`, the single source of truth:
  - `identity` (name, contact, links, work authorization)
  - `experience[]`, each with `facts[]` (atomic, quantified, with IDs such as `exp2.f4`)
  - `skills` (with evidence references), `education`, `certs`
  - `preferences` (titles, seniority, locations, comp floor, company blocklist)
  - `answer_bank` (reusable answers: why-leaving, notice period, sponsorship, EEO choices, salary expectation)
- An LLM extracts it; **you confirm it**. Everything downstream depends on this file being right.

### 4.2 Discover
- `Source` interface: `search(query) -> [JobPosting]` and `get(job_ref) -> JobPosting`.
- Two modes:
  - **Company watchlist:** poll the Greenhouse, Lever, and Ashby boards of target companies. This is the highest-quality signal and has no auth.
  - **Search:** Indeed MCP, Adzuna, JSearch, Remotive, and similar.
- When a search hit's apply URL points at a supported ATS, it is **resolved to its canonical ATS posting**. That makes it applicable by us.
- Normalize into one `JobPosting` schema. Dedupe on a hash of (company, title, location) plus the canonical URL.
- **Incremental** (STAGE1_REVIEW §7a):
  - Boards are fetched conditionally (ETag → 304). Each job has a change key, so unchanged jobs are only touched.
  - Descriptions are rendered lazily: a job failing the cheap filters is stored as a light row and hydrated only if it is shortlisted later.
  - Each board is written in its own transaction as it arrives (WAL mode, so readers are never blocked).

### 4.3 Filter (deterministic, no LLM, cheap)
Hard rules from preferences: location and remote, visa, posted within N days, blocklist, already applied, seniority keywords. This cuts LLM cost by about 70–90%.

### 4.4 Score (LLM, structured output)
A rubric returns JSON and must cite evidence:
```json
{ "score": 0-100, "tier": "apply|maybe|skip",
  "dimensions": {"skills": 0-5, "seniority": 0-5, "domain": 0-5, "comp": 0-5, "location": 0-5},
  "must_have_gaps": ["..."], "matched_facts": ["exp2.f4", "..."], "rationale": "..." }
```
A cheap model handles bulk scoring. A stronger model re-scores the top N. The rubric weights can be configured.

### 4.5 Draft (for each job in the `apply` tier)
- **Tailored resume:** select and reorder facts from `master.yaml`, then rephrase them toward the JD. A **verifier pass** rejects any bullet whose claim is not backed by its cited fact ID. Render to PDF from a template.
- **Questions:** pull the job's real question schema from the ATS API or by scraping the form. Answer from `answer_bank` first and use the LLM only for job-specific questions. Flag low-confidence answers for review.
- **Cover letter:** only when the form asks for one.
- Output: `drafts/{job_id}/` containing `resume.pdf`, `answers.json`, `draft.json`, and a content hash.

### 4.6 Review (human gate)
- The local UI (or `kestrel review` in the terminal) shows a queue: job, score, gaps, a resume diff against master, answers, and flagged items.
- Actions: **approve**, **edit** (resets the hash, so re-approval is needed), **reject**, or **snooze**.
- An approval is stored as `(draft_id, content_hash, timestamp)`.

### 4.7 Apply
- `Submitter` interface: `prefill(draft) -> FilledForm`, then `submit(filled) -> Receipt`.
- Flow for each job: open the hosted form in Playwright (a persistent profile, visible by default) → map fields to the draft → upload the resume → **screenshot the filled form** → check that the approval hash still matches → submit → capture the confirmation page or email as a receipt.
- **Stop and hand off to you** on a CAPTCHA, a required login, an unknown required field, or a validation error. Never guess.
- Throttling: random delays, per-domain rate limits, and a daily cap.
- Modes: `--dry-run` (fill without submitting), `assisted` (fill, then you click submit), and `auto` (submit approved drafts).

### 4.8 Track
Each application moves through `discovered → scored → drafted → approved → submitted → responded/rejected/interview`. A Gmail or IMAP watcher (optional, later) detects ATS confirmation and rejection emails and updates status.

---

## 5. Agent integration (MCP tools)

Running `kestrel mcp` exposes these tools:

| Tool | Purpose |
|---|---|
| `profile_get` / `profile_update` | Read or patch the master profile |
| `jobs_discover` | Run sources with a query or the watchlist |
| `jobs_list` | Filter by stage, tier, or score |
| `job_score` | Score one job, or save a score the agent computed |
| `draft_create` / `draft_get` / `draft_update` | Build and edit drafts |
| `review_queue` | List drafts that await approval |
| `apply_submit` | Submit **only** approved drafts whose hash matches; refuses otherwise |
| `applications_status` | Tracker view |

When an agent drives the tool, scoring and drafting can use **the agent's own model**: the tool returns the prompt and context, and the agent writes the result back. Then you don't need a separate API key. In standalone CLI mode, LiteLLM calls the provider you configured. Approval is **never** exposed as an MCP tool. It happens only in the CLI or UI, so an agent cannot approve its own drafts.

Ship a `skills/` folder (a Claude Code skill and Codex `AGENTS.md` instructions) that teaches agents the workflow.

---

## 6. Configuration

```yaml
# kestrel.yaml
llm:
  default: gemini/gemini-2.5-flash      # bulk scoring
  strong:  anthropic/claude-sonnet-5-5  # top-N rescoring and drafting
sources:
  watchlist: [greenhouse:stripe, lever:netflix, ashby:openai]
  indeed_mcp: true
  adzuna: { app_id: env:ADZUNA_ID, key: env:ADZUNA_KEY }
apply:
  mode: assisted        # dry-run | assisted | auto
  daily_cap: 15
  headless: false
scoring:
  apply_threshold: 75
  maybe_threshold: 60
```

---

## 7. Repository layout

```
kestrel/
  core/        models.py, pipeline.py, store.py, approval.py
  setup/       resume_parser.py, interview.py
  sources/     base.py, greenhouse.py, lever.py, ashby.py, indeed_mcp.py, adzuna.py, resolver.py
  scoring/     filters.py, rubric.py, prompts/
  drafting/    tailor.py, verifier.py, answers.py, render/ (templates)
  submit/      base.py, greenhouse.py, lever.py, ashby.py, workday_assisted.py, email.py
  llm/         gateway.py (LiteLLM wrapper)
  interfaces/  cli.py, mcp_server.py, web/ (review UI)
skills/        claude-code/SKILL.md, codex/AGENTS.md
data/          (gitignored) profile/, drafts/, evidence/, kestrel.db
```

---

## 8. Build phases

| Phase | Scope | Exit test |
|---|---|---|
| **1. Core + discovery** ✅ | Models, SQLite, Greenhouse, Lever, and Ashby sources, filters, CLI | Returns 200+ normalized jobs from a 20-company watchlist |
| **1.5 Harden** ✅ | See [docs/STAGE2_READINESS.md](docs/STAGE2_READINESS.md) Part 4. P0 done: migrations and event history, liveness, reposts, strict preferences, profile validation, deterministic eligibility parsing, role dedupe, sanitizer, HTTP retries and board health | P0 ✅. 1.5-11 company resolver ✅, 1.5-12 SmartRecruiters/Recruitee/Workable/Personio ✅ (+ Keka for India), 1.5-13 apply-URL resolver ✅, CI green on Windows and Linux ✅ (exit criteria met). P1: 1.5-14 ghost-job signals ✅, 1.5-15 doctor and export ✅. P2: 1.5-16 schedule and digest ✅, 1.5-17 company cooldown ✅. **Stage 1.5 complete** |
| **1.6 Patch** ✅ | [docs/STAGE1_REVIEW.md](docs/STAGE1_REVIEW.md) §6 and §7a: eligibility bugs B1-B12, legitimacy calibration (D1), no age cut by default (D3), discovery performance (PF1-PF5), nightly live contract tests (D5) | B1-B12, D1, D3 ✅ (13.5% medium/low legitimacy on the 15-board check). PF1-PF5 ✅: first run 30 s (was 78), DB 9.6 MB (was 108), unchanged run ~3 s in-process, the same decisions as a full re-fetch (0 stage or link differences on 4,574 jobs). D5 ✅ |
| **2. Score + draft** (in progress) | Redesigned in STAGE2_READINESS.md Part 5: evidence-matrix scoring with a deterministic aggregate, fail-closed verifier, onboarding from a CV, evals | Thin slice (STAGE1_REVIEW §8.1) ✅: own LLM layer (Claude + Gemini SDKs, schema, re-ask, cache, cost log, budget), `setup --resume` with contact details kept local and facts grounded in the CV, `score` / `why`, `draft` with a fail-closed verifier and Typst PDF, `cost`. Drafter v2 ✅: job keywords with synonyms and broader terms (`keywords.py`), a verified per-job summary, keyword-led rewrites, grouped skills in the job's wording, a template with clickable links and fitted density, an ATS report (match rate, coverage, gaps, fill, tailoring). Agent mode (`--packet` / `--rewrite`) ✅. Application answers (5.6) ✅: Greenhouse question schema or a questions file; answer bank, then profile, then verified free text; EEO declines by default; salary never invented; user-only questions flagged. Gap interview (5.4) ✅: gaps counted from stored matrices, a yes becomes the user's own fact after confirmation, a no joins the upskill list. Evals (5.11) ✅ offline: fabrication red-team (15 postings, worst-case writer and fooled judge, 0 unsupported claims), injection (10), ATS round-trip; live opt-in: score stability, and tier agreement and extraction F1 against the user's own labels. Read-only MCP server ✅ (stdio, own JSON-RPC, read-only database). Not yet: cover letters, apply-by-email drafts (5.7), the 30/40-posting labeled sets (need human labels), the 100-job cost run |
| **3. Review + apply** (in progress) | Review UI, approval hashing, Greenhouse submitter in dry-run, then assisted | Built ✅: approval bound to a hash of the resume PDF and answer values (`approval.py`, migration v13); local review page (127.0.0.1, per-run token, escaped output, no JavaScript) with approve / snooze / reject and answer editing; `drafts`, `review --text`; `form` reads hosted Lever, Ashby, Greenhouse and Keka forms by visible label; `apply` fills from approved content only in the user's Chrome, dry-run or assisted (the user clicks Submit), detects the confirmation, stores screenshot and receipt. Auto-submit is deliberately not built. Exit criterion not yet met: 5 real applications end to end. Not yet: email apply (SMTP) First real run (Sigmoid, Greenhouse) ✅ submitted from an agent in agent mode; it led to: searchable dropdowns picked by a unique match and checked on the page (ambiguous or missing options left for the user, never counted as filled), education dates, discipline and the current role mapped from the profile, and `review --until-decided` so an agent runs review and apply for the user with no terminal |
| **4. MCP + agents** (in progress) | MCP server, skills for Claude Code and Codex | Built ✅: `kestrel agent init` writes one playbook (`src/kestrel/agent/playbook.md`) as AGENTS.md, CLAUDE.md, a Claude Code skill, GEMINI.md and Copilot instructions, and registers the read-only MCP server for Claude Code, VS Code/Copilot, Cursor, Gemini CLI and Codex; the playbook maps plain-language requests to commands and fixes a results table per step; `--json` on jobs, drafts, why, gaps. Approval stays in the UI. Agent mode ✅: `llm.provider` auto picks the coding agent when kestrel runs inside one (environment markers), else a key, else the agent; `setup` asks once and `kestrel use agent|api` switches. In agent mode the gateway queues every task packet (onboard, extract, match, draft, answers, judge) in `agent_tasks` (migration v14) and raises `NeedsAgent`; `kestrel tasks` shows and accepts answers, validated against the same Pydantic schema and stored in the response cache, so a re-run continues; judge tasks are flagged for a fresh context; the 13 slash commands include `/kestrel-tasks` and `/kestrel-use`. Exit criterion not yet met: Claude Code runs the full loop on a real job. Not yet: outcome calibration |
| **5. Breadth** | Lever and Ashby submitters, Indeed MCP resolver, Workday assisted mode, email tracker | — |

---

## 9. Main risks

- **ATS form changes** break submitters. Mitigation: field mapping by label semantics, not CSS selectors; a contract test per ATS against a live sample form; fail closed.
- **Bot detection and ToS.** Mitigation: a visible browser, human pacing, low daily caps, no CAPTCHA bypass.
- **Hallucinated resume content**, the biggest reputational risk to you. Mitigation: the fact-ID verifier gates every draft.
- **Volume trap.** Sending 15 well-targeted applications a day beats sending 200. The scoring threshold should be strict by default.
