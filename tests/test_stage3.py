"""Stage 3: approval bound to content, the review UI, and filling hosted forms (assisted mode).

Browser tests drive the installed Chrome through Playwright on local HTML forms shaped like
Lever and Ashby; they are skipped where Chrome is not available."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from kestrel import approval
from kestrel.answers import save_edits
from kestrel.models import Stage
from kestrel.review import ReviewApp, serve
from kestrel.store import Store
from kestrel.submit import Field, match_answers


def _setup(tmp_path, gate=True, title="ML Engineer", company="Contoso"):
    store = Store(tmp_path / "k.db")
    store.db.execute("INSERT INTO jobs (id, source, company_slug, external_id, company, title, fingerprint, stage, "
                     "first_seen, last_seen, url) VALUES ('lever:c:1', 'lever', 'c', '1', ?, ?, 'f', 'drafted', 'x', "
                     "'x', 'https://jobs.lever.co/c/1')", (company, title))
    job = store.db.execute("SELECT * FROM jobs").fetchone()
    drafts = tmp_path / "drafts"
    folder = approval.job_dir(drafts, job)
    (folder / "v1").mkdir(parents=True)
    pdf = folder / "v1" / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.7 fake resume")
    report = {"gate_passed": gate, "bullets": [{"block": "exp1", "text": "Built <b>things</b>", "facts": [],
                                                "status": "verified", "problems": []}], "ats": {}}
    store.db.execute("INSERT INTO drafts (job_id, version, content_hash, path, status, verify_json, created_at) "
                     "VALUES (?, 1, 'h', ?, 'drafted', ?, 'x')", (job["id"], str(pdf), json.dumps(report)))
    answers = {"job": {"num": job["num"], "company": company, "title": title}, "answers": [
        {"qid": "q1", "label": "Full name", "value": "Neha Verma", "source": "profile", "confidence": "high",
         "needs_review": False, "note": "", "fact_ids": [], "proposed": "", "problems": [], "required": True},
        {"qid": "q2", "label": "Why Contoso?", "value": "", "source": "generated", "confidence": "low",
         "needs_review": True, "note": "write this yourself", "fact_ids": [], "proposed": "x", "problems": ["p"]}]}
    (folder / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
    store.db.commit()
    return store, drafts, job


# ---- approval -----------------------------------------------------------------------------------

def test_approval_binds_to_resume_and_answers(tmp_path):
    store, drafts, job = _setup(tmp_path)
    assert approval.status(store.db, drafts, job)[0] == "pending"
    with pytest.raises(ValueError, match="not approved"):
        approval.check(store.db, drafts, job)
    b = approval.bundle(store.db, drafts, job)
    approval.record(store, job, b, "approved")
    job = store.get(job["id"])
    assert job["stage"] == Stage.APPROVED.value and approval.check(store.db, drafts, job).content_hash == b.content_hash
    # editing an answer voids the approval
    assert save_edits(b.answers, {"q2": "Because of the retrieval work."}) == 1
    assert approval.status(store.db, drafts, job)[0] == "void"
    with pytest.raises(ValueError, match="void"):
        approval.check(store.db, drafts, job)
    edited = json.loads(b.answers.read_text(encoding="utf-8"))["answers"][1]
    assert edited["source"] == "user" and not edited["needs_review"]
    # so does a changed resume
    approval.record(store, job, approval.bundle(store.db, drafts, job), "approved")
    b.pdf.write_bytes(b"%PDF-1.7 different")
    assert approval.status(store.db, drafts, job)[0] == "void"
    store.close()


# ---- review UI ----------------------------------------------------------------------------------

def test_review_pages_escape_and_decisions_check_the_hash(tmp_path):
    store, drafts, job = _setup(tmp_path, title="<script>alert(1)</script>")
    app = ReviewApp(store, drafts, None, token="tok")
    page = app.job_page(str(job["num"]))
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page
    assert "Built &lt;b&gt;things&lt;/b&gt;" in page and "Approve resume v1" in page
    assert "<script>" not in app.index()
    b = approval.bundle(store.db, drafts, job)
    assert "changed" in app.decide(str(job["num"]), {"hash": "stale", "decision": "approved"})
    assert approval.status(store.db, drafts, job)[0] == "pending"
    assert app.decide(str(job["num"]), {"hash": b.content_hash, "decision": "approved"}).startswith("Approved")
    assert approval.status(store.db, drafts, job)[0] == "approved"
    assert "Saved 1 change" in app.save_answers(str(job["num"]), {"a_q2": "My own answer"})
    assert approval.status(store.db, drafts, job)[0] == "void"
    store.close()


def test_a_draft_that_failed_its_checks_cannot_be_approved(tmp_path):
    store, drafts, job = _setup(tmp_path, gate=False)
    app = ReviewApp(store, drafts, None, token="tok")
    b = approval.bundle(store.db, drafts, job)
    assert "cannot be approved" in app.decide(str(job["num"]), {"hash": b.content_hash, "decision": "approved"})
    assert "cannot approve" in app.job_page(str(job["num"]))
    store.close()


def _request(server, url, data=None):
    """The server runs in this thread (it owns the SQLite connection); the client in another."""
    out = {}

    def client():
        try:
            req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data else None)
            with urllib.request.urlopen(req, timeout=10) as r:
                out["status"], out["body"] = r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            out["status"], out["body"] = e.code, e.read().decode()

    t = threading.Thread(target=client)
    t.start()
    while t.is_alive():
        server.handle_request()  # one per request (the redirect after a POST is a second one)
        t.join(0.05)
    return out


def test_review_server_requires_the_token_and_binds_localhost(tmp_path):
    store, drafts, job = _setup(tmp_path)
    app = ReviewApp(store, drafts, None, token="secret-token")
    server = serve(app)
    server.timeout = 5
    host, port = server.server_address
    assert host == "127.0.0.1"
    base = f"http://127.0.0.1:{port}"
    assert _request(server, f"{base}/")["status"] == 403
    assert _request(server, f"{base}/?t=wrong")["status"] == 403
    assert _request(server, f"{base}/job/{job['num']}?t=secret-token")["status"] == 200
    b = approval.bundle(store.db, drafts, job)
    forged = _request(server, f"{base}/job/{job['num']}/decide", {"hash": b.content_hash, "decision": "approved"})
    assert forged["status"] == 403 and approval.status(store.db, drafts, job)[0] == "pending"
    ok = _request(server, f"{base}/job/{job['num']}/decide",
                  {"t": "secret-token", "hash": b.content_hash, "decision": "approved"})
    assert ok["status"] == 200 and "Approved" in ok["body"]
    assert approval.status(store.db, drafts, job)[0] == "approved"
    server.server_close()
    store.close()


# ---- form matching (no browser) ------------------------------------------------------------------

def test_answers_match_fields_by_label_and_duplicates_are_left_alone():
    fields = [Field("f1", "Full name", required=True), Field("f2", "Email ✱"), Field("f3", "Full name"),
              Field("f4", ""), Field("f5", "What excites you about Contoso?", "textarea")]
    answers = [{"label": "Full name", "value": "Neha"}, {"label": "Email", "value": "n@example.com"},
               {"label": "What excites you about Contoso", "value": "RAG"}]
    m = match_answers(fields, answers)
    assert set(m) == {"f1", "f2", "f5"}  # f3 repeats a label, f4 has none: both left for the user


# ---- filling in Chrome ------------------------------------------------------------------------------

LEVER_LIKE = """<html><body><form>
<div class="application-question"><div class="application-label">Resume/CV ✱</div>
  <input type="file" name="resume" id="resume-upload-input"></div>
<div class="application-question"><div class="application-label">Full name ✱</div><input type="text" name="name" required></div>
<div class="application-question"><div class="application-label">Email ✱</div><input type="email" name="email" required></div>
<div class="application-question"><div class="application-label">Current company</div><input type="text" name="org"></div>
<div class="application-question"><div class="application-label">What excites you about Contoso? ✱</div><textarea name="c1" required></textarea></div>
<div class="application-question"><div class="application-label">Expected fixed CTC ✱</div><input type="text" name="c2" required></div>
<label for="src">How did you hear about us?</label><select id="src"><option>Select...</option><option>LinkedIn</option><option>Company website</option></select>
<fieldset><legend>Are you authorized to work in India?</legend>
  <label><input type="radio" name="auth" value="y"> Yes</label><label><input type="radio" name="auth" value="n"> No</label></fieldset>
<div class="g-recaptcha"></div>
<button type="button" id="submit" onclick="document.body.innerHTML='<h2>Thank you for applying!</h2>'">Submit application</button>
</form></body></html>"""

ASHBY_LIKE = """<html><body>
<div class="_fieldEntry"><label class="_heading">Are you currently eligible to work in India?</label>
  <div><button type="button" onclick="this.dataset.on=1">Yes</button><button type="button" onclick="this.dataset.on=1">No</button></div></div>
<div class="_fieldEntry"><label for="loc" class="_heading">Location</label>
  <input id="loc" role="combobox" aria-autocomplete="list" oninput="document.getElementById('opts').hidden=false">
  <ul id="opts" hidden><li>Gurugram, Haryana, India</li></ul></div>
</body></html>"""

# a react-select-like dropdown (Greenhouse): typing filters options, the first is highlighted (Enter
# picks it, ArrowDown moves to the next), a click shows the choice beside the input and clears it,
# and typed text that was not picked is cleared on blur
REACT_SELECT = """<html><body>
<script>
const OPTS = {school: ['Delhi University', 'Dronacharya College of Engineering', 'DTU'],
              pref: ['Bengaluru', 'Hyderabad', 'Pune']};
function render(key) {
  const inp = document.getElementById(key), menu = document.getElementById(key + '-menu');
  const q = inp.value.toLowerCase();
  menu.innerHTML = '';
  OPTS[key].filter(o => o.toLowerCase().includes(q)).forEach((o, i) => {
    const d = document.createElement('div');
    d.setAttribute('role', 'option'); d.id = key + '-option-' + i; d.textContent = o;
    d.onmousedown = () => { document.getElementById(key + '-value').textContent = o; inp.value = ''; menu.innerHTML = ''; };
    menu.appendChild(d);
  });
}
</script>
<div class="field"><label for="school">School *</label>
  <div><div id="school-value"></div><input id="school" role="combobox" required oninput="render('school')"
    onblur="setTimeout(() => {this.value=''; document.getElementById('school-menu').innerHTML='';}, 50)">
  <div id="school-menu"></div></div></div>
<div class="field"><label for="pref">Location Preference *</label>
  <div><div id="pref-value"></div><input id="pref" role="combobox" required oninput="render('pref')"
    onblur="setTimeout(() => {this.value=''; document.getElementById('pref-menu').innerHTML='';}, 50)">
  <div id="pref-menu"></div></div></div>
</body></html>"""


@pytest.fixture(scope="module")
def browser():
    try:
        from kestrel.submit import launch

        pw, ctx = launch(None, headless=True)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Chrome via Playwright not available: {exc}")
    yield ctx
    ctx.close()
    pw.stop()


def _load(ctx, html_text: str):
    from kestrel.submit import read_page

    page = ctx.new_page()
    page.set_content(html_text)
    return page, read_page(page)


def test_reads_a_lever_like_form(browser):
    _, read = _load(browser, LEVER_LIKE)
    by = {f.label: f for f in read.fields}
    assert by["Resume/CV"].kind == "file"
    assert by["Full name"].required and by["What excites you about Contoso?"].kind == "textarea"
    assert by["How did you hear about us?"].options == ["LinkedIn", "Company website"]
    assert by["Are you authorized to work in India?"].kind == "radio"
    assert by["Are you authorized to work in India?"].options == ["Yes", "No"]
    assert read.captcha and not read.login


def test_fills_only_approved_answers_then_detects_the_confirmation(browser, tmp_path):
    from kestrel.submit import fill, submitted

    page, read = _load(browser, LEVER_LIKE)
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.7")
    answers = [{"label": "Full name", "value": "Neha Verma"}, {"label": "Email", "value": "neha@example.com"},
               {"label": "What excites you about Contoso?", "value": "Retrieval at scale."},
               {"label": "How did you hear about us?", "value": "Company website"},
               {"label": "Are you authorized to work in India?", "value": "Yes"},
               {"label": "Expected fixed CTC", "value": ""}]
    rep = fill(page, read, answers, resume)
    assert rep.uploaded == "Resume/CV" and not rep.problems
    assert page.input_value("[name=name]") == "Neha Verma" and page.input_value("[name=c1]") == "Retrieval at scale."
    assert page.input_value("[name=org]") == ""  # no approved answer: untouched
    assert page.eval_on_selector("#src", "e => e.options[e.selectedIndex].text") == "Company website"
    assert page.is_checked("input[value=y]")
    assert rep.left_empty == ["Expected fixed CTC"] and "Current company" in rep.skipped
    assert page.eval_on_selector("[name=resume]", "e => e.files.length") == 1
    assert not submitted(page)
    page.click("#submit")  # in real use, the user clicks Submit
    assert submitted(page)


def test_fills_ashby_style_buttons_and_combobox(browser, tmp_path):
    from kestrel.submit import fill

    page, read = _load(browser, ASHBY_LIKE)
    kinds = {f.label: f.kind for f in read.fields}
    assert kinds == {"Are you currently eligible to work in India?": "buttons", "Location": "combobox"}
    rep = fill(page, read, [{"label": "Are you currently eligible to work in India?", "value": "Yes"},
                            {"label": "Location", "value": "Gurugram"}], tmp_path / "r.pdf")
    assert page.eval_on_selector("button", "b => b.dataset.on") == "1"  # "Yes" clicked
    assert page.input_value("#loc") == "Gurugram"
    assert "no resume upload field found" in rep.problems


def test_form_url_per_ats():
    from kestrel.submit import form_url

    base = {"company_slug": "acme", "external_id": "42", "apply_url": ""}
    assert form_url({**base, "source": "lever", "url": "https://jobs.lever.co/acme/x"}).endswith("/x/apply")
    assert form_url({**base, "source": "ashby", "url": "https://jobs.ashbyhq.com/acme/y"}).endswith("/y/application")
    assert form_url({**base, "source": "greenhouse", "url": ""}) == "https://job-boards.greenhouse.io/acme/jobs/42"
    keka = {**base, "source": "keka", "url": "https://niyo.keka.com/careers/jobdetails/7",
            "apply_url": "https://niyo.keka.com/careers/jobdetails/7"}
    assert form_url(keka) == keka["url"]


def test_react_select_dropdowns_pick_the_matching_option_and_report_honestly(browser, tmp_path):
    from kestrel.submit import fill

    page, read = _load(browser, REACT_SELECT)
    assert {f.label: f.kind for f in read.fields} == {"School": "combobox", "Location Preference": "combobox"}
    rep = fill(page, read, [{"label": "School", "value": "Dronacharya College of Engineering, Gurgaon"},
                            {"label": "Location Preference", "value": "Gurgaon, India"}], tmp_path / "r.pdf")
    # the longer value finds its option by a shorter search; the shown choice is checked, not assumed
    assert page.inner_text("#school-value") == "Dronacharya College of Engineering"
    assert "School" in rep.filled and any("picked 'Dronacharya College of Engineering'" in p for p in rep.problems)
    # no option matches: the field stays empty and is reported, not counted as filled
    assert page.inner_text("#pref-value") == "" and page.input_value("#pref") == ""
    assert "Location Preference" not in rep.filled and "Location Preference" in rep.left_empty


def test_review_until_decided_stops_on_the_users_decision(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from typer.testing import CliRunner

    from kestrel import cli, cli_stage2, review  # noqa: F401 - registers the commands
    from kestrel.config import init_workspace, load_workspace
    from kestrel.models import JobPosting
    from kestrel.store import Store

    init_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KESTREL_HOME", raising=False)
    ws = load_workspace(tmp_path)
    store = Store(ws.data_dir / "kestrel.db")
    store.upsert([JobPosting(source="lever", company_slug="acme", external_id="1", company="Acme", title="AI PM",
                             location="Noida", url="u", apply_url="a", posted_at=datetime.now(UTC))])
    job_id, num = store.db.execute("SELECT id, num FROM jobs").fetchone()
    store.close()

    class FakeServer:  # stands in for the page: the second request is the user's click on Approve
        server_address = ("127.0.0.1", 1)
        timeout = None

        def __init__(self, app):
            self.app, self.requests = app, 0

        def handle_request(self):
            self.requests += 1
            if self.requests == 2:
                self.app.store.db.execute("INSERT INTO approvals (job_id, draft_version, content_hash, decision, at)"
                                          " VALUES (?, 1, 'abcdef123456789', 'approved', 'now')", (job_id,))

        def server_close(self):
            pass

    monkeypatch.setattr(review, "serve", lambda app, port=0: FakeServer(app))
    res = CliRunner().invoke(cli.app, ["review", str(num), "--until-decided", "--no-browser"])
    assert res.exit_code == 0, res.output
    assert f"decision: approved #{num}" in res.output and f"kestrel apply {num}" in res.output
    res = CliRunner().invoke(cli.app, ["review", "--until-decided", "--no-browser"])
    assert res.exit_code == 2  # needs a job #


def test_dropdown_matching_picks_one_meaning_and_never_guesses():
    from kestrel.submit import _best_option, _queries

    assert _best_option("India", ["British Indian Ocean Territory +246", "India +91"]) == (1, "")
    assert _best_option("Computer Science (AI & ML)", ["Computer Science", "Computer Engineering"]) == (0, "")
    i, why = _best_option("Gurgaon, India", ["Gurgaon, Bihar, India", "Gurgaon, Haryana, India"])
    assert i is None and why.startswith("several options match")  # ambiguous: left for the user
    assert _best_option("Gurgaon, India", ["Bengaluru", "Hyderabad", "Other - Not Listed"]) == (None, "")
    # a B.Tech is offered as "Bachelor's Degree": a same-meaning equivalent, searched for by name
    assert ("Bachelor", "Bachelor") in _queries("B.Tech, Computer Science (AI & ML)")
    assert _best_option("Bachelor", ["Associate's Degree", "Bachelor's Degree", "Master's Degree"]) == (1, "")
    assert all(t != "Bachelor" for _, t in _queries("Diploma in Design"))
