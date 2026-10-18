"""Every config YAML writer goes through settings_io.dump_config."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from ziro.core.settings_io import MODELINE_PREFIX
from ziro.schemas.finalize import schema_url

ROOT = Path(__file__).resolve().parents[1]
_DUMP = re.compile(r"\byaml\.(safe_)?dump\(")
# (file, line substring) pairs that may call yaml.dump directly: dump_config
# itself, and the subagent .md frontmatter, which is not a config file.
_ALLOWED = {
    ("packages/ziro-core/src/ziro/core/settings_io.py", "yaml.dump("),
    ("packages/ziro-cli/src/ziro_cli/cli/manage_agents.py", "yaml.safe_dump(frontmatter"),
}


def _modeline(schema: str) -> str:
    return MODELINE_PREFIX + schema_url(schema)


def test_config_writers_go_through_dump_config() -> None:
    offenders = []
    for base in ("packages/ziro-core/src/ziro", "packages/ziro-cli/src/ziro_cli"):
        for path in sorted((ROOT / base).rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _DUMP.search(line) and not any(rel == f and s in line for f, s in _ALLOWED):
                    offenders.append(f"{rel}:{n}: {line.strip()}")
    assert offenders == [], (
        "Write config YAML through ziro.core.settings_io.dump_config so the schema "
        "modeline survives a rewrite:\n" + "\n".join(offenders)
    )


def test_capability_policy_write(tmp_path: Path) -> None:
    from ziro.capabilities.manager import _write_yaml

    path = tmp_path / "agents" / "a" / "shell_policy.yaml"
    _write_yaml(path, {"enabled": True, "mode": "host"})
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == _modeline("sections/shell")
    assert lines[1] == "# Managed by the ziro capability manager (F21). Hand-edits are kept."
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {"enabled": True, "mode": "host"}


def test_capability_policy_rewrite_keeps_one_modeline(tmp_path: Path) -> None:
    from ziro.capabilities.manager import _read_yaml, _write_yaml

    path = tmp_path / "guardrails_policy.yaml"
    _write_yaml(path, {"enable_input_guard": False})
    _write_yaml(path, {**_read_yaml(path), "enable_output_guard": False})
    text = path.read_text(encoding="utf-8")
    assert text.count(MODELINE_PREFIX) == 1
    assert text.splitlines()[0] == _modeline("sections/guardrails")


def test_init_writes_modelines(tmp_path: Path) -> None:
    from ziro_cli.cli.init import init_project

    root = init_project(tmp_path, agent_id="assistant")
    registry = (root / "agents" / "registry.yaml").read_text(encoding="utf-8")
    assert registry.splitlines()[0] == _modeline("registry")
    assert yaml.safe_load(registry) == {"default": "assistant"}
    settings = (root / "agents" / "assistant" / "settings.yaml").read_text(encoding="utf-8")
    assert settings.splitlines()[0] == _modeline("agent-settings")


def test_init_policy_merge_writes_modeline(tmp_path: Path) -> None:
    from ziro_cli.cli.init import _merge_policy_yaml

    path = tmp_path / "agents" / "a" / "webfetch_policy.yaml"
    _merge_policy_yaml(path, {"enabled": False})
    _merge_policy_yaml(path, {"max_bytes": 10})
    text = path.read_text(encoding="utf-8")
    assert text.splitlines()[0] == _modeline("sections/webfetch")
    assert text.count(MODELINE_PREFIX) == 1
    assert yaml.safe_load(text) == {"enabled": False, "max_bytes": 10}


def test_manage_agents_meta_stays_ascii(tmp_path: Path) -> None:
    import ziro_cli.cli.manage_agents as manage_agents

    agent = tmp_path / "agents" / "demo"
    agent.mkdir(parents=True)
    manage_agents._write_meta(agent, {"name": "Café", "enabled": True})
    raw = (agent / "meta.yaml").read_bytes()
    # Readers open meta.yaml without an explicit encoding (cp1252 on Windows),
    # so the file must stay ASCII.
    assert raw.isascii()
    assert raw.decode("ascii").splitlines()[0] == _modeline("sections/meta")
    assert manage_agents._read_meta(agent) == {"name": "Café", "enabled": True}


def test_manage_agents_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import ziro_cli.cli.manage_agents as manage_agents

    agents = tmp_path / "agents"
    monkeypatch.setattr(manage_agents, "AGENTS_DIR", agents)
    monkeypatch.setattr(manage_agents, "MANIFEST", agents / "registry.yaml")
    manage_agents._write_manifest({"default": "coder"})
    text = (agents / "registry.yaml").read_text(encoding="utf-8")
    assert text.splitlines()[0] == _modeline("registry")
    assert manage_agents._read_manifest() == {"default": "coder"}
