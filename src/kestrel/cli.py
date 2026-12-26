"""kestrel command line."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import typer
from rich import box as box_mod
from rich.console import Console
from rich.table import Table

from kestrel import pipeline
from kestrel.config import NotInitialized, ProfileError, Workspace, init_workspace, load_workspace
from kestrel.http import RetryingClient
from kestrel.models import Stage
from kestrel.profile import validate_profile
from kestrel.resolver import _probe, find_companies
from kestrel.sources import SOURCES, parse_board_ref
from kestrel.store import Store, load_enrichment
from kestrel.urls import parse_ats_url, resolve_url

# Redirected output (a pipe, or the scheduled task's log file) would use the Windows ANSI code page
# and crash on the first job title outside it. Write UTF-8 instead.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure") and not _stream.isatty():
        _stream.reconfigure(encoding="utf-8", errors="replace")

app = typer.Typer(help="Find, score, tailor and apply to jobs. You approve every submission.",
                  no_args_is_help=True)
watch_app = typer.Typer(help="Manage the company watchlist.", no_args_is_help=True)
app.add_typer(watch_app, name="watch")
profile_app = typer.Typer(help="Work with the master profile.", no_args_is_help=True)
app.add_typer(profile_app, name="profile")
schedule_app = typer.Typer(help="Run discovery on a schedule (Task Scheduler or cron).", no_args_is_help=True)
app.add_typer(schedule_app, name="schedule")
# Redirected output (a log file, the scheduled task) is often cp1252 on Windows: a character it
# cannot encode must not crash the run, so replace it instead.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure") and (_stream.encoding or "").lower().replace("-", "") != "utf8":
        _stream.reconfigure(errors="replace")
console = Console()


def _status(message: str):
    """A spinner in a terminal; nothing when output is redirected."""
    return console.status(message) if console.is_terminal else contextlib.nullcontext()


def _prefs_or_exit(ws: Workspace):
    try:
        return ws.preferences()
    except ProfileError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None


def _open() -> tuple[Workspace, Store]:
    try:
        ws = load_workspace()
    except NotInitialized as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    other_city = (ws.config.get("dedupe") or {}).get("other_city", "link")
    return ws, Store(ws.db_path, other_city=other_city)


@app.command()
def init(path: Path = typer.Argument(Path("."), help="Folder to set up.")):
    """Create kestrel.yaml and a master profile template."""
    path.mkdir(parents=True, exist_ok=True)
    created = init_workspace(path.resolve())
    for p in created:
        console.print(f"[green]created[/green] {p}")
    if not created:
        console.print("Already set up; nothing changed.")
    console.print("\nNext: fill in [bold]data/profile/master.yaml[/bold] (at least `preferences`), "
                  "edit the watchlist in [bold]kestrel.yaml[/bold], then run [bold]kestrel discover[/bold]. "
                  "AI work (scoring, resumes) runs on your coding agent or your API key: "
                  "[bold]kestrel use agent[/bold] or [bold]kestrel use api[/bold].")


@watch_app.command("list")
def watch_list():
    """Show watched company boards."""
    ws, _ = _open()
    for ref in ws.watchlist:
        console.print(ref)


EMPTY_BOARD_HINT = "the slug may be wrong or the company changed ATS; try `kestrel watch find <company>`"


def probe_board(source, slug: str) -> int | None:
    """Jobs on a board right now, or None if the board does not answer."""
    client = RetryingClient(attempts=2)
    try:
        hit = _probe(client, source, slug)
    finally:
        client.close()
    return hit.job_count if hit else None


@watch_app.command("add")
def watch_add(
    refs: list[str] = typer.Argument(..., help="e.g. greenhouse:stripe lever:palantir ashby:openai=OpenAI"),
    check: bool = typer.Option(True, "--check/--no-check", help="Probe each board once and warn if it is empty."),
):
    """Add boards to the watchlist."""
    ws, store = _open()
    store.close()
    current = ws.watchlist
    for ref in refs:
        try:
            source, slug = parse_board_ref(ref)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from None
        if check:
            n = probe_board(source, slug)
            if not n:
                console.print(f"[yellow]warn[/yellow] {ref}: "
                              f"{'no such board' if n is None else '0 open jobs'}; {EMPTY_BOARD_HINT}")
            else:
                console.print(f"  {ref}: {n} open jobs")
        base = ref.partition("=")[0]
        current = [r for r in current if r.partition("=")[0] != base]  # replace, e.g. to add a name
        current.append(ref)
    ws.config.setdefault("sources", {})["watchlist"] = current
    ws.save_config()
    console.print(f"Watchlist now has {len(current)} boards.")


def _add_to_watchlist(ws: Workspace, refs: list[str]) -> list[str]:
    current = ws.watchlist
    for ref in refs:
        base = ref.partition("=")[0]
        current = [r for r in current if r.partition("=")[0] != base]
        current.append(ref)
    ws.config.setdefault("sources", {})["watchlist"] = current
    ws.save_config()
    return current


def _resolve_and_add(ws: Workspace, store: Store, names: list[str], yes: bool) -> int:
    """Probe every ATS for each company; add the confirmed boards. Returns boards added."""
    added = []
    with _status(f"Looking up {len(names)} compan{'y' if len(names) == 1 else 'ies'} "
                        f"on {', '.join(SOURCES)}..."):
        results = find_companies(names)
    for name in names:
        hits = results[name]
        if not hits:
            console.print(f"[yellow]{name}[/yellow]: no board found on {', '.join(SOURCES)}. "
                          "Try `kestrel watch from-url <careers URL>`.")
            continue
        for h in hits:
            console.print(f"  {name}: [bold]{h.board}[/bold]  {h.job_count} open jobs"
                          + (f"  (ATS name: {h.name})" if h.name and h.name.lower() != name.lower() else ""))
        best = hits[0]
        if len(hits) > 1 and hits[1].job_count > 0:
            console.print(f"  [yellow]Found on {len(hits)} ATSs.[/yellow] The one with the most jobs is the likely "
                          "live board; the others may be old.")
        if yes and best.job_count == 0:
            # Some ATSs answer for any slug; with nobody choosing, an empty match is not added.
            console.print(f"  [yellow]{name}: not added[/yellow], the only match has 0 open jobs (likely the wrong "
                          f"company). Add it by hand if you are sure: `kestrel watch add {best.board}`")
            continue
        picks = [best] if yes else [h for h in hits if typer.confirm(f"  Add {h.board}?", default=h is best)]
        for h in picks:
            display = name.strip()
            store.record_company(h.source, h.slug, display, h.job_count)
            added.append(h.board if h.source == "greenhouse" else f"{h.board}={display}")
    if added:
        current = _add_to_watchlist(ws, added)
        console.print(f"Added {', '.join(added)}. Watchlist now has {len(current)} boards.")
    return len(added)


@watch_app.command("find")
def watch_find(names: list[str] = typer.Argument(..., help='Company names, e.g. "Hugging Face" Ramp'),
               yes: bool = typer.Option(False, "--yes", "-y", help="Add the best match without asking.")):
    """Find companies' job boards by name, then add them."""
    ws, store = _open()
    _resolve_and_add(ws, store, names, yes)
    store.close()


@watch_app.command("from-url")
def watch_from_url(urls: list[str] = typer.Argument(..., help="Careers page or job posting URLs")):
    """Add boards from careers or job URLs (Greenhouse, Lever, Ashby, ...)."""
    ws, _ = _open()
    refs = []
    for url in urls:
        ref = parse_ats_url(url)
        if ref is None:
            console.print(f"[yellow]Not a supported ATS URL:[/yellow] {url}. If it is the company's own site, "
                          "open a job there and copy the link of the application page.")
            continue
        refs.append(ref.board)
        console.print(f"  {url} -> [bold]{ref.board}[/bold]")
    if refs:
        current = _add_to_watchlist(ws, refs)
        console.print(f"Watchlist now has {len(current)} boards. Run `kestrel discover`.")


@watch_app.command("import")
def watch_import(path: Path = typer.Argument(..., exists=True, help="CSV with a 'name' column (optional 'url'), "
                                                                    "or a text file with one company per line"),
                 yes: bool = typer.Option(False, "--yes", "-y", help="Add best matches without asking.")):
    """Resolve and add many companies from a file."""
    ws, store = _open()
    text = path.read_text(encoding="utf-8-sig")
    rows: list[dict] = []
    if "," in text.splitlines()[0] or text.splitlines()[0].strip().lower() in ("name", "company"):
        for row in csv.DictReader(io.StringIO(text)):
            row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            rows.append({"name": row.get("name") or row.get("company") or "", "url": row.get("url", "")})
    else:
        rows = [{"name": line.strip(), "url": ""} for line in text.splitlines() if line.strip()]
    by_url = [r for r in rows if r["url"] and parse_ats_url(r["url"])]
    if by_url:
        _add_to_watchlist(ws, [parse_ats_url(r["url"]).board + (f"={r['name']}" if r["name"] else "")
                               for r in by_url])
        console.print(f"Added {len(by_url)} board(s) from URLs.")
    names = [r["name"] for r in rows if r["name"] and r not in by_url]
    _resolve_and_add(ws, store, names, yes)
    store.close()


@watch_app.command("remove")
def watch_remove(refs: list[str]):
    """Remove boards from the watchlist."""
    ws, _ = _open()

    def bare(ref: str) -> str:  # "ashby:openai=OpenAI" -> "ashby:openai"; case-insensitive
        return ref.split("=", 1)[0].strip().lower()

    drop = {bare(r) for r in refs}
    current = [r for r in ws.watchlist if bare(r) not in drop]
    missing = drop - {bare(r) for r in ws.watchlist}
    for m in sorted(missing):
        console.print(f"[yellow]{m} is not in the watchlist[/yellow]")
    ws.config.setdefault("sources", {})["watchlist"] = current
    ws.save_config()
    console.print(f"Watchlist now has {len(current)} boards.")


@profile_app.command("validate")
def profile_validate():
    """Check master.yaml: schema, unique fact ids, evidence links, dates."""
    ws, _ = _open()
    if not ws.profile_path.exists():
        console.print(f"[red]No profile at {ws.profile_path}. Run `kestrel init`.[/red]")
        raise typer.Exit(1)
    report = validate_profile(ws.load_profile())
    for e in report.errors:
        console.print(f"[red]error[/red]   {e}")
    for w in report.warnings:
        console.print(f"[yellow]warning[/yellow] {w}")
    if report.ok:
        facts = len(report.profile.facts())
        console.print(f"[green]Profile OK[/green]: {len(report.profile.experience)} roles, {facts} facts, "
                      f"{len(report.warnings)} warning(s).")
    else:
        console.print(f"\n{len(report.errors)} error(s) in {ws.profile_path}")
        raise typer.Exit(1)


@app.command()
def discover(
    board: list[str] = typer.Option(None, "--board", "-b", help="Fetch only these boards."),
    no_filter: bool = typer.Option(False, help="Skip the hard filters after fetching."),
    digest_after: bool = typer.Option(False, "--digest", help="Send the digest of new shortlisted jobs afterwards."),
):
    """Fetch jobs from the watchlist, store them, then apply hard filters."""
    ws, store = _open()
    keep = None
    if not no_filter:
        _prefs_or_exit(ws)
        keep = pipeline.cheap_keep(ws, store)
        if store.migrated_from < 11 <= store.version:
            pipeline.compact(ws, store)

    def on_board(ref, status, detail):  # printed as each board finishes (PF5)
        if status == "fail":
            console.print(f"  [red]fail[/red]      {ref}: {detail}")
        elif status == "empty":
            console.print(f"  [yellow]empty[/yellow]     {ref}: 0 jobs; {EMPTY_BOARD_HINT}")
        elif status == "unchanged":
            console.print(f"  [dim]unchanged[/dim] {ref}: {detail} jobs")
        else:
            console.print(f"  [green]ok[/green]        {ref}: {detail} jobs")

    res = pipeline.discover(ws, store, board or None, keep=keep, on_board=on_board)
    boards = f"; {len(res.not_modified)} board(s) unchanged" if res.not_modified else ""
    console.print(f"\nnew {res.new}, updated {res.updated}, unchanged {res.unchanged}, duplicates {res.duplicate}, "
                  f"closed {res.closed}{boards}")
    if not no_filter:
        counts = pipeline.run_filters(ws, store)
        console.print(f"filters: {counts['shortlisted']} shortlisted, {counts['filtered_out']} filtered out")
        with _status("Fetching descriptions for shortlisted jobs..."):
            hydrated = pipeline.hydrate_shortlisted(ws, store)
        if hydrated:
            left = store.stage_counts().get("shortlisted", {}).get("open", 0)
            console.print(f"fetched {hydrated} description(s); {left} still shortlisted after re-filtering")
    if digest_after:
        _send_digest(ws, store, dry_run=False, everything=False)
    store.close()


def _send_digest(ws: Workspace, store: Store, dry_run: bool, everything: bool) -> None:
    from kestrel import notify
    try:
        settings = notify.settings(ws.config)
    except notify.NotifyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from None
    rows = store.newly_shortlisted(None if everything else store.last_digest())
    d = notify.build(rows)
    if dry_run:
        console.print(d.title + "\n" + d.body, markup=False)
        console.print(f"(dry run: would send to {', '.join(settings['channels'])})")
        return
    if not rows:
        console.print("digest: no new shortlisted jobs since the last digest")
        store.record_digest(0, {})
        return
    results = notify.send(d, settings, echo=lambda text: console.print(text, markup=False))
    store.record_digest(d.count, results)
    for ch, res in results.items():
        if res != "ok":
            console.print(f"[yellow]digest via {ch} failed:[/yellow] {res}")


@app.command()
def digest(
    dry_run: bool = typer.Option(False, "--dry-run", help="Print it; send nothing and keep the last-digest mark."),
    everything: bool = typer.Option(False, "--all", help="Include every open shortlisted job, not just new ones."),
):
    """Send new shortlisted jobs (since the last digest) to the channels in kestrel.yaml."""
    ws, store = _open()
    try:
        _send_digest(ws, store, dry_run, everything)
    finally:
        store.close()


@schedule_app.command("install")
def schedule_install(
    every: str = typer.Option("6h", "--every", help="How often, in whole hours (1h-24h)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be registered; change nothing."),
):
    """Register `kestrel discover --digest` with Task Scheduler (Windows) or cron."""
    from kestrel import schedule
    ws, store = _open()
    store.close()
    try:
        hours = schedule.parse_every(every)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from None
    if dry_run:
        runner = schedule.write_runner(ws.root, ws.data_dir)
        what = (" ".join(schedule.install_command(ws.root, runner, hours)) if sys.platform == "win32"
                else "crontab: " + schedule.cron_line(ws.root, runner, hours))
        console.print(f"would register: {what}\nrunner: {runner}", markup=False)
        return
    try:
        name = schedule.install(ws.root, ws.data_dir, hours)
    except (RuntimeError, OSError) as exc:
        console.print(f"[red]could not register the task:[/red] {exc}")
        raise typer.Exit(1) from None
    console.print(f"Scheduled task {name}: discover --digest every {hours}h. "
                  f"Log: {ws.data_dir / 'logs' / 'schedule.log'}. Remove with `kestrel schedule remove`.")


@schedule_app.command("remove")
def schedule_remove():
    """Remove this workspace's scheduled task."""
    from kestrel import schedule
    ws, store = _open()
    store.close()
    console.print("Removed." if schedule.remove(ws.root) else "No scheduled task for this workspace.")


@schedule_app.command("show")
def schedule_show():
    """Show this workspace's scheduled task, if any."""
    from kestrel import schedule
    ws, store = _open()
    store.close()
    console.print(schedule.show(ws.root) or "No scheduled task for this workspace.", markup=False)


@app.command("filter")
def filter_cmd(all_: bool = typer.Option(False, "--all", help="Re-check jobs already sorted.")):
    """Apply hard filters from master.yaml preferences."""
    ws, store = _open()
    _prefs_or_exit(ws)
    counts = pipeline.run_filters(ws, store, refilter=all_)
    console.print(f"{counts['shortlisted']} shortlisted, {counts['filtered_out']} filtered out")
    # Jobs stored without a description (they failed a cheap filter before) and now pass get one.
    with _status("Fetching descriptions for newly shortlisted jobs..."):
        hydrated = pipeline.hydrate_shortlisted(ws, store)
    if hydrated:
        left = store.stage_counts().get("shortlisted", {}).get("open", 0)
        console.print(f"fetched {hydrated} description(s); {left} shortlisted after re-filtering")
    if all_:
        pipeline.compact(ws, store)
    store.close()


@app.command("enrich")
def enrich_cmd(force: bool = typer.Option(False, help="Recompute every job, not only stale ones.")):
    """Re-run location, pay, sponsorship, clearance and seniority parsing on stored jobs."""
    _, store = _open()
    n = store.reenrich(force=force)
    console.print(f"Enriched {n} job(s).")
    store.close()


@app.command()
def jobs(
    stage: list[str] = typer.Option(["shortlisted"], "--stage", "-s",
                                    help=f"One or more of: {', '.join(s.value for s in Stage)}, or 'all'."),
    company: str = typer.Option(None, "--company", "-c"),
    search: str = typer.Option(None, "--search", "-q", help="Text in title or description."),
    limit: int = typer.Option(50, "--limit", "-n"),
    include_closed: bool = typer.Option(False, "--include-closed", help="Also list jobs no longer posted."),
    wide: bool = typer.Option(False, "--wide", "-w", help="Every column, nothing truncated."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output (for agents and scripts)."),
):
    """List jobs. ! marks a posting with instruction-shaped text aimed at AI tools (see `show`)."""
    _, store = _open()
    stages = None if "all" in stage else stage
    rows = store.query(stages=stages, company=company, search=search, limit=limit, open_only=not include_closed)
    if as_json:
        print(json.dumps([job_summary(store, r) for r in rows], ensure_ascii=False, indent=1))
        store.close()
        return
    table = Table(show_lines=False, box=None if not wide else box_mod.SQUARE, pad_edge=False)
    cols = ["#", "", "Company", "Title", "Location", "Posted", "Legit"] + (["Apply via", "Stage"] if wide else [])
    for col in cols:
        table.add_column(col, overflow="fold" if wide else "ellipsis", no_wrap=not wide)
    cut = (lambda s, n: s) if wide else (lambda s, n: s if len(s) <= n else s[:n - 1] + "…")
    for r in rows:
        loc = (r["location"] or "") + (" [remote]" if r["remote"] else "")
        cells = [str(r["num"]), "[red]![/red]" if r["injection_flags"] not in (None, "[]") else "",
                 cut(r["company"], 16), cut(r["title"], 48), cut(loc, 28), (r["posted_at"] or "")[:10],
                 _LEGIT_STYLE.get(r["legitimacy"], "")]
        table.add_row(*cells, *([r["apply_method"], r["stage"]] if wide else []))
    console.print(table)
    console.print(f"{len(rows)} shown" + ("" if wide else "  (--wide for every column)"))
    store.close()


def job_summary(store, r) -> dict:
    """One job as plain data: what an agent needs to show a row and decide the next step."""
    enrich = json.loads(r["enrich_json"]) if r["enrich_json"] else {}
    sen = enrich.get("seniority") or {}
    s = store.db.execute("SELECT score, tier FROM scores WHERE job_id = ?", (r["id"],)).fetchone()
    return {"num": r["num"], "company": r["company"], "title": r["title"], "location": r["location"] or "",
            "remote": bool(r["remote"]), "posted": (r["posted_at"] or "")[:10], "stage": r["stage"],
            "level": sen.get("level"), "years_min": sen.get("years_min"),
            "score": s["score"] if s else None, "tier": s["tier"] if s else None,
            "apply_via": r["apply_method"], "url": r["url"], "legitimacy": r["legitimacy"],
            "ai_text_flag": r["injection_flags"] not in (None, "[]")}


_LEGIT_STYLE = {"high": "high", "medium": "[yellow]medium[/yellow]", "low": "[red]low[/red]"}


@app.command()
def show(ref: str = typer.Argument(..., help="Job # from `kestrel jobs`, or full id.")):
    """Show one job in full."""
    _, store = _open()
    r = store.get(ref)
    if not r:
        console.print("[red]No such job.[/red]")
        raise typer.Exit(1) from None
    console.print(f"[bold]{r['title']}[/bold] at [bold]{r['company']}[/bold]  (#{r['num']}, {r['id']})")
    console.print(f"Location: {r['location']}{' (remote)' if r['remote'] else ''}   Type: {r['employment_type']}")
    if r["compensation"]:
        console.print(f"Compensation: {r['compensation']}")
    status = "open" if r["is_open"] else f"CLOSED {r['closed_at'][:10]}"
    console.print(f"Posted: {r['posted_at']}   Stage: {r['stage']}   Listing: {status}"
                  + (f" (reopened {r['reopened_count']}x)" if r["reopened_count"] else ""))
    flags = json.loads(r["injection_flags"] or "[]")
    if flags:
        console.print("[bold red]! This posting contains text aimed at AI tools. The employer may be screening "
                      "for AI-written applications; kestrel never follows instructions in a posting.[/bold red]")
        console.print(f"[red]Sanitizer flagged {len(flags)} item(s):[/red]")
        for f in flags[:10]:
            console.print(f"  [red]![/red] {f}", markup=False)
    if r["repost_of"]:
        console.print(f"[yellow]Repost[/yellow] #{r['repost_count']} of {r['repost_of']}")
    if r["already_applied"]:
        console.print("[yellow]You already applied to this role under another listing.[/yellow]")
    if r["signals_json"]:
        sig = json.loads(r["signals_json"])
        listed = (f"listed {sig['days_listed']} days (from {sig['days_listed_from']})"
                  if sig["days_listed"] is not None else "listing age unknown")
        console.print(f"Legitimacy: {_LEGIT_STYLE[sig['legitimacy']]}; {listed}"
                      + "".join(f"; {x}" for x in sig["reasons"] if not x.startswith("listed ")))
    reasons = json.loads(r["filter_reasons"])
    if reasons:
        console.print(f"Filter notes: {'; '.join(reasons)}")
    e = load_enrichment(r)
    if e:
        loc = e.location
        scope = {"global": "anywhere", "unknown": "region not stated"}.get(loc.remote_scope,
                                                                          ", ".join(loc.remote_regions))
        remote = (f"remote ({scope})"
                  if loc.remote else "on-site" + (" / hybrid" if loc.hybrid else ""))
        pay = (f"{e.comp.currency} {e.comp.annual_min:,.0f}-{e.comp.annual_max:,.0f}/yr ({e.comp.source})"
               if e.comp else "not stated")
        console.print(f"Parsed: {remote}; countries {', '.join(loc.countries) or '?'}; pay {pay}; "
                      f"sponsorship {e.sponsorship.status}; clearance {e.clearance.status}; "
                      f"seniority {e.seniority.level or '?'}"
                      + (f", {e.seniority.years_min}+ yrs" if e.seniority.years_min else ""))
    console.print(f"Posting: {r['url']}\nApply:   {r['apply_url']} ({r['apply_method']})\n")
    console.print(r["description"])
    store.close()


@app.command()
def outcome(
    ref: str = typer.Argument(..., help="Job # from `kestrel jobs`, or full id."),
    result: str = typer.Argument(..., help="rejected | interview | offer | withdrawn | ghosted"),
    note: str = typer.Option("", "--note", help="Free text, kept with the event."),
):
    """Record what happened with an application. A rejection starts the company cooldown."""
    ws, store = _open()
    row = store.get(ref)
    if not row:
        console.print("[red]No such job.[/red]")
        raise typer.Exit(1)
    try:
        store.record_outcome(row["id"], result, note)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from None
    console.print(f"Recorded: {row['title']} at {row['company']}: {result}")
    if result == "rejected":
        prefs = _prefs_or_exit(ws)
        if prefs.company_cooldown_days:
            hidden = pipeline.apply_company_limits(ws, store)
            console.print(f"{row['company']} is on cooldown for {prefs.company_cooldown_days} days; "
                          f"{hidden} shortlisted job(s) there hidden.")
        else:
            console.print("Set company_cooldown_days in your preferences to hide this company for a while.")
    store.close()


@app.command()
def resolve(urls: list[str] = typer.Argument(..., help="Job or apply links from anywhere")):
    """Map job links to their canonical ATS posting and how they can be applied to."""
    _, store = _open()
    for url in urls:
        r = resolve_url(url, store.find_posting)
        console.print(f"[bold]{url}[/bold]")
        if r.ats:
            console.print(f"  ATS: {r.ats.source}" + (f", board {r.ats.board}" if r.ats.slug else "")
                          + (f", job {r.ats.job_id}" if r.ats.job_id else ""))
        console.print(f"  apply via: {r.apply_method}")
        if r.job_key:
            row = store.get(r.job_key)
            console.print(f"  in database: #{row['num']} {row['title']} at {row['company']} ({row['stage']})")
        if r.note:
            console.print(f"  note: {r.note}")
    store.close()


@app.command()
def doctor(fix: bool = typer.Option(False, "--fix", help="Compact the database (drop unneeded text, VACUUM).")):
    """Check config, profile, database and board health."""
    ws, store = _open()
    if fix:
        try:
            out = pipeline.compact(ws, store)
        except ProfileError:
            out = store.compact([])
        size = store.vacuum()
        console.print(f"fixed: {out['light']} description(s) dropped from filtered-out jobs, {out['repacked']} raw "
                      f"payload(s) compressed, {out['raw_dropped']} old payload(s) removed; database is "
                      f"{size / 1e6:.1f} MB")
    problems = warnings = 0

    def line(ok: bool, text: str, warn: bool = False):
        nonlocal problems, warnings
        tag = "[green]ok[/green]  " if ok else ("[yellow]warn[/yellow]" if warn else "[red]fail[/red]")
        problems += 0 if ok or warn else 1
        warnings += 1 if not ok and warn else 0
        console.print(f"{tag}  {text}")

    line(True, f"config {ws.root / 'kestrel.yaml'}")
    bad_refs = []
    for ref in ws.watchlist:
        try:
            parse_board_ref(ref)
        except ValueError:
            bad_refs.append(ref)
    line(not bad_refs, f"watchlist: {len(ws.watchlist)} boards" + (f", invalid: {bad_refs}" if bad_refs else ""))
    try:
        ws.preferences()
        line(True, "preferences valid")
    except ProfileError as exc:
        line(False, str(exc))
    report = validate_profile(ws.load_profile())
    line(report.ok, "profile complete" if report.ok else
         f"profile has {len(report.errors)} error(s); run `kestrel profile validate`")
    integrity = store.db.execute("PRAGMA quick_check").fetchone()[0]
    line(integrity == "ok", f"database {ws.db_path} (schema v{store.version})"
         + ("" if integrity == "ok" else f": integrity check failed: {integrity}"))
    try:
        probe = ws.data_dir / ".kestrel-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        free_gb = shutil.disk_usage(ws.data_dir).free / 1e9
        line(free_gb >= 0.5, f"data folder {ws.data_dir} writable, {free_gb:.1f} GB free",
             warn=free_gb >= 0.1)
    except OSError as exc:
        line(False, f"data folder {ws.data_dir} not writable: {exc}")

    health = store.board_health()
    watched = {(src.name, slug) for src, slug in (parse_board_ref(r) for r in ws.watchlist if r not in bad_refs)}
    for h in health:
        if (h["source"], h["slug"]) not in watched:
            continue
        ok = h["status"] == "ok"
        if ok:
            detail = f"{h['job_count']} jobs, last ok {(h['last_ok'] or 'never')[:16]}"
        elif h["status"] == "emptied":
            detail = f"emptied: was {h['peak_job_count'] or h['prev_job_count']} jobs, now 0"
        elif h["status"] == "empty":
            detail = f"empty: 0 jobs on every fetch; {EMPTY_BOARD_HINT}"
        else:
            detail = f"{h['status']}: {h['consecutive_failures']} failure(s) in a row, {h['last_error'] or ''}"
        line(ok, f"board {h['source']}:{h['slug']}: {detail}", warn=h["status"] in ("erroring", "emptied", "empty"))
    never = watched - {(h["source"], h["slug"]) for h in health}
    if never:
        names = ", ".join(f"{s}:{slug}" for s, slug in sorted(never))
        line(False, f"never fetched: {names} (run `kestrel discover`)", warn=True)
    if problems:
        console.print(f"\n{problems} problem(s)" + (f", {warnings} warning(s)." if warnings else "."))
    elif warnings:
        console.print(f"\nNo failures; {warnings} warning(s) to look at.")
    else:
        console.print("\nAll checks passed.")
    store.close()
    raise typer.Exit(1 if problems else 0)


_TRACKER_STAGES = [s.value for s in Stage if s not in (Stage.DISCOVERED, Stage.FILTERED_OUT)]


@app.command()
def export(
    fmt: str = typer.Option("csv", "--format", "-f", help="csv (opens in Excel) or md"),
    stage: list[str] = typer.Option(None, "--stage", "-s",
                                    help="Stages to include (default: shortlisted and later; 'all' for every job)."),
    include_closed: bool = typer.Option(False, "--include-closed", help="Also export jobs no longer posted."),
    out: Path = typer.Option(None, "--out", "-o", help="Output file (default: data/exports/kestrel-<date>.<ext>)."),
):
    """Write a tracker of your jobs as CSV or Markdown."""
    from kestrel import export as export_mod
    if fmt not in ("csv", "md"):
        console.print("[red]--format must be csv or md[/red]")
        raise typer.Exit(2)
    ws, store = _open()
    stages = None if stage and "all" in stage else (stage or _TRACKER_STAGES)
    rows = store.query(stages=stages, limit=None, open_only=not include_closed)
    text = export_mod.to_csv(rows) if fmt == "csv" else export_mod.to_markdown(rows)
    store.close()
    if out is None:
        out = ws.data_dir / "exports" / f"kestrel-{datetime.now():%Y-%m-%d}.{fmt}"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", newline="")
    console.print(f"{len(rows)} job(s) written to {out}")


@app.command()
def stats():
    """Counts by stage, and the most common reasons jobs were filtered out."""
    _, store = _open()
    console.print(f"{'stage':>14}  {'open':>6}  {'closed':>6}")
    for stage_name, n in sorted(store.stage_counts().items()):
        console.print(f"{stage_name:>14}  {n['open']:>6}  {n['closed']:>6}")
    alerts = store.events(kind="alert")
    if alerts:
        console.print(f"\n[yellow]{len(alerts)} alert(s):[/yellow]")
        for a in alerts[-10:]:
            console.print(f"  {a['at'][:10]}  {json.loads(a['detail_json']).get('message', '')}")
    reasons = Counter()
    for r in store.query(stages=[Stage.FILTERED_OUT.value], limit=None):
        for reason in json.loads(r["filter_reasons"]):
            # group variable parts: "location 'X' not in ...", "duplicate of <id>"
            key = reason.split(" '")[0] if reason.startswith("location") else reason
            for prefix in ("duplicate", "already applied"):
                if key.startswith(prefix):
                    key = prefix
            reasons[key] += 1
    if reasons:
        console.print("\nTop filter reasons:")
        for reason, n in reasons.most_common(8):
            console.print(f"  {n:>5}  {reason}")
    store.close()


from kestrel import cli_stage2 as _stage2  # noqa: E402, F401  (registers setup, score, why, draft, cost, llm)

if __name__ == "__main__":
    app()
