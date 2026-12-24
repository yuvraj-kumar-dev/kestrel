"""1.5-16: digest of new shortlisted jobs, its channels, and the scheduler."""

import base64
import smtplib
from types import SimpleNamespace

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from kestrel import notify, schedule
from kestrel.models import Stage
from kestrel.sources.greenhouse import GreenhouseSource
from kestrel.store import Store


@pytest.fixture
def store(tmp_path, fixture):
    s = Store(tmp_path / "data" / "kestrel.db")
    s.upsert(GreenhouseSource().parse("stripe", fixture("greenhouse_stripe.json")))
    s.update_signals()
    yield s
    s.close()


def _ids(store):
    return [r["id"] for r in store.db.execute("SELECT id FROM jobs ORDER BY num")]


def test_newly_shortlisted_since_last_digest(store):
    a, b, c = _ids(store)[:3]
    store.set_stages([(a, Stage.SHORTLISTED, None), (b, Stage.SHORTLISTED, None)])
    assert {r["id"] for r in store.newly_shortlisted(store.last_digest())} == {a, b}
    store.record_digest(2, {"console": "ok"})
    assert store.newly_shortlisted(store.last_digest()) == []
    store.set_stage(c, Stage.SHORTLISTED)
    assert [r["id"] for r in store.newly_shortlisted(store.last_digest())] == [c]
    store.set_stage(a, Stage.FILTERED_OUT)  # no longer shortlisted: never in a digest
    assert a not in {r["id"] for r in store.newly_shortlisted(None)}


def test_build_digest(store):
    for i in _ids(store):
        store.set_stage(i, Stage.SHORTLISTED)
    rows = store.newly_shortlisted(None)
    d = notify.build(rows, limit=2)
    assert d.title == f"kestrel: {len(rows)} new shortlisted jobs" and d.count == len(rows)
    assert len(d.lines) == 3 and d.lines[-1].startswith(f"... and {len(rows) - 2} more")
    assert notify.build(rows[:1]).title.endswith("1 new shortlisted job")


def test_settings_default_and_validation():
    assert notify.settings({})["channels"] == ["console"]
    with pytest.raises(notify.NotifyError, match="slack"):
        notify.settings({"notify": {"channels": ["slack"]}})


D = notify.Digest("kestrel: 1 new shortlisted job", ["#1 Engineer <b>&amp</b> at Acme\n  https://x"], 1)


def test_ntfy_posts_body_with_title():
    seen = {}

    def handler(request):
        seen.update(url=str(request.url), body=request.content.decode(), title=request.headers["Title"],
                    auth=request.headers.get("Authorization"))
        return httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    notify.ntfy(D, {"ntfy": {"server": "https://ntfy.example/", "topic": "t-123"}}, client=client)
    assert seen["url"] == "https://ntfy.example/t-123" and "Engineer" in seen["body"]
    assert seen["title"] == D.title and seen["auth"] is None
    with pytest.raises(notify.NotifyError, match="topic"):
        notify.ntfy(D, {"ntfy": {}}, client=client)
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    with pytest.raises(notify.NotifyError, match="403"):
        notify.ntfy(D, {"ntfy": {"topic": "t"}}, client=bad)


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout):
        self.host, self.port, self.logged = host, port, None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        self.logged = (user, password)

    def send_message(self, msg):
        FakeSMTP.sent.append((self, msg))


def test_email(monkeypatch):
    conf = {"email": {"smtp_host": "smtp.example", "username": "me", "to": "me@example.com"}}
    monkeypatch.delenv("KESTREL_SMTP_PASSWORD", raising=False)
    with pytest.raises(notify.NotifyError, match="KESTREL_SMTP_PASSWORD"):
        notify.email(D, conf, smtp_factory=FakeSMTP)
    monkeypatch.setenv("KESTREL_SMTP_PASSWORD", "pw")
    notify.email(D, conf, smtp_factory=FakeSMTP)
    smtp, msg = FakeSMTP.sent[-1]
    assert smtp.logged == ("me", "pw") and smtp.port == 587 and msg["Subject"] == D.title
    with pytest.raises(notify.NotifyError, match="smtp_host"):
        notify.email(D, {"email": {"to": "x"}}, smtp_factory=FakeSMTP)

    def refuse(*a, **k):
        raise smtplib.SMTPConnectError(421, "busy")

    with pytest.raises(notify.NotifyError, match="email"):
        notify.email(D, conf, smtp_factory=refuse)


def test_windows_toast_escapes_posting_text(monkeypatch):
    calls = []
    monkeypatch.setattr(notify.platform, "system", lambda: "Windows")
    notify.desktop(D, run=lambda cmd, **k: calls.append(cmd) or SimpleNamespace(returncode=0, stderr=b""))
    cmd = calls[0]
    assert cmd[:4] == ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand"]
    script = base64.b64decode(cmd[4]).decode("utf-16-le")
    assert "Engineer &lt;b&gt;&amp;amp&lt;/b&gt; at Acme" in script and "<b>" not in script


def test_send_isolates_failing_channels(monkeypatch):
    monkeypatch.setattr(notify, "desktop", lambda d: (_ for _ in ()).throw(notify.NotifyError("no notifier")))
    out = []
    res = notify.send(D, {"channels": ["desktop", "console"]}, echo=out.append)
    assert res == {"desktop": "no notifier", "console": "ok"} and out[0].startswith(D.title)


def test_cli_digest(tmp_path, monkeypatch, fixture):
    from kestrel import cli
    from kestrel.config import init_workspace

    init_workspace(tmp_path)
    cfg = yaml.safe_load((tmp_path / "kestrel.yaml").read_text(encoding="utf-8"))
    cfg["notify"]["channels"] = ["console"]
    (tmp_path / "kestrel.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KESTREL_HOME", raising=False)
    s = Store(tmp_path / "data" / "kestrel.db")
    s.upsert(GreenhouseSource().parse("stripe", fixture("greenhouse_stripe.json")))
    s.set_stage(_ids(s)[0], Stage.SHORTLISTED)
    s.close()
    runner = CliRunner()
    res = runner.invoke(cli.app, ["digest", "--dry-run"])
    assert res.exit_code == 0 and "1 new shortlisted job" in res.output and "dry run" in res.output
    res = runner.invoke(cli.app, ["digest"])
    assert res.exit_code == 0 and "1 new shortlisted job" in res.output
    res = runner.invoke(cli.app, ["digest"])
    assert "no new shortlisted jobs" in res.output


class FakeRun:
    def __init__(self, crontab=""):
        self.calls, self.crontab = [], crontab

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw.get("input")))
        if cmd[:2] == ["crontab", "-l"]:
            return SimpleNamespace(returncode=0, stdout=self.crontab, stderr="")
        if cmd[:2] == ["crontab", "-"]:
            self.crontab = kw["input"]
        return SimpleNamespace(returncode=0, stdout="TaskName: x", stderr="")


def test_parse_every():
    assert schedule.parse_every("6h") == 6 and schedule.parse_every("24") == 24
    for bad in ("0h", "25h", "30m", "x"):
        with pytest.raises(ValueError):
            schedule.parse_every(bad)


def test_schedule_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule.platform, "system", lambda: "Windows")
    run = FakeRun()
    name = schedule.install(tmp_path, tmp_path / "data", 6, run=run)
    cmd = run.calls[0][0]
    assert cmd[:3] == ["schtasks", "/Create", "/F"] and cmd[cmd.index("/MO") + 1] == "6" and name in cmd
    runner = (tmp_path / "data" / "schedule" / "run.cmd").read_text(encoding="utf-8")
    assert "-m kestrel discover --digest" in runner and "schedule.log" in runner
    assert schedule.remove(tmp_path, run=run) and run.calls[-1][0][:2] == ["schtasks", "/Delete"]


def test_schedule_cron_replaces_only_its_own_line(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule.platform, "system", lambda: "Linux")
    run = FakeRun("0 1 * * * backup.sh\n")
    name = schedule.install(tmp_path, tmp_path / "data", 6, run=run)
    schedule.install(tmp_path, tmp_path / "data", 24, run=run)  # reinstall: one line, new time
    lines = run.crontab.splitlines()
    assert lines[0] == "0 1 * * * backup.sh" and len(lines) == 2 and lines[1].startswith("0 9 * * *")
    assert name in schedule.show(tmp_path, run=run)
    assert schedule.remove(tmp_path, run=run) and run.crontab.strip() == "0 1 * * * backup.sh"
    assert not schedule.remove(tmp_path, run=run)


def test_task_name_is_per_workspace(tmp_path):
    assert schedule.task_name(tmp_path / "a") != schedule.task_name(tmp_path / "b")


def test_send_survives_unexpected_errors():
    def boom(text):
        raise UnicodeEncodeError("charmap", "\u0141", 0, 1, "character maps to <undefined>")

    res = notify.send(D, {"channels": ["console"]}, echo=boom)
    assert res["console"].startswith("UnicodeEncodeError")
