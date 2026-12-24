"""Tracker export (1.5-15): CSV for Excel, Markdown for notes. Read-only over the database."""

from __future__ import annotations

import csv
import io
import json
import sqlite3

from kestrel.store import load_enrichment

COLUMNS = ["#", "Company", "Title", "Location", "Remote", "Pay", "Posted", "Days listed", "Legitimacy",
           "Legitimacy notes", "Stage", "Listing", "Apply via", "Apply URL", "Posting URL", "Filter notes", "Id"]

# Postings are untrusted text. A cell starting with one of these runs as a formula in Excel or
# Sheets (CSV injection), so it gets a leading apostrophe.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _pay(row: sqlite3.Row) -> str:
    e = load_enrichment(row)
    if e and e.comp and e.comp.annual_min:
        lo, hi = e.comp.annual_min, e.comp.annual_max or e.comp.annual_min
        return f"{e.comp.currency or ''} {lo:,.0f}" + (f"-{hi:,.0f}" if hi != lo else "") + "/yr"
    return row["compensation"] or ""


def record(row: sqlite3.Row) -> dict[str, str]:
    sig = json.loads(row["signals_json"]) if row["signals_json"] else {}
    days = sig.get("days_listed")
    return {
        "#": str(row["num"]),
        "Company": row["company"],
        "Title": row["title"],
        "Location": row["location"] or "",
        "Remote": "yes" if row["remote"] else "",
        "Pay": _pay(row).strip(),
        "Posted": (row["posted_at"] or "")[:10],
        "Days listed": "" if days is None else str(days),
        "Legitimacy": row["legitimacy"] or "",
        "Legitimacy notes": "; ".join(sig.get("reasons", [])),
        "Stage": row["stage"],
        "Listing": "open" if row["is_open"] else f"closed {(row['closed_at'] or '')[:10]}",
        "Apply via": row["apply_method"] or "",
        "Apply URL": row["apply_url"] or "",
        "Posting URL": row["url"] or "",
        "Filter notes": "; ".join(json.loads(row["filter_reasons"] or "[]")),
        "Id": row["id"],
    }


def _cell(value: str) -> str:
    value = " ".join(value.split())  # one line per cell
    return "'" + value if value.startswith(_FORMULA_START) else value


def to_csv(rows: list[sqlite3.Row]) -> str:
    """CSV with a UTF-8 BOM, so Excel on Windows opens accents and currency symbols correctly."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\r\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: _cell(v) for k, v in record(r).items()})
    return "\ufeff" + buf.getvalue()


_MD_COLUMNS = ["#", "Company", "Title", "Location", "Pay", "Days listed", "Legitimacy", "Stage", "Apply via"]


def _md(value: str) -> str:
    return " ".join(value.split()).replace("|", "\\|")


def _link(url: str) -> str:
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def to_markdown(rows: list[sqlite3.Row]) -> str:
    lines = ["| " + " | ".join(_MD_COLUMNS) + " |", "|" + "---|" * len(_MD_COLUMNS)]
    for r in rows:
        rec = record(r)
        title = f"[{_md(rec['Title'])}]({_link(rec['Posting URL'])})" if rec["Posting URL"] else _md(rec["Title"])
        cells = [title if c == "Title" else _md(rec[c]) for c in _MD_COLUMNS]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
