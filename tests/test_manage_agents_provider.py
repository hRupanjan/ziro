"""Tests for `manage_agents set-provider` (mirrors `set-model`, which has no
prior dedicated test coverage — this covers only the new command)."""

from __future__ import annotations

import argparse

import yaml

import ziro_cli.cli.manage_agents as manage_agents


def _agent_dir(tmp_path, monkeypatch, agent_id="demo"):
    agents_dir = tmp_path / "agents"
    agent_dir = agents_dir / agent_id
    agent_dir.mkdir(parents=True)
    (agent_dir / "meta.yaml").write_text(yaml.dump({"name": agent_id}))
    monkeypatch.setattr(manage_agents, "AGENTS_DIR", agents_dir)
    return agent_dir


def test_set_provider_writes_meta(tmp_path, monkeypatch):
    agent_dir = _agent_dir(tmp_path, monkeypatch)
    args = argparse.Namespace(agent_id="demo", provider="anthropic")
    assert manage_agents.cmd_set_provider(args) == 0
    meta = yaml.safe_load((agent_dir / "meta.yaml").read_text())
    assert meta["provider"] == "anthropic"


def test_set_provider_none_clears_override(tmp_path, monkeypatch):
    agent_dir = _agent_dir(tmp_path, monkeypatch)
    (agent_dir / "meta.yaml").write_text(
        yaml.dump({"name": "demo", "provider": "anthropic"})
    )
    args = argparse.Namespace(agent_id="demo", provider="none")
    assert manage_agents.cmd_set_provider(args) == 0
    meta = yaml.safe_load((agent_dir / "meta.yaml").read_text())
    assert "provider" not in meta


def test_set_provider_missing_agent_errors(tmp_path, monkeypatch):
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    monkeypatch.setattr(manage_agents, "AGENTS_DIR", agents_dir)
    args = argparse.Namespace(agent_id="ghost", provider="anthropic")
    assert manage_agents.cmd_set_provider(args) == 1
