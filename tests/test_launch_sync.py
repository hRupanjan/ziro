"""Tests for the VS Code agent-picker generator (``app.cli.launch_sync``).

Offline + filesystem-only: agent profiles are stubbed and launch.json is a tmp
file, so we assert the generator builds ``{label: meta-name, value: id}`` options,
preserves the rest of the file, is idempotent, and never corrupts an unparseable
file.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from app.cli import launch_sync


def _prof(agent_id: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(agent_id=agent_id, name=name)


def _patch_agents(monkeypatch, profiles, default="default") -> None:
    monkeypatch.setattr(launch_sync, "list_agent_profiles", lambda: profiles)
    monkeypatch.setattr(launch_sync, "default_agent_id", lambda: default)


def _write(tmp_path: Path, data: dict) -> Path:
    p = tmp_path / "launch.json"
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return p


def _base_launch() -> dict:
    return {
        "version": "0.2.0",
        "configurations": [{"name": "DeepAgent: Run (pick agent)"}],
        "inputs": [
            {"id": "userId", "type": "promptString", "default": "test-user"},
            {
                "id": "agentId",
                "type": "pickString",
                "description": "Agent to run",
                "options": ["default", "researcher"],   # stale, string-only
                "default": "default",
            },
        ],
    }


def test_sync_populates_label_value_options(tmp_path, monkeypatch):
    _patch_agents(
        monkeypatch,
        [_prof("default", "Generalist"), _prof("researcher", "Researcher"),
         _prof("life_coach", "Life Coach")],
    )
    path = _write(tmp_path, _base_launch())
    changed = launch_sync.sync_launch_inputs(path, quiet=True)
    assert changed is True

    data = json.loads(path.read_text(encoding="utf-8"))
    agent_input = next(i for i in data["inputs"] if i["id"] == "agentId")
    assert agent_input["options"] == [
        {"label": "Generalist", "value": "default"},
        {"label": "Researcher", "value": "researcher"},
        {"label": "Life Coach", "value": "life_coach"},
    ]
    assert agent_input["default"] == "default"
    assert agent_input["type"] == "pickString"


def test_sync_preserves_other_inputs_and_configurations(tmp_path, monkeypatch):
    _patch_agents(monkeypatch, [_prof("default", "Generalist")])
    path = _write(tmp_path, _base_launch())
    launch_sync.sync_launch_inputs(path, quiet=True)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == "0.2.0"
    assert data["configurations"] == [{"name": "DeepAgent: Run (pick agent)"}]
    assert any(i["id"] == "userId" for i in data["inputs"])  # untouched


def test_sync_is_idempotent(tmp_path, monkeypatch):
    _patch_agents(monkeypatch, [_prof("default", "Generalist")])
    path = _write(tmp_path, _base_launch())
    assert launch_sync.sync_launch_inputs(path, quiet=True) is True   # first applies
    assert launch_sync.sync_launch_inputs(path, quiet=True) is False  # already synced


def test_sync_adds_agent_input_when_absent(tmp_path, monkeypatch):
    _patch_agents(monkeypatch, [_prof("default", "Generalist")])
    data = {"version": "0.2.0", "configurations": [], "inputs": [
        {"id": "userId", "type": "promptString", "default": "u"}]}
    path = _write(tmp_path, data)
    assert launch_sync.sync_launch_inputs(path, quiet=True) is True
    out = json.loads(path.read_text(encoding="utf-8"))
    agent_input = next(i for i in out["inputs"] if i["id"] == "agentId")
    assert agent_input["options"] == [{"label": "Generalist", "value": "default"}]


def test_default_falls_back_when_default_not_enabled(tmp_path, monkeypatch):
    # The manifest default is disabled (not in the enabled list) → first enabled wins.
    _patch_agents(
        monkeypatch,
        [_prof("researcher", "Researcher"), _prof("life_coach", "Life Coach")],
        default="default",
    )
    path = _write(tmp_path, _base_launch())
    launch_sync.sync_launch_inputs(path, quiet=True)
    data = json.loads(path.read_text(encoding="utf-8"))
    agent_input = next(i for i in data["inputs"] if i["id"] == "agentId")
    assert agent_input["default"] == "researcher"


def test_missing_file_returns_false(tmp_path, monkeypatch):
    _patch_agents(monkeypatch, [_prof("default", "Generalist")])
    assert launch_sync.sync_launch_inputs(tmp_path / "nope.json", quiet=True) is False


def test_unparseable_file_left_unchanged(tmp_path, monkeypatch):
    _patch_agents(monkeypatch, [_prof("default", "Generalist")])
    path = tmp_path / "launch.json"
    raw = "{ this is : not json at all "
    path.write_text(raw, encoding="utf-8")
    assert launch_sync.sync_launch_inputs(path, quiet=True) is False
    assert path.read_text(encoding="utf-8") == raw  # untouched


def test_real_launch_json_is_in_sync():
    # The shipped .vscode/launch.json was synced; a re-run must be a no-op (proves the
    # repo file matches the live agent folders + meta.yaml names).
    assert launch_sync.sync_launch_inputs(quiet=True) is False
