"""Digest of newly shortlisted jobs (1.5-16) and the channels that deliver it.

Channels (set `notify.channels` in kestrel.yaml): console, desktop, ntfy, email. Nothing leaves
the machine unless you configure ntfy or email; the digest then carries job titles, companies
and links, never your profile.
"""

from __future__ import annotations

import base64
import os
import platform
import shutil
import smtplib
import subprocess
from dataclasses import dataclass
from email.message import EmailMessage
from xml.sax.saxutils import escape

import httpx

CHANNELS = ("console", "desktop", "ntfy", "email")


class NotifyError(Exception):
    pass


@dataclass
class Digest:
    title: str
    lines: list[str]  # one per job
    count: int

    @property
    def body(self) -> str:
        return "\n".join(self.lines)


def build(rows, limit: int = 20) -> Digest:
    lines = []
    canaries = sum(1 for r in rows if r["injection_flags"] not in (None, "[]"))
    for r in rows[:limit]:
        flag = f" [{r['legitimacy']} legitimacy]" if r["legitimacy"] in ("low", "medium") else ""
        if r["injection_flags"] not in (None, "[]"):
            flag += " [! text aimed at AI tools]"
        lines.append(f"#{r['num']} {r['title']} at {r['company']} ({r['location'] or '?'}){flag}\n  {r['url']}")
    if len(rows) > limit:
        lines.append(f"... and {len(rows) - limit} more: run `kestrel jobs`")
    n = len(rows)
    if canaries:
        lines.append(f"{canaries} of these contain text aimed at AI tools (the employer may screen for "
                     "AI-written applications): see `kestrel show <#>`")
    return Digest(f"kestrel: {n} new shortlisted job{'s' if n != 1 else ''}", lines, n)


def settings(config: dict) -> dict:
    s = dict(config.get("notify") or {})
    s.setdefault("channels", ["console"])
    bad = [c for c in s["channels"] if c not in CHANNELS]
    if bad:
        raise NotifyError(f"unknown notify channel(s) {bad}; use {', '.join(CHANNELS)}")
    return s


# ---- channels ------------------------------------------------------------------------------

def desktop(d: Digest, run=subprocess.run) -> None:
    """A native notification with no extra packages: a Windows toast through PowerShell,
    osascript on macOS, notify-send on Linux."""
    summary = "\n".join(line.split("\n")[0] for line in d.lines[:3])
    system = platform.system()
    if system == "Windows":
        xml = (f"<toast><visual><binding template='ToastGeneric'><text>{escape(d.title)}</text>"
               f"<text>{escape(summary)}</text></binding></visual></toast>")
        app_id = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
        script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]"
            " > $null; [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType=WindowsRuntime] > $null;"
            f" $x = New-Object Windows.Data.Xml.Dom.XmlDocument; $x.LoadXml(@'\n{xml}\n'@);"
            " [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
            f"'{app_id}').Show([Windows.UI.Notifications.ToastNotification]::new($x))"
        )
        # -EncodedCommand: job text never reaches a command line unquoted
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
               base64.b64encode(script.encode("utf-16-le")).decode()]
    elif system == "Darwin":
        show = "display notification (item 2 of argv) with title (item 1 of argv)"
        cmd = ["osascript", "-e", "on run argv", "-e", show, "-e", "end run", d.title, summary]
    elif shutil.which("notify-send"):
        cmd = ["notify-send", d.title, summary]
    else:
        raise NotifyError("no desktop notifier found (install libnotify's notify-send)")
    res = run(cmd, capture_output=True, timeout=30)
    if res.returncode != 0:
        raise NotifyError(f"desktop notification failed: {(res.stderr or b'').decode(errors='replace')[:200]}")


def ntfy(d: Digest, s: dict, client: httpx.Client | None = None) -> None:
    conf = s.get("ntfy") or {}
    topic = conf.get("topic")
    if not topic:
        raise NotifyError("notify.ntfy.topic is not set")
    url = f"{(conf.get('server') or 'https://ntfy.sh').rstrip('/')}/{topic}"
    headers = {"Title": d.title.encode("ascii", "replace").decode(), "Tags": "briefcase"}
    if token_env := conf.get("token_env"):
        if token := os.environ.get(token_env):
            headers["Authorization"] = f"Bearer {token}"
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        res = client.post(url, content=d.body.encode("utf-8"), headers=headers)
        if res.status_code >= 400:
            raise NotifyError(f"ntfy answered {res.status_code}")
    except httpx.HTTPError as exc:
        raise NotifyError(f"ntfy: {exc}") from exc
    finally:
        if own:
            client.close()


def email(d: Digest, s: dict, smtp_factory=smtplib.SMTP) -> None:
    conf = s.get("email") or {}
    missing = [k for k in ("smtp_host", "to") if not conf.get(k)]
    if missing:
        raise NotifyError(f"notify.email is missing {', '.join(missing)}")
    password_env = conf.get("password_env") or "KESTREL_SMTP_PASSWORD"
    password = os.environ.get(password_env)
    msg = EmailMessage()
    msg["Subject"] = d.title
    msg["From"] = conf.get("from") or conf.get("username") or conf["to"]
    msg["To"] = conf["to"]
    msg.set_content(d.body + "\n")
    try:
        with smtp_factory(conf["smtp_host"], int(conf.get("smtp_port") or 587), timeout=30) as smtp:
            smtp.starttls()
            if conf.get("username"):
                if not password:
                    raise NotifyError(f"set the {password_env} environment variable")
                smtp.login(conf["username"], password)
            smtp.send_message(msg)
    except (OSError, smtplib.SMTPException) as exc:
        raise NotifyError(f"email: {exc}") from exc


def send(d: Digest, s: dict, echo=print) -> dict[str, str]:
    """Deliver on every configured channel. Returns {channel: 'ok' | error}; one failing channel
    does not stop the others."""
    results = {}
    for ch in s["channels"]:
        try:
            if ch == "console":
                echo(d.title + ("\n" + d.body if d.lines else ""))
            elif ch == "desktop":
                desktop(d)
            elif ch == "ntfy":
                ntfy(d, s)
            elif ch == "email":
                email(d, s)
            results[ch] = "ok"
        except NotifyError as exc:
            results[ch] = str(exc)
        except Exception as exc:  # a broken channel must not stop the others
            results[ch] = f"{type(exc).__name__}: {exc}"
    return results
