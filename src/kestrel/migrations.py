"""Ordered schema migrations tracked with PRAGMA user_version.

Rules: never edit a released migration; append a new one. Each migration runs in a
transaction, so a failure leaves the database at the previous version.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Callable


def _script(db: sqlite3.Connection, sql: str):
    """Run statements one by one. (executescript would COMMIT and break atomicity.)"""
    for stmt in sql.split(";"):
        if stmt.strip():
            db.execute(stmt)


def jd_hash(description: str) -> str:
    norm = re.sub(r"\s+", " ", description or "").strip().lower()
    return hashlib.sha1(norm.encode()).hexdigest()[:16]


def _v1_jobs(db: sqlite3.Connection):
    """Stage 1 schema. IF NOT EXISTS so Stage-1 databases (user_version 0) pass through."""
    _script(db, """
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
    """)


def _v2_history(db: sqlite3.Connection):
    """Event log, JD hashing and JD version history (1.5-02)."""
    _script(db, """
    CREATE TABLE events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id     TEXT,
        at         TEXT NOT NULL,
        kind       TEXT NOT NULL,
        from_stage TEXT,
        to_stage   TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX events_job ON events(job_id);
    CREATE INDEX events_kind ON events(kind);

    CREATE TABLE job_versions (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id      TEXT NOT NULL,
        replaced_at TEXT NOT NULL,
        jd_hash     TEXT NOT NULL,
        description TEXT
    );
    CREATE INDEX job_versions_job ON job_versions(job_id);

    ALTER TABLE jobs ADD COLUMN jd_hash TEXT;
    """)
    rows = db.execute("SELECT id, description FROM jobs").fetchall()
    db.executemany("UPDATE jobs SET jd_hash = ? WHERE id = ?", [(jd_hash(r[1]), r[0]) for r in rows])


def _v3_liveness(db: sqlite3.Connection):
    """Liveness is separate from stage (1.5-03). Old CLOSED rows get their prior stage back."""
    _script(db, """
    ALTER TABLE jobs ADD COLUMN is_open INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE jobs ADD COLUMN closed_at TEXT;
    ALTER TABLE jobs ADD COLUMN reopened_count INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX jobs_open ON jobs(is_open)
    """)
    for (job_id, last_seen) in db.execute("SELECT id, last_seen FROM jobs WHERE stage = 'closed'").fetchall():
        prior = db.execute(
            "SELECT from_stage FROM events WHERE job_id = ? AND to_stage = 'closed' ORDER BY id DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        db.execute(
            "UPDATE jobs SET is_open = 0, closed_at = ?, stage = ? WHERE id = ?",
            (last_seen, (prior[0] if prior and prior[0] else "discovered"), job_id),
        )


def _v4_reposts(db: sqlite3.Connection):
    """Repost and already-applied tracking (1.5-04)."""
    _script(db, """
    ALTER TABLE jobs ADD COLUMN repost_of TEXT;
    ALTER TABLE jobs ADD COLUMN repost_count INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE jobs ADD COLUMN already_applied INTEGER NOT NULL DEFAULT 0
    """)


def _v5_enrichment(db: sqlite3.Connection):
    """Deterministic eligibility fields (1.5-07). Filled on the next discover or `kestrel enrich`."""
    _script(db, """
    ALTER TABLE jobs ADD COLUMN posted_at_source TEXT;
    ALTER TABLE jobs ADD COLUMN enrich_json TEXT
    """)


def _v6_dedupe(db: sqlite3.Connection):
    """Fingerprint = normalized (company, title); same role in another city is linked via
    sibling_of; companies table holds display names (1.5-08)."""
    from kestrel.normalize import fingerprint  # frozen semantics: v6 fingerprints

    _script(db, """
    ALTER TABLE jobs ADD COLUMN sibling_of TEXT;
    CREATE TABLE companies (
        source     TEXT NOT NULL,
        slug       TEXT NOT NULL,
        name       TEXT NOT NULL,
        name_source TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (source, slug)
    )
    """)
    rows = db.execute("SELECT id, company, title FROM jobs").fetchall()
    db.executemany("UPDATE jobs SET fingerprint = ? WHERE id = ?", [(fingerprint(r[1], r[2]), r[0]) for r in rows])


def _v7_injection_flags(db: sqlite3.Connection):
    """Sanitizer findings per job (1.5-09). Filled on the next discover."""
    _script(db, "ALTER TABLE jobs ADD COLUMN injection_flags TEXT NOT NULL DEFAULT '[]'")


def _v8_board_health(db: sqlite3.Connection):
    """Per-board fetch health (1.5-10)."""
    _script(db, """
    CREATE TABLE board_health (
        source               TEXT NOT NULL,
        slug                 TEXT NOT NULL,
        last_attempt         TEXT NOT NULL,
        last_ok              TEXT,
        consecutive_failures INTEGER NOT NULL DEFAULT 0,
        last_error           TEXT,
        job_count            INTEGER,
        prev_job_count       INTEGER,
        PRIMARY KEY (source, slug)
    )
    """)


def _v9_company_resolver(db: sqlite3.Connection):
    """Resolver metadata on companies (1.5-11)."""
    _script(db, """
    ALTER TABLE companies ADD COLUMN domain TEXT;
    ALTER TABLE companies ADD COLUMN verified_at TEXT;
    ALTER TABLE companies ADD COLUMN job_count INTEGER
    """)


def _v10_signals(db: sqlite3.Connection):
    """Ghost-job and freshness signals (1.5-14)."""
    _script(db, """
    ALTER TABLE jobs ADD COLUMN signals_json TEXT;
    ALTER TABLE jobs ADD COLUMN legitimacy TEXT;
    ALTER TABLE board_health ADD COLUMN peak_job_count INTEGER;
    UPDATE board_health SET peak_job_count = max(coalesce(job_count, 0), coalesce(prev_job_count, 0))
    """)


def _v11_incremental(db: sqlite3.Connection):
    """Incremental discovery (STAGE1_REVIEW §7a): per-job change keys, light rows, board validators."""
    _script(db, """
    ALTER TABLE jobs ADD COLUMN raw_hash TEXT;
    ALTER TABLE jobs ADD COLUMN hydrated INTEGER NOT NULL DEFAULT 1;
    UPDATE jobs SET hydrated = (coalesce(description, '') != '');
    ALTER TABLE board_health ADD COLUMN etag TEXT;
    ALTER TABLE board_health ADD COLUMN last_modified TEXT;
    ALTER TABLE board_health ADD COLUMN last_changed TEXT;
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)
    """)


def _v12_stage2(db: sqlite3.Connection):
    """Stage 2: LLM call log and response cache, JD extractions, scores, drafts."""
    _script(db, """
    CREATE TABLE llm_calls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        run_id TEXT,
        provider TEXT, model TEXT, tier TEXT,
        purpose TEXT, job_id TEXT,
        prompt_name TEXT, prompt_version INTEGER, prompt_hash TEXT,
        input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
        cost_usd REAL DEFAULT 0, latency_ms INTEGER DEFAULT 0,
        cached INTEGER DEFAULT 0, attempts INTEGER DEFAULT 1,
        ok INTEGER DEFAULT 1, error TEXT
    );
    CREATE INDEX llm_calls_at ON llm_calls(at);
    CREATE TABLE llm_cache (
        key TEXT PRIMARY KEY,
        model TEXT, schema_name TEXT, prompt_version INTEGER,
        output_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE jd_requirements (
        jd_hash TEXT PRIMARY KEY,
        data_json TEXT NOT NULL,
        model TEXT, prompt_version INTEGER,
        created_at TEXT NOT NULL
    );
    CREATE TABLE scores (
        job_id TEXT PRIMARY KEY,
        score INTEGER, tier TEXT, confidence TEXT,
        data_json TEXT NOT NULL,
        profile_hash TEXT, model TEXT, prompt_version INTEGER, weights_version INTEGER,
        created_at TEXT NOT NULL
    );
    CREATE TABLE drafts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        content_hash TEXT NOT NULL,
        path TEXT,
        status TEXT NOT NULL,
        verify_json TEXT,
        cost_usd REAL DEFAULT 0,
        created_at TEXT NOT NULL,
        UNIQUE (job_id, version)
    )
    """)


def _v13_approvals(db: sqlite3.Connection):
    """Stage 3: an approval binds a decision to the exact resume and answers (content_hash)."""
    _script(db, """
    CREATE TABLE approvals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL,
        draft_version INTEGER,
        content_hash TEXT NOT NULL,
        decision TEXT NOT NULL,
        note TEXT,
        at TEXT NOT NULL
    );
    CREATE INDEX approvals_job ON approvals(job_id, id);
    """)


def _v14_agent_tasks(db: sqlite3.Connection):
    """Agent mode: LLM tasks queued for the coding agent driving kestrel (llm/tasks.py)."""
    _script(db, """
    CREATE TABLE agent_tasks (
        id TEXT PRIMARY KEY,
        key TEXT NOT NULL,
        purpose TEXT,
        prompt_name TEXT NOT NULL,
        prompt_version INTEGER,
        tier TEXT,
        job_id TEXT,
        schema_name TEXT NOT NULL,
        packet_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        error TEXT,
        created_at TEXT NOT NULL,
        answered_at TEXT
    );
    CREATE INDEX agent_tasks_status ON agent_tasks(status, created_at);
    """)


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [
    _v1_jobs,
    _v2_history,
    _v3_liveness,
    _v4_reposts,
    _v5_enrichment,
    _v6_dedupe,
    _v7_injection_flags,
    _v8_board_health,
    _v9_company_resolver,
    _v10_signals,
    _v11_incremental,
    _v12_stage2,
    _v13_approvals,
    _v14_agent_tasks,
]

LATEST = len(MIGRATIONS)


def migrate(db: sqlite3.Connection) -> tuple[int, int]:
    """Bring the database to the latest version. Returns (from_version, to_version)."""
    start = db.execute("PRAGMA user_version").fetchone()[0]
    if start > LATEST:
        raise RuntimeError(f"Database is version {start}, newer than this kestrel ({LATEST}). Upgrade kestrel.")
    saved, db.isolation_level = db.isolation_level, None  # manual transaction control
    try:
        for version in range(start + 1, LATEST + 1):
            db.execute("BEGIN")
            try:
                MIGRATIONS[version - 1](db)
                db.execute(f"PRAGMA user_version = {version}")
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
    finally:
        db.isolation_level = saved
    return start, LATEST
