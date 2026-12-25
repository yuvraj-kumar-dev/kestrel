"""Name normalization for dedupe fingerprints."""

from __future__ import annotations

import hashlib
import re
from functools import lru_cache

_COMPANY_SUFFIX = re.compile(
    r"[,.]?\s+\b(inc|incorporated|llc|l\.l\.c|ltd|limited|gmbh|corp|corporation|co|company|plc|pbc|"
    r"s\.?a|ag|b\.?v|n\.?v|pty|sas|srl|ab|oy|as|kk)\b\.?\s*$", re.I)

_TITLE_ABBREV = [
    (r"\bsr\b\.?", "senior"), (r"\bjr\b\.?", "junior"), (r"\bengr?\b\.?", "engineer"),
    (r"\bswe\b", "software engineer"), (r"\bsde\b", "software development engineer"),
    (r"\bml\b", "machine learning"), (r"\bai\b", "artificial intelligence"), (r"\bmgr\b\.?", "manager"),
    (r"\bdir\b\.?", "director"), (r"\bvp\b", "vice president"), (r"\bpm\b", "product manager"),
    (r"\bqa\b", "quality assurance"), (r"\bdevops\b", "devops"), (r"&", " and "),
]
# req codes: "R12345", "JR-1234", "Req #123", "(REQ-99)", "#4521"
_REQ_CODE = re.compile(r"\b(req(uisition)?\s*#?\s*[-:]?\s*\w*\d\w*|j?r-?\d{3,}|#\d{3,})\b", re.I)


def normalize_company(name: str) -> str:
    s = (name or "").strip()
    while True:
        new = _COMPANY_SUFFIX.sub("", s)
        if new == s:
            break
        s = new
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def company_words(name: str) -> list[str]:
    """Company name as words, corporate suffix removed: "Meta Platforms, Inc." -> [meta, platforms]."""
    s = (name or "").strip()
    while (new := _COMPANY_SUFFIX.sub("", s)) != s:
        s = new
    return re.findall(r"[a-z0-9]+", s.lower())


def company_matches(name: str, entry: str) -> bool:
    """Does a blocklist entry name this company? Whole leading words: "Meta" matches
    "Meta Platforms, Inc." but not "Metabase"; "Open AI" matches "OpenAI"."""
    words, want = company_words(name), company_words(entry)
    if not want:
        return False
    return words[:len(want)] == want or normalize_company(name) == normalize_company(entry)


_MODE_WORDS = re.compile(r"^\s*(remote|hybrid|on-?site|in-?office|flexible|wfh|full[- ]time|part[- ]time)"
                         r"(\s*[-,/]\s*.*)?$", re.I)


_TITLE_ABBREV_RE = [(re.compile(p), r) for p, r in _TITLE_ABBREV]


def _drop_bracket(inner: str) -> bool:
    """Brackets often carry role identity ("(French-speaking)", "(Enterprise)"): drop only
    locations, work modes and req codes."""
    from kestrel.enrich.location import parse_location

    if _MODE_WORDS.match(inner) or _REQ_CODE.fullmatch(inner.strip()):
        return True
    info = parse_location(inner)
    return bool(info.cities or info.countries or info.remote_regions) and not info.unresolved


@lru_cache(maxsize=16384)
def normalize_title(title: str) -> str:
    s = re.sub(r"\(([^)]*)\)|\[([^\]]*)\]",
               lambda m: " " if _drop_bracket(m.group(1) or m.group(2) or "") else f" {m.group(1) or m.group(2)} ",
               title or "")
    s = _REQ_CODE.sub(" ", s)
    s = s.lower()
    for pat, rep in _TITLE_ABBREV_RE:
        s = pat.sub(rep, s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def fingerprint(company: str, title: str) -> str:
    key = f"{normalize_company(company)}|{normalize_title(title)}"
    return hashlib.sha1(key.encode()).hexdigest()[:16]
