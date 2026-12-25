"""Prompts live in kestrel/prompts/<name>.md: a front matter block, then `## system` and
`## user` sections. Variables are {{name}}. Bump `version` whenever the wording changes: the
version is part of every cache key and stored with every output.

    ---
    version: 1
    tier: cheap
    ---
    ## system
    ...
    ## user
    ... {{posting}} ...
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
_VAR = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    tier: str
    system: str
    user: str

    def _render(self, text: str, variables: dict) -> str:
        missing = sorted({m for m in _VAR.findall(text) if m not in variables})
        if missing:
            raise KeyError(f"prompt {self.name}: missing variables {', '.join(missing)}")
        return _VAR.sub(lambda m: str(variables[m.group(1)]), text)

    def render_system(self, **variables) -> str:
        return self._render(self.system, variables)

    def render_user(self, **variables) -> str:
        return self._render(self.user, variables)


@cache
def load_prompt(name: str) -> Prompt:
    path = PROMPT_DIR / f"{name}.md"
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text.replace("\r\n", "\n"), re.S)
    if not m:
        raise ValueError(f"{path}: missing front matter")
    meta = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
    meta = {k.strip(): v.strip() for k, v in meta.items()}
    body = m.group(2)
    parts = re.split(r"^## (system|user)\s*$", body, flags=re.M)
    sections = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    if "user" not in sections:
        raise ValueError(f"{path}: needs a '## user' section")
    return Prompt(name=name, version=int(meta.get("version", 1)), tier=meta.get("tier", "cheap"),
                  system=sections.get("system", ""), user=sections["user"])


def all_prompts() -> list[Prompt]:
    return [load_prompt(p.stem) for p in sorted(PROMPT_DIR.glob("*.md"))]
