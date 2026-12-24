"""SQLite persistence for jobs and their pipeline stage."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from jobpilot.models import JobPosting, Stage

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    num            INTEGER PRIMARY KEY AUTOINCREMENT,
    id             TEXT NOT NULL UNIQUE,
    source         TEXT NOT NULL,
    company_slug   TEXT NOT NULL,
    external_id    TEXT NOT NULL,
    company        TEXT NOT NULL,
    title          TEXT NOT NULL,
    location       TEXT,
    remote         INTEGER NOT NULL DEFAULT 0,
    workplace_type TEXT,
    department     TEXT,
    employment_type TEXT,
    description    TEXT,
    compensation   TEXT,
    url            TEXT,
    apply_url      TEXT,
    apply_method   TEXT,
    posted_at      TEXT,
    fingerprint    TEXT NOT NULL,
    duplicate_of   TEXT,
    stage          TEXT NOT NULL,
    filter_reasons TEXT NOT NULL DEFAULT '[]',
    first_seen     TEXT NOT NULL,
    last_seen      TEXT NOT NULL,
    raw            TEXT
);
CREATE INDEX IF NOT EXISTS jobs_stage ON jobs(stage);
CREATE INDEX IF NOT EXISTS jobs_fingerprint ON jobs(fingerprint);
CREATE INDEX IF NOT EXISTS jobs_board ON jobs(source, company_slug);
"""

_CONTENT_COLS = (
    "company", "title", "location", "remote", "workplace_type", "department", "employment_type",
    "description", "compensation", "url", "apply_url", "apply_method", "posted_at", "fingerprint", "raw",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _content(job: JobPosting) -> dict:
    return {
        "company": job.company,
        "title": job.title,
        "location": job.location,
        "remote": int(job.remote),
        "workplace_type": job.workplace_type,
        "department": job.department,
        "employment_type": job.employment_type,
        "description": job.description,
        "compensation": job.compensation,
        "url": job.url,
        "apply_url": job.apply_url,
        "apply_method": job.apply_method.value,
        # normalize to UTC so string ordering in SQL is chronological
        "posted_at": job.posted_at.astimezone(timezone.utc).isoformat() if job.posted_at else None,
        "fingerprint": job.fingerprint,
        "raw": json.dumps(job.raw, ensure_ascii=False),
    }


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # ---- writes -------------------------------------------------------------

    def upsert(self, jobs: list[JobPosting]) -> dict[str, int]:
        """Insert new jobs, refresh existing ones. Returns counts of new/updated/duplicate."""
        counts = {"new": 0, "updated": 0, "duplicate": 0}
        now = _now()
        with self.db:
            for job in jobs:
                data = _content(job)
                existing = self.db.execute("SELECT stage FROM jobs WHERE id = ?", (job.id,)).fetchone()
                if existing:
                    sets = ", ".join(f"{c} = :{c}" for c in _CONTENT_COLS)
                    stage = Stage.DISCOVERED.value if existing["stage"] == Stage.CLOSED else existing["stage"]
                    self.db.execute(
                        f"UPDATE jobs SET {sets}, last_seen = :now, stage = :stage WHERE id = :id",
                        {**data, "now": now, "stage": stage, "id": job.id},
                    )
                    counts["updated"] += 1
                    continue

                dup = self.db.execute(
                    "SELECT id FROM jobs WHERE fingerprint = ? AND duplicate_of IS NULL AND id != ?",
                    (job.fingerprint, job.id),
                ).fetchone()
                stage, reasons = Stage.DISCOVERED.value, []
                if dup:
                    stage, reasons = Stage.FILTERED_OUT.value, [f"duplicate of {dup['id']}"]
                    counts["duplicate"] += 1
                else:
                    counts["new"] += 1
                cols = ["id", "source", "company_slug", "external_id", *_CONTENT_COLS,
                        "duplicate_of", "stage", "filter_reasons", "first_seen", "last_seen"]
                self.db.execute(
                    f"INSERT INTO jobs ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})",
                    {
                        **data,
                        "id": job.id,
                        "source": job.source,
                        "company_slug": job.company_slug,
                        "external_id": job.external_id,
                        "duplicate_of": dup["id"] if dup else None,
                        "stage": stage,
                        "filter_reasons": json.dumps(reasons),
                        "first_seen": now,
                        "last_seen": now,
                    },
                )
        return counts

    def close_missing(self, source: str, company_slug: str, seen_ids: set[str]) -> int:
        """Mark jobs from a board that was fetched successfully but no longer lists them."""
        rows = self.db.execute(
            "SELECT id FROM jobs WHERE source = ? AND company_slug = ? AND stage NOT IN (?, ?)",
            (source, company_slug, Stage.CLOSED.value, Stage.SUBMITTED.value),
        ).fetchall()
        gone = [r["id"] for r in rows if r["id"] not in seen_ids]
        with self.db:
            self.db.executemany("UPDATE jobs SET stage = ? WHERE id = ?", [(Stage.CLOSED.value, i) for i in gone])
        return len(gone)

    def set_stage(self, job_id: str, stage: Stage, reasons: list[str] | None = None):
        with self.db:
            self.db.execute(
                "UPDATE jobs SET stage = ?, filter_reasons = ? WHERE id = ?",
                (stage.value, json.dumps(reasons or []), job_id),
            )

    # ---- reads --------------------------------------------------------------

    def get(self, ref: str) -> sqlite3.Row | None:
        """Look up by row number (as shown in lists) or full id."""
        if ref.isdigit():
            return self.db.execute("SELECT * FROM jobs WHERE num = ?", (int(ref),)).fetchone()
        return self.db.execute("SELECT * FROM jobs WHERE id = ?", (ref,)).fetchone()

    def query(self, stages: list[str] | None = None, company: str | None = None,
              search: str | None = None, limit: int | None = 50) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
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

    def stage_counts(self) -> dict[str, int]:
        rows = self.db.execute("SELECT stage, COUNT(*) AS n FROM jobs GROUP BY stage").fetchall()
        return {r["stage"]: r["n"] for r in rows}


def row_to_posting(row: sqlite3.Row) -> JobPosting:
    from jobpilot.textutil import parse_datetime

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
        apply_method=row["apply_method"],
        posted_at=parse_datetime(row["posted_at"]),
    )
