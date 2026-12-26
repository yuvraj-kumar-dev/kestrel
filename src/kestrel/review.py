"""Review UI (ARCHITECTURE.md 4.6): a local web page to check each draft and approve, reject or
snooze it. Approval is only possible here (never an MCP tool, never a CLI flag).

- Listens on 127.0.0.1 only. Every page and form needs the per-run token in the link kestrel
  prints, so another site or user on the machine cannot approve for you.
- Plain HTML, no JavaScript. Every value from a posting or a model is escaped.
- Editing an answer saves it as yours; the approval hash then changes, so an earlier approval
  is void until you approve again.
"""

from __future__ import annotations

import html
import json
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from kestrel import approval
from kestrel.answers import save_edits

E = html.escape

CSS = """
body{font:15px/1.45 system-ui,Segoe UI,sans-serif;margin:0;color:#1d2430;background:#f6f7f9}
header{background:#1d2430;color:#fff;padding:10px 24px}header a{color:#fff;text-decoration:none;font-weight:600}
main{max-width:1180px;margin:0 auto;padding:18px 24px}
table{border-collapse:collapse;width:100%;background:#fff}td,th{padding:6px 8px;border-bottom:1px solid #e4e7ec;
text-align:left;vertical-align:top}th{background:#eef1f5;font-weight:600}
.card{background:#fff;border:1px solid #e4e7ec;border-radius:8px;padding:14px 16px;margin:14px 0}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600}
.ok{background:#dcfce7;color:#166534}.warn{background:#fef3c7;color:#92400e}.bad{background:#fee2e2;color:#991b1b}
.mute{color:#667085;font-size:13px}.fact{color:#475467;font-size:13px;margin:2px 0 8px 14px}
textarea{width:100%;min-height:70px;font:inherit;padding:6px;box-sizing:border-box}
button{font:inherit;padding:7px 16px;border-radius:6px;border:1px solid #98a2b3;background:#fff;cursor:pointer}
button.primary{background:#166534;color:#fff;border-color:#166534}button.danger{color:#991b1b}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}iframe{width:100%;height:880px;border:1px solid #e4e7ec}
"""

STATE_TAG = {"approved": "ok", "pending": "warn", "void": "bad", "rejected": "bad", "snoozed": "warn",
             "no-draft": "bad"}


class ReviewApp:
    def __init__(self, store, drafts_dir: Path, profile, token: str | None = None, profile_path: Path | None = None):
        self.store, self.drafts_dir, self.profile = store, drafts_dir, profile
        self.profile_path = profile_path  # set: short answers you type here are learned by the answer bank
        self.token = token or secrets.token_urlsafe(18)

    # ---- data ----------------------------------------------------------------------------------

    def queue(self) -> list[dict]:
        rows = self.store.db.execute(
            "SELECT j.*, s.score, s.tier FROM jobs j JOIN drafts d ON d.job_id = j.id AND d.status = 'drafted' "
            "LEFT JOIN scores s ON s.job_id = j.id WHERE j.stage IN ('drafted', 'approved', 'submitted') "
            "GROUP BY j.id ORDER BY (j.stage = 'submitted'), s.score DESC").fetchall()
        out = []
        for r in rows:
            state, detail = approval.status(self.store.db, self.drafts_dir, r)
            out.append({"job": r, "state": "submitted" if r["stage"] == "submitted" else state, "detail": detail})
        return out

    def _job(self, num: str):
        return self.store.db.execute("SELECT * FROM jobs WHERE num = ?", (int(num),)).fetchone() if num.isdigit() \
            else None

    # ---- pages ---------------------------------------------------------------------------------

    def page(self, title: str, body: str) -> str:
        return (f"<!doctype html><html><head><meta charset='utf-8'><title>{E(title)}</title><style>{CSS}</style>"
                f"</head><body><header><a href='/?t={self.token}'>kestrel review</a></header><main>{body}</main>"
                "</body></html>")

    def index(self) -> str:
        items = self.queue()
        if not items:
            return self.page("Review", "<p>Nothing to review. Run <code>kestrel draft &lt;#&gt;</code> first.</p>")
        rows = "".join(
            f"<tr><td>#{i['job']['num']}</td><td><a href='/job/{i['job']['num']}?t={self.token}'>"
            f"{E(i['job']['company'])}: {E(i['job']['title'])}</a></td><td>{i['job']['score'] or ''}"
            f" {E(i['job']['tier'] or '')}</td><td><span class='tag {STATE_TAG.get(i['state'], 'ok')}'>"
            f"{E(i['state'])}</span> <span class='mute'>{E(i['detail'])}</span></td></tr>" for i in items)
        return self.page("Review", "<h2>Drafts</h2><table><tr><th>#</th><th>Job</th><th>Score</th><th>Status</th>"
                                   f"</tr>{rows}</table>")

    def job_page(self, num: str, flash: str = "") -> str | None:
        job = self._job(num)
        if job is None:
            return None
        db = self.store.db
        b = approval.bundle(db, self.drafts_dir, job)
        state, detail = approval.status(db, self.drafts_dir, job)
        srow = db.execute("SELECT data_json FROM scores WHERE job_id = ?", (job["id"],)).fetchone()
        score = json.loads(srow[0]) if srow else {}
        drow = db.execute("SELECT verify_json FROM drafts WHERE job_id = ? AND status = 'drafted' "
                          "ORDER BY version DESC LIMIT 1", (job["id"],)).fetchone()
        rep = json.loads(drow[0]) if drow and drow[0] else {}
        facts = self.profile.facts() if self.profile else {}
        t = self.token
        parts = [f"<h2>#{job['num']} {E(job['company'])}: {E(job['title'])}</h2>",
                 f"<p class='mute'>{E(job['location'] or '')} · <a href='{E(job['url'] or '')}' target='_blank' "
                 f"rel='noopener noreferrer'>posting</a> · score {score.get('score', '?')} "
                 f"({E(score.get('tier', '?'))})</p>"]
        if flash:
            parts.append(f"<div class='card'><b>{E(flash)}</b></div>")
        tag = STATE_TAG.get(state, "ok")
        parts.append(f"<div class='card'><span class='tag {tag}'>{E(state)}</span> {E(detail)}"
                     + (f"<div class='mute'>covers resume v{b.version} and answers, hash {b.short}</div>" if b else "")
                     + "</div>")
        # resume and checks side by side
        bullets = []
        for x in rep.get("bullets", []):
            mark = "<span class='tag ok'>verified</span>" if x["status"] == "verified" else \
                "<span class='tag warn'>your fact text</span>"
            src = "".join(f"<div class='fact'>↳ {E(facts[f].text)}</div>" for f in x.get("facts", []) if f in facts)
            why = f"<div class='fact'>rewrite rejected: {E('; '.join(x.get('problems', [])))}</div>" \
                if x["status"] != "verified" and x.get("problems") else ""
            bullets.append(f"<div>{mark} <b>{E(x['block'])}</b>: {E(x['text'])}{src}{why}</div>")
        ats = rep.get("ats", {})
        kw = ats.get("keywords", {})
        ats_html = ""
        if kw:
            rate = kw.get("match_rate")
            ats_html = (f"<p>Job keywords in the resume: {len(kw.get('present', []))}/{len(kw.get('job', []))}"
                        + (f" ({int(rate * 100)}%)" if rate is not None else "") + "</p>"
                        + (f"<p class='mute'>Not in your profile (left out): {E(', '.join(kw.get('gaps', [])))}</p>"
                           if kw.get("gaps") else "")
                        + "".join(f"<p class='tag warn'>{E(w)}</p> " for w in ats.get("warnings", [])))
        colour = {"strong": "ok", "partial": "warn"}
        matrix = "".join(
            f"<tr><td><span class='tag {colour.get(m['status'], 'bad')}'>{E(m['status'])}</span></td>"
            f"<td>{E(m['kind'])}</td><td>{E(m['text'])}</td></tr>" for m in score.get("matrix", []))
        pdf = f"<iframe src='/pdf/{job['num']}?t={t}' title='resume'></iframe>" if b else "<p>No passing draft.</p>"
        parts.append(f"<div class='grid'><div>{pdf}</div><div><div class='card'><h3>Checks</h3>{ats_html}"
                     f"{''.join(bullets)}</div><div class='card'><h3>Requirements</h3><table>{matrix}</table>"
                     "</div></div></div>")
        # answers
        parts.append(self._answers_card(job, b))
        # decision
        can = b is not None and rep.get("gate_passed", False)
        parts.append(
            f"<div class='card'><h3>Decision</h3><form method='post' action='/job/{job['num']}/decide'>"
            f"<input type='hidden' name='t' value='{t}'><input type='hidden' name='hash' "
            f"value='{b.content_hash if b else ''}'><input name='note' placeholder='note (optional)' size='50'> "
            + (f"<button class='primary' name='decision' value='approved'>Approve resume v{b.version} and answers"
               "</button> " if can else "<span class='tag bad'>cannot approve: no passing draft</span> ")
            + "<button name='decision' value='snoozed'>Snooze</button> "
              "<button class='danger' name='decision' value='rejected'>Reject</button></form>"
              "<p class='mute'>Approving lets <code>kestrel apply</code> fill this application in your browser. "
              "You still click Submit yourself.</p></div>")
        return self.page(f"#{job['num']} review", "".join(parts))

    def _answers_card(self, job, b) -> str:
        path = approval.job_dir(self.drafts_dir, job) / "answers.json"
        if not path.exists():
            return (f"<div class='card'><h3>Answers</h3><p>No answers yet. Run <code>kestrel form {job['num']}</code>"
                    f" then <code>kestrel answers {job['num']}</code>.</p></div>")
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = []
        for a in data.get("answers", []):
            flag = "<span class='tag warn'>review</span>" if a.get("needs_review") else "<span class='tag ok'>ok</span>"
            req = " <span class='tag bad'>required</span>" if a.get("required") and not a.get("value") else ""
            proposed = (f"<div class='fact'>proposed but failed the check ({E('; '.join(a.get('problems', [])))}): "
                        f"{E(a['proposed'])}</div>") if a.get("proposed") else ""
            rows.append(f"<div style='margin:10px 0'><b>{E(a['label'])}</b> {flag}{req} <span class='mute'>"
                        f"{E(a.get('source', ''))}{' · ' + E(a['note']) if a.get('note') else ''}</span>"
                        f"<textarea name='a_{E(a['qid'])}'>{E(a.get('value') or '')}</textarea>{proposed}</div>")
        return (f"<div class='card'><h3>Answers</h3><form method='post' action='/job/{job['num']}/answers'>"
                f"<input type='hidden' name='t' value='{self.token}'>{''.join(rows)}"
                "<button>Save answers</button> <span class='mute'>Saving changes voids an earlier approval.</span>"
                "</form></div>")

    # ---- actions -------------------------------------------------------------------------------

    def decide(self, num: str, form: dict) -> str:
        job = self._job(num)
        if job is None:
            return "no such job"
        b = approval.bundle(self.store.db, self.drafts_dir, job)
        if b is None:
            return "no passing draft to decide on"
        if form.get("hash") != b.content_hash:
            return "the draft or answers changed while this page was open; reload and check again"
        decision = form.get("decision", "")
        if decision == "approved":
            drow = self.store.db.execute("SELECT verify_json FROM drafts WHERE job_id = ? AND version = ?",
                                         (job["id"], b.version)).fetchone()
            if not json.loads(drow[0] or "{}").get("gate_passed"):
                return "this draft did not pass its checks; it cannot be approved"
        approval.record(self.store, job, b, decision, form.get("note", "")[:300])
        return {"approved": f"Approved (hash {b.short}). Next: kestrel apply {num}",
                "rejected": "Rejected.", "snoozed": "Snoozed."}.get(decision, decision)

    def save_answers(self, num: str, form: dict) -> str:
        job = self._job(num)
        path = approval.job_dir(self.drafts_dir, job) / "answers.json" if job else None
        if not path or not path.exists():
            return "no answers file"
        edits = {k[2:]: v for k, v in form.items() if k.startswith("a_")}
        before = {a["qid"]: a for a in json.loads(path.read_text(encoding="utf-8"))["answers"]}
        n = save_edits(path, edits)
        learned = {}
        if n and self.profile_path:
            from kestrel import bank

            pairs = [(before[q]["label"], v.strip()) for q, v in edits.items()
                     if q in before and v.strip() and v.strip() != (before[q].get("value") or "")]
            learned = bank.learn(self.profile_path, pairs)
        return (f"Saved {n} change(s)." + (" Approve again to use them." if n else "")
                + (f" {len(learned)} saved to your answer bank for later forms." if learned else ""))


def _handler(app: ReviewApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype="text/html; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; "
                                                        "frame-ancestors 'self'; form-action 'self'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _ok_token(self, given: str | None) -> bool:
            return bool(given) and secrets.compare_digest(given, app.token)

        def do_GET(self):  # noqa: N802 - http.server API
            u = urlsplit(self.path)
            if not self._ok_token((parse_qs(u.query).get("t") or [None])[0]):
                return self._send(403, b"Open the link kestrel printed (it carries a token).")
            parts = [p for p in u.path.split("/") if p]
            if not parts:
                return self._send(200, app.index().encode())
            if parts[0] == "job" and len(parts) == 2:
                page = app.job_page(parts[1], (parse_qs(u.query).get("msg") or [""])[0])
                return self._send(200, page.encode()) if page else self._send(404, b"no such job")
            if parts[0] == "pdf" and len(parts) == 2:
                job = app._job(parts[1])
                b = approval.bundle(app.store.db, app.drafts_dir, job) if job else None
                if b is None:
                    return self._send(404, b"no draft")
                return self._send(200, b.pdf.read_bytes(), "application/pdf")
            self._send(404, b"not found")

        def do_POST(self):  # noqa: N802 - http.server API
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                return self._send(413, b"too large")
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode("utf-8"), keep_blank_values=True).items()}
            if not self._ok_token(form.get("t")):
                return self._send(403, b"bad token")
            parts = [p for p in urlsplit(self.path).path.split("/") if p]
            if len(parts) != 3 or parts[0] != "job":
                return self._send(404, b"not found")
            msg = app.decide(parts[1], form) if parts[2] == "decide" else \
                app.save_answers(parts[1], form) if parts[2] == "answers" else None
            if msg is None:
                return self._send(404, b"not found")
            from urllib.parse import quote

            self.send_response(303)
            self.send_header("Location", f"/job/{parts[1]}?t={app.token}&msg={quote(msg)}")
            self.end_headers()

    return Handler


def serve(app: ReviewApp, port: int = 0) -> HTTPServer:
    """One thread (the store's SQLite connection belongs to it); call serve_forever() in it."""
    return HTTPServer(("127.0.0.1", port), _handler(app))
