"""Run discovery on a schedule (1.5-16): Windows Task Scheduler, or cron on macOS and Linux.

The task runs a small script in data/schedule/ (`discover --digest`, output appended to
data/logs/schedule.log). One task per workspace, named after the workspace path.
"""

from __future__ import annotations

import hashlib
import platform
import subprocess
import sys
from pathlib import Path


def task_name(root: Path) -> str:
    return "kestrel-" + hashlib.sha1(str(root.resolve()).lower().encode()).hexdigest()[:8]


def _python() -> str:
    return sys.executable  # the environment kestrel is installed in (e.g. the project's .venv)


def write_runner(root: Path, data_dir: Path) -> Path:
    (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    (data_dir / "schedule").mkdir(parents=True, exist_ok=True)
    log = data_dir / "logs" / "schedule.log"
    run = f'"{_python()}" -m kestrel discover --digest >> "{log}" 2>&1'
    if platform.system() == "Windows":
        path = data_dir / "schedule" / "run.cmd"
        path.write_text(f'@echo off\r\ncd /d "{root}"\r\n{run}\r\n', encoding="utf-8")
    else:
        path = data_dir / "schedule" / "run.sh"
        path.write_text(f'#!/bin/sh\ncd "{root}" || exit 1\n{run}\n', encoding="utf-8")
        path.chmod(0o755)
    return path


def parse_every(every: str) -> int:
    """'6h' -> 6 hours. Whole hours from 1 to 24."""
    text = every.strip().lower().removesuffix("h")
    if not text.isdigit() or not 1 <= int(text) <= 24:
        raise ValueError("--every takes whole hours from 1h to 24h, e.g. 6h")
    return int(text)


def install_command(root: Path, runner: Path, hours: int) -> list[str]:
    name = task_name(root)
    if platform.system() == "Windows":
        return ["schtasks", "/Create", "/F", "/SC", "HOURLY", "/MO", str(hours), "/TN", name, "/TR", f'"{runner}"']
    return ["crontab", "-"]  # fed the new table on stdin by install()


def cron_line(root: Path, runner: Path, hours: int) -> str:
    when = "0 9 * * *" if hours == 24 else f"0 */{hours} * * *"
    return f'{when} "{runner}"  # {task_name(root)}'


def _crontab(run) -> list[str]:
    res = run(["crontab", "-l"], capture_output=True, text=True)
    return res.stdout.splitlines() if res.returncode == 0 else []


def install(root: Path, data_dir: Path, hours: int, run=subprocess.run) -> str:
    runner = write_runner(root, data_dir)
    if platform.system() == "Windows":
        res = run(install_command(root, runner, hours), capture_output=True, text=True)
    else:
        lines = [x for x in _crontab(run) if task_name(root) not in x] + [cron_line(root, runner, hours)]
        res = run(["crontab", "-"], input="\n".join(lines) + "\n", capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "scheduler refused the task").strip())
    return task_name(root)


def remove(root: Path, run=subprocess.run) -> bool:
    name = task_name(root)
    if platform.system() == "Windows":
        res = run(["schtasks", "/Delete", "/F", "/TN", name], capture_output=True, text=True)
        return res.returncode == 0
    lines = _crontab(run)
    keep = [x for x in lines if name not in x]
    if len(keep) == len(lines):
        return False
    run(["crontab", "-"], input="\n".join(keep) + "\n", capture_output=True, text=True)
    return True


def show(root: Path, run=subprocess.run) -> str | None:
    name = task_name(root)
    if platform.system() == "Windows":
        res = run(["schtasks", "/Query", "/TN", name, "/FO", "LIST"], capture_output=True, text=True)
        return res.stdout.strip() if res.returncode == 0 else None
    hit = [x for x in _crontab(run) if name in x]
    return hit[0] if hit else None
