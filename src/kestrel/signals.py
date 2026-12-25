"""Ghost-job and freshness signals (1.5-14).

Deterministic and based on what kestrel has observed over time, not on guessing from the
text: how long a role has been listed, how often it closed and came back, whether it is a
repost of an earlier listing, how often its description changed, and whether the company's
board has shrunk. The signals combine into legitimacy high | medium | low with reasons.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from kestrel.textutil import parse_datetime

# Date fields that mark when the posting was first published. Greenhouse `updated_at` moves on
# every edit, so it says nothing about age.
TRUSTED_POSTED_FIELDS = {"first_published", "publishedAt", "createdAt", "published_at", "created_at",
                         "releasedDate", "published_on"}

# Days listed counts only relative to the company: big employers keep roles open for months.
# A job is long-listed past twice its board's median age, and never before these floors.
LONG_LISTED_FLOOR = 90
VERY_LONG_LISTED_FLOOR = 240
BOARD_MEDIAN_FACTOR = 2
MANY_JD_CHANGES = 3
BOARD_SHRINK = 0.5  # board at half its peak size or less
MIN_PEAK_FOR_SHRINK = 10

_EVERGREEN = re.compile(
    r"\b(talent (pool|community|network)|general application|open application|future (opportunities|openings)"
    r"|expression of interest|spontaneous application|don'?t see (a|the) role|evergreen)\b",
    re.I,
)


@dataclass
class Signals:
    days_listed: int | None = None
    days_listed_from: str = ""  # posted_at | first_seen
    reopened_count: int = 0
    repost_count: int = 0
    jd_changes: int = 0
    board_size_change: float | None = None  # current/peak - 1, e.g. -0.6 = board shrank 60%
    board_median_days: int | None = None  # median days listed of the company's open jobs
    evergreen: bool = False
    legitimacy: str = "high"
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _days(start: datetime | None, end: datetime) -> int | None:
    if start is None:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    return max(0, (end - start).days)


def days_listed(job: dict, now: datetime | None = None) -> tuple[int | None, str]:
    """(days, "posted_at" | "first_seen"): the trusted posted date if older than first sight."""
    now = now or datetime.now(UTC)
    end = (parse_datetime(job.get("closed_at")) or now) if not job.get("is_open", 1) else now
    seen = _days(parse_datetime(job.get("first_seen")), end)
    posted = (_days(parse_datetime(job.get("posted_at")), end)
              if job.get("posted_at_source") in TRUSTED_POSTED_FIELDS else None)
    if posted is not None and (seen is None or posted >= seen):
        return posted, "posted_at"
    if seen is not None:
        return seen, "first_seen"
    return None, ""


def compute(job: dict, jd_changes: int = 0, board: dict | None = None, now: datetime | None = None) -> Signals:
    """job: a jobs row as a dict. board: its board_health row (job_count, peak_job_count) plus
    median_days, the median days listed of the board's open jobs."""
    now = now or datetime.now(UTC)
    s = Signals(reopened_count=job.get("reopened_count") or 0, repost_count=job.get("repost_count") or 0,
                jd_changes=jd_changes)
    s.days_listed, s.days_listed_from = days_listed(job, now)

    if board and board.get("job_count") is not None and (board.get("peak_job_count") or 0) >= MIN_PEAK_FOR_SHRINK:
        s.board_size_change = round(board["job_count"] / board["peak_job_count"] - 1, 2)
    s.evergreen = bool(_EVERGREEN.search(job.get("title") or ""))

    s.board_median_days = (board or {}).get("median_days")
    median = s.board_median_days or 0

    # strong: one is enough for "low". signals: two independent ones make "low". weak: counts
    # only next to another signal (a long listing alone is normal at a big company).
    strong, signals, weak = [], [], []
    if s.evergreen:
        strong.append("talent-pool or general-application posting, not a specific opening")
    if s.days_listed is not None:
        long_at = max(LONG_LISTED_FLOOR, BOARD_MEDIAN_FACTOR * median)
        very_long_at = max(VERY_LONG_LISTED_FLOOR, BOARD_MEDIAN_FACTOR * median)
        if s.days_listed >= long_at:
            typical = f"; this company's typical listing is {median} days" if median else ""
            if s.days_listed >= very_long_at:
                signals.append(f"listed {s.days_listed} days (very long{typical})")  # age alone is never "low"
            else:
                weak.append(f"listed {s.days_listed} days (long{typical})")
    if s.repost_count >= 2:
        strong.append(f"reposted {s.repost_count} times")
    elif s.repost_count == 1:
        signals.append("reposted once after closing")
    if s.reopened_count >= 2:
        signals.append(f"closed and reopened {s.reopened_count} times")
    if s.jd_changes >= MANY_JD_CHANGES:
        signals.append(f"description changed {s.jd_changes} times")
    if s.board_size_change is not None and s.board_size_change <= -BOARD_SHRINK:
        signals.append(f"company board shrank {-s.board_size_change:.0%} from its peak (hiring slowdown?)")

    counted = signals + (weak if signals else [])
    if strong or len(counted) >= 2:
        s.legitimacy = "low"
    elif counted:
        s.legitimacy = "medium"
    s.reasons = strong + signals + weak
    return s
