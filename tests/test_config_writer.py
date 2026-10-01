"""dump_config / schema_for: the single writer for config YAML."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ziro.core.settings_io import (
    MODELINE_PREFIX,
    SECTION_MAP,
    dump_config,
    fold_agent_dir,
    schema_for,
    write_section,
)
from ziro.schemas.finalize import schema_url

PUBLISHED = Path(__file__).resolve().parents[1] / "apps" / "web" / "public" / "schemas" / "v1"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("proj/.ziro/agents/coder/settings.yaml", "agent-settings"),
        ("pkg/ziro/agents/default/settings.yaml", "agent-settings"),
        ("proj/.ziro/settings.yaml", "layer-settings"),
        ("proj/.ziro/agents/registry.yaml", "registry"),
        ("pkg/ziro/flavours/chat/flavour.yaml", "flavour"),
        ("proj/.ziro/agents/coder/shell_policy.yaml", "sections/shell"),
        ("proj/.ziro/guardrails_policy.yaml", "sections/guardrails"),
        ("proj/.ziro/agents/coder/meta.yaml", "sections/meta"),
        ("proj/.ziro/agents/coder/notes.yaml", None),
    ],
)
def test_schema_for(path: str, expected: str | None) -> None:
    assert schema_for(Path(path)) == expected


def test_every_mapped_schema_is_published() -> None:
    names = {"agent-settings", "layer-settings", "registry", "flavour"}
    names |= {f"sections/{s}" for s in SECTION_MAP.values()}
    missing = [n for n in sorted(names) if not (PUBLISHED / f"{n}.schema.json").is_file()]
    assert missing == []


def test_dump_config_modeline_first() -> None:
    text = dump_config({"enabled": True}, "sections/shell")
    first, rest = text.split("\n", 1)
    assert first == MODELINE_PREFIX + schema_url("sections/shell")
    assert first == "# yaml-language-server: $schema=https://ziro-agent.com/schemas/v1/sections/shell.schema.json"
    assert yaml.safe_load(text) == {"enabled": True}
    assert not rest.startswith("#")


def test_dump_config_note_follows_modeline() -> None:
    lines = dump_config({"a": 1}, "sections/fs", note="Managed by X.").splitlines()
    assert lines[0].startswith(MODELINE_PREFIX)
    assert lines[1] == "# Managed by X."


def test_dump_config_without_schema() -> None:
    text = dump_config({"a": 1}, None)
    assert not text.startswith("#")
    assert yaml.safe_load(text) == {"a": 1}


def test_dump_config_ascii_mode() -> None:
    text = dump_config({"name": "Café"}, "sections/meta", allow_unicode=False)
    assert text.isascii()
    assert yaml.safe_load(text) == {"name": "Café"}
    assert "Café" in dump_config({"name": "Café"}, "sections/meta")


def test_dump_config_keeps_block_literals() -> None:
    text = dump_config({"prompt": "line one\nline two\n"}, None)
    assert "prompt: |" in text


def test_write_section_keeps_one_modeline(tmp_path: Path) -> None:
    agent = tmp_path / "agents" / "a"
    write_section(agent, "shell", {"enabled": True})
    write_section(agent, "tools", {"search_k": 9})
    lines = (agent / "settings.yaml").read_text(encoding="utf-8").splitlines()
    assert lines[0] == MODELINE_PREFIX + schema_url("agent-settings")
    assert sum(1 for line in lines if line.startswith(MODELINE_PREFIX)) == 1


def test_fold_writes_modeline(tmp_path: Path) -> None:
    agent = tmp_path / "agents" / "a"
    agent.mkdir(parents=True)
    (agent / "shell_policy.yaml").write_text("enabled: true\n", encoding="utf-8")
    assert fold_agent_dir(agent) == ["shell"]
    first = (agent / "settings.yaml").read_text(encoding="utf-8").splitlines()[0]
    assert first == MODELINE_PREFIX + schema_url("agent-settings")
