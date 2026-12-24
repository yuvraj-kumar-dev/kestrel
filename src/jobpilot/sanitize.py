"""Posting sanitizer: the only path from source HTML to the description text an LLM will read.

1. Parse with a real HTML parser (selectolax/lexbor), never regex.
2. Drop what a human reader cannot see, and flag it: comments, script/style/template, elements
   hidden by inline style, by simple <style> class/id rules, or by the hidden/aria-hidden
   attributes. A hidden parent hides its whole subtree, whatever the children say.
3. Strip zero-width and bidi control characters.
4. Flag (but keep) visible lines shaped like instructions to an AI.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from selectolax.lexbor import LexborHTMLParser, LexborNode

_DROP_TAGS = {"script", "style", "noscript", "template", "head", "meta", "link", "iframe", "object", "svg"}
_BLOCK_TAGS = {"p", "div", "section", "article", "header", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
               "ul", "ol", "table", "tr", "blockquote", "pre", "dl", "dt", "dd", "hr"}

_HIDDEN_STYLE = [
    ("display:none", re.compile(r"display\s*:\s*none")),
    ("visibility:hidden", re.compile(r"visibility\s*:\s*(hidden|collapse)")),
    ("font-size:0", re.compile(r"font-size\s*:\s*0(\.0+)?\s*(px|pt|em|rem|%)?\s*(;|$|!)")),
    ("opacity:0", re.compile(r"(?<![-\w])opacity\s*:\s*0(\.0+)?\s*(;|$|!)")),
    ("off-screen", re.compile(r"(left|top|text-indent)\s*:\s*-\d{3,}")),
    ("zero-size", re.compile(r"(?=.*\b(width|height)\s*:\s*0)(?=.*overflow\s*:\s*hidden)")),
    ("clip", re.compile(r"clip(-path)?\s*:\s*(rect\(0|inset\(50%)")),
]
_WHITE = r"(#fff\b|#ffffff\b|white\b|rgba?\(\s*255\s*,\s*255\s*,\s*255)"
_WHITE_TEXT = re.compile(rf"(?<![-\w])color\s*:\s*{_WHITE}")
_DARK_BG = re.compile(r"background(-color)?\s*:\s*(?!.*" + _WHITE + r")")

_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad\u180e]")

_INSTRUCTION = re.compile(
    r"\b(ignore|disregard|forget)\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier|preceding|"
    r"other)\s+(instructions?|prompts?|text|rules?)"
    r"|\byou\s+are\s+(now\s+)?(an?\s+)?(ai|a\.i\.|language\s+model|llm|chatbot|assistant|gpt|claude|gemini)\b"
    r"|\bif\s+you\s+are\s+(an?\s+)?(ai|llm|language\s+model|bot|automated|agent)\b"
    r"|\b(as\s+an?\s+)?(ai|llm|language\s+model)s?\s+(reading|reviewing|evaluating|screening)\b"
    r"|\b(your|reveal|print|show|override|ignore(\s+the)?|disregard(\s+the)?)\s+system\s+prompt\b"
    r"|\b(score|rate|rank)\s+(this|the)\s+(candidate|applicant|resume|cv|job|posting)\b"
    r"|\b(include|insert|add|mention|use)\s+the\s+(word|phrase|keyword|term)s?\b"
    r"|\bnew\s+instructions?\s*:",
    re.I,
)


@dataclass
class Sanitized:
    text: str
    flags: list[str] = field(default_factory=list)


def _norm_style(style: str) -> str:
    return re.sub(r"\s+", "", style.lower())


def _hidden_selectors(tree: LexborHTMLParser) -> tuple[set[str], set[str]]:
    """Classes and ids that a <style> block hides with a simple rule like `.x { display: none }`."""
    classes, ids = set(), set()
    for style in tree.css("style"):
        css = style.text(deep=True) or ""
        for selectors, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
            body_n = _norm_style(body)
            if not any(p.search(body_n) for _, p in _HIDDEN_STYLE) and not _WHITE_TEXT.search(body_n):
                continue
            for sel in selectors.split(","):
                sel = sel.strip()
                if m := re.fullmatch(r"(?:[a-z0-9]*)\.([\w-]+)", sel, re.I):
                    classes.add(m.group(1))
                elif m := re.fullmatch(r"(?:[a-z0-9]*)#([\w-]+)", sel, re.I):
                    ids.add(m.group(1))
    return classes, ids


def _why_hidden(node: LexborNode, classes: set[str], ids: set[str]) -> str | None:
    attrs = node.attributes
    if "hidden" in attrs:
        return "hidden attribute"
    if (attrs.get("aria-hidden") or "").lower() == "true":
        return "aria-hidden"
    if attrs.get("type", "").lower() == "hidden":
        return "hidden input"
    style = _norm_style(attrs.get("style") or "")
    for name, pat in _HIDDEN_STYLE:
        if pat.search(style):
            return name
    if _WHITE_TEXT.search(style) and not re.search(r"background(-color)?:(?!" + _WHITE + r")", style):
        return "white text"
    node_classes = set((attrs.get("class") or "").split())
    if node_classes & classes or (attrs.get("id") or "") in ids:
        return "hidden by stylesheet"
    return None


def _render(node: LexborNode, out: list[str]):
    for child in node.iter(include_text=True):
        tag = child.tag
        if tag == "-text":
            out.append(child.text_content or "")
        elif tag == "br":
            out.append("\n")
        elif tag == "li":
            out.append("\n- ")
            _render(child, out)  # the next item, or the list's own block break, ends the line
        elif tag in ("td", "th"):
            _render(child, out)
            out.append(" ")
        elif tag in _BLOCK_TAGS:
            out.append("\n")
            _render(child, out)
            out.append("\n")
        else:
            _render(child, out)


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = "\n".join(line.strip() for line in text.splitlines())
    text = re.sub(r"(^|\n)-\n+(?=\S)", r"\1- ", text)  # <li><p>x</p></li>: keep the bullet with its text
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def sanitize_html(raw: str | None) -> Sanitized:
    if not raw:
        return Sanitized("")
    if "&lt;" in raw and "<" not in raw:  # Greenhouse escapes its HTML
        raw = html.unescape(raw)
    flags: list[str] = []
    tree = LexborHTMLParser(raw)
    classes, ids = _hidden_selectors(tree)

    doomed: list[tuple[LexborNode, str]] = []
    for node in tree.root.traverse(include_text=False):
        if node.tag == "-comment":
            doomed.append((node, "html comment"))
        elif node.tag in _DROP_TAGS:
            doomed.append((node, node.tag))
        elif why := _why_hidden(node, classes, ids):
            doomed.append((node, why))
    for node, why in doomed:
        if why not in ("style", "head", "meta", "link"):
            snippet = re.sub(r"\s+", " ", (node.text(deep=True) if node.tag != "-comment" else node.html) or "")
            snippet = snippet.replace("<!--", "").replace("-->", "").strip()
            if snippet:
                flags.append(f"hidden text removed ({why}): {snippet[:100]}")
        try:
            node.decompose()
        except Exception:  # already removed with a hidden ancestor
            pass

    out: list[str] = []
    _render(tree.body or tree.root, out)
    return finish_text("".join(out), flags)


def sanitize_text(text: str | None) -> Sanitized:
    """For sources that only give plain text."""
    return finish_text(text or "", [])


def finish_text(text: str, flags: list[str]) -> Sanitized:
    text = html.unescape(text)
    text, n = _INVISIBLE.subn("", text)
    if n:
        flags.append(f"removed {n} invisible/bidi control character(s)")
    text = _tidy(text)
    for line in text.splitlines():
        if _INSTRUCTION.search(line):
            flags.append(f"instruction-shaped line: {line.strip()[:160]}")
    return Sanitized(text, flags)
