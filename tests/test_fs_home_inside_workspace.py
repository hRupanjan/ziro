"""#230: a ``ZIRO_HOME`` inside the workspace under any name is as closed to the fs tools as ``.ziro``."""
from __future__ import annotations

import pytest

from ziro.fs import tools as fs_tools
from ziro.fs.models import FsConfig


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    for folder in ("state", "docs/state"):
        (workspace / folder).mkdir(parents=True)
        (workspace / folder / "settings.yaml").write_text("needle: 1\n")
    monkeypatch.setattr(fs_tools, "WORKSPACE_ROOT", workspace)
    monkeypatch.setenv("ZIRO_HOME", str(workspace / "state"))
    return workspace


def _tools() -> dict:
    cfg = FsConfig()
    return {t.name: t for t in [*fs_tools.make_fs_tools(cfg), *fs_tools.make_fs_write_tools(cfg)]}


def test_home_inside_workspace_denied(ws):
    tools = _tools()
    other_case = ["STATE/settings.yaml"] if (ws / "STATE").exists() else []  # a case-insensitive disk
    for name in ["state/settings.yaml", *other_case]:
        assert "sensitive path" in tools["read_file"].invoke({"path": name})
    assert "sensitive path" in tools["write_file"].invoke({"path": "state/trusted.json", "content": "{}"})
    assert not (ws / "state" / "trusted.json").exists()
    for output in (tools["grep"].invoke({"pattern": "needle", "output_mode": "files"}),
                   tools["glob_files"].invoke({"pattern": "**/*.yaml"})):
        assert output.split() == ["docs/state/settings.yaml"]


def test_folder_with_the_same_name_elsewhere_is_readable(ws):
    assert "needle" in _tools()["read_file"].invoke({"path": "docs/state/settings.yaml"})


@pytest.mark.parametrize("home", ["outside", "workspace", "parent"])
def test_home_outside_workspace_not_added(ws, monkeypatch, home):
    """A home that is the workspace, or holds it, would otherwise close the whole project."""
    monkeypatch.setenv("ZIRO_HOME", str({"outside": ws.parent / "home", "workspace": ws, "parent": ws.parent}[home]))
    assert "needle" in _tools()["read_file"].invoke({"path": "state/settings.yaml"})
