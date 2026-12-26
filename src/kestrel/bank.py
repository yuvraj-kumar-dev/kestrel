"""The answer bank: reusable answers to application-form questions, in the user's own words.

Three sources, in this order:
1. The CV / profile: what it already shows is filled in without asking (current location, current
   role, education years, preferred cities, sponsorship from preferences). `derive`.
2. A short set of questions the CV cannot answer (notice period, CTC, graduation month, ...), asked
   once at setup: in the terminal by `kestrel setup` / `kestrel bank fill`, or by a coding agent in
   chat (`kestrel bank missing --json`, then `kestrel bank set`). `STANDARD`.
3. Questions a real form asks that the bank cannot answer yet: asked once per question, saved under
   a key made from the question, and reused whenever a later form asks the same thing. `learn`.

Values are what the user typed, never written by a model. Salary and notice period are never
guessed. Long free-text answers (why this company, ...) are job-specific and are not learned.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class BankQuestion:
    key: str
    question: str
    hint: str = ""


# asked when the CV / profile does not answer them; keys match BANK_PATTERNS in answers.py
STANDARD: list[BankQuestion] = [
    BankQuestion("notice_period", "Notice period in days (0 if you can join right away)", "e.g. 0, 30, 60"),
    BankQuestion("current_salary", "Current annual CTC or stipend, as you want to state it", "e.g. 0, 3.6 LPA"),
    BankQuestion("salary_expectation", "Expected annual CTC", "e.g. 8 LPA, 8-10 LPA"),
    BankQuestion("total_experience", "Total professional experience, as you would state it",
                 "e.g. less than 1 year, 1 year"),
    BankQuestion("relevant_experience", "Relevant experience for the roles you apply to", "e.g. less than 1 year"),
    BankQuestion("edu_start_month", "Month you started your degree", "e.g. August"),
    BankQuestion("edu_end_month", "Month you finish (or finished) your degree", "e.g. May"),
    BankQuestion("graduation_year", "Year you graduate (expected is fine)", "e.g. 2028"),
    BankQuestion("relocation", "Willing to relocate? Where?", "e.g. Yes, to Bengaluru or NCR"),
    BankQuestion("how_did_you_hear", "Default answer to \"How did you hear about us?\"", "e.g. Company website"),
    BankQuestion("why_leaving", "Why you are looking for a change (one line; blank to skip)", ""),
]
STANDARD_KEYS = [q.key for q in STANDARD]

# learned answers longer than this are job-specific writing, not reusable facts
MAX_LEARNED_CHARS = 200


def _years(text: str) -> list[str]:
    return re.findall(r"\b(?:19|20)\d{2}\b", str(text or ""))


def derive(data: dict) -> dict[str, str]:
    """Bank values the CV / profile already shows (raw master.yaml dict)."""
    out: dict[str, str] = {}
    ident = data.get("identity") or {}
    prefs = data.get("preferences") or {}
    edu = (data.get("education") or [{}])[0] or {}
    years = _years(edu.get("year", ""))
    if len(years) > 1:
        out["graduation_year"] = years[1]
    if ident.get("location"):
        out["current_location"] = str(ident["location"])
    if prefs.get("locations"):
        out["preferred_locations"] = ", ".join(str(x) for x in prefs["locations"])
    if "needs_sponsorship" in prefs and prefs.get("needs_sponsorship") is not None:
        out["sponsorship_required"] = "Yes" if prefs["needs_sponsorship"] else "No"
    return out


def key_for(label: str) -> str:
    """A bank key made from a form question: "How did you come to know about Sigmoid?" ->
    "how_did_you_come_to_know_about_sigmoid"."""
    words = re.findall(r"[a-z0-9]+", label.lower())
    key = "_".join(words)[:60].strip("_")
    return key or "answer"


def missing(data: dict) -> list[BankQuestion]:
    """Standard questions the bank and the profile cannot answer yet."""
    bank = {**derive(data), **{k: v for k, v in (data.get("answer_bank") or {}).items() if v not in (None, "")}}
    return [q for q in STANDARD if not str(bank.get(q.key) or "").strip()]


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def save(path: Path, data: dict) -> None:
    head = path.read_text(encoding="utf-8").splitlines()[0] if path.exists() else ""
    head = head + "\n" if head.startswith("#") else ""
    path.write_text(head + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")


def set_values(path: Path, values: dict[str, str]) -> dict[str, str]:
    """Write bank values (the user's words) into master.yaml. Returns what changed."""
    data = load(path)
    bank = data.get("answer_bank") or {}
    changed = {}
    for k, v in values.items():
        v = (v or "").strip()
        if v and bank.get(k) != v:
            bank[k] = v
            changed[k] = v
    if changed:
        data["answer_bank"] = bank
        save(path, data)
    return changed


def fill_derived(path: Path) -> dict[str, str]:
    """Copy into the bank what the profile already shows, without overwriting the user's values."""
    data = load(path)
    bank = data.get("answer_bank") or {}
    new = {k: v for k, v in derive(data).items() if not str(bank.get(k) or "").strip()}
    return set_values(path, new) if new else {}


def learnable(label: str, value: str) -> bool:
    """A short answer to a plain question: reusable. Long writing or a file path is not."""
    from kestrel.answers import _is_free_text

    v = (value or "").strip()
    return bool(v) and len(v) <= MAX_LEARNED_CHARS and not _is_free_text(label) and not re.search(
        r"\.(pdf|docx?)$", v, re.I)


def learn(path: Path, pairs: list[tuple[str, str]]) -> dict[str, str]:
    """Save the user's answers to form questions so later forms reuse them. Each goes under the
    standard key it matches (notice period, CTC, ...) or a key made from the question."""
    from kestrel.answers import bank_match

    data = load(path)
    bank = dict(data.get("answer_bank") or {})
    values = {}
    for label, value in pairs:
        if not learnable(label, value):
            continue
        key = bank_match(label, {**{k: "" for k in STANDARD_KEYS}, **bank}) or key_for(label)
        values[key] = value.strip()
    return set_values(path, values)
