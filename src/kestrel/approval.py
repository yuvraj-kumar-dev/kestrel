"""Approval bound to content (ARCHITECTURE.md principle 3, section 4.6).

An approval stores the hash of exactly what you reviewed: the resume PDF bytes and the answer
values. If either changes afterwards (a new draft version, an edited answer), the approval no
longer matches and nothing can be filled from it until you approve again. Approval happens only
in the review UI; it is never an MCP tool and has no CLI flag an agent could pass.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from kestrel.models import Stage


def job_dir(drafts_dir: Path, job) -> Path:
    from kestrel.draft import _slug

    return drafts_dir / f"{job['num']}-{_slug(job['company'])}-{_slug(job['title'])}"


@dataclass
class Bundle:
    """What an approval covers: the latest passing draft and the answers file."""

    version: int
    pdf: Path
    answers: Path | None
    content_hash: str

    @property
    def short(self) -> str:
        return self.content_hash[:12]


def _answers_digest(path: Path | None) -> str:
    if not path or not path.exists():
        return "no-answers"
    data = json.loads(path.read_text(encoding="utf-8"))
    pairs = [[a["label"], a.get("value", "")] for a in data.get("answers", [])]
    return json.dumps(pairs, ensure_ascii=False, sort_keys=True)


def bundle(db, drafts_dir: Path, job) -> Bundle | None:
    row = db.execute("SELECT version, path FROM drafts WHERE job_id = ? AND status = 'drafted' "
                     "ORDER BY version DESC LIMIT 1", (job["id"],)).fetchone()
    if not row or not row[1] or not Path(row[1]).exists():
        return None
    pdf = Path(row[1])
    answers = job_dir(drafts_dir, job) / "answers.json"
    h = hashlib.sha256()
    h.update(job["id"].encode())
    h.update(pdf.read_bytes())
    h.update(_answers_digest(answers).encode())
    return Bundle(row[0], pdf, answers if answers.exists() else None, h.hexdigest())


def latest(db, job_id: str):
    return db.execute("SELECT * FROM approvals WHERE job_id = ? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()


def record(store, job, b: Bundle, decision: str, note: str = "") -> None:
    """decision: approved | rejected | snoozed."""
    if decision not in ("approved", "rejected", "snoozed"):
        raise ValueError(decision)
    store.db.execute("INSERT INTO approvals (job_id, draft_version, content_hash, decision, note, at) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (job["id"], b.version, b.content_hash, decision, note,
                                                   datetime.now(UTC).isoformat(timespec="seconds")))
    if decision == "approved":
        store.set_stage(job["id"], Stage.APPROVED)
    elif job["stage"] == Stage.APPROVED.value:
        store.set_stage(job["id"], Stage.DRAFTED)
    store._event(job["id"], decision, draft_version=b.version, note=f"{b.short} {note}".strip())
    store.db.commit()


def status(db, drafts_dir: Path, job) -> tuple[str, str]:
    """(state, detail). state: approved | void | rejected | snoozed | pending | no-draft."""
    b = bundle(db, drafts_dir, job)
    if b is None:
        return "no-draft", "no passing draft"
    a = latest(db, job["id"])
    if a is None:
        return "pending", "not reviewed"
    if a["decision"] != "approved":
        return a["decision"], a["at"]
    if a["content_hash"] != b.content_hash:
        return "void", "the resume or answers changed after approval; review again"
    return "approved", f"approved {a['at']} ({b.short})"


def check(db, drafts_dir: Path, job) -> Bundle:
    """The approved bundle, or ValueError saying why it cannot be used."""
    state, detail = status(db, drafts_dir, job)
    if state != "approved":
        raise ValueError(f"#{job['num']} is not approved ({state}: {detail}). Approve it in `kestrel review`.")
    return bundle(db, drafts_dir, job)
