"""The home folder as the workspace: its ``.ziro`` is ziro's own user root (installed versions, chats, the trust
store), not project config, so no trust check reads it and no record makes it a trusted project."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.plugin_fx import plugin_env  # noqa: F401
from ziro.core import trust
from ziro.plugins import cc_settings, discovery


@pytest.fixture(params=["default", "ziro_home"])
def home(request: pytest.FixtureRequest, plugin_env: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    """A workspace that holds the user root: ``~/.ziro``, or the ``.ziro`` that ``ZIRO_HOME`` names."""
    root = plugin_env / "userhome"
    if request.param == "default":
        monkeypatch.delenv("ZIRO_HOME")
    else:
        root = plugin_env / "elsewhere"
        monkeypatch.setenv("ZIRO_HOME", str(root / ".ziro"))
    for name in ("ZIRO_WORKSPACE", "ZIRO_PROJECT", "ZIRO_TRUST_ALL"):
        monkeypatch.delenv(name, raising=False)
    module = root / ".ziro/versions/0.4.3/lib/module.py"
    module.parent.mkdir(parents=True)
    module.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(root))
    monkeypatch.setattr(cc_settings, "default_project_dir", lambda: root)
    return root


def _claude(folder: Path, name: str, **keys: object) -> None:
    (folder / ".claude").mkdir(parents=True, exist_ok=True)
    (folder / ".claude" / name).write_text(json.dumps(keys), encoding="utf-8")


def _cc_plugins(cc_dir: Path, *markets: str) -> None:
    """One Claude Code plugin installed from each marketplace."""
    installed: dict[str, list[dict[str, str]]] = {}
    for market in markets:
        tree = cc_dir / "cache" / market / "tool" / "1.0.0"
        (tree / ".claude-plugin").mkdir(parents=True)
        (tree / ".claude-plugin/plugin.json").write_text(json.dumps({"name": "tool"}), encoding="utf-8")
        installed[f"tool@{market}"] = [{"scope": "user", "installPath": str(tree), "version": "1.0.0"}]
    (cc_dir / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": installed}), encoding="utf-8")


def _spy_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    read: list[Path] = []
    real = Path.read_bytes

    def spy(self: Path) -> bytes:
        read.append(self)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", spy)
    return read


def test_discovery_reads_nothing_in_the_user_root(home: Path, plugin_env: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    trust.record_trust(home)
    _claude(home, "settings.json", enabledPlugins={})
    cc_dir = plugin_env / "cc"
    _cc_plugins(cc_dir, "one", "two")
    read = _spy_reads(monkeypatch)
    plugins = discovery.discover_plugins(claude_code_dir=cc_dir)
    assert {p.id for p in plugins} == {"one/tool", "two/tool"}
    assert [p for p in read if "versions" in p.parts] == []


def test_no_record_makes_the_home_folder_a_trusted_project(home: Path):
    trust.record_trust(home)
    assert not trust.is_trusted(home)
    # not even one that names the hash ziro computes for it
    trust._update(lambda data: data["trusted"].__setitem__(trust._key(home), {"hash": trust.config_hash(home)}))
    assert not trust.is_trusted(home)
    _claude(home, "settings.local.json", enabledPlugins={"tool@one": True})
    assert cc_settings.load_cc_settings(home).enabled_plugins == {}


def test_the_trust_prompt_is_not_shown_for_the_home_folder(home: Path, monkeypatch: pytest.MonkeyPatch):
    import sys

    from ziro_cli.main import _maybe_prompt_trust

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("asked to trust the user root"))
    _maybe_prompt_trust()


def test_one_discovery_evaluates_the_policy_once(plugin_env: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    project = plugin_env / "proj"
    (project / ".ziro").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_WORKSPACE", str(project))
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    monkeypatch.setattr(cc_settings, "default_project_dir", lambda: project)
    _claude(project, "settings.json", strictKnownMarketplaces=[])
    trust.record_trust(project)
    cc_dir = plugin_env / "cc"
    _cc_plugins(cc_dir, "one", "two", "three")
    policies: list[Path | None] = []
    real = cc_settings.load_cc_settings

    def spy(project_dir: Path | None) -> cc_settings.CCSettings:
        policies.append(project_dir)
        return real(project_dir)

    # the enabled-plugins reader shares the loader but has its own cache: keep it out of the count
    monkeypatch.setattr(discovery, "_cc_enabled", dict)
    monkeypatch.setattr(cc_settings, "load_cc_settings", spy)
    discovery.discover_plugins(claude_code_dir=cc_dir)
    assert policies == [project]
    assert discovery.POLICY_BLOCKED == {"one/tool", "two/tool", "three/tool"}

    # an edited config revokes trust, and the very next pass sees it
    (project / ".ziro/settings.yaml").write_text("{}\n", encoding="utf-8")
    discovery.discover_plugins(claude_code_dir=cc_dir)
    assert discovery.POLICY_BLOCKED == set()


def test_an_ordinary_projects_hash_is_unchanged(tmp_path: Path):
    (tmp_path / ".ziro/data").mkdir(parents=True)
    (tmp_path / ".ziro/data/chat").write_bytes(b"skipped")
    (tmp_path / ".ziro/settings.yaml").write_bytes(b"a: 1\n")
    # computed by 0.4.3: another value makes every user trust every project again
    assert trust.config_hash(tmp_path) == "24e8dcacfa14dcfd9a9dae2f47039e7e129eef2c7f182bfcb1c4bfb59ef12d89"
