"""Hosted application forms: read their questions, fill them from an approved bundle, and wait for
you to submit (ARCHITECTURE.md 4.7; assisted mode).

kestrel never clicks Submit. It opens the employer's hosted form in your installed Chrome (a
separate kestrel profile under data/browser), uploads the approved resume, fills only fields that
have an approved answer, saves a screenshot, and then waits while you check the form and click
Submit yourself. When the confirmation page appears it saves a receipt and marks the job
submitted. It stops on a login page; a CAPTCHA is yours to solve; required fields with no
approved answer are listed and left empty (fail closed).

Fields are found by their visible label (label[for], aria-labelledby, aria-label, or the label
in the field's container), not by CSS selectors, so one reader covers Lever, Ashby, Greenhouse
and Keka forms and survives small layout changes.
"""

from __future__ import annotations

import difflib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

# ---- where the form is ------------------------------------------------------------------------


def form_url(job) -> str:
    src, url = job["source"], (job["url"] or "").rstrip("/")
    if src == "greenhouse":
        return f"https://job-boards.greenhouse.io/{job['company_slug']}/jobs/{job['external_id']}"
    if src == "lever":
        return url if url.endswith("/apply") else f"{url}/apply"
    if src == "ashby":
        return url if url.endswith("/application") else f"{url}/application"
    return job["apply_url"] or url


# ---- reading the form (runs in the page) --------------------------------------------------------

EXTRACT_JS = r"""
() => {
  const clean = t => (t || '').replace(/✱/g, ' ').replace(/\s+/g, ' ').replace(/[\s*]+$/, '').trim();
  const starred = t => /\*|✱|\(required\)/i.test(t || '');
  const visible = el => {
    if (el.type === 'file') return true;  // file inputs are often hidden behind a button
    const st = getComputedStyle(el), r = el.getBoundingClientRect();
    if (el.getAttribute('aria-hidden') === 'true' || (r.width <= 2 && r.height <= 2)) return false;
    return st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
  };
  const LABELISH = ['label, legend', '[class*="label" i]', '[class*="question" i] > :first-child, h3, h4'];
  const shown = n => { const st = getComputedStyle(n); return st.display !== 'none' && st.visibility !== 'hidden'; };
  const NOISE = /unable to|error|invalid|is required|please (add|enter|upload)|drag (and|&) drop|max(imum)? file/i;
  const ownText = el => {
    if (el.labels && el.labels.length) return [...el.labels].map(l => l.innerText).join(' ');
    const p = el.closest('label');
    return p ? p.innerText : '';
  };
  const byAria = el => {
    const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    const t = ids.map(i => document.getElementById(i)).filter(Boolean).map(n => n.innerText).join(' ');
    return t.trim() ? t : (el.getAttribute('aria-label') || '');
  };
  // the question text in a container around el that is not el's own option label
  const containerLabel = (el, skip, avoid) => {
    let n = el.parentElement;
    for (let i = 0; i < 6 && n && n !== document.body; i++, n = n.parentElement) {
      const fs = n.tagName === 'FIELDSET' ? n.querySelector('legend') : null;
      if (fs && clean(fs.innerText)) return fs.innerText;
      for (const sel of LABELISH) {
        for (const l of n.querySelectorAll(sel)) {
          if (l.contains(el) || (skip && skip.some(s => l.contains(s) || s.contains(l)))) continue;
          if (l.tagName === 'LABEL' && l.control && ['radio', 'checkbox'].includes(l.control.type)) continue;
          if (l.tagName === 'LABEL' && l.control && l.control.type === 'file' && l.control !== el) continue;
          const t = clean(l.innerText);
          if (avoid && avoid.includes(t)) continue;
          if (t && shown(l) && !NOISE.test(t) && !/^(attach|upload|browse|choose file|or)$/i.test(t)) return l.innerText;
        }
      }
    }
    return '';
  };
  const fields = [];
  let k = 0;
  const groups = {};
  for (const el of document.querySelectorAll('input, textarea, select')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'search', 'password'].includes(type)) continue;
    if (!visible(el) || el.disabled) continue;
    const req = el.required || el.getAttribute('aria-required') === 'true';
    if (type === 'radio' || type === 'checkbox') {
      const key = type + ':' + (el.name || ('_' + k));
      const opt = clean(ownText(el)) || el.value;
      if (!groups[key]) {
        const id = 'f' + (++k);
        groups[key] = {id, kind: type === 'radio' ? 'radio' : 'checkbox', els: [], options: [], req: false};
        fields.push(groups[key]);
      }
      const g = groups[key];
      el.setAttribute('data-kestrel', g.id);
      el.setAttribute('data-kestrel-opt', opt);
      g.els.push(el); g.options.push(opt); g.req = g.req || req;
      continue;
    }
    const id = 'f' + (++k);
    el.setAttribute('data-kestrel', id);
    const marks = `${el.id} ${el.name} ${el.className}`.toLowerCase();
    const fileHint = type !== 'file' ? '' : /cover/.test(marks) ? 'Cover letter'
      : /resume|\bcv\b|curriculum/.test(marks) ? 'Resume/CV' : '';
    const own = ownText(el);
    const weak = !own || /^(attach|upload|browse|choose file)\b/i.test(clean(own));
    const raw = fileHint || (type === 'file' && weak)
      ? (fileHint || containerLabel(el, [...(el.labels || [])]) || own || el.name || '')
      : (own || byAria(el) || containerLabel(el) || el.getAttribute('placeholder') || el.name || '');
    const combo = el.getAttribute('role') === 'combobox' || el.getAttribute('aria-autocomplete') === 'list';
    const kind = type === 'file' ? 'file' : el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA'
      ? 'textarea' : combo ? 'combobox' : 'text';
    const options = el.tagName === 'SELECT' ? [...el.options].map(o => clean(o.text)).filter(t => t && !/^select/i.test(t)) : [];
    fields.push({id, kind, label: clean(raw), required: req || starred(raw), options});
  }
  for (const g of Object.values(groups)) {
    const raw = containerLabel(g.els[0], g.els, g.options);
    g.label = clean(raw) || (g.els.length === 1 ? g.options[0] : '');
    g.required = g.req || starred(raw);
    if (g.kind === 'checkbox' && g.els.length > 1) g.kind = 'multi';
    delete g.els; delete g.req;
  }
  // Ashby-style yes/no answered by two buttons
  for (const box of document.querySelectorAll('div, fieldset')) {
    const btns = [...box.children].filter(c => c.tagName === 'BUTTON');
    if (btns.length !== 2) continue;
    const texts = btns.map(b => clean(b.innerText));
    if (!(texts.includes('Yes') && texts.includes('No'))) continue;
    if (btns.some(b => b.hasAttribute('data-kestrel'))) continue;
    const id = 'f' + (++k);
    btns.forEach((b, i) => { b.setAttribute('data-kestrel', id); b.setAttribute('data-kestrel-opt', texts[i]); });
    const raw = containerLabel(box, btns);
    fields.push({id, kind: 'buttons', label: clean(raw), required: starred(raw), options: texts});
  }
  const captcha = !!document.querySelector('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], ' +
    'iframe[src*="turnstile"], .g-recaptcha, .h-captcha, .cf-turnstile');
  const login = [...document.querySelectorAll('input[type=password]')].some(visible);
  return {fields, captcha, login};
}
"""

DONE_JS = r"""
() => {
  const t = (document.body && document.body.innerText || '').slice(0, 20000);
  return /thank(s| you) for (applying|your (application|interest))|application (has been |was )?(submitted|received)|we('|’)ve received your application|successfully (submitted|applied)/i.test(t)
    || /\/(thanks|thank-you|confirmation|success)(\/|$|\?)/i.test(location.pathname);
}
"""

APPLY_BUTTON = re.compile(r"^\s*(apply|apply now|apply for this (job|position|role)|i'?m interested)\s*$", re.I)


@dataclass
class Field:
    id: str
    label: str
    kind: str = "text"
    required: bool = False
    options: list[str] = field(default_factory=list)


@dataclass
class FormRead:
    url: str
    fields: list[Field]
    captcha: bool = False
    login: bool = False


def read_page(page) -> FormRead:
    raw = page.evaluate(EXTRACT_JS)
    fields = [Field(f["id"], f.get("label", ""), f["kind"], bool(f.get("required")), f.get("options") or [])
              for f in raw["fields"]]
    return FormRead(page.url, fields, bool(raw["captcha"]), bool(raw["login"]))


def open_form(page, url: str, settle_ms: int = 2500) -> FormRead:
    """Go to the form; if the page is a job description with an Apply button (Keka), click it."""
    page.goto(url, wait_until="domcontentloaded")
    try:  # single-page forms (Ashby, Keka) render after load
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:  # noqa: BLE001 - a page that keeps polling never goes idle; read it anyway
        pass
    page.wait_for_timeout(settle_ms)
    form = read_page(page)
    if len([f for f in form.fields if f.kind != "file"]) < 2 and not form.login:
        for el in page.query_selector_all("a, button"):
            try:
                if el.is_visible() and APPLY_BUTTON.match(el.inner_text() or ""):
                    el.click()
                    page.wait_for_timeout(settle_ms)
                    form = read_page(page)
                    break
            except Exception:  # noqa: BLE001 - a detached element: keep looking
                continue
    return form


def save_form(form: FormRead, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "form.json"
    path.write_text(json.dumps({"url": form.url, "read_at": datetime.now(UTC).isoformat(timespec="seconds"),
                                "captcha": form.captcha, "login": form.login,
                                "fields": [asdict(f) for f in form.fields]}, indent=2, ensure_ascii=False),
                    encoding="utf-8")
    return path


# ---- filling ------------------------------------------------------------------------------------


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def match_answers(fields: list[Field], answers: list[dict]) -> dict[str, dict]:
    """field id -> approved answer, matched on the label (exact after normalizing, else close)."""
    by_label = {_norm(a["label"]): a for a in answers if a.get("label")}
    out, seen = {}, set()
    for f in fields:
        n = _norm(f.label)
        if not n or (n in seen and f.kind != "file"):
            continue  # an unlabeled field, or a second field with the same label: left for you
        seen.add(n)
        a = by_label.get(n)
        if a is None:
            close = difflib.get_close_matches(n, list(by_label), n=1, cutoff=0.88)
            a = by_label[close[0]] if close else None
        if a is not None:
            out[f.id] = a
    return out


_RESUME = re.compile(r"\b(resume|résumé|cv|curriculum)\b", re.I)


@dataclass
class FillReport:
    filled: list[str] = field(default_factory=list)
    uploaded: str = ""
    left_empty: list[str] = field(default_factory=list)  # required, no approved answer
    skipped: list[str] = field(default_factory=list)  # optional, no approved answer
    problems: list[str] = field(default_factory=list)


def _pick(page, fid: str, value: str, multi: bool = False) -> bool:
    wanted = [v.strip() for v in re.split(r"[;\n]", value) if v.strip()] if multi else [value]
    hit = False
    for el in page.query_selector_all(f'[data-kestrel="{fid}"]'):
        opt = _norm(el.get_attribute("data-kestrel-opt") or "")
        if any(_norm(w) == opt for w in wanted):
            el.click()
            hit = True
            if not multi:
                break
    return hit


def fill(page, form: FormRead, answers: list[dict], resume: Path) -> FillReport:
    rep = FillReport()
    matched = match_answers(form.fields, answers)
    # the resume first: some ATSs (Lever) parse it and overwrite fields typed earlier
    for f in form.fields:
        if f.kind == "file" and _RESUME.search(f.label or ""):
            page.set_input_files(f'[data-kestrel="{f.id}"]', str(resume))
            rep.uploaded = f.label
            page.wait_for_timeout(2500)
            break
    else:
        files = [f for f in form.fields if f.kind == "file"]
        if len(files) == 1 and not files[0].label:
            page.set_input_files(f'[data-kestrel="{files[0].id}"]', str(resume))
            rep.uploaded = "file upload"
            page.wait_for_timeout(2500)
        else:
            rep.problems.append("no resume upload field found")
    for f in form.fields:
        if f.kind == "file":
            continue
        a = matched.get(f.id)
        value = (a or {}).get("value", "") or ""
        if not value:
            (rep.left_empty if f.required else rep.skipped).append(f.label or f.id)
            continue
        sel = f'[data-kestrel="{f.id}"]'
        try:
            if f.kind in ("text", "textarea"):
                page.fill(sel, value)
            elif f.kind == "select":
                try:
                    page.select_option(sel, label=value)
                except Exception:  # noqa: BLE001 - fall back to a close option text
                    close = difflib.get_close_matches(value, f.options, n=1, cutoff=0.8)
                    if not close:
                        raise
                    page.select_option(sel, label=close[0])
            elif f.kind == "combobox":
                picked, why = _combo(page, sel, value)
                if picked is None:
                    raise ValueError(f"{why} (left for you)")
                if picked != value:
                    rep.problems.append(f"{f.label}: picked '{picked}' for '{value}'; check it")
            elif f.kind in ("radio", "buttons", "multi"):
                if not _pick(page, f.id, value, multi=f.kind == "multi"):
                    raise ValueError(f"'{value}' is not one of {f.options}")
            elif f.kind == "checkbox":
                if _norm(value) in ("yes", "true", "i agree", "agree"):
                    page.check(sel)
                else:
                    rep.skipped.append(f.label)
                    continue
            rep.filled.append(f.label)
        except Exception as exc:  # noqa: BLE001 - report the field, keep filling the rest
            rep.problems.append(f"{f.label}: {str(exc).splitlines()[0][:120]}")
            if f.required:
                rep.left_empty.append(f.label)
    return rep


OPTION_SEL = '[role="option"], [id*="-option-"]'

_SHOWN_JS = """([sel, want]) => {
  const el = document.querySelector(sel); if (!el) return false;
  const norm = s => (s || '').toLowerCase().replace(/\\s+/g, ' ').trim();
  const w = norm(want);
  if (norm(el.value) === w) return true;
  let n = el;  // a select-like control shows the choice next to the input, not in it
  for (let i = 0; i < 5 && n; i++, n = n.parentElement) {
    if (norm(n.innerText).includes(w)) return true;
    const sv = n.querySelector && n.querySelector('[class*="single-value"], [class*="singleValue"]');
    const t = sv && norm(sv.innerText);
    if (t && (w.includes(t) || t.includes(w))) return true;  // e.g. a phone country shown as "+91"
  }
  return false;
}"""

_STOP = {"of", "the", "and", "in", "at", "a", "an"}
# a degree written one way and offered another way; only safe, same-meaning equivalents
DEGREE_EQUIV = [(r"^\s*(b\.?\s?tech|b\.?\s?e\b|b\.?\s?sc|b\.?\s?s\b|b\.?\s?a\b|bachelor)", "Bachelor"),
                (r"^\s*(m\.?\s?tech|m\.?\s?sc|m\.?\s?s\b|m\.?\s?e\b|master)", "Master"),
                (r"^\s*(ph\.?\s?d|doctor of philosophy)", "Doctor of Philosophy")]


def _toks(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower())) - _STOP


def _queries(value: str) -> list[tuple[str, str]]:
    """(what to type, what the option must match): the value, shorter forms of it, then equivalents."""
    out = [value, value.split(",")[0], value.split("(")[0], " ".join(value.split()[:2]), value.split()[0]]
    pairs = [(q.strip(), value) for q in out]
    for pat, equiv in DEGREE_EQUIV:
        if re.search(pat, value, re.I):
            pairs.append((equiv, equiv))
    seen, res = set(), []
    for q, target in pairs:
        if len(q) >= 3 and (q.lower(), target) not in seen:
            seen.add((q.lower(), target))
            res.append((q, target))
    return res


def _best_option(value: str, options: list[str]) -> tuple[int | None, str]:
    """The one option that means `value`, or (None, why). Never guesses between several."""
    v = _toks(value)
    for i, o in enumerate(options):
        if _toks(o) == v:
            return i, ""
    has_all = [i for i, o in enumerate(options) if v and v <= _toks(o)]  # "India" -> "India +91"
    if len(has_all) == 1:
        return has_all[0], ""
    if len(has_all) > 1:
        return None, "several options match: " + "; ".join(options[i] for i in has_all[:3])
    inside = [i for i, o in enumerate(options) if _toks(o) and _toks(o) <= v]  # "Computer Science" in the value
    if inside:
        top = max(len(_toks(options[i])) for i in inside)
        best = [i for i in inside if len(_toks(options[i])) == top]
        if len(best) == 1:
            return best[0], ""
        return None, "several options match: " + "; ".join(options[i] for i in best[:3])
    return None, ""


def _visible_options(page) -> tuple[object, list[int], list[str]]:
    loc = page.locator(OPTION_SEL)
    idx = [i for i in range(loc.count()) if loc.nth(i).is_visible()]
    return loc, idx, [loc.nth(i).inner_text().strip() for i in idx]


def _focus(page, sel: str) -> None:
    loc = page.locator(sel)
    loc.scroll_into_view_if_needed(timeout=3000)
    try:
        loc.click(timeout=3000)
    except Exception:  # noqa: BLE001 - a label or an open menu over the input: click through it
        loc.click(force=True, timeout=3000)


def _combo(page, sel: str, value: str, wait_ms: int = 4000) -> tuple[str | None, str]:
    """Fill a searchable dropdown (react-select and similar): type, wait for the options (often
    fetched as you type), click the single option that means the value, and check the control
    shows it. Returns (text chosen, "") or (None, why). A free-text combobox that offers no
    options keeps the typed value. Nothing picked: the field is cleared, never left looking filled."""
    saw_options, why = False, ""
    for q, target in _queries(value):
        _focus(page, sel)
        page.fill(sel, "")
        page.locator(sel).press_sequentially(q, delay=30)
        texts: list[str] = []
        for _ in range(max(1, wait_ms // 250)):
            loc, idx, texts = _visible_options(page)
            if texts and not (len(texts) == 1 and re.search(r"no (options|results)|loading", texts[0], re.I)):
                break
            texts = []
            page.wait_for_timeout(250)
        if not texts:
            continue
        saw_options = True
        i, reason = _best_option(target, texts)
        why = reason or why
        if i is None:
            if reason:  # ambiguous: shorter searches only add more candidates
                break
            continue
        loc, idx, _ = _visible_options(page)
        loc.nth(idx[i]).click()
        page.wait_for_timeout(300)
        if page.evaluate(_SHOWN_JS, [sel, texts[i]]):
            return texts[i], ""
        why = f"clicked '{texts[i]}' but the field did not show it"
    page.keyboard.press("Escape")
    if not saw_options:  # a free-text combobox: keep what was typed if it stays
        _focus(page, sel)
        page.fill(sel, value)
        page.keyboard.press("Escape")
        page.evaluate("s => document.querySelector(s) && document.querySelector(s).blur()", sel)
        page.wait_for_timeout(200)
        if page.evaluate(_SHOWN_JS, [sel, value]):
            return value, ""
    try:
        page.fill(sel, "")
    except Exception:  # noqa: BLE001 - detached or read-only now: nothing typed is left behind
        pass
    return None, why or f"no option matching '{value}'"


def submitted(page) -> bool:
    try:
        return bool(page.evaluate(DONE_JS))
    except Exception:  # noqa: BLE001 - navigating: not yet
        return False


def wait_for_submit(page, minutes: float, poll: float = 2.0, on_tick=None) -> str:
    """'submitted' when a confirmation page appears, 'closed' if you closed the tab, else 'timeout'."""
    end = time.monotonic() + minutes * 60
    while time.monotonic() < end:
        if page.is_closed():
            return "closed"
        if submitted(page):
            return "submitted"
        if on_tick:
            on_tick()
        try:
            page.wait_for_timeout(poll * 1000)
        except Exception:  # noqa: BLE001 - the page or browser went away
            return "closed"
    return "timeout"


# ---- browser ------------------------------------------------------------------------------------


def launch(profile_dir: Path | None, headless: bool):
    """Playwright with the installed Chrome (no browser download). Returns (playwright, context)."""
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    try:
        if profile_dir is None:
            browser = pw.chromium.launch(channel="chrome", headless=headless)
            ctx = browser.new_context()
        else:
            profile_dir.mkdir(parents=True, exist_ok=True)
            ctx = pw.chromium.launch_persistent_context(str(profile_dir), channel="chrome", headless=headless,
                                                        viewport=None)
    except Exception:
        pw.stop()
        raise
    return pw, ctx
