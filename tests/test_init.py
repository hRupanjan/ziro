"""F19b — `ziro init` project scaffolding."""
from __future__ import annotations

from pathlib import Path

import pytest

from ziro_cli.cli.init import init_project


def test_init_scaffolds_tree(tmp_path: Path) -> None:
    root = init_project(tmp_path, agent_id="assistant")
    assert root == tmp_path / ".ziro"
    assert (root / "agents" / "assistant" / "settings.yaml").is_file()  # consolidated seed
    assert (root / "agents" / "registry.yaml").is_file()
    assert (root / ".subagents").is_dir()
    assert (root / "skills").is_dir()
    assert not (root / "data").exists()  # chats live in the home folder by default
    assert (root / ".gitignore").read_text().strip() == "data/"


def test_init_seeds_from_bundled_default(tmp_path: Path) -> None:
    import yaml

    root = init_project(tmp_path, agent_id="assistant")
    # The bundled default ships one consolidated settings.yaml; the seed copies it
    # and stamps THIS agent's identity into the meta section.
    agent_dir = root / "agents" / "assistant"
    settings = yaml.safe_load((agent_dir / "settings.yaml").read_text())
    assert "persona" in settings  # persona carried from bundled default
    assert settings["meta"]["name"] == "Assistant"  # stamped, not "Generalist"
    reg = (root / "agents" / "registry.yaml").read_text()
    assert "assistant" in reg


def test_init_refuses_clobber(tmp_path: Path) -> None:
    init_project(tmp_path, agent_id="assistant")
    with pytest.raises(FileExistsError):
        init_project(tmp_path, agent_id="assistant")
    # --force overwrites.
    assert init_project(tmp_path, agent_id="assistant", force=True) == tmp_path / ".ziro"


def test_init_agent_is_discoverable(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))  # isolate trust store
    monkeypatch.setenv("ZIRO_PROJECT", str(tmp_path))
    init_project(tmp_path, agent_id="assistant")
    from ziro.core import agent_profiles as ap

    ids = {p.agent_id for p in ap.all_agent_profiles()}
    assert "assistant" in ids
    assert ap.default_agent_id() == "assistant"  # project registry.yaml wins


def test_init_records_trust(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "userhome"))
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    init_project(tmp_path, agent_id="assistant")
    from ziro.core import trust

    assert trust.is_trusted(tmp_path) is True
