"""Numbers in prose, normalized so a verifier can compare them: "1.2M", "1,200,000", "40%",
"0.47-0.59", "~70%", "400+", "23/23". Used by onboarding (facts must come from the CV) and the
draft verifier (bullets must come from the facts)."""

from __future__ import annotations

import re

_NUM = re.compile(r"(?<![\w.])(\d+(?:,\d{3})*(?:\.\d+)?)\s*([kKmMbB](?![a-zA-Z])|%)?")
_SCALE = {"k": 1e3, "m": 1e6, "b": 1e9}


def _canon(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:g}"


def number_forms(text: str) -> list[set[str]]:
    """One set per number in text: the equivalent spellings of it ("1.2M" -> {1.2, 1200000})."""
    out = []
    for m in _NUM.finditer(text or ""):
        value, suffix = float(m.group(1).replace(",", "")), (m.group(2) or "").lower()
        forms = {_canon(value)}
        if suffix in _SCALE:
            forms.add(_canon(value * _SCALE[suffix]))
        out.append(forms)
    return out


def numbers(text: str) -> set[str]:
    return {f for forms in number_forms(text) for f in forms}


def ungrounded(claim: str, source: str) -> list[str]:
    """Numbers in claim that do not appear in source in any equivalent form."""
    have = numbers(source)
    missing = []
    for forms, m in zip(number_forms(claim), _NUM.finditer(claim or ""), strict=True):
        if not forms & have:
            missing.append(m.group(0).strip())
    return missing
