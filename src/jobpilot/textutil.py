"""Small text helpers. HTML to text lives in sanitize.py (parser-based, strips hidden content)."""

from __future__ import annotations

from datetime import UTC, datetime


def parse_datetime(value) -> datetime | None:
    """Accept ISO strings or epoch milliseconds; always return an aware UTC datetime."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=UTC)
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (ValueError, OSError):
        return None


def looks_remote(*texts: str) -> bool:
    return any("remote" in (t or "").lower() for t in texts)
