"""Agent setup: the playbook in every agent's convention, MCP configs, and --json outputs."""

from __future__ import annotations

import json

import yaml
from typer.testing import CliRunner

from kestrel.agent import MARK, install


def test_install_writes_every_convention_and_is_idempotent(tmp_path):
    done = dict(install(tmp_path))
    assert {"AGENTS.md", "GEMINI.md", ".github/copilot-instructions.md", "CLAUDE.md",
            ".claude/skills/kestrel/SKILL.md", ".mcp.json", ".cursor/mcp.json", ".gemini/settings.json",
            ".vscode/mcp.json", ".codex/config.toml"} <= set(done)
    assert set(done.values()) == {"created"}
    agents = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert agents.startswith(MARK) and "`kestrel discover`" not in agents and "Never approve and never submit" in agents
    assert "kestrel <command>" in agents  # not a dev checkout: the installed command
    skill = (tmp_path / ".claude/skills/kestrel/SKILL.md").read_text(encoding="utf-8")
    head = yaml.safe_load(skill.split("---")[1])
    assert head["name"] == "kestrel" and "job" in head["description"]
    mcp = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["kestrel"]
    assert mcp == {"command": "kestrel", "args": ["mcp"], "env": {"KESTREL_HOME": str(tmp_path.resolve())}}
    assert "[mcp_servers.kestrel]" in (tmp_path / ".codex/config.toml").read_text(encoding="utf-8")
    again = dict(install(tmp_path))
    assert all(v.startswith("unchanged") for v in again.values()), again


def test_install_keeps_your_files_and_other_servers(tmp_path):
    (tmp_path / "AGENTS.md").write_text("# my own notes\n", encoding="utf-8")
    (tmp_path / ".vscode").mkdir()
    (tmp_path / ".vscode/mcp.json").write_text(json.dumps({"servers": {"github": {"type": "http", "url": "x"}}}),
                                               encoding="utf-8")
    done = dict(install(tmp_path))
    assert done["AGENTS.md"].startswith("kept")
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == "# my own notes\n"
    servers = json.loads((tmp_path / ".vscode/mcp.json").read_text(encoding="utf-8"))["servers"]
    assert set(servers) == {"github", "kestrel"} and servers["kestrel"]["type"] == "stdio"
    assert dict(install(tmp_path, force=True))["AGENTS.md"] == "updated"


def test_dev_checkout_uses_uv_run(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "kestrel"\n', encoding="utf-8")
    install(tmp_path)
    assert "`uv run kestrel <command>`" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    mcp = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["kestrel"]
    assert mcp == {"command": "uv", "args": ["run", "kestrel", "mcp"]}


def test_json_outputs_for_agents(tmp_path, monkeypatch):
    from kestrel.cli import app
    from kestrel.store import Store

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["init", "."]).exit_code == 0
    store = Store(tmp_path / "data" / "kestrel.db")
    store.db.execute("INSERT INTO jobs (id, source, company_slug, external_id, company, title, fingerprint, stage, "
                     "first_seen, last_seen, enrich_json) VALUES ('keka:n:1', 'keka', 'n', '1', 'Niyo', "
                     "'Associate Product Manager', 'f', 'shortlisted', 'x', 'x', ?)",
                     (json.dumps({"seniority": {"level": "junior", "years_min": 1}}),))
    store.db.commit()
    store.close()
    res = runner.invoke(app, ["jobs", "-s", "shortlisted", "--json"])
    assert res.exit_code == 0, res.output
    row = json.loads(res.output)[0]
    assert (row["company"], row["years_min"], row["level"], row["score"]) == ("Niyo", 1, "junior", None)
    res = runner.invoke(app, ["drafts", "--json"])
    assert res.exit_code == 0
    assert runner.invoke(app, ["agent", "init"]).exit_code == 0
    assert (tmp_path / "AGENTS.md").exists()


def test_slash_commands_for_every_agent_parse_and_use_each_argument_syntax(tmp_path):
    import tomllib

    from kestrel.agent.commands import COMMANDS

    done = dict(install(tmp_path, codex_home=tmp_path / "codexhome"))
    n = len(COMMANDS)
    assert done[f".claude/commands/kestrel-*.md ({n})"] == "created"
    for c in COMMANDS:
        claude = (tmp_path / f".claude/commands/kestrel-{c.name}.md").read_text(encoding="utf-8")
        head = yaml.safe_load(claude.split("---")[1])
        assert head["description"] == c.description and ("{ARGS}" not in claude and "{RUN}" not in claude)
        assert "kestrel " in claude and "never approve or submit" in claude
        gem = tomllib.loads((tmp_path / f".gemini/commands/kestrel-{c.name}.toml").read_text(encoding="utf-8"))
        assert gem["description"] == c.description and "kestrel" in gem["prompt"]
        cop = (tmp_path / f".github/prompts/kestrel-{c.name}.prompt.md").read_text(encoding="utf-8")
        assert yaml.safe_load(cop.split("---")[1])["mode"] == "agent"
        assert (tmp_path / f".cursor/commands/kestrel-{c.name}.md").exists()
        assert (tmp_path / f"codexhome/prompts/kestrel-{c.name}.md").exists()
    why = (tmp_path / ".claude/commands/kestrel-why.md").read_text(encoding="utf-8")
    assert "kestrel why $ARGUMENTS --json" in why
    assert "{{args}}" in (tmp_path / ".gemini/commands/kestrel-why.toml").read_text(encoding="utf-8")
    assert "${input:args:" in (tmp_path / ".github/prompts/kestrel-why.prompt.md").read_text(encoding="utf-8")
    # your own command with the same name is kept
    mine = tmp_path / ".claude/commands/kestrel-find.md"
    mine.write_text("my version", encoding="utf-8")
    install(tmp_path)
    assert mine.read_text(encoding="utf-8") == "my version"
