"""SQLite persistence for jobs, their pipeline stage and their history."""

from __future__ import annotations

import json
import sqlite3
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

from kestrel.enrich import ENRICH_VERSION, Enrichment, dump_enrichment, enrich, enrich_raw
from kestrel.enrich.geo import expand
from kestrel.migrations import jd_hash, migrate
from kestrel.models import JobPosting, Stage
from kestrel.normalize import normalize_company

_CONTENT_COLS = (
    "company", "title", "location", "remote", "workplace_type", "department", "employment_type",
    "description", "compensation", "url", "apply_url", "apply_method", "posted_at", "fingerprint", "raw",
    "jd_hash", "posted_at_source", "enrich_json", "injection_flags",
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _content(job: JobPosting) -> dict:
    e = job.enrichment or enrich(job)
    return {
        "company": job.company,
        "title": job.title,
        "location": job.location,
        # One source of truth: the parsed location. The adapter's flag is only an input to it
        # (Ashby marks hybrid jobs isRemote=true; hybrid is never remote).
        "remote": int(e.location.remote),
        "workplace_type": job.workplace_type,
        "department": job.department,
        "employment_type": job.employment_type,
        "description": job.description,
        "compensation": job.compensation,
        "url": job.url,
        "apply_url": job.apply_url,
        "apply_method": job.apply_method.value,
        # normalize to UTC so string ordering in SQL is chronological
        "posted_at": job.posted_at.astimezone(UTC).isoformat() if job.posted_at else None,
        "fingerprint": job.fingerprint,
        "raw": pack_raw(job.raw),
        "jd_hash": jd_hash(job.description),
        "posted_at_source": job.posted_at_source,
        "enrich_json": dump_enrichment(e),
        "injection_flags": json.dumps(job.injection_flags, ensure_ascii=False),
    }


def same_place(a: Enrichment | None, b: Enrichment | None) -> bool:
    """Do two listings of the same role describe overlapping locations?"""
    if a is None or b is None:
        return True
    la, lb = a.location, b.location
    if la.remote and lb.remote:
        if {"global", "unknown"} & {la.remote_scope, lb.remote_scope}:
            return True
        return bool(expand(la.remote_regions) & expand(lb.remote_regions))
    # Compare at city/state level when both sides name one (including names not in our tables:
    # "Kitsap, WA" vs "New York, NY" must not fall back to "both US").
    ca = {c.lower() for c in la.cities} | set(la.places)
    cb = {c.lower() for c in lb.cities} | set(lb.places)
    if ca and cb:
        return bool(ca & cb)
    if la.countries and lb.countries:
        return bool(set(la.countries) & set(lb.countries))
    return not (ca or cb or la.countries or lb.countries)  # both unknown: assume same


class Store:
    def __init__(self, path: Path, other_city: str = "link"):
        """other_city: what to do with the same role listed in a different city:
        'link' (keep it, sibling_of points at the first) or 'drop' (treat as duplicate)."""
        self.other_city = other_city
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=5)
        self.db.row_factory = sqlite3.Row
        # WAL: `kestrel jobs` can read while discover writes (PF5).
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.migrated_from, self.version = migrate(self.db)
        if self.migrated_from < 6 <= self.version:
            # Fingerprints changed in v6: re-link rows stored before it. Linking compares
            # locations, so rows must be enriched first.
            self.reenrich()
            self.relink()
        if self.migrated_from < 10 <= self.version:
            self.update_signals()

    def close(self):
        self.db.close()

    # ---- events -------------------------------------------------------------

    def _event(self, job_id: str | None, kind: str, from_stage: str | None = None,
               to_stage: str | None = None, **detail):
        self.db.execute(
            "INSERT INTO events (job_id, at, kind, from_stage, to_stage, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, _now(), kind, from_stage, to_stage, json.dumps(detail, ensure_ascii=False)),
        )

    def events(self, job_id: str | None = None, kind: str | None = None) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM events WHERE 1=1", []
        if job_id:
            sql += " AND job_id = ?"
            args.append(job_id)
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        return self.db.execute(sql + " ORDER BY id", args).fetchall()

    # ---- writes -------------------------------------------------------------

    def upsert(self, jobs: list[JobPosting], keep=None, force: bool = False) -> dict[str, int]:
        """Insert new jobs, refresh changed ones, and touch unchanged ones. One transaction.

        Unchanged (same change key and enrichment version as the stored row): only last_seen
        moves, in one batched UPDATE (PF2). force writes every job (hydration). A job with a
        pending description is rendered only if keep(job) is true (it passed the cheap filters);
        otherwise it is stored as a light row without one, and hydrated if it ever passes.
        Returns counts of new/updated/duplicate/unchanged."""
        counts = {"new": 0, "updated": 0, "duplicate": 0, "unchanged": 0}
        now = _now()
        known = self._known([j.id for j in jobs])
        touch = []
        with self.db:
            for job in jobs:
                k = known.get(job.id)
                if (not force and k and k["is_open"] and job.change_key and k["raw_hash"] == job.change_key
                        and k["ev"] == ENRICH_VERSION):
                    touch.append(job.id)
                    continue
                if job.pending:
                    if keep is None or keep(job):
                        job.materialize()
                        job.enrichment = None  # recompute with the description
                    else:
                        job.defer(None)
                        job.raw = enrich_raw(job.source, job.raw)
                data = _content(job)
                existing = self.db.execute(
                    "SELECT stage, jd_hash, description, is_open, injection_flags, raw_hash, hydrated FROM jobs"
                    " WHERE id = ?", (job.id,)
                ).fetchone()
                data["raw_hash"] = job.change_key or None
                data["hydrated"] = int(bool(job.description))
                if existing and not job.description and existing["description"]:
                    # A list refresh without descriptions (SmartRecruiters, Greenhouse light list) must
                    # not wipe a hydrated one. If the item changed, the kept text is stale: re-hydrate.
                    job = job.model_copy(update={"description": existing["description"], "enrichment": None,
                                                 "injection_flags": json.loads(existing["injection_flags"])})
                    stale = existing["raw_hash"] != job.change_key or not existing["hydrated"]
                    data = {**_content(job), "raw_hash": job.change_key or None, "hydrated": int(not stale)}
                if existing:
                    self._update(job, data, existing, now)
                    counts["updated"] += 1
                else:
                    counts["duplicate" if self._insert(job, data, now) else "new"] += 1
            for i in range(0, len(touch), 500):
                chunk = touch[i:i + 500]
                self.db.execute(f"UPDATE jobs SET last_seen = ? WHERE id IN ({','.join('?' * len(chunk))})",
                                [now, *chunk])
        counts["unchanged"] = len(touch)
        return counts

    def _known(self, ids: list[str]) -> dict[str, sqlite3.Row]:
        out = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for r in self.db.execute(
                    "SELECT id, is_open, raw_hash, json_extract(enrich_json, '$.version') AS ev FROM jobs"
                    f" WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                out[r["id"]] = r
        return out

    def _update(self, job: JobPosting, data: dict, existing: sqlite3.Row, now: str):
        if existing["description"] and existing["jd_hash"] != data["jd_hash"]:  # not for first hydration
            self.db.execute(
                "INSERT INTO job_versions (job_id, replaced_at, jd_hash, description) VALUES (?, ?, ?, ?)",
                (job.id, now, existing["jd_hash"], existing["description"]),
            )
            self._event(job.id, "jd_changed", old_hash=existing["jd_hash"], new_hash=data["jd_hash"])
        if not existing["is_open"]:
            self.db.execute(
                "UPDATE jobs SET is_open = 1, closed_at = NULL, reopened_count = reopened_count + 1 WHERE id = ?",
                (job.id,),
            )
            self._event(job.id, "reopened", stage=existing["stage"])
        sets = ", ".join(f"{c} = :{c}" for c in (*_CONTENT_COLS, "raw_hash", "hydrated"))
        self.db.execute(
            f"UPDATE jobs SET {sets}, last_seen = :now WHERE id = :id",
            {**data, "now": now, "id": job.id},
        )

    def _match(self, job: JobPosting, data: dict) -> tuple[str, sqlite3.Row] | None:
        """Classify existing rows with the same role fingerprint, most important first:
        'applied' (you submitted this role, any city), 'duplicate' (open, same place),
        'repost' (closed, same place), 'sibling' (same role, another place)."""
        rows = self.db.execute(
            "SELECT id, stage, is_open, repost_count, enrich_json, sibling_of FROM jobs"
            " WHERE fingerprint = ? AND duplicate_of IS NULL AND id != ? ORDER BY num DESC",
            (job.fingerprint, job.id),
        ).fetchall()
        if not rows:
            return None
        mine = Enrichment.model_validate_json(data["enrich_json"])
        here = {r["id"]: same_place(mine, load_enrichment(r)) for r in rows}
        for kind, test in (
            ("applied", lambda r: r["stage"] == Stage.SUBMITTED),
            ("duplicate", lambda r: r["is_open"] and here[r["id"]]),
            ("repost", lambda r: not r["is_open"] and here[r["id"]]),
            ("sibling", lambda r: True),
        ):
            hit = next((r for r in rows if test(r)), None)
            if hit:
                if kind == "sibling" and self.other_city == "drop" and hit["is_open"]:
                    return "duplicate", hit
                return kind, hit
        return None

    def _insert(self, job: JobPosting, data: dict, now: str) -> bool:
        """Insert a new row. Returns True if it was recorded as a duplicate."""
        match = self._match(job, data)
        kind, other = match if match else (None, None)
        extra = {"duplicate_of": None, "repost_of": None, "repost_count": 0, "already_applied": 0,
                 "sibling_of": None}
        stage, reasons = Stage.DISCOVERED.value, []
        if kind == "duplicate":
            extra["duplicate_of"] = other["id"]
            stage, reasons = Stage.FILTERED_OUT.value, [f"duplicate of {other['id']}"]
        elif kind == "repost":
            extra.update(repost_of=other["id"], repost_count=other["repost_count"] + 1)
        elif kind == "sibling":
            extra["sibling_of"] = other["sibling_of"] or other["id"]  # same role, other city: kept, linked
        elif kind == "applied":
            # Kept as its own row (it may be a fresh req) but out of scoring by default.
            extra["already_applied"] = 1
            stage, reasons = Stage.FILTERED_OUT.value, [f"already applied (as {other['id']})"]

        cols = ["id", "source", "company_slug", "external_id", *_CONTENT_COLS, "raw_hash", "hydrated", *extra,
                "stage", "filter_reasons", "first_seen", "last_seen"]
        self.db.execute(
            f"INSERT INTO jobs ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})",
            {
                **data,
                **extra,
                "id": job.id,
                "source": job.source,
                "company_slug": job.company_slug,
                "external_id": job.external_id,
                "stage": stage,
                "filter_reasons": json.dumps(reasons),
                "first_seen": now,
                "last_seen": now,
            },
        )
        self._event(job.id, "discovered", None, stage, match=kind, match_id=other["id"] if other else None)
        return kind == "duplicate"

    # A closing job in one of these stages has work riding on it: raise an alert.
    ALERT_ON_CLOSE = (Stage.DRAFTED.value, Stage.APPROVED.value)

    def close_missing(self, source: str, company_slug: str, seen_ids: set[str]) -> int:
        """Mark open jobs from a board that was fetched successfully but no longer lists them.
        The stage is left alone, so scores and drafts survive if the job comes back."""
        rows = self.db.execute(
            "SELECT id, stage, title, company FROM jobs WHERE source = ? AND company_slug = ? AND is_open = 1",
            (source, company_slug),
        ).fetchall()
        gone = [r for r in rows if r["id"] not in seen_ids]
        now = _now()
        with self.db:
            for r in gone:
                self.db.execute("UPDATE jobs SET is_open = 0, closed_at = ? WHERE id = ?", (now, r["id"]))
                self._event(r["id"], "closed", stage=r["stage"])
                if r["stage"] in self.ALERT_ON_CLOSE:
                    self._event(r["id"], "alert", stage=r["stage"],
                                message=f"{r['title']} at {r['company']} closed while {r['stage']}")
            if gone:
                self._promote_orphans()
        return len(gone)

    def _promote_orphans(self) -> int:
        """A duplicate or sibling whose canonical job closed must not vanish with it. The oldest
        open copy becomes canonical (a duplicate goes back to DISCOVERED to be filtered on its
        own); the other open copies are re-pointed at it. Idempotent. Runs inside a transaction."""
        promoted = 0
        for link in ("duplicate_of", "sibling_of"):
            groups = self.db.execute(
                f"SELECT j.{link} AS root, group_concat(j.id, char(31)) AS ids FROM jobs j"
                f" JOIN jobs c ON c.id = j.{link} WHERE j.is_open = 1 AND c.is_open = 0"
                f" GROUP BY j.{link}").fetchall()
            for g in groups:
                ids = g["ids"].split("\x1f")
                nums = dict(self.db.execute(
                    f"SELECT id, num FROM jobs WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall())
                head, *rest = sorted(ids, key=nums.get)
                if link == "duplicate_of":
                    self.db.execute("UPDATE jobs SET duplicate_of = NULL, stage = ?, filter_reasons = '[]'"
                                    " WHERE id = ?", (Stage.DISCOVERED.value, head))
                    self._event(head, "promoted", Stage.FILTERED_OUT.value, Stage.DISCOVERED.value,
                                was_duplicate_of=g["root"])
                    reason = json.dumps([f"duplicate of {head}"])
                    for other in rest:
                        self.db.execute("UPDATE jobs SET duplicate_of = ?, filter_reasons = ? WHERE id = ?",
                                        (head, reason, other))
                else:
                    self.db.execute("UPDATE jobs SET sibling_of = NULL WHERE id = ?", (head,))
                    self._event(head, "promoted", was_sibling_of=g["root"])
                    for other in rest:
                        self.db.execute("UPDATE jobs SET sibling_of = ? WHERE id = ?", (head, other))
                promoted += 1
        return promoted

    def set_stage(self, job_id: str, stage: Stage, reasons: list[str] | None = None):
        self.set_stages([(job_id, stage, reasons)])

    def set_stages(self, updates: list[tuple[str, Stage, list[str] | None]]):
        """Apply many stage changes in one transaction (one event per actual change)."""
        with self.db:
            for job_id, stage, reasons in updates:
                row = self.db.execute("SELECT stage FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    raise KeyError(job_id)
                self.db.execute(
                    "UPDATE jobs SET stage = ?, filter_reasons = ? WHERE id = ?",
                    (stage.value, json.dumps(reasons or []), job_id),
                )
                if row["stage"] != stage.value:
                    self._event(job_id, "stage", row["stage"], stage.value, reasons=reasons or [])

    def reenrich(self, force: bool = False) -> int:
        """Recompute enrichment from the stored raw payload for rows that lack it or were
        enriched by an older extractor version. Returns rows updated."""
        where = "" if force else " WHERE enrich_json IS NULL OR json_extract(enrich_json, '$.version') IS NOT ?"
        rows = self.db.execute("SELECT * FROM jobs" + where, () if force else (ENRICH_VERSION,)).fetchall()
        todo = [r for r in rows if force or load_enrichment(r) is None]
        with self.db:
            for r in todo:
                job = row_to_posting(r, with_raw=True)
                e = enrich(job)
                self.db.execute("UPDATE jobs SET enrich_json = ?, remote = ? WHERE id = ?",
                                (dump_enrichment(e), int(e.location.remote), r["id"]))
        return len(todo)

    # Stages a re-link may still move to FILTERED_OUT. Later stages carry user work.
    _RELINKABLE = (Stage.DISCOVERED.value, Stage.SHORTLISTED.value, Stage.FILTERED_OUT.value)

    def relink(self) -> dict[str, int]:
        """Recompute duplicate/sibling links over existing rows, oldest first."""
        counts = {"duplicate": 0, "sibling": 0}
        rows = self.db.execute(
            "SELECT * FROM jobs WHERE duplicate_of IS NULL AND repost_of IS NULL AND already_applied = 0"
            " ORDER BY num"
        ).fetchall()
        roots: dict[str, list[sqlite3.Row]] = {}
        with self.db:
            for r in rows:
                earlier = roots.setdefault(r["fingerprint"], [])
                mine = load_enrichment(r)
                same = next((e for e in earlier if same_place(mine, load_enrichment(e))), None)
                if same is not None and r["stage"] in self._RELINKABLE:
                    reasons = [f"duplicate of {same['id']}"]
                    self.db.execute(
                        "UPDATE jobs SET duplicate_of = ?, sibling_of = NULL, stage = ?, filter_reasons = ?"
                        " WHERE id = ?", (same["id"], Stage.FILTERED_OUT.value, json.dumps(reasons), r["id"]))
                    if r["stage"] != Stage.FILTERED_OUT.value:
                        self._event(r["id"], "stage", r["stage"], Stage.FILTERED_OUT.value, reasons=reasons)
                    counts["duplicate"] += 1
                    continue
                if earlier and r["sibling_of"] is None:
                    root = earlier[0]["id"]
                    if self.other_city == "drop" and r["stage"] in self._RELINKABLE:
                        self.db.execute(
                            "UPDATE jobs SET duplicate_of = ?, stage = ?, filter_reasons = ? WHERE id = ?",
                            (root, Stage.FILTERED_OUT.value, json.dumps([f"duplicate of {root}"]), r["id"]))
                        counts["duplicate"] += 1
                        continue
                    self.db.execute("UPDATE jobs SET sibling_of = ? WHERE id = ?", (root, r["id"]))
                    counts["sibling"] += 1
                earlier.append(r)
        return counts

    FAILING_AFTER = 3

    def record_board(self, source: str, slug: str, job_count: int | None = None, error: str | None = None,
                     etag: str | None = None, last_modified: str | None = None, unchanged: bool = False,
                     changed: bool = True):
        """Record one fetch attempt: job_count on success, error on failure, unchanged for a 304
        (the count stays; a 304 never makes a board look empty). etag/last_modified are the
        validators for the next conditional fetch (None clears them)."""
        now = _now()
        with self.db:
            if unchanged:
                self.db.execute(
                    "UPDATE board_health SET last_attempt = ?, last_ok = ?, consecutive_failures = 0,"
                    " last_error = NULL WHERE source = ? AND slug = ?", (now, now, source, slug))
            elif error is None:
                self.db.execute(
                    "INSERT INTO board_health (source, slug, last_attempt, last_ok, consecutive_failures, job_count,"
                    " peak_job_count) VALUES (?, ?, ?, ?, 0, ?, ?) ON CONFLICT(source, slug) DO UPDATE SET"
                    " last_attempt = excluded.last_attempt, last_ok = excluded.last_ok,"
                    " consecutive_failures = 0, last_error = NULL,"
                    " prev_job_count = board_health.job_count, job_count = excluded.job_count,"
                    " peak_job_count = max(coalesce(board_health.peak_job_count, 0), excluded.job_count)",
                    (source, slug, now, now, job_count, job_count),
                )
                self.db.execute(
                    "UPDATE board_health SET etag = ?, last_modified = ?,"
                    " last_changed = CASE WHEN ? THEN ? ELSE coalesce(last_changed, ?) END"
                    " WHERE source = ? AND slug = ?",
                    (etag, last_modified, int(changed), now, now, source, slug))
            else:
                self.db.execute(
                    "INSERT INTO board_health (source, slug, last_attempt, consecutive_failures, last_error)"
                    " VALUES (?, ?, ?, 1, ?) ON CONFLICT(source, slug) DO UPDATE SET"
                    " last_attempt = excluded.last_attempt, last_error = excluded.last_error,"
                    " consecutive_failures = board_health.consecutive_failures + 1",
                    (source, slug, now, error),
                )

    def update_signals(self, now=None) -> dict[str, int]:
        """Recompute ghost-job signals and legitimacy for every job. Returns counts per level."""
        from kestrel.signals import compute, days_listed

        changes = dict(self.db.execute(
            "SELECT job_id, count(*) FROM events WHERE kind = 'jd_changed' GROUP BY job_id").fetchall())
        boards = {(r["source"], r["slug"]): dict(r) for r in self.db.execute("SELECT * FROM board_health")}
        rows = self.db.execute(
            "SELECT id, source, company_slug, title, first_seen, posted_at, posted_at_source, is_open, closed_at,"
            " reopened_count, repost_count, signals_json, legitimacy FROM jobs").fetchall()
        # Median age of each board's open jobs: "listed long" is relative to the company.
        ages: dict[tuple, list[int]] = {}
        for r in rows:
            if r["is_open"]:
                d = days_listed(dict(r), now)[0]
                if d is not None:
                    ages.setdefault((r["source"], r["company_slug"]), []).append(d)
        for key, days in ages.items():
            days.sort()
            boards.setdefault(key, {})["median_days"] = days[len(days) // 2]
        counts: dict[str, int] = {}
        updates = []
        for r in rows:
            s = compute(dict(r), changes.get(r["id"], 0), boards.get((r["source"], r["company_slug"])), now)
            counts[s.legitimacy] = counts.get(s.legitimacy, 0) + 1
            text = json.dumps(s.to_dict(), separators=(",", ":"))
            if text != r["signals_json"] or s.legitimacy != r["legitimacy"]:  # write only what changed
                updates.append((text, s.legitimacy, r["id"]))
        with self.db:
            self.db.executemany("UPDATE jobs SET signals_json = ?, legitimacy = ? WHERE id = ?", updates)
            self.set_meta("signals_day", (now or datetime.now(UTC)).date().isoformat())
        return counts

    def signals_current(self) -> bool:
        """Were signals computed today? Listing ages move by whole days, so with no board changed
        since, recomputing would give the same answer."""
        return self.get_meta("signals_day") == datetime.now(UTC).date().isoformat()

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str):
        self.db.execute("INSERT INTO meta (key, value) VALUES (?, ?)"
                        " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    OUTCOMES = ("rejected", "interview", "offer", "withdrawn", "ghosted")

    def record_outcome(self, job_id: str, outcome: str, note: str = ""):
        if outcome not in self.OUTCOMES:
            raise ValueError(f"outcome must be one of {', '.join(self.OUTCOMES)}")
        row = self.get(job_id)
        with self.db:
            self._event(row["id"], "outcome", outcome=outcome, company=row["company"],
                        company_key=normalize_company(row["company"]), note=note)

    def company_history(self, now: datetime | None = None) -> tuple[dict[str, datetime], dict[str, int]]:
        """({company_key: last rejection time}, {company_key: applications approved or submitted in
        the last 7 days}). Keys are normalized company names, so every board of a company counts."""
        now = now or datetime.now(UTC)
        rejected: dict[str, datetime] = {}
        for r in self.db.execute("SELECT at, detail_json FROM events WHERE kind = 'outcome'"):
            d = json.loads(r["detail_json"])
            if d.get("outcome") == "rejected":
                at = datetime.fromisoformat(r["at"])
                key = d.get("company_key") or normalize_company(d.get("company", ""))
                rejected[key] = max(at, rejected.get(key, at))
        week_ago = (now - timedelta(days=7)).isoformat(timespec="seconds")
        applied: dict[str, int] = {}
        for r in self.db.execute(
            "SELECT DISTINCT j.id, j.company FROM events e JOIN jobs j ON j.id = e.job_id"
            " WHERE e.to_stage IN ('approved', 'submitted') AND e.at >= ?", (week_ago,)):
            key = normalize_company(r["company"])
            applied[key] = applied.get(key, 0) + 1
        return rejected, applied

    def last_digest(self) -> int | None:
        """Event id of the last digest. Ids, not timestamps: those have one-second resolution."""
        return self.db.execute("SELECT max(id) FROM events WHERE kind = 'digest'").fetchone()[0]

    def newly_shortlisted(self, since: int | None) -> list[sqlite3.Row]:
        """Open jobs still shortlisted that moved to shortlisted after event `since` (all if None)."""
        return self.db.execute(
            "SELECT * FROM jobs WHERE is_open = 1 AND stage = 'shortlisted' AND id IN"
            " (SELECT job_id FROM events WHERE to_stage = 'shortlisted' AND id > ?)"
            " ORDER BY legitimacy = 'low', legitimacy = 'medium', posted_at DESC",
            (since or 0,),
        ).fetchall()

    def record_digest(self, count: int, results: dict[str, str]):
        with self.db:
            self._event(None, "digest", count=count, results=results)

    def compact(self, light_ids: list[str], raw_days: int = 30) -> dict[str, int]:
        """Store less (PF4): drop the description of rows that failed a cheap filter (they are
        hydrated again if they ever pass), re-pack raw stored before v11, and drop raw for jobs
        FILTERED_OUT and closed for more than raw_days."""
        out = {"light": 0, "repacked": 0, "raw_dropped": 0}
        with self.db:
            for i in range(0, len(light_ids), 500):
                chunk = light_ids[i:i + 500]
                rows = self.db.execute(
                    f"SELECT id, source, raw FROM jobs WHERE description != ''"
                    f" AND id IN ({','.join('?' * len(chunk))})", chunk).fetchall()
                self.db.executemany(
                    "UPDATE jobs SET description = '', hydrated = 0, raw = ? WHERE id = ?",
                    [(pack_raw(enrich_raw(r["source"], unpack_raw(r["raw"]))), r["id"]) for r in rows])
                out["light"] += len(rows)
            for r in self.db.execute("SELECT id, raw FROM jobs WHERE typeof(raw) = 'text'").fetchall():
                self.db.execute("UPDATE jobs SET raw = ? WHERE id = ?", (pack_raw(json.loads(r["raw"])), r["id"]))
                out["repacked"] += 1
            # enrichment written before the compact format: rewrite it (same content, fewer bytes)
            for r in self.db.execute(
                    "SELECT id, enrich_json FROM jobs WHERE enrich_json LIKE '{\"version\":%'").fetchall():
                self.db.execute("UPDATE jobs SET enrich_json = ? WHERE id = ?",
                                (dump_enrichment(Enrichment.model_validate_json(r["enrich_json"])), r["id"]))
            cutoff = (datetime.now(UTC) - timedelta(days=raw_days)).isoformat(timespec="seconds")
            out["raw_dropped"] = self.db.execute(
                "UPDATE jobs SET raw = NULL WHERE raw IS NOT NULL AND stage = ? AND is_open = 0 AND closed_at < ?",
                (Stage.FILTERED_OUT.value, cutoff)).rowcount
        return out

    def vacuum(self) -> int:
        """VACUUM, then return the database size in bytes."""
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.db.execute("VACUUM")
        page = self.db.execute("PRAGMA page_size").fetchone()[0]
        return page * self.db.execute("PRAGMA page_count").fetchone()[0]

    def validators(self) -> dict[str, dict]:
        """{"source:slug": {"etag", "last_modified"}} for conditional fetches."""
        return {f"{r['source']}:{r['slug']}": {"etag": r["etag"], "last_modified": r["last_modified"]}
                for r in self.db.execute("SELECT source, slug, etag, last_modified FROM board_health"
                                         " WHERE etag IS NOT NULL OR last_modified IS NOT NULL")}

    def board_job_count(self, source: str, slug: str) -> int:
        row = self.db.execute("SELECT job_count FROM board_health WHERE source = ? AND slug = ?",
                              (source, slug)).fetchone()
        return (row["job_count"] or 0) if row else 0

    def board_health(self) -> list[dict]:
        """Every board with a status: ok | failing (3+ failures in a row) | erroring | emptied (had
        jobs, now 0) | empty (0 jobs on every fetch so far: the slug may be wrong)."""
        out = []
        for r in self.db.execute("SELECT * FROM board_health ORDER BY source, slug").fetchall():
            d = dict(r)
            if d["consecutive_failures"] >= self.FAILING_AFTER:
                d["status"] = "failing"
            elif d["consecutive_failures"]:
                d["status"] = "erroring"
            elif d["job_count"] == 0 and (d.get("peak_job_count") or d["prev_job_count"] or 0) > 0:
                d["status"] = "emptied"
            elif d["job_count"] == 0:
                d["status"] = "empty"  # never had a job: the slug may be wrong
            else:
                d["status"] = "ok"
            out.append(d)
        return out

    def set_company_name(self, source: str, slug: str, name: str, name_source: str):
        with self.db:
            self.db.execute(
                "INSERT INTO companies (source, slug, name, name_source, updated_at) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(source, slug) DO UPDATE SET name = excluded.name,"
                " name_source = excluded.name_source, updated_at = excluded.updated_at",
                (source, slug, name, name_source, _now()),
            )

    def record_company(self, source: str, slug: str, name: str, job_count: int, domain: str | None = None):
        """A board confirmed by the resolver."""
        now = _now()
        with self.db:
            self.db.execute(
                "INSERT INTO companies (source, slug, name, name_source, updated_at, domain, verified_at, job_count)"
                " VALUES (?, ?, ?, 'resolver', ?, ?, ?, ?) ON CONFLICT(source, slug) DO UPDATE SET"
                " name = excluded.name, domain = COALESCE(excluded.domain, companies.domain),"
                " verified_at = excluded.verified_at, job_count = excluded.job_count, updated_at = excluded.updated_at",
                (source, slug, name, now, domain, now, job_count),
            )

    def companies(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM companies ORDER BY name").fetchall()

    # ---- reads --------------------------------------------------------------

    def get(self, ref: str) -> sqlite3.Row | None:
        """Look up by row number (as shown in lists) or full id."""
        if ref.isdigit():
            return self.db.execute("SELECT * FROM jobs WHERE num = ?", (int(ref),)).fetchone()
        return self.db.execute("SELECT * FROM jobs WHERE id = ?", (ref,)).fetchone()

    def find_posting(self, ref, url: str) -> str | None:
        """jobs.id for an ATS reference or URL, if stored. See urls.resolve_url."""
        if ref is not None and ref.job_id:
            sql, args = "SELECT id FROM jobs WHERE source = ?", [ref.source]
            if ref.slug:
                sql += " AND lower(company_slug) = lower(?)"
                args.append(ref.slug)
            order = " ORDER BY is_open DESC LIMIT 1"
            row = self.db.execute(sql + " AND external_id = ?" + order, [*args, ref.job_id]).fetchone()
            if row is None:  # the id is a URL segment, e.g. a Recruitee offer slug
                likes = [f"%/{ref.job_id}", f"%/{ref.job_id}/%", f"%/{ref.job_id}?%"]
                cond = " OR ".join(["url LIKE ? OR apply_url LIKE ?"] * len(likes))
                row = self.db.execute(sql + f" AND ({cond})" + order,
                                      [*args, *[x for lk in likes for x in (lk, lk)]]).fetchone()
            if row:
                return row["id"]
        base = url.split("?")[0].rstrip("/")
        row = self.db.execute(
            "SELECT id FROM jobs WHERE rtrim(url, '/') = ? OR rtrim(apply_url, '/') = ? ORDER BY is_open DESC LIMIT 1",
            (base, base),
        ).fetchone()
        return row["id"] if row else None

    def versions(self, job_id: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM job_versions WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()

    def query(self, stages: list[str] | None = None, company: str | None = None,
              search: str | None = None, limit: int | None = 50, open_only: bool = True) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
        if open_only:
            sql += " AND is_open = 1"
        if stages:
            sql += f" AND stage IN ({', '.join('?' * len(stages))})"
            args += stages
        if company:
            sql += " AND (lower(company) LIKE ? OR lower(company_slug) LIKE ?)"
            args += [f"%{company.lower()}%"] * 2
        if search:
            sql += " AND (lower(title) LIKE ? OR lower(description) LIKE ?)"
            args += [f"%{search.lower()}%"] * 2
        sql += " ORDER BY posted_at IS NULL, posted_at DESC"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return self.db.execute(sql, args).fetchall()

    def stage_counts(self) -> dict[str, dict[str, int]]:
        """{stage: {"open": n, "closed": n}}"""
        rows = self.db.execute("SELECT stage, is_open, COUNT(*) AS n FROM jobs GROUP BY stage, is_open").fetchall()
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            out.setdefault(r["stage"], {"open": 0, "closed": 0})["open" if r["is_open"] else "closed"] = r["n"]
        return out


# Strings this long in a source payload are descriptions (content, descriptionHtml, lists[].content):
# the sanitized text is already a column, so they are not kept in raw (PF4).
_RAW_TEXT_MAX = 300


def _strip(value):
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if not (isinstance(v, str) and len(v) > _RAW_TEXT_MAX)}
    if isinstance(value, list):
        return [_strip(v) for v in value if not (isinstance(v, str) and len(v) > _RAW_TEXT_MAX)]
    return value


def pack_raw(raw: dict) -> bytes | None:
    """Source metadata kept for re-enrichment: description-sized strings dropped, zlib-compressed."""
    if not raw:
        return None
    return zlib.compress(json.dumps(_strip(raw), ensure_ascii=False, separators=(",", ":")).encode(), 6)


def unpack_raw(value) -> dict:
    if not value:
        return {}
    if isinstance(value, bytes):
        return json.loads(zlib.decompress(value))
    return json.loads(value)  # stored before v11


def row_to_posting(row: sqlite3.Row, with_raw: bool = False) -> JobPosting:
    from kestrel.textutil import parse_datetime

    return JobPosting(
        source=row["source"],
        company_slug=row["company_slug"],
        external_id=row["external_id"],
        company=row["company"],
        title=row["title"],
        location=row["location"] or "",
        remote=bool(row["remote"]),
        workplace_type=row["workplace_type"] or "",
        department=row["department"] or "",
        employment_type=row["employment_type"] or "",
        description=row["description"] or "",
        compensation=row["compensation"] or "",
        url=row["url"] or "",
        apply_url=row["apply_url"] or "",
        apply_method=row["apply_method"] or "external",
        posted_at=parse_datetime(row["posted_at"]),
        posted_at_source=row["posted_at_source"] or "",
        raw=unpack_raw(row["raw"]) if with_raw else {},
        enrichment=None if with_raw else load_enrichment(row),
        injection_flags=json.loads(row["injection_flags"] or "[]"),
    )


def load_enrichment(row: sqlite3.Row) -> Enrichment | None:
    """Stored enrichment, or None if missing or produced by an older extractor version."""
    if not row["enrich_json"]:
        return None
    e = Enrichment.model_validate_json(row["enrich_json"])
    return e if e.version == ENRICH_VERSION else None
