"""Stage 2 and 3 commands: setup --resume, score, why, draft, answers, gaps, applied, mcp, cost, llm check;
drafts, review, form, apply.

Registered on the main app at the end of kestrel.cli. LLM modules are imported inside each
command so the rest of the CLI starts fast.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import typer
import yaml
from rich.table import Table

from kestrel.cli import _open, app, console, profile_app, watch_app
from kestrel.models import Stage
from kestrel.profile import Profile, validate_profile

llm_app = typer.Typer(help="Check the LLM setup (keys, models, prices).", no_args_is_help=True)
app.add_typer(llm_app, name="llm")


def _profile_or_exit(ws) -> Profile:
    report = validate_profile(ws.load_profile())
    if not report.ok:
        for e in report.errors:
            console.print(f"[red]profile error[/red] {e}")
        console.print("Fix data/profile/master.yaml (or run `kestrel setup --resume <cv>`), then retry.")
        raise typer.Exit(1)
    return report.profile


def _gateway(ws, store):
    from kestrel.llm import Gateway

    return Gateway.from_workspace(ws, store)


def _llm_fail(exc) -> None:
    console.print(f"[red]{exc}[/red]")
    raise typer.Exit(1)


AGENT_WAIT_EXIT = 3  # agent mode: tasks are queued; answer them, then run the same command again


def _agent_wait(gw, again: str, stop: bool = True) -> None:
    """Agent mode: say what is waiting and how to continue; exit 3 so a driving agent can tell."""
    n = len(gw.waiting)
    if not n:
        return
    from kestrel.llm.tasks import detect_agent

    console.print(f"[yellow]{n} task(s) waiting for an agent[/yellow] (AI work is set to your coding agent; no API "
                  f"key is used). Answer them with `kestrel tasks show --json` and `kestrel tasks answer`, then run "
                  f"`kestrel {again}` again.", highlight=False)
    if not detect_agent():
        console.print("[dim]Running this yourself? Open this folder in your coding agent (Claude Code, Codex, Copilot, "
                      "Cursor, Gemini CLI) and ask it to answer kestrel's tasks (/kestrel-tasks), or switch to an API "
                      "key with `kestrel use api`.[/dim]", highlight=False)
    if stop:
        raise typer.Exit(AGENT_WAIT_EXIT)


# ---- setup ----------------------------------------------------------------------------------

def _show_block(kind: str, head: str, facts: list) -> None:
    console.print(f"\n[bold]{kind}:[/bold] {head}", markup=True, highlight=False)
    for f in facts:
        tags = f" [dim]({', '.join(f.skills)})[/dim]" if f.skills else ""
        console.print(f"  - {f.text}{tags}", highlight=False)


def _ask_list(label: str, current: list[str]) -> list[str]:
    raw = typer.prompt(label + " (comma separated)", default=", ".join(current), show_default=True)
    return [x.strip() for x in raw.split(",") if x.strip()]


def _interview(prefs: dict) -> dict:
    """A short preferences interview; Enter keeps the shown value."""
    console.print("\n[bold]Preferences[/bold] (Enter keeps the value shown)")
    prefs = dict(prefs)
    prefs["title_include"] = _ask_list("Job titles to look for", prefs.get("title_include") or [])
    prefs["title_exclude"] = _ask_list("Title words to exclude", prefs.get("title_exclude") or [])
    prefs["locations"] = _ask_list("Cities you can work in on-site or hybrid", prefs.get("locations") or [])
    home = typer.prompt("Home country (ISO-2, e.g. IN, US)", default=prefs.get("home_country") or "")
    prefs["home_country"] = home.strip().upper() or None
    prefs["remote_ok"] = typer.confirm("Open to remote roles?", default=prefs.get("remote_ok", True))
    prefs["remote_regions"] = _ask_list("Where can you work remotely from (e.g. IN, APAC, EU)",
                                        prefs.get("remote_regions") or ([home.upper()] if home else []))
    level = typer.prompt("Highest level to consider (intern, junior, mid, senior, lead; blank = any)",
                         default=prefs.get("seniority_max") or "")
    prefs["seniority_max"] = level.strip().lower() or None
    floor = typer.prompt("Minimum annual pay (blank = none)", default=str(prefs.get("salary_floor") or ""))
    prefs["salary_floor"] = int(floor.replace(",", "")) if floor.strip() else None
    if prefs["salary_floor"]:
        prefs["salary_currency"] = typer.prompt("Currency", default=prefs.get("salary_currency") or "USD").upper()
    prefs["needs_sponsorship"] = typer.confirm("Do you need visa sponsorship for the roles you want?",
                                               default=prefs.get("needs_sponsorship", False))
    return prefs


@app.command()
def setup(
    resume: Path = typer.Option(..., "--resume", "-r", exists=True, dir_okay=False,
                                help="Your CV: .pdf, .docx, .md or .txt"),
    proposal: Path = typer.Option(None, help="Use this ProfileProposal JSON instead of calling a model "
                                             "(an agent such as Claude Code can write it; see --packet)."),
    packet: bool = typer.Option(False, help="Print the task packet (prompt and schema) for an agent, then stop."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Keep every block and skip the preferences interview."),
):
    """Build master.yaml from your CV. Contact details stay local; every fact is checked against the CV."""
    from kestrel import onboard
    from kestrel.llm import LLMError, NeedsAgent

    ws, store = _open()
    if not (yes or proposal or packet):
        _ask_mode(ws)
    text = onboard.extract_text(resume)
    contact, redacted = onboard.split_contact(text)
    gw = _gateway(ws, store)
    task = gw.packet("onboard_cv", onboard.ProfileProposal, purpose="onboard", max_tokens=8000, resume=redacted)
    if packet:
        print(json.dumps(task.to_dict(), indent=2, ensure_ascii=False))
        return
    if proposal:
        prop = onboard.ProfileProposal.model_validate_json(proposal.read_text(encoding="utf-8"))
    else:
        with console.status("Reading your CV...") if console.is_terminal else _null():
            try:
                prop = gw.run(task, onboard.ProfileProposal)
            except NeedsAgent:
                store.close()
                _agent_wait(gw, f"setup -r {resume}")
            except LLMError as exc:
                _llm_fail(f"{exc}\nOr let an agent write the proposal: `kestrel setup -r {resume} --packet`, "
                          "then `--proposal file.json`.")
    prop, g = onboard.ground(prop, redacted)
    for d in g.dropped:
        console.print(f"[yellow]dropped[/yellow] {d}", highlight=False)
    for w in g.warnings:
        console.print(f"[yellow]check[/yellow]   {w}", highlight=False)
    if g.untagged:
        console.print(f"[dim]removed skill tags not in the CV: {', '.join(sorted(set(g.untagged)))}[/dim]")

    keep_roles, keep_projects = [], []
    for r in prop.experience:
        _show_block("Role", f"{r.title}, {r.company} ({r.start} - {r.end})", r.facts)
        if yes or typer.confirm("Keep this role?", default=True):
            keep_roles.append(r)
    for p in prop.projects:
        _show_block("Project", p.name, p.facts)
        if yes or typer.confirm("Keep this project?", default=True):
            keep_projects.append(p)
    if prop.achievements:
        _show_block("Achievements", "", prop.achievements)
    prop = prop.model_copy(update={"experience": keep_roles, "projects": keep_projects})

    existing = ws.load_profile()
    data = onboard.to_profile(prop, contact, existing)
    prefs = existing.get("preferences") or {}
    data["preferences"] = prefs if yes else _interview(prefs)
    if ws.profile_path.exists():
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        backup = ws.profile_path.with_name(f"master.{stamp}.bak.yaml")
        backup.write_text(ws.profile_path.read_text(encoding="utf-8"), encoding="utf-8")
        console.print(f"[dim]previous profile saved as {backup.name}[/dim]")
    ws.profile_path.parent.mkdir(parents=True, exist_ok=True)
    ws.profile_path.write_text("# Written by `kestrel setup`. Edit freely; keep fact ids stable.\n" +
                               yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110),
                               encoding="utf-8")
    report = validate_profile(data)
    console.print(f"\nwrote {ws.profile_path}: {len(report.profile.facts()) if report.profile else 0} facts")
    for e in report.errors:
        console.print(f"[red]error[/red]   {e}")
    for w in report.warnings:
        console.print(f"[yellow]warning[/yellow] {w}", highlight=False)
    if gw.calls:
        console.print(f"[dim]LLM cost: ${gw.spent:.4f}[/dim]")
    store.close()
    if report.ok:
        import sys

        from kestrel import bank as B

        if not yes and sys.stdin.isatty():
            _ask_bank(ws)
        else:
            B.fill_derived(ws.profile_path)
            left = B.missing(B.load(ws.profile_path))
            if left:
                console.print(f"{len(left)} common form question(s) your CV does not answer (notice period, CTC, "
                              "...): `kestrel bank fill`, or your agent asks you (`kestrel bank missing --json`).")
    if not report.ok:
        raise typer.Exit(1)


MODES = {
    "agent": "your coding agent (Claude Code, Codex, Copilot, Cursor, Gemini CLI) does the AI work: no key, no cost",
    "api": "your API key does it (GEMINI_API_KEY or ANTHROPIC_API_KEY; whichever is set)",
    "auto": "your coding agent when kestrel runs inside one, else your API key",
    "gemini": "your Gemini key only",
    "anthropic": "your Claude (Anthropic) key only",
}


def _mode_now(ws) -> tuple[str, str, str]:
    """(setting, what it resolves to, why)."""
    from kestrel.llm import LLMError, LLMSettings
    from kestrel.llm.providers import available
    from kestrel.llm.tasks import detect_agent

    s = LLMSettings.from_config(ws.config)
    try:
        resolved = s.resolve_provider()
    except LLMError:
        resolved = "none"
    agent, keys = detect_agent(), available()
    if os.environ.get("KESTREL_LLM_PROVIDER"):
        why = "set by the KESTREL_LLM_PROVIDER environment variable"
    elif s.provider == "auto":
        why = (f"running inside {agent}" if agent and resolved == "agent" else
               "no coding agent detected, and a key is set" if keys else "no API key set")
    elif resolved == "none":
        why = "no API key is set"
    else:
        why = "your choice (`kestrel use`)"
    return s.provider, resolved, why


def _save_mode(ws, mode: str) -> None:
    ws.config.setdefault("llm", {})
    if ws.config["llm"] is None:
        ws.config["llm"] = {}
    ws.config["llm"]["provider"] = mode
    ws.save_config()


def _ask_mode(ws) -> None:
    """First setup in a terminal: ask who does the AI work, once, and save it."""
    import sys

    from kestrel.llm.providers import available
    from kestrel.llm.tasks import detect_agent

    setting = str(((ws.config.get("llm") or {}).get("provider")) or "auto")
    if setting != "auto" or os.environ.get("KESTREL_LLM_PROVIDER") or not sys.stdin.isatty():
        return
    agent, keys = detect_agent(), available()
    console.print("\n[bold]Who should do the AI work[/bold] (reading your CV, scoring jobs, writing resumes)?")
    console.print("  1. your coding agent (Claude Code, Codex, Copilot, Cursor, Gemini CLI): no API key, no cost"
                  + (f" [green]({agent} detected)[/green]" if agent else ""))
    console.print("  2. your own API key (Gemini or Claude)" + (f" [green]({', '.join(keys)} key set)[/green]"
                                                                if keys else " [dim](no key set yet)[/dim]"))
    choice = typer.prompt("Choose 1 or 2", default="1" if agent or not keys else "2").strip()
    mode = "api" if choice == "2" else "agent"
    _save_mode(ws, mode)
    console.print(f"[green]saved[/green] llm.provider: {mode}. Switch any time with `kestrel use agent` or "
                  "`kestrel use api`.")
    if mode == "api" and not keys:
        console.print("[yellow]No key set yet.[/yellow] Set GEMINI_API_KEY or ANTHROPIC_API_KEY in your environment "
                      "(never in kestrel.yaml), then run setup again.")
        raise typer.Exit(1)


@app.command()
def use(mode: str = typer.Argument(None, help="agent | api | auto | gemini | anthropic. Omit to show the current.")):
    """Switch who does the AI work: your coding agent (no key) or your API key."""
    from kestrel.llm.providers import available

    ws, store = _open()
    store.close()
    if mode is None:
        setting, resolved, why = _mode_now(ws)
        shown = {"agent": "your coding agent", "none": "nothing (no key)"}.get(resolved, f"your {resolved} API key")
        console.print(f"AI work: [bold]{shown}[/bold] (llm.provider: {setting}; {why})", highlight=False)
        for m, text in MODES.items():
            console.print(f"  kestrel use {m:9}  {text}", highlight=False)
        return
    mode = mode.strip().lower()
    if mode not in MODES:
        console.print(f"[red]Unknown mode {mode}.[/red] Use one of: {', '.join(MODES)}.")
        raise typer.Exit(2)
    _save_mode(ws, mode)
    console.print(f"[green]AI work set to {mode}[/green]: {MODES[mode]}.", highlight=False)
    needs = {"api": available(), "gemini": [k for k in available() if k == "gemini"],
             "anthropic": [k for k in available() if k == "anthropic"]}
    if mode in needs and not needs[mode]:
        env = {"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}.get(mode, "GEMINI_API_KEY or "
                                                                                    "ANTHROPIC_API_KEY")
        console.print(f"[yellow]No key found.[/yellow] Set {env} in your environment (never in kestrel.yaml).")
    if os.environ.get("KESTREL_LLM_PROVIDER"):
        console.print(f"[yellow]Note:[/yellow] KESTREL_LLM_PROVIDER={os.environ['KESTREL_LLM_PROVIDER']} is set in "
                      "this shell and overrides this setting.")


class _null:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# ---- score / why --------------------------------------------------------------------------------

@app.command()
def score(
    top: int = typer.Option(20, "--top", "-k", help="Score at most this many shortlisted jobs (best matches first)."),
    rescore: bool = typer.Option(False, help="Score again even if already scored with this profile."),
    dry_run: bool = typer.Option(False, help="Show which jobs would be scored; call no model."),
    job: list[str] = typer.Option(None, "--job", "-j", help="Score only these job #s (e.g. one you added)."),
):
    """Score shortlisted jobs: requirements, evidence from your facts, and a score computed in code."""
    from kestrel import pipeline
    from kestrel.llm import BudgetExceeded, LLMError, NeedsAgent
    from kestrel.score import profile_hash, rank, save_score, score_job

    ws, store = _open()
    profile = _profile_or_exit(ws)
    if not dry_run:
        with console.status("Fetching descriptions for shortlisted jobs...") if console.is_terminal else _null():
            pipeline.hydrate_shortlisted(ws, store)
    phash = profile_hash(profile)
    done = {r[0] for r in store.db.execute("SELECT job_id FROM scores WHERE profile_hash = ?", (phash,))}
    rows = [dict(r) for r in store.query(stages=[Stage.SHORTLISTED.value, Stage.SCORED.value], limit=None)]
    rows = [r for r in rows if r["description"] and (rescore or r["id"] not in done)]
    if job:
        wanted = {str(x) for x in job}
        rows = [r for r in rows if str(r["num"]) in wanted or r["id"] in wanted]
    if not rows:
        console.print("Nothing to score: no shortlisted jobs with a description that are not scored yet.")
        raise typer.Exit(0)
    ranked = rank(rows, profile)
    picked, skipped = ranked[:top], ranked[top:]
    if skipped:
        console.print(f"[dim]{len(skipped)} lower-ranked job(s) not scored this run (raise --top to include)[/dim]")
    if dry_run:
        for s, r in picked:
            console.print(f"  {s:6.1f}  #{r['num']} {r['company']}: {r['title']}", highlight=False)
        return
    gw = _gateway(ws, store)
    weights = ((ws.config.get("scoring") or {}).get("weights")) or None
    results = []
    for i, (_, r) in enumerate(picked, 1):
        try:
            with console.status(f"Scoring {i}/{len(picked)}: {r['company']}") if console.is_terminal else _null():
                data = score_job(gw, store.db, r, profile, weights)
        except BudgetExceeded as exc:
            console.print(f"[yellow]stopped: {exc}[/yellow]")
            break
        except NeedsAgent:
            continue  # queued; the next run picks the answer up from the cache
        except LLMError as exc:
            console.print(f"[red]#{r['num']} failed:[/red] {exc}", highlight=False)
            continue
        save_score(store.db, r["id"], data, profile)
        store.set_stage(r["id"], Stage.SCORED)
        results.append((r, data))
    t = Table(box=None)
    for c in ("#", "Score", "Tier", "Conf", "Company", "Title"):
        t.add_column(c)
    for r, d in sorted(results, key=lambda x: -x[1]["score"]):
        style = {"apply": "green", "maybe": "yellow"}.get(d["tier"], "dim")
        t.add_row(str(r["num"]), str(d["score"]), f"[{style}]{d['tier']}[/{style}]", d["confidence"],
                  r["company"], r["title"])
    console.print(t)
    console.print(f"scored {len(results)}; {gw.calls} model call(s), {gw.cache_hits} from cache, "
                  f"${gw.spent:.4f}. `kestrel why <#>` explains a score.")
    store.close()
    _agent_wait(gw, f"score --top {top}" + (" --rescore" if rescore else "")
                + "".join(f" --job {x}" for x in job or []))


def _score_row(store, ref: str):
    job = store.get(ref)
    if not job:
        console.print(f"[red]No job {ref}[/red]")
        raise typer.Exit(1)
    row = store.db.execute("SELECT * FROM scores WHERE job_id = ?", (job["id"],)).fetchone()
    return job, (json.loads(row["data_json"]) if row else None)


@app.command()
def why(ref: str = typer.Argument(..., help="Job # from `kestrel jobs`."),
        as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")):
    """Explain a job's score: each requirement with the facts that support it, dimensions and caps."""
    ws, store = _open()
    job, data = _score_row(store, ref)
    if not data:
        console.print(f"#{job['num']} is not scored yet. Run `kestrel score`.")
        raise typer.Exit(1)
    if as_json:
        keep = ("score", "raw", "tier", "confidence", "caps", "dims", "why", "matrix", "years", "years_min", "notes")
        print(json.dumps({"num": job["num"], "company": job["company"], "title": job["title"],
                          **{k: data.get(k) for k in keep}}, ensure_ascii=False, indent=1))
        store.close()
        return
    profile = validate_profile(ws.load_profile()).profile
    facts = profile.facts() if profile else {}
    style = {"apply": "green", "maybe": "yellow"}.get(data["tier"], "red")
    console.print(f"[bold]#{job['num']} {job['company']}: {job['title']}[/bold]", highlight=False)
    console.print(f"Score [bold]{data['score']}[/bold] ([{style}]{data['tier']}[/{style}], confidence "
                  f"{data['confidence']}); before caps {data['raw']}")
    for c in data["caps"]:
        console.print(f"  [red]cap[/red] {c}", highlight=False)
    t = Table(box=None, title="Requirements")
    for c in ("", "Req", "Evidence"):
        t.add_column(c, overflow="fold")
    mark = {"strong": "[green]strong[/green]", "partial": "[yellow]partial[/yellow]", "none": "[red]none[/red]",
            "unknown": "[dim]unknown[/dim]"}
    for m in data["matrix"]:
        ev = "; ".join(f"{f}: {facts[f].text[:70]}" if f in facts else f for f in m["fact_ids"])
        t.add_row(mark[m["status"]], f"[{m['kind']}] {m['text']}", ev)
    console.print(t)
    d = Table(box=None, title="Dimensions")
    for c in ("Dimension", "Value", "Weight", "Why"):
        d.add_column(c, overflow="fold")
    for k, v in data["dims"].items():
        d.add_row(k, "unknown" if v is None else f"{v:.2f}", f"{data['weights'][k]:.2f}", data["why"].get(k, ""))
    console.print(d)
    for n in data.get("notes", []):
        console.print(f"[dim]note: {n}[/dim]", highlight=False)
    if data.get("injection_flags"):
        console.print("[red]![/red] this posting contains text aimed at AI tools; it was treated as data")
    console.print(f"[dim]{data.get('model')}, prompt v{data.get('prompt_version')}, weights v{data['weights_version']}"
                  "[/dim]")
    store.close()


# ---- draft ----------------------------------------------------------------------------------------

@app.command()
def draft(
    ref: str = typer.Argument(..., help="Job # from `kestrel jobs` (must be scored)."),
    pages: int = typer.Option(None, help="Page budget (default: 1 under 8 years of experience, else 2)."),
    packet: bool = typer.Option(False, help="Print the rewrite task (prompt and schema) for an agent, then stop."),
    rewrite: Path = typer.Option(None, help="Use this rewrite JSON (written by an agent from --packet) instead of "
                                            "calling the strong model. It is still verified by the judge model."),
    agent: str = typer.Option("agent", help="Who wrote --rewrite, recorded in the report (e.g. claude-code)."),
):
    """Write a tailored resume PDF. Every bullet is verified against your facts or replaced by them."""
    from kestrel.draft import Rewrite, make_draft
    from kestrel.llm import LLMError, NeedsAgent

    ws, store = _open()
    profile = _profile_or_exit(ws)
    job, data = _score_row(store, ref)
    if not data:
        console.print(f"#{job['num']} is not scored yet. Run `kestrel score` first.")
        raise typer.Exit(1)
    gw = _gateway(ws, store)
    try:
        with console.status("Drafting and verifying...") if console.is_terminal else _null():
            given = Rewrite.model_validate_json(rewrite.read_text(encoding="utf-8")) if rewrite else None
            report = make_draft(gw, store.db, dict(job), data, profile, ws.data_dir / "drafts", pages,
                                rewrite=given, author=agent, packet_only=packet)
    except NeedsAgent:
        store.close()
        _agent_wait(gw, f"draft {ref}" + (f" --pages {pages}" if pages else "")
                    + (f" --rewrite {rewrite} --agent {agent}" if rewrite else ""))
    except LLMError as exc:
        _llm_fail(exc)
    if packet:
        print(json.dumps(report["packet"], indent=2, ensure_ascii=False))
        store.close()
        return
    for b in report["bullets"]:
        if b["status"] == "fallback":
            console.print(f"[yellow]fallback[/yellow] {b['text'][:80]}", highlight=False)
            console.print(f"  [dim]proposed: {b['proposed'][:100]}\n  why: {'; '.join(b['problems'])}[/dim]",
                          highlight=False)
    ats = report["ats"]
    kw = ats["keywords"]
    tail = report["tailoring"]
    fill = f", page filled {int(ats['fill'] * 100)}%" if ats.get("fill") else ""
    console.print(f"{tail['rewritten']}/{tail['bullets']} bullets tailored, {report['fallback']} kept as your fact "
                  f"text; summary {tail['summary']}; {ats['pages']} page(s){fill}")
    if kw["match_rate"] is not None:
        console.print(f"job keywords in the resume: {len(kw['present'])}/{len(kw['job'])} "
                      f"({int(kw['match_rate'] * 100)}%); of those your profile supports: "
                      f"{int((kw['supported_coverage'] or 0) * 100)}%")
    if kw["gaps"]:
        console.print(f"[dim]not in your profile (left out, never invented): {', '.join(kw['gaps'])}[/dim]",
                      highlight=False)
    for w in ats["warnings"]:
        console.print(f"[yellow]note[/yellow] {w}", highlight=False)
    for p in ats["problems"]:
        console.print(f"[red]ATS check[/red] {p}", highlight=False)
    if report["gate_passed"]:
        store.set_stage(job["id"], Stage.DRAFTED)
        console.print(f"[green]drafted[/green] v{report['version']}: {report['pdf']}", highlight=False)
    else:
        console.print("[red]draft did not pass the checks; not marked drafted[/red]")
    console.print(f"[dim]LLM cost ${gw.spent:.4f}[/dim]")
    store.close()
    if not report["gate_passed"]:
        raise typer.Exit(1)


# ---- cost / llm check -------------------------------------------------------------------------------

@app.command()
def cost(days: int = typer.Option(30, help="Look back this many days.")):
    """LLM spend by purpose and model."""
    from kestrel.llm import cost_report

    _, store = _open()
    rep = cost_report(store.db, days)
    if not rep["rows"]:
        console.print(f"No LLM calls in the last {days} days.")
        return
    t = Table(box=None)
    for c in ("Purpose", "Model", "Calls", "Cached", "Jobs", "In tok", "Out tok", "Failed", "USD"):
        t.add_column(c, justify="right" if c not in ("Purpose", "Model") else "left")
    for r in rep["rows"]:
        t.add_row(r["purpose"] or "", r["model"] or "", str(r["calls"]), str(r["cached"] or 0), str(r["jobs"]),
                  f"{r['input_tokens'] or 0:,}", f"{r['output_tokens'] or 0:,}", str(r["failed"] or 0),
                  f"{r['cost'] or 0:.4f}")
    console.print(t)
    console.print(f"total ${rep['total']:.4f} over {days} days")
    if rep["unpriced"]:
        console.print(f"[yellow]no price for {', '.join(rep['unpriced'])}: set llm.prices in kestrel.yaml[/yellow]")
    store.close()


@llm_app.command("check")
def llm_check(ping: bool = typer.Option(False, help="Make one tiny call to confirm the key and model work.")):
    """Show which provider and models would be used. With --ping, test them."""
    from pydantic import BaseModel

    from kestrel.llm import Gateway, LLMError, LLMSettings, TaskPacket, output_schema
    from kestrel.llm.providers import KEY_ENV, has_key

    ws, store = _open()
    s = LLMSettings.from_config(ws.config)
    for p, envs in KEY_ENV.items():
        state = "[green]set[/green]" if has_key(p) else "[dim]not set[/dim]"
        console.print(f"{p:10} {' or '.join(envs)}: {state}")
    try:
        provider = s.resolve_provider()
    except LLMError as exc:
        _llm_fail(exc)

    console.print(f"provider: [bold]{provider}[/bold] (llm.provider: {s.provider}; {_mode_now(ws)[2]}). "
                  "Switch with `kestrel use agent|api`.", highlight=False)
    if provider == "agent":
        console.print("agent mode: no API is called and nothing is spent. Commands queue their model tasks for "
                      "the coding agent driving kestrel; it answers them with `kestrel tasks`. Switch to your API "
                      "key with `kestrel use api`.")
        store.close()
        return
    for tier in ("cheap", "strong", "judge"):
        m = s.model(provider, tier)
        price = s.price(m)
        console.print(f"  {tier:6} {m}" + (f"  ${price[0]}/${price[1]} per M tokens" if price else
                                          "  [yellow]no price: set llm.prices[/yellow]"))
    console.print(f"budget: ${s.max_usd_per_run:.2f} per run, ${s.max_usd_per_day:.2f} per day")
    if ping:
        class Pong(BaseModel):
            ok: bool
            word: str

        gw = Gateway(s, store.db)
        for tier in ("cheap", "strong"):
            pk = TaskPacket("ping", "ping", 1, tier, "Reply with JSON only.",
                            f"Return ok=true and word='kestrel'. ({datetime.now(UTC).isoformat()})", "Pong",
                            output_schema(Pong), max_tokens=200)
            try:
                out = gw.run(pk, Pong)
                console.print(f"  {tier}: [green]ok[/green] ({out.word})")
            except LLMError as exc:
                console.print(f"  {tier}: [red]failed[/red] {exc}")
        console.print(f"[dim]cost ${gw.spent:.5f}[/dim]")
    store.close()


# ---- applied ----------------------------------------------------------------------------------------

@app.command()
def applied(
    refs: list[str] = typer.Argument(..., help="Job #s from `kestrel jobs` that you have submitted yourself."),
    note: str = typer.Option("", "--note", help="Free text, kept with the event (e.g. the resume version)."),
):
    """Record applications you submitted. Counts toward the weekly cap and marks the job as applied."""
    ws, store = _open()
    for ref in refs:
        row = store.get(ref)
        if not row:
            console.print(f"[red]No such job: {ref}[/red]")
            continue
        draft = store.db.execute("SELECT max(version) FROM drafts WHERE job_id = ? AND status = 'drafted'",
                                 (row["id"],)).fetchone()[0]
        store.set_stage(row["id"], Stage.SUBMITTED)
        store._event(row["id"], "applied", note=note, draft_version=draft)
        store.db.commit()
        console.print(f"Recorded as applied: #{row['num']} {row['title']} at {row['company']}"
                      + (f" (resume v{draft})" if draft else ""), highlight=False)
    console.print("[dim]When you hear back: `kestrel outcome <#> interview|rejected|offer|ghosted`.[/dim]")
    store.close()


# ---- answers ----------------------------------------------------------------------------------------

@app.command()
def answers(
    ref: str = typer.Argument(..., help="Job # from `kestrel jobs`."),
    questions: Path = typer.Option(None, exists=True, dir_okay=False,
                                   help="The form's questions: .txt (one per line) or .yaml. Default: the "
                                        "Greenhouse form when the job is on Greenhouse, else common questions."),
    packet: bool = typer.Option(False, help="Print the task for the free-text answers (for an agent), then stop."),
    written: Path = typer.Option(None, help="Use this answers JSON (written by an agent from --packet). It is "
                                            "still checked against your facts and by the judge model."),
    agent: str = typer.Option("agent", help="Who wrote --written, recorded in the report."),
):
    """Answer an application form: bank and profile first, verified free text last; flags what only you know."""
    from kestrel import answers as A
    from kestrel.http import RetryingClient
    from kestrel.llm import LLMError, NeedsAgent

    ws, store = _open()
    profile = _profile_or_exit(ws)
    job, data = _score_row(store, ref)
    job = dict(job)
    from kestrel.approval import job_dir

    saved_form = job_dir(ws.data_dir / "drafts", job) / "form.json"
    if questions:
        qs = A.load_questions(questions)
    elif saved_form.exists():
        qs = A.form_questions(saved_form)
        console.print(f"[dim]questions from the hosted form ({len(qs)}), read by `kestrel form`[/dim]")
    else:
        qs = None
        if job["source"] == "greenhouse":
            client = RetryingClient(attempts=2)
            try:
                qs = A.fetch_greenhouse_questions(client, job)
            except Exception as exc:  # noqa: BLE001 - a network failure falls back to the defaults
                console.print(f"[yellow]could not fetch the Greenhouse form ({exc}); using common questions[/yellow]")
            finally:
                client.client.close()
        if qs is None:
            console.print(f"[dim]using common questions; run `kestrel form {job['num']}` first to read the real "
                          "form[/dim]")
            qs = A.DEFAULT_QUESTIONS
    pdf = store.db.execute("SELECT path FROM drafts WHERE job_id = ? AND status = 'drafted' ORDER BY version DESC",
                           (job["id"],)).fetchone()
    gw = _gateway(ws, store)
    try:
        given = A.WrittenAnswers.model_validate_json(written.read_text(encoding="utf-8")) if written else None
        with console.status("Answering...") if console.is_terminal else _null():
            report = A.make_answers(gw, job, data, profile, qs, ws.data_dir / "drafts", pdf[0] if pdf else "",
                                    written=given, author=agent if written else "", packet_only=packet)
    except NeedsAgent:
        store.close()
        _agent_wait(gw, f"answers {ref}" + (f" --questions {questions}" if questions else "")
                    + (f" --written {written} --agent {agent}" if written else ""))
    except LLMError as exc:
        _llm_fail(f"{exc}\nOr let an agent write them: `kestrel answers {ref} --packet`, then --written file.json.")
    if packet:
        print(json.dumps(report["packet"], indent=2, ensure_ascii=False) if report["packet"] else
              "No free-text questions: nothing for an agent to write.")
        store.close()
        return
    t = Table(box=None)
    for c in ("", "Question", "Answer", "From"):
        t.add_column(c, overflow="fold")
    for a in report["answers"]:
        mark = "[yellow]review[/yellow]" if a["needs_review"] else "[green]ok[/green]"
        value = a["value"] or f"[dim]{a['note'] or '(empty)'}[/dim]"
        t.add_row(mark, a["label"][:70], value[:160], a["source"])
    console.print(t)
    for a in report["answers"]:
        if a["proposed"]:
            console.print(f"[yellow]not used[/yellow] {a['label'][:60]}: {'; '.join(a['problems'])}", highlight=False)
    review = sum(a["needs_review"] for a in report["answers"])
    console.print(f"{len(report['answers'])} answers, {review} to review: {report['path']}", highlight=False)
    mine = _pending(Path(report["path"]).with_name("answers.json"))
    if mine:
        console.print(f"{len(mine)} question(s) only you can answer: `kestrel bank ask {job['num']}` asks them once "
                      "and saves them to your answer bank for later forms (or your agent asks you in chat).",
                      highlight=False)
    if gw.calls:
        console.print(f"[dim]LLM cost ${gw.spent:.4f}[/dim]")
    store.close()


# ---- gaps -------------------------------------------------------------------------------------------

@app.command()
def gaps(
    top: int = typer.Option(20, "--top", "-k", help="Look at this many best-scored jobs."),
    interview: bool = typer.Option(False, "--interview", "-i", help="Ask about each gap; a yes becomes a fact "
                                                                     "(your words, after you confirm)."),
    limit: int = typer.Option(15, help="Show or ask about at most this many gaps."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output (no interview)."),
):
    """Requirements your best jobs ask for that your facts do not show, most frequent first."""
    from kestrel.gaps import DECLINED_KEY, add_fact, blocks, collect_gaps

    ws, store = _open()
    profile = _profile_or_exit(ws)
    declined = set(json.loads(store.get_meta(DECLINED_KEY) or "[]"))
    found = collect_gaps(store.db, profile, top, declined)[:limit]
    if as_json:
        print(json.dumps([{"term": g.term, "jobs": g.jobs, "must": g.must, "example": (g.examples or [""])[0],
                           "already_in_profile": g.in_profile} for g in found], ensure_ascii=False, indent=1))
        store.close()
        return
    if not found:
        console.print("No gaps found in the scored jobs (or nothing is scored yet: run `kestrel score`).")
        store.close()
        return
    t = Table(box=None)
    for c in ("Jobs", "Must", "Gap", "e.g."):
        t.add_column(c, overflow="fold")
    for g in found:
        hint = " [cyan](in your profile: rescore)[/cyan]" if g.in_profile else ""
        example = next((e for e in g.examples if e.strip().lower() != g.term.lower()), "")
        t.add_row(str(g.count), str(g.must), g.term[:110] + hint, example[:80])
    console.print(t)
    if declined:
        console.print(f"[dim]upskill list (you said no): {', '.join(sorted(declined))}[/dim]")
    if not interview:
        console.print("[dim]`kestrel gaps --interview` turns real experience into facts.[/dim]")
        store.close()
        return
    data = ws.load_profile()
    places = blocks(data)
    added = 0
    for g in found:
        if g.in_profile:
            continue
        ans = typer.prompt(f"\n{g.term} is asked by {g.count} job(s). Real experience? (y/n/s=skip/q=quit)",
                           default="s").strip().lower()
        if ans.startswith("q"):
            break
        if ans.startswith("n"):
            declined.add(g.term)
            continue
        if not ans.startswith("y"):
            continue
        for i, (_, label) in enumerate(places, 1):
            console.print(f"  {i}. {label}", highlight=False)
        pick = typer.prompt("Where did you use it? (number)", type=int, default=1)
        if not 1 <= pick <= len(places):
            continue
        text = typer.prompt("What did you do with it, in one sentence? Include a number only if it is true").strip()
        if not text:
            continue
        console.print(f"  new fact: {text} [dim](skills: {g.term})[/dim]", highlight=False)
        if typer.confirm("Add this to your profile?", default=True):
            fid = add_fact(data, places[pick - 1][0], text, [g.term])
            console.print(f"  added {fid}")
            added += 1
    store.set_meta(DECLINED_KEY, json.dumps(sorted(declined)))
    if added:
        report = validate_profile(data)
        if not report.ok:
            for e in report.errors:
                console.print(f"[red]profile error[/red] {e}")
            console.print("[red]not saved[/red]")
            store.close()
            raise typer.Exit(1)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        ws.profile_path.with_name(f"master.{stamp}.bak.yaml").write_text(
            ws.profile_path.read_text(encoding="utf-8"), encoding="utf-8")
        ws.profile_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110),
                                   encoding="utf-8")
        console.print(f"saved {added} new fact(s) to {ws.profile_path.name} (backup kept). "
                      "Run `kestrel score --rescore` to see the effect.")
    store.close()


# ---- mcp ----------------------------------------------------------------------------------------------

@app.command()
def mcp():
    """Run the read-only MCP server on stdio (jobs, scores, drafts, answers). It cannot apply or approve."""
    import sys

    from kestrel.mcp_server import Server

    ws, store = _open()  # creates and migrates the database if needed
    store.close()
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    Server(ws.db_path, ws.data_dir / "drafts").serve()


# ---- Stage 3: drafts, review, form, apply -------------------------------------------------------------

@app.command()
def drafts(as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")):
    """Drafted jobs with their approval state."""
    from kestrel import approval

    ws, store = _open()
    rows = store.db.execute(
        "SELECT j.*, max(d.version) AS v, s.score FROM jobs j "
        "JOIN drafts d ON d.job_id = j.id AND d.status = 'drafted' LEFT JOIN scores s ON s.job_id = j.id "
        "GROUP BY j.id ORDER BY s.score DESC").fetchall()
    if as_json:
        out = []
        for r in rows:
            state, detail = approval.status(store.db, ws.data_dir / "drafts", r)
            folder = approval.job_dir(ws.data_dir / "drafts", r)
            b = approval.bundle(store.db, ws.data_dir / "drafts", r)
            out.append({"num": r["num"], "company": r["company"], "title": r["title"], "score": r["score"],
                        "resume_version": r["v"], "pdf": str(b.pdf) if b else None,
                        "answers": (folder / "answers.json").exists(), "form_read": (folder / "form.json").exists(),
                        "approval": "submitted" if r["stage"] == Stage.SUBMITTED.value else state, "detail": detail})
        print(json.dumps(out, ensure_ascii=False, indent=1))
        store.close()
        return
    if not rows:
        console.print("No drafts yet. `kestrel draft <#>` writes one.")
        return
    t = Table(box=None)
    for c in ("#", "Score", "Job", "Resume", "Answers", "Approval"):
        t.add_column(c, overflow="fold")
    for r in rows:
        state, _ = approval.status(store.db, ws.data_dir / "drafts", r)
        if r["stage"] == Stage.SUBMITTED.value:
            state = "submitted"
        has = (approval.job_dir(ws.data_dir / "drafts", r) / "answers.json").exists()
        style = {"approved": "green", "submitted": "cyan", "void": "red", "rejected": "red"}.get(state, "yellow")
        t.add_row(str(r["num"]), str(r["score"] or ""), f"{r['company']}: {r['title']}", f"v{r['v']}",
                  "yes" if has else "-", f"[{style}]{state}[/{style}]")
    console.print(t)
    console.print("[dim]`kestrel review` to check and approve; `kestrel apply <#>` once approved.[/dim]")
    store.close()


@app.command()
def review(
    ref: str = typer.Argument(None, help="Job # to show as text (omit to open the review page)."),
    text: bool = typer.Option(False, "--text", help="Print the review in the terminal (read-only)."),
    port: int = typer.Option(0, help="Port for the review page (default: any free port)."),
    no_browser: bool = typer.Option(False, help="Do not open the browser; just print the link."),
    until_decided: bool = typer.Option(False, "--until-decided", help="Stop as soon as you approve, reject or "
                                       "snooze this job, and print the decision (for agents running it for you)."),
    wait: float = typer.Option(30, help="With --until-decided: give up after this many minutes."),
):
    """Open the review page (approve, edit answers, reject) or print one job's review as text."""
    import webbrowser

    from kestrel import approval
    from kestrel.review import ReviewApp, serve

    ws, store = _open()
    profile = validate_profile(ws.load_profile()).profile
    drafts_dir = ws.data_dir / "drafts"
    if ref and text:
        job = store.get(ref)
        if not job:
            console.print(f"[red]No job {ref}[/red]")
            raise typer.Exit(1)
        state, detail = approval.status(store.db, drafts_dir, job)
        console.print(f"[bold]#{job['num']} {job['company']}: {job['title']}[/bold]  {state}: {detail}",
                      highlight=False)
        row = store.db.execute("SELECT verify_json FROM drafts WHERE job_id = ? AND status = 'drafted' "
                               "ORDER BY version DESC LIMIT 1", (job["id"],)).fetchone()
        facts = profile.facts() if profile else {}
        for b in json.loads(row[0]).get("bullets", []) if row else []:
            mark = "[green]verified[/green]" if b["status"] == "verified" else "[yellow]fact text[/yellow]"
            console.print(f"{mark} {b['text']}", highlight=False)
            for f in b.get("facts", []):
                if f in facts:
                    console.print(f"    [dim]<- {facts[f].text}[/dim]", highlight=False)
        path = approval.job_dir(drafts_dir, job) / "answers.json"
        if path.exists():
            for a in json.loads(path.read_text(encoding="utf-8"))["answers"]:
                flag = "[yellow]review[/yellow]" if a["needs_review"] else "[green]ok[/green]"
                console.print(f"{flag} {a['label']}: {a['value'] or '[dim](empty)[/dim]'}", highlight=False)
        store.close()
        return
    job = None
    if until_decided:
        job = store.get(ref) if ref else None
        if not job:
            console.print("[red]--until-decided needs a job #[/red]")
            raise typer.Exit(2)
    last = store.db.execute("SELECT coalesce(max(id), 0) FROM approvals").fetchone()[0]
    app_ = ReviewApp(store, drafts_dir, profile, profile_path=ws.profile_path)
    server = serve(app_, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/" + (f"job/{ref}" if ref else "") + f"?t={app_.token}"
    console.print(f"Review page: {url}\n[dim]Only this link works (it carries a one-time token). Ctrl+C to stop.[/dim]",
                  highlight=False)
    if not no_browser:
        webbrowser.open(url)
    try:
        if not until_decided:
            server.serve_forever()
        else:
            import time

            server.timeout = 1.0
            end = time.monotonic() + wait * 60
            decision = None
            while decision is None and time.monotonic() < end:
                server.handle_request()
                decision = store.db.execute("SELECT decision, substr(content_hash, 1, 12) FROM approvals "
                                            "WHERE job_id = ? AND id > ? ORDER BY id DESC LIMIT 1",
                                            (job["id"], last)).fetchone()
            if decision is None:
                console.print(f"no decision within {wait:g} min; the page is closed (run review again)")
            else:
                console.print(f"decision: {decision[0]} #{job['num']} (hash {decision[1]})", highlight=False)
                if decision[0] == "approved":
                    console.print(f"Next: kestrel apply {job['num']}")
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()


@app.command()
def form(ref: str = typer.Argument(..., help="Job # from `kestrel jobs`.")):
    """Read the hosted application form's questions (headless, nothing typed), for `kestrel answers`."""
    from kestrel.approval import job_dir
    from kestrel.submit import form_url, launch, open_form, save_form

    ws, store = _open()
    job = store.get(ref)
    if not job:
        console.print(f"[red]No job {ref}[/red]")
        raise typer.Exit(1)
    if job["source"] == MANUAL:
        console.print(MANUAL_HINT.format(num=job["num"]), highlight=False)
        raise typer.Exit(1)
    url = form_url(job)
    try:
        pw, ctx = launch(None, headless=True)
    except Exception as exc:  # noqa: BLE001 - Chrome or Playwright missing
        _llm_fail(f"could not start Chrome via Playwright: {exc}")
    try:
        with console.status("Reading the form...") if console.is_terminal else _null():
            read = open_form(ctx.new_page(), url)
    finally:
        ctx.close()
        pw.stop()
    if read.login:
        console.print("[red]the form needs a login; kestrel does not sign in for you[/red]")
    path = save_form(read, job_dir(ws.data_dir / "drafts", job))
    t = Table(box=None)
    for c in ("", "Field", "Type", "Options"):
        t.add_column(c, overflow="fold")
    for f in read.fields:
        t.add_row("*" if f.required else "", f.label or "[dim](no label)[/dim]", f.kind, ", ".join(f.options[:5]))
    console.print(t)
    if read.captcha:
        console.print("[yellow]this form has a CAPTCHA: you will solve it yourself when you submit[/yellow]")
    console.print(f"{len(read.fields)} fields saved to {path}. Next: `kestrel answers {job['num']}`.", highlight=False)
    store.close()


@app.command()
def apply(
    ref: str = typer.Argument(..., help="Job # (must be approved in `kestrel review`)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Fill and screenshot, then close; do not wait to submit."),
    wait: float = typer.Option(20, help="Minutes to wait for you to click Submit."),
):
    """Fill the approved application in Chrome. You check it and click Submit; kestrel records the receipt."""
    from kestrel import approval
    from kestrel.submit import fill, form_url, launch, open_form, wait_for_submit

    ws, store = _open()
    job = store.get(ref)
    if not job:
        console.print(f"[red]No job {ref}[/red]")
        raise typer.Exit(1)
    if job["source"] == MANUAL:
        console.print(MANUAL_HINT.format(num=job["num"]), highlight=False)
        raise typer.Exit(1)
    drafts_dir = ws.data_dir / "drafts"
    try:
        b = approval.check(store.db, drafts_dir, job)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    answers = json.loads(b.answers.read_text(encoding="utf-8"))["answers"] if b.answers else []
    out_dir = ws.data_dir / "applications" / approval.job_dir(drafts_dir, job).name
    out_dir.mkdir(parents=True, exist_ok=True)

    def stamp() -> str:  # each file named for when it was taken (local time, as on your clock)
        return datetime.now().strftime("%Y%m%d-%H%M%S")

    try:
        pw, ctx = launch(ws.data_dir / "browser", headless=False)
    except Exception as exc:  # noqa: BLE001 - Chrome or Playwright missing, or the profile is open
        _llm_fail(f"could not start Chrome via Playwright: {exc}")
    status = "dry-run"
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        read = open_form(page, form_url(job))
        if read.login:
            console.print("[red]the form asks you to sign in; sign in yourself, then run apply again[/red]")
            status = "login"
        else:
            rep = fill(page, read, answers, b.pdf)
            page.screenshot(path=str(out_dir / f"filled-{stamp()}.png"), full_page=True)
            console.print(f"filled {len(rep.filled)} field(s); resume: {rep.uploaded or '[red]not uploaded[/red]'}",
                          highlight=False)
            for x in rep.left_empty:
                console.print(f"  [red]required, no approved answer:[/red] {x}", highlight=False)
            for x in rep.problems:
                console.print(f"  [yellow]problem:[/yellow] {x}", highlight=False)
            if read.captcha:
                console.print("  [yellow]CAPTCHA on the form: solve it yourself[/yellow]")
            if approval.check(store.db, drafts_dir, job).content_hash != b.content_hash:
                raise ValueError("the approved files changed while filling; nothing to submit")
            if not dry_run:
                console.print(f"[bold]Check every field in Chrome and click Submit yourself.[/bold] Waiting up to "
                              f"{wait:g} min for the confirmation page...")
                status = wait_for_submit(page, wait)
                if status == "submitted":
                    receipt = out_dir / f"receipt-{stamp()}.png"
                    page.screenshot(path=str(receipt), full_page=True)
                    store.set_stage(job["id"], Stage.SUBMITTED)
                    store._event(job["id"], "applied", draft_version=b.version, content_hash=b.content_hash,
                                 receipt=str(receipt), filled=len(rep.filled), via="kestrel apply")
                    store.db.commit()
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        status = "error"
    finally:
        try:
            ctx.close()
        finally:
            pw.stop()
    msg = {"submitted": f"[green]submitted[/green]: receipt saved in {out_dir}",
           "dry-run": f"dry run: screenshot in {out_dir}; nothing submitted",
           "closed": "the browser was closed before a confirmation page; if you did submit, run "
                     f"`kestrel applied {job['num']}`",
           "timeout": f"no confirmation seen; if you submitted, run `kestrel applied {job['num']}`",
           "login": "stopped at a login page", "error": "stopped"}.get(status, status)
    console.print(msg, highlight=False)
    store.close()


# ---- agents -----------------------------------------------------------------------------------------

agent_app = typer.Typer(help="Let a coding agent (Claude Code, Codex, Copilot, Cursor, Gemini CLI) drive kestrel.",
                        no_args_is_help=True)
app.add_typer(agent_app, name="agent")


@agent_app.command("init")
def agent_init(force: bool = typer.Option(False, help="Replace playbook files you wrote yourself."),
               codex_home: bool = typer.Option(False, "--codex-home", help="Also add the slash commands to "
                                               "~/.codex/prompts (Codex reads prompts only from your home folder).")):
    """Write the agent playbook (AGENTS.md, CLAUDE.md, a Claude skill, ...) and MCP configs into this workspace."""
    from kestrel.agent import install

    ws, store = _open()
    store.close()
    home = (Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")) if codex_home else None
    for rel, state in install(ws.root, force, home):
        style = "green" if state in ("created", "updated") else "dim"
        console.print(f"[{style}]{state:>9}[/{style}] {rel}" if len(state) <= 9 else f"[dim]{rel}: {state}[/dim]",
                      highlight=False)
    console.print("\nOpen this folder in your agent and ask in plain words, e.g. [bold]\"find me new jobs and show "
                  "the shortlist\"[/bold], or type a slash command: /kestrel-find, /kestrel-score, /kestrel-why <#>, "
                  "/kestrel-prepare <#>, /kestrel-apply <#>, /kestrel-status, /kestrel-cycle. "
                  "Approval and Submit stay with you." + ("" if codex_home else
                  " (Codex: add --codex-home to install them as /prompts:kestrel-*.)"))


# ---- agent tasks ------------------------------------------------------------------------------------

tasks_app = typer.Typer(help="Agent mode: model tasks waiting for the coding agent that drives kestrel (no API key).",
                        invoke_without_command=True)
app.add_typer(tasks_app, name="tasks")


@tasks_app.callback()
def tasks_list(ctx: typer.Context, purpose: str = typer.Option(None, help="Only extract, match, draft, verify, "
                                                                         "answers or onboard tasks."),
               as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")):
    """List the tasks waiting for an agent."""
    if ctx.invoked_subcommand:
        return
    from kestrel.llm import tasks as T

    _, store = _open()
    rows = T.pending(store.db, purpose)
    store.close()
    if as_json:
        print(json.dumps([{"id": r["id"], "purpose": r["purpose"], "fresh_context": r["tier"] == "judge",
                           "job": f"#{r['num']} {r['company']}: {r['title']}" if r["num"] else None,
                           "previous_error": r["error"]} for r in rows], ensure_ascii=False, indent=1))
        return
    if not rows:
        console.print("No tasks waiting.")
        return
    t = Table(box=None)
    for c in ("Id", "Purpose", "Job", "Note"):
        t.add_column(c, overflow="fold")
    for r in rows:
        note = "judge: answer in a fresh context" if r["tier"] == "judge" else ""
        if r["error"]:
            note = (note + "; " if note else "") + "last answer was invalid"
        t.add_row(r["id"], r["purpose"], f"#{r['num']} {r['company']}: {r['title']}" if r["num"] else "", note)
    console.print(t)
    console.print(f"{len(rows)} waiting. `kestrel tasks show --json` prints them in full; `kestrel tasks answer "
                  "<id> <file>` or `--batch <file>` posts the answers.")


@tasks_app.command("show")
def tasks_show(ids: list[str] = typer.Argument(None, help="Task ids (default: all waiting)."),
               purpose: str = typer.Option(None, help="Only tasks with this purpose."),
               limit: int = typer.Option(None, help="At most this many."),
               as_json: bool = typer.Option(True, "--json/--text", help="JSON (default) or readable text.")):
    """Print waiting tasks in full: instructions, prompt, JSON schema."""
    from kestrel.llm import tasks as T

    _, store = _open()
    items = T.show(store.db, ids or None, purpose, limit)
    store.close()
    if as_json:
        print(json.dumps(items, ensure_ascii=False, indent=1))
        return
    for it in items:
        console.print(f"[bold]task {it['id']}[/bold] {it['purpose']} {it['job'] or ''}", highlight=False)
        console.print(it["instructions"], highlight=False, markup=False)
        console.print(f"--- system ---\n{it['system']}\n--- user ---\n{it['user']}\n--- schema {it['schema_name']} "
                      f"---\n{json.dumps(it['schema'])}\n", highlight=False, markup=False)


def _read_arg(path: str) -> str:
    import sys

    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


@tasks_app.command("answer")
def tasks_answer(task: str = typer.Argument(None, help="Task id."),
                 file: str = typer.Argument(None, help="JSON file with the answer ('-' reads stdin)."),
                 batch: str = typer.Option(None, help='One file for many tasks: {"<id>": <answer>, ...} '
                                                      '(or [{"id": ..., "output": ...}]).')):
    """Post an agent's JSON answer. It is validated against the task's schema, then cached for the next run."""
    from kestrel.llm import tasks as T

    if batch:
        raw = json.loads(_read_arg(batch))
        pairs = [(i["id"], i["output"]) for i in raw] if isinstance(raw, list) else list(raw.items())
    elif task and file:
        pairs = [(task, _read_arg(file))]
    else:
        console.print("Give a task id and a file, or --batch <file>.")
        raise typer.Exit(2)
    _, store = _open()
    bad = 0
    for tid, out in pairs:
        ok, msg = T.answer(store.db, tid, out)
        bad += not ok
        console.print(f"[green]ok[/green] {msg}" if ok else f"[red]rejected[/red] {msg}", highlight=False)
    left = len(T.pending(store.db))
    store.close()
    console.print(f"{len(pairs) - bad} accepted, {bad} rejected, {left} still waiting."
                  + (" Run the command that queued them again." if not left else ""))
    if bad:
        raise typer.Exit(1)


@tasks_app.command("clear")
def tasks_clear(answered: bool = typer.Option(False, "--answered", help="Only remove answered tasks.")):
    """Remove queued tasks (answers already cached are kept)."""
    from kestrel.llm import tasks as T

    _, store = _open()
    n = T.clear(store.db, answered)
    store.close()
    console.print(f"removed {n} task(s)")


# ---- answer bank ------------------------------------------------------------------------------------

bank_app = typer.Typer(help="Your answer bank: reusable answers to application questions, in your own words.",
                       invoke_without_command=True)
app.add_typer(bank_app, name="bank")


def _bank_rows(ws) -> list[dict]:
    from kestrel import bank as B

    data = B.load(ws.profile_path)
    saved = {k: v for k, v in (data.get("answer_bank") or {}).items()}
    derived = B.derive(data)
    rows = []
    for k in dict.fromkeys([*B.STANDARD_KEYS, *saved, *derived]):
        v = str(saved.get(k) or "").strip()
        src = ("from your CV" if v == str(derived.get(k) or "") else "you") if v else ""
        if not v and derived.get(k):
            v, src = derived[k], "from your CV"
        q = next((x.question for x in B.STANDARD if x.key == k), k.replace("_", " "))
        rows.append({"key": k, "question": q, "value": v, "source": src or "missing"})
    return rows


@bank_app.callback()
def bank_list(ctx: typer.Context, as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")):
    """Show the answer bank: what is filled (by you or from your CV) and what is missing."""
    if ctx.invoked_subcommand:
        return
    ws, store = _open()
    store.close()
    rows = _bank_rows(ws)
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    t = Table(box=None)
    for c in ("Key", "Answer", "From"):
        t.add_column(c, overflow="fold")
    for r in rows:
        style = {"you": "green", "from your CV": "cyan"}.get(r["source"], "yellow")
        t.add_row(r["key"], r["value"] or "[dim]-[/dim]", f"[{style}]{r['source']}[/{style}]")
    console.print(t)
    gaps = sum(r["source"] == "missing" for r in rows)
    if gaps:
        console.print(f"{gaps} missing: `kestrel bank fill` asks them (or your agent asks you in chat).")


def _ask_bank(ws) -> None:
    """Terminal: fill what the CV shows, then ask the standard questions it cannot answer."""
    from kestrel import bank as B

    got = B.fill_derived(ws.profile_path)
    if got:
        console.print(f"[dim]from your CV: {', '.join(f'{k}={v}' for k, v in got.items())}[/dim]", highlight=False)
    todo = B.missing(B.load(ws.profile_path))
    if not todo:
        return
    console.print("\n[bold]Answer bank[/bold]: questions application forms ask that your CV does not answer. "
                  "Your words are saved and reused on every form; Enter skips one.")
    values = {}
    for q in todo:
        v = typer.prompt(f"{q.question}" + (f" ({q.hint})" if q.hint else ""), default="", show_default=False)
        if v.strip():
            values[q.key] = v.strip()
    changed = B.set_values(ws.profile_path, values)
    console.print(f"[green]saved[/green] {len(changed)} answer(s) to answer_bank in {ws.profile_path.name}")


@bank_app.command("fill")
def bank_fill():
    """Fill the bank: copy what your CV shows, then ask the common questions it cannot answer."""
    import sys

    ws, store = _open()
    store.close()
    if not sys.stdin.isatty():
        from kestrel import bank as B

        got = B.fill_derived(ws.profile_path)
        todo = B.missing(B.load(ws.profile_path))
        console.print(f"filled {len(got)} from your CV; {len(todo)} need you. Not a terminal: "
                      "`kestrel bank missing --json` lists them, `kestrel bank set <key> \"<answer>\"` saves one.")
        return
    _ask_bank(ws)


@bank_app.command("missing")
def bank_missing(as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")):
    """The common questions the bank and your CV cannot answer yet (for an agent to ask you in chat)."""
    from kestrel import bank as B

    ws, store = _open()
    store.close()
    B.fill_derived(ws.profile_path)
    todo = B.missing(B.load(ws.profile_path))
    if as_json:
        print(json.dumps([{"key": q.key, "question": q.question, "hint": q.hint} for q in todo], ensure_ascii=False,
                         indent=1))
        return
    for q in todo:
        console.print(f"{q.key:22} {q.question}" + (f" [dim]({q.hint})[/dim]" if q.hint else ""), highlight=False)
    if not todo:
        console.print("Nothing missing.")


def _job_answers_path(ws, store, ref: str):
    from kestrel.approval import job_dir

    job = store.get(ref)
    if not job:
        console.print(f"[red]No job {ref}[/red]")
        raise typer.Exit(1)
    path = job_dir(ws.data_dir / "drafts", dict(job)) / "answers.json"
    if not path.exists():
        console.print(f"[red]No answers for #{job['num']} yet: run `kestrel answers {job['num']}`[/red]")
        raise typer.Exit(1)
    return job, path


def _pending(path) -> list[dict]:
    """A job's questions that still need the user (files and free-text writing excluded)."""
    from kestrel.answers import _is_free_text

    out = []
    for a in json.loads(path.read_text(encoding="utf-8"))["answers"]:
        if a["needs_review"] and not a["value"] and a.get("kind") != "file" and not _is_free_text(a["label"]):
            out.append({"qid": a["qid"], "label": a["label"], "options": a.get("options") or [],
                        "required": a.get("required", False), "note": a.get("note", "")})
    return out


def _apply_to_job(ws, path, pairs: list[tuple[str, str]]) -> int:
    """Put the user's answers into a job's answers.json (as their own) and learn them for later forms."""
    from kestrel import bank as B
    from kestrel.answers import _norm, save_edits

    labels = {_norm(a["label"]): a["qid"] for a in json.loads(path.read_text(encoding="utf-8"))["answers"]}
    edits = {labels[_norm(lab)]: v for lab, v in pairs if _norm(lab) in labels}
    n = save_edits(path, edits) if edits else 0
    B.learn(ws.profile_path, pairs)
    return n


@bank_app.command("set")
def bank_set(key: str = typer.Argument(None, help="Bank key (see `kestrel bank`), e.g. notice_period."),
             value: str = typer.Argument(None, help="Your answer, in your words."),
             question: str = typer.Option(None, "--question", "-q", help="Save the answer to this form question "
                                          "instead of a key (the bank learns it for later forms)."),
             job: str = typer.Option(None, "--job", help="Also put it into this job's answers (voids its approval).")):
    """Save one answer to the bank, in your words."""
    from kestrel import bank as B

    if question and value is None and key is not None:
        key, value = None, key  # `bank set -q "<question>" "<answer>"`
    if value is None or not (key or question):
        console.print("Give a key and an answer, or --question \"<question>\" and an answer.")
        raise typer.Exit(2)
    ws, store = _open()
    try:
        if job:
            j, path = _job_answers_path(ws, store, job)
            label = question or next((p["label"] for p in _pending(path) if B.key_for(p["label"]) == key), key)
            n = _apply_to_job(ws, path, [(label, value)])
            if key and not question:
                B.set_values(ws.profile_path, {key: value})
            console.print(f"saved; #{j['num']}: {n} answer(s) updated" + (" (approve again on the review page)"
                                                                          if n else ""), highlight=False)
        elif question:
            changed = B.learn(ws.profile_path, [(question, value)])
            console.print(f"saved as {', '.join(changed) or 'nothing (empty, too long or free-text writing)'}",
                          highlight=False)
        else:
            B.set_values(ws.profile_path, {key: value})
            console.print(f"saved {key}", highlight=False)
    finally:
        store.close()


@bank_app.command("ask")
def bank_ask(ref: str = typer.Argument(..., help="Job #: ask its questions that only you can answer."),
             as_json: bool = typer.Option(False, "--json", help="List them instead of asking (for an agent).")):
    """Ask the questions a job's form needs from you, save them to that job and to the bank."""
    ws, store = _open()
    try:
        job, path = _job_answers_path(ws, store, ref)
        todo = _pending(path)
        if as_json:
            print(json.dumps(todo, ensure_ascii=False, indent=1))
            return
        if not todo:
            console.print(f"#{job['num']}: nothing left that only you can answer.")
            return
        console.print(f"[bold]#{job['num']} {job['company']}[/bold]: {len(todo)} question(s) need you. Your answers "
                      "are saved to this job and to your answer bank for later forms; Enter skips one.",
                      highlight=False)
        pairs = []
        for p in todo:
            opts = f" [{' / '.join(p['options'][:8])}]" if p["options"] else ""
            v = typer.prompt(f"{p['label']}{opts}", default="", show_default=False)
            if v.strip():
                pairs.append((p["label"], v.strip()))
        n = _apply_to_job(ws, path, pairs)
        console.print(f"[green]saved[/green] {n} answer(s) to #{job['num']}" +
                      (" (approve again on the review page)" if n else ""), highlight=False)
    finally:
        store.close()


# ---- preferences, profile blocks and starter boards (so setup runs from an agent's chat) -------------

prefs_app = typer.Typer(help="Your job preferences (the filters), without editing master.yaml by hand.",
                        invoke_without_command=True)
app.add_typer(prefs_app, name="prefs")

_LIST_HINT = "comma-separated"


def _pref_fields() -> dict:
    from kestrel.models import Preferences

    return Preferences.model_fields


def _pref_value(key: str, raw: str):
    """Turn what the user said into the field's type: lists from commas, yes/no, whole numbers, none."""
    import types
    import typing

    field = _pref_fields()[key]
    text = raw.strip()
    ann = field.annotation
    optional = typing.get_origin(ann) in (typing.Union, types.UnionType)
    args = typing.get_args(ann) if optional else ()
    kind = next((a for a in args if a is not type(None)), str) if optional else ann
    if text.lower() in ("", "none", "null", "-", "any") and type(None) in args:
        return None
    if typing.get_origin(kind) is list or kind is list:
        return [x.strip() for x in text.split(",") if x.strip()]
    if kind is bool:
        if text.lower() in ("yes", "y", "true", "1", "on"):
            return True
        if text.lower() in ("no", "n", "false", "0", "off"):
            return False
        raise ValueError(f"{key}: say yes or no")
    if kind is int:
        digits = text.replace(",", "").replace("_", "")
        if not digits.isdigit():
            raise ValueError(f"{key}: a whole number, e.g. 1200000 (annual, no 'LPA')")
        return int(digits)
    return text.lower() if key.startswith("seniority") else text


@prefs_app.callback()
def prefs_show(ctx: typer.Context, as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")):
    """Show your preferences: what each filter is set to."""
    if ctx.invoked_subcommand:
        return
    from kestrel import bank as B

    ws, store = _open()
    store.close()
    prefs = B.load(ws.profile_path).get("preferences") or {}
    rows = [{"key": k, "value": prefs.get(k, f.default if f.default is not None else None),
             "type": _LIST_HINT if "list" in str(f.annotation) else str(f.annotation).replace("typing.", "")}
            for k, f in _pref_fields().items()]
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=1, default=str))
        return
    t = Table(box=None)
    for c in ("Key", "Value"):
        t.add_column(c, overflow="fold")
    for r in rows:
        v = ", ".join(r["value"]) if isinstance(r["value"], list) else r["value"]
        t.add_row(r["key"], "[dim]-[/dim]" if v in (None, "", []) else str(v))
    console.print(t)


@prefs_app.command("set")
def prefs_set(pairs: list[str] = typer.Argument(..., help='key value [key value ...], e.g. title_include '
                                                          '"ml engineer, ai engineer" seniority_max junior')):
    """Set preferences. Lists are comma-separated; yes/no for switches; 'none' clears one."""
    from pydantic import ValidationError

    from kestrel import bank as B
    from kestrel.models import Preferences

    if len(pairs) % 2:
        console.print("Give key value pairs, e.g. `kestrel prefs set seniority_max junior`.")
        raise typer.Exit(2)
    ws, store = _open()
    store.close()
    data = B.load(ws.profile_path)
    prefs = dict(data.get("preferences") or {})
    fields = _pref_fields()
    for key, raw in zip(pairs[::2], pairs[1::2], strict=True):
        if key not in fields:
            console.print(f"[red]unknown preference {key}[/red]; one of: {', '.join(fields)}")
            raise typer.Exit(2)
        try:
            prefs[key] = _pref_value(key, raw)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(2) from None
    try:
        Preferences(**prefs)
    except ValidationError as exc:
        console.print(f"[red]not saved:[/red] {exc.errors()[0]['loc'][0]}: {exc.errors()[0]['msg']}")
        raise typer.Exit(2) from None
    data["preferences"] = prefs
    B.save(ws.profile_path, data)
    console.print(f"saved {', '.join(pairs[::2])}. `kestrel filter` re-applies them to stored jobs.", highlight=False)


def _blocks(data: dict) -> list[dict]:
    out = []
    for r in data.get("experience") or []:
        out.append({"id": r.get("id"), "kind": "role", "name": f"{r.get('title', '')}, {r.get('company', '')}",
                    "dates": f"{r.get('start', '')} - {r.get('end', '')}", "facts": len(r.get("facts") or [])})
    for p in data.get("projects") or []:
        out.append({"id": p.get("id"), "kind": "project", "name": p.get("name", ""), "dates": "",
                    "facts": len(p.get("facts") or [])})
    return out


@profile_app.command("blocks")
def profile_blocks(as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")):
    """Your roles and projects (what the resume is built from), with ids for `kestrel profile drop`."""
    from kestrel import bank as B

    ws, store = _open()
    store.close()
    rows = _blocks(B.load(ws.profile_path))
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    t = Table(box=None)
    for c in ("Id", "Kind", "Name", "Dates", "Facts"):
        t.add_column(c, overflow="fold")
    for r in rows:
        t.add_row(r["id"], r["kind"], r["name"], r["dates"], str(r["facts"]))
    console.print(t)


@profile_app.command("drop")
def profile_drop(ids: list[str] = typer.Argument(..., help="Role or project ids from `kestrel profile blocks`.")):
    """Remove roles or projects you do not want on resumes (a backup of master.yaml is kept)."""
    from kestrel import bank as B

    ws, store = _open()
    store.close()
    data = B.load(ws.profile_path)
    known = {b["id"] for b in _blocks(data)}
    bad = [i for i in ids if i not in known]
    if bad:
        console.print(f"[red]no such role or project: {', '.join(bad)}[/red] (see `kestrel profile blocks`)")
        raise typer.Exit(2)
    gone_facts = set()
    for key in ("experience", "projects"):
        keep = []
        for b in data.get(key) or []:
            if b.get("id") in ids:
                gone_facts |= {f.get("id") for f in b.get("facts") or []}
            else:
                keep.append(b)
        data[key] = keep
    for s in data.get("skills") or []:  # skills no longer point at removed facts
        if isinstance(s, dict) and s.get("evidence"):
            s["evidence"] = [e for e in s["evidence"] if e not in gone_facts]
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    backup = ws.profile_path.with_name(f"master.{stamp}.bak.yaml")
    backup.write_text(ws.profile_path.read_text(encoding="utf-8"), encoding="utf-8")
    B.save(ws.profile_path, data)
    report = validate_profile(data)
    console.print(f"removed {', '.join(ids)} ({len(gone_facts)} facts); backup: {backup.name}"
                  + ("" if report.ok else f"; [red]profile now has errors[/red]: {report.errors[:2]}"), highlight=False)


@watch_app.command("starter")
def watch_starter(name: str = typer.Argument(None, help="A starter list: india-tech or ai-global."),
                  yes: bool = typer.Option(False, "--yes", "-y", help="Add it without asking.")):
    """Starter watchlists of company job boards; omit the name to see them."""
    from kestrel.starters import STARTERS

    ws, store = _open()
    store.close()
    if not name:
        for k, (desc, boards) in STARTERS.items():
            console.print(f"[bold]{k}[/bold] ({len(boards)} boards): {desc}", highlight=False)
        console.print("Add one with `kestrel watch starter <name> --yes`.")
        return
    if name not in STARTERS:
        console.print(f"[red]no starter {name}[/red]; one of: {', '.join(STARTERS)}")
        raise typer.Exit(2)
    desc, boards = STARTERS[name]
    current = ws.watchlist
    have = {r.partition("=")[0] for r in current}
    new = [b for b in boards if b.partition("=")[0] not in have]
    if not yes:
        console.print(f"{name}: {desc}\nwould add {len(new)} board(s): {', '.join(new)}", highlight=False)
        if not new or not typer.confirm("Add them?", default=True):
            return
    ws.config.setdefault("sources", {})["watchlist"] = current + new
    ws.save_config()
    console.print(f"added {len(new)} board(s); watchlist now has {len(current) + len(new)}.")


# ---- add: a job you paste in ---------------------------------------------------------------------

MANUAL = "manual"
MANUAL_HINT = ("kestrel cannot read or fill this job's form (you added it by hand). Apply at the job's link yourself "
               "with the resume PDF, then record it with `kestrel applied {num}`. For answers, save the form's "
               "questions one per line and run `kestrel answers {num} --questions <file>`.")


def _slug(text: str) -> str:
    import re

    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "company"


@app.command()
def add(
    title: str = typer.Option(..., "--title", "-t", help="The job title, as the posting says it."),
    company: str = typer.Option(..., "--company", "-c", help="The company, as the posting says it."),
    file: Path = typer.Option(None, "--file", "-f", exists=True, dir_okay=False,
                              help="The job description as text. '-' or none: read it from stdin."),
    text: str = typer.Option(None, "--text", help="The job description, inline (a file is easier for long text)."),
    url: str = typer.Option("", "--url", help="Where the job is posted (Indeed, LinkedIn, a careers page...)."),
    location: str = typer.Option("", "--location", "-l", help="Location, as the posting says it."),
):
    """Add a job you found elsewhere by pasting its description. It is scored and tailored like any other."""
    import hashlib
    import sys

    from kestrel.filters import apply_filters
    from kestrel.models import ApplyMethod, JobPosting
    from kestrel.sanitize import sanitize_text
    from kestrel.urls import resolve_url

    body = text if text is not None else (file.read_text(encoding="utf-8") if file else sys.stdin.read())
    if len(body.strip()) < 200:
        console.print("[red]that description is too short to score[/red]; paste the whole posting "
                      "(what the job is, the requirements).")
        raise typer.Exit(2)
    ws, store = _open()
    if url:
        r = resolve_url(url, store.find_posting)
        if r.job_key and (row := store.get(r.job_key)):
            console.print(f"already stored as #{row['num']} {row['title']} at {row['company']} ({row['stage']}).",
                          highlight=False)
            store.close()
            return
        if r.ats and r.ats.slug:
            console.print(f"[yellow]this job is on {r.ats.source}:{r.ats.slug}[/yellow], a board kestrel reads "
                          f"itself: `kestrel watch add {r.ats.source}:{r.ats.slug}` then `kestrel discover` gets "
                          "it with form filling too. Adding the pasted copy anyway.", highlight=False)
    clean = sanitize_text(body)
    key = url.strip().lower() or f"{company.strip().lower()}|{title.strip().lower()}"
    ext = hashlib.sha1(key.encode()).hexdigest()[:12]
    job = JobPosting(source=MANUAL, company_slug=_slug(company), external_id=ext,
                     company=company.strip(), title=title.strip(), location=location.strip(),
                     description=clean.text, injection_flags=list(clean.flags), url=url.strip(),
                     apply_url=url.strip(),
                     apply_method=ApplyMethod.INDEED_ASSISTED if "indeed." in url.lower() else ApplyMethod.EXTERNAL)
    counts = store.upsert([job], force=True)
    row = store.get(job.id)
    if row["duplicate_of"]:
        other = store.get(row["duplicate_of"])
        console.print(f"the same role is already stored as #{other['num']} ({other['source']}); use that one: it "
                      "came from the company's board.", highlight=False)
        store.close()
        return
    try:
        res = apply_filters(job, ws.preferences())
        reasons = [] if res.passed else res.reasons
    except Exception:  # noqa: BLE001 - no valid preferences yet: nothing to warn about
        reasons = []
    store.set_stage(job.id, Stage.SHORTLISTED, [])
    verb = "added" if counts["new"] else "updated"
    console.print(f"{verb} #{row['num']} {job.title} at {job.company}; shortlisted. Next: `kestrel score "
                  f"--job {row['num']}`, then `kestrel draft {row['num']}`.", highlight=False)
    if reasons:
        console.print(f"[yellow]your filters would have left it out:[/yellow] {'; '.join(reasons)}", highlight=False)
    if clean.flags:
        console.print(f"[yellow]the text has instruction-shaped lines aimed at AI tools[/yellow] ({len(clean.flags)}); "
                      "they are treated as data.")
    console.print("[dim]kestrel cannot fill this job's form: you apply at its link with the resume PDF.[/dim]")
    store.close()
