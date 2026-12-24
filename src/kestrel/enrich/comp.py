"""Compensation: structured source fields first, then the comp string, then the description.

Greenhouse note (verified 2026-12-24): GET /v1/boards/{token}/jobs/{id}?pay_transparency=true returns
`pay_input_ranges`, but it is a per-job request and often empty. Use it for shortlisted jobs only
(Stage 2); bulk discovery parses the description.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

Period = Literal["year", "month", "week", "day", "hour"]
ANNUAL_FACTOR = {"year": 1, "month": 12, "week": 52, "day": 260, "hour": 2080}

_SYMBOLS = {"US$": "USD", "C$": "CAD", "CA$": "CAD", "A$": "AUD", "AU$": "AUD", "S$": "SGD", "$": "USD",
            "£": "GBP", "€": "EUR", "₹": "INR", "¥": "JPY"}
_CODES = ("USD", "CAD", "GBP", "EUR", "AUD", "INR", "SGD", "CHF", "JPY")
_DOLLAR_BY_COUNTRY = {"CA": "CAD", "AU": "AUD", "SG": "SGD", "NZ": "NZD"}
# Upper sanity bound on annual pay, per currency (catches "$100B market" style numbers).
_MAX_ANNUAL = {"JPY": 200_000_000, "INR": 100_000_000}

_CUR = r"(?:US\$|C\$|CA\$|A\$|AU\$|S\$|\$|£|€|₹|¥|(?:USD|CAD|GBP|EUR|AUD|INR|SGD|CHF|JPY)\s?)"
_NUM = r"(?:\d{1,3}(?:,\d{2})+,\d{3}|\d{1,3}(?:[.,\s]\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_AMOUNT = rf"(?P<@cur>{_CUR})\s?(?P<@num>{_NUM})\s?(?P<@k>[kK]\b)?"
_RANGE = re.compile(
    _AMOUNT.replace("@", "a")
    + r"(?P<scale>\s?(?:[mMbB]\b|mn\b|bn\b|million|billion))?"
    + r"(?:\s*(?:/\s*\w+\s*)?(?:-|–|—|to)\s*"
    + rf"(?P<bcur>{_CUR})?\s?(?P<bnum>{_NUM})\s?(?P<bk>[kK]\b)?)?"
    + r"(?=(?P<tail>[^.\n]{0,40}))",  # lookahead: the tail must not swallow the next range
)
_PERIODS = [
    ("hour", r"(/\s*h(ou)?r|per\s+hour|an\s+hour|hourly|/hour|p/h)"),
    ("day", r"(/\s*day|per\s+day|daily)"),
    ("week", r"(/\s*w(ee)?k|per\s+week|weekly)"),
    ("month", r"(/\s*mo(nth)?|per\s+month|monthly|a\s+month)"),
    ("year", r"(/\s*y(ea)?r|per\s+(year|annum)|annual(ly)?|a\s+year|yearly|p\.?a\.?\b|\bLPA\b)"),
]
# "salary" is context, not a period: "Salary: $10,500 per month" is monthly.

# Currency after the number: "80.000 - 95.000 EUR", "60.000 €"
_TRAILING = re.compile(
    rf"(?<![\w$£€₹¥.,])(?P<anum>{_NUM})\s?(?P<ak>[kK]\b)?"
    rf"(?:\s*(?:-|–|—|to)\s*(?P<bnum>{_NUM})\s?(?P<bk>[kK]\b)?)?"
    r"\s?(?P<cur>€|£|\b(?:USD|CAD|GBP|EUR|AUD|SGD|CHF)\b)"
    r"(?=(?P<tail>[^.\n]{0,40}))")
# Indian pay: "12-18 LPA", "25 lakhs per annum", "1.2 crore"
_INDIAN = re.compile(
    r"(?<![\w.])(?:₹|INR|Rs\.?)?\s?(?P<anum>\d+(?:\.\d+)?)(?:\s*(?:-|–|to)\s*(?P<bnum>\d+(?:\.\d+)?))?\s*"
    r"(?P<unit>LPA\b|lakhs?\b|lacs?\b|L\b|crores?\b|cr\b)"
    r"(?=(?P<tail>[^.\n]{0,40}))", re.I)
_INDIAN_UNIT = {"l": 100_000, "c": 10_000_000}
# Currencies whose annual figures are never below this: an undated amount at or above it is a year.
_ANNUAL_ONLY_ABOVE = {"USD": 30_000, "EUR": 30_000, "GBP": 25_000, "CAD": 30_000, "AUD": 30_000, "CHF": 30_000,
                      "SGD": 30_000}
_SALARY_CONTEXT = re.compile(r"salary|compensation|pay\b|pay range|base|ote|wage|range|ctc|stipend", re.I)


class Compensation(BaseModel):
    min: float | None = None
    max: float | None = None
    currency: str | None = None
    period: Period = "year"
    annual_min: float | None = None
    annual_max: float | None = None
    source: Literal["structured", "field", "description"] = "description"
    # explicit: the text names the period; magnitude: no period, but the amount can only be a
    # yearly figure; inferred: guessed. Filters do not reject on inferred pay.
    period_source: Literal["structured", "explicit", "magnitude", "inferred"] = "inferred"
    raw: str = ""
    confidence: float = 0.0


def _to_number(num: str, k: str | None) -> float | None:
    s = num.strip()
    if re.fullmatch(r"\d{1,3}(?:,\d{2})+,\d{3}", s):  # Indian grouping 30,00,000
        val = float(s.replace(",", ""))
    elif re.fullmatch(r"\d{1,3}(?:[.,\s]\d{3})+", s):  # 170,400 / €70.000 / 70 000
        val = float(re.sub(r"[.,\s]", "", s))
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+\.\d+", s):
        val = float(s.replace(",", ""))
    else:
        try:
            val = float(s)
        except ValueError:
            return None
    return val * 1000 if k else val


def _currency(token: str | None, tail: str, country_hint: str | None) -> str | None:
    for code in _CODES:
        if re.search(rf"\b{code}\b", tail):
            return code
    if not token:
        return None
    token = token.strip()
    if token.upper() in _CODES:
        return token.upper()
    cur = _SYMBOLS.get(token)
    if token == "$" and country_hint in _DOLLAR_BY_COUNTRY:
        return _DOLLAR_BY_COUNTRY[country_hint]
    return cur


def _period(context: str) -> Period | None:
    for name, pat in _PERIODS:
        if re.search(pat, context, re.I):
            return name
    return None


def _build(lo: float, hi: float, currency: str | None, period: Period | None, source: str, raw: str,
           confidence: float) -> Compensation | None:
    if hi < lo:
        lo, hi = hi, lo
    if source == "structured":
        period_source = "structured"
    elif period is not None:
        period_source = "explicit"
    elif currency in _ANNUAL_ONLY_ABOVE and lo >= _ANNUAL_ONLY_ABOVE[currency]:
        period_source = "magnitude"
    else:
        period_source = "inferred"
    if period is None:
        period = "hour" if hi < 1000 else "year"
    factor = ANNUAL_FACTOR[period]
    amin, amax = lo * factor, hi * factor
    if amax < 10_000 or amax > _MAX_ANNUAL.get(currency or "", 3_000_000):
        return None
    return Compensation(min=lo, max=hi, currency=currency, period=period, annual_min=amin, annual_max=amax,
                        source=source, period_source=period_source, raw=raw.strip(), confidence=confidence)


def _find_period(tail: str, amount: str, before: str) -> Period | None:
    """The words right after the amount decide first ("$10,500 per month"), then the amount
    itself ("$40/hr"), then the words before it ("hourly rate: $40")."""
    return _period(tail[:25]) or _period(amount) or _period(before[-40:])


def parse_comp_text(text: str, source: str = "description", country_hint: str | None = None,
                    require_context: bool = True) -> Compensation | None:
    """Find pay ranges in free text. Multiple ranges in one currency become their envelope
    (US postings often list one range per location)."""
    found: list[Compensation] = []
    for m in _RANGE.finditer(text or ""):
        if m.group("scale"):
            continue  # "$20M", "$100B market"
        before = text[max(0, m.start() - 80):m.start()]
        tail = m.group("tail") or ""
        single = m.group("bnum") is None
        if (single or require_context) and not _SALARY_CONTEXT.search(before + tail):
            continue
        k = m.group("ak") or m.group("bk")  # "$150-190k": the k applies to both ends
        lo = _to_number(m.group("anum"), k if (m.group("ak") or not single) else None)
        hi = lo if single else _to_number(m.group("bnum"), k)
        if lo is None or hi is None:
            continue
        currency = _currency(m.group("acur"), tail, country_hint)
        period = _find_period(tail, m.group(0), before)
        amount_end = m.end("anum") if single else m.end("bnum")
        raw = text[m.start():amount_end + (1 if (m.group("bk") or (single and m.group("ak"))) else 0)]
        comp = _build(lo, hi, currency, period, source, raw,
                      0.85 if source == "field" else (0.5 if single else 0.7))
        if comp:
            found.append((m.start(), m.end(), comp))
    found += _other_formats(text or "", source, require_context, [(s, e) for s, e, _ in found])
    found = [c for _, _, c in sorted(found, key=lambda x: x[0])]
    if not found:
        return None
    first = found[0]
    same = [c for c in found if c.currency == first.currency and c.period == first.period]
    if len(same) == 1:
        return first
    return first.model_copy(update={
        "min": min(c.min for c in same), "max": max(c.max for c in same),
        "annual_min": min(c.annual_min for c in same), "annual_max": max(c.annual_max for c in same),
        "raw": "; ".join(c.raw for c in same)[:300],
    })


def _other_formats(text: str, source: str, require_context: bool, taken: list[tuple[int, int]]):
    """Trailing-currency and Indian (LPA, lakh, crore) amounts not already matched."""
    out = []

    def free(s, e):
        return all(e <= ts or s >= te for ts, te in taken)

    for m in _TRAILING.finditer(text):
        if not free(m.start(), m.end()):
            continue
        before, tail = text[max(0, m.start() - 80):m.start()], m.group("tail") or ""
        single = m.group("bnum") is None
        if (single or require_context) and not _SALARY_CONTEXT.search(before + tail):
            continue
        k = m.group("ak") or m.group("bk")
        lo = _to_number(m.group("anum"), k if (m.group("ak") or not single) else None)
        hi = lo if single else _to_number(m.group("bnum"), k)
        if lo is None or hi is None:
            continue
        cur = {"€": "EUR", "£": "GBP"}.get(m.group("cur"), m.group("cur"))
        comp = _build(lo, hi, cur, _find_period(tail, m.group(0), before), source, m.group(0),
                      0.85 if source == "field" else (0.5 if single else 0.7))
        if comp:
            out.append((m.start(), m.end(), comp))
            taken.append((m.start(), m.end()))
    for m in _INDIAN.finditer(text):
        if not free(m.start(), m.end()):
            continue
        unit = m.group("unit").lower()
        before = text[max(0, m.start() - 80):m.start()]
        if unit != "lpa" and not _SALARY_CONTEXT.search(before + (m.group("tail") or "")):
            continue  # "1 lakh users" is not pay
        mult = _INDIAN_UNIT["c" if unit.startswith("c") else "l"]
        lo = float(m.group("anum")) * mult
        hi = float(m.group("bnum")) * mult if m.group("bnum") else lo
        comp = _build(lo, hi, "INR", "year", source, m.group(0), 0.7 if m.group("bnum") else 0.6)
        if comp:
            out.append((m.start(), m.end(), comp))
    return out


def _ashby_structured(raw: dict) -> Compensation | None:
    comp = raw.get("compensation") or {}
    for comp_part in comp.get("summaryComponents") or []:
        if comp_part.get("compensationType") != "Salary" or comp_part.get("minValue") is None:
            continue
        interval = (comp_part.get("interval") or "1 YEAR").split()[-1].lower()
        period = interval if interval in ANNUAL_FACTOR else "year"
        lo, hi = comp_part["minValue"], comp_part.get("maxValue") or comp_part["minValue"]
        return _build(lo, hi, comp_part.get("currencyCode"), period, "structured",
                      comp.get("scrapeableCompensationSalarySummary") or "", 0.95)
    return None


def _lever_structured(raw: dict) -> Compensation | None:
    rng = raw.get("salaryRange") or {}
    if rng.get("min") is None:
        return None
    interval = rng.get("interval") or ""
    period = next((p for p in ANNUAL_FACTOR if p in interval), "year")
    return _build(rng["min"], rng.get("max") or rng["min"], rng.get("currency"), period, "structured",
                  f"{rng.get('currency', '')} {rng['min']}-{rng.get('max')} {interval}", 0.95)


def _recruitee_structured(raw: dict) -> Compensation | None:
    sal = raw.get("salary") or {}
    try:
        lo = float(sal.get("min")) if sal.get("min") not in (None, "") else None
        hi = float(sal.get("max")) if sal.get("max") not in (None, "") else lo
    except (TypeError, ValueError):
        return None
    if lo is None and hi is None:
        return None
    lo = lo if lo is not None else hi
    period = sal.get("period") if sal.get("period") in ANNUAL_FACTOR else "year"
    return _build(lo, hi, (sal.get("currency") or "").upper() or None, period, "structured",
                  f"{sal.get('currency', '')} {sal.get('min')}-{sal.get('max')} {sal.get('period', '')}", 0.95)


def extract_comp(source: str, raw: dict, comp_field: str, description: str,
                 country_hint: str | None = None) -> Compensation | None:
    structured = {"ashby": _ashby_structured, "lever": _lever_structured,
                  "recruitee": _recruitee_structured}.get(source)
    if structured and raw and (c := structured(raw)):
        return c
    if comp_field and (c := parse_comp_text(comp_field, "field", country_hint, require_context=False)):
        return c
    return parse_comp_text(description, "description", country_hint)
