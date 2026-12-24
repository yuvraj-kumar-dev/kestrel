"""Fail if any tracked file is larger than the limit (keeps API dumps out of git)."""

import subprocess
import sys
from pathlib import Path

LIMIT = 500 * 1024

files = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True).stdout.split("\n")
too_big = [(f, Path(f).stat().st_size) for f in files if f and Path(f).exists() and Path(f).stat().st_size > LIMIT]
for f, size in too_big:
    print(f"tracked file over {LIMIT // 1024} KB: {f} ({size // 1024} KB)")
sys.exit(1 if too_big else 0)
