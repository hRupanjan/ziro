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


@pytest.fixture
def project(plugin_env: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    root = plugin_env / "proj"
    (root / ".ziro").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_WORKSPACE", str(root))
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    monkeypatch.setattr(cc_settings, "default_project_dir", lambda: root)
    trust.record_trust(root)
    return root


def _spy_hashes(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    hashed: list[Path] = []
    real = trust.config_hash

    def spy(project_dir: Path) -> str:
        hashed.append(project_dir)
        return real(project_dir)

    monkeypatch.setattr(trust, "config_hash", spy)
    return hashed


def test_one_discovery_hashes_the_project_once(project: Path, plugin_env: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    _claude(project, "settings.json", strictKnownMarketplaces=[])
    cc_dir = plugin_env / "cc"
    _cc_plugins(cc_dir, "one", "two", "three")
    hashed = _spy_hashes(monkeypatch)
    discovery.discover_plugins(claude_code_dir=cc_dir)
    assert len(hashed) == 1
    assert discovery.POLICY_BLOCKED == {"one/tool", "two/tool", "three/tool"}

    # an edited config revokes trust, and the very next pass sees it
    (project / ".ziro/settings.yaml").write_text("{}\n", encoding="utf-8")
    discovery.discover_plugins(claude_code_dir=cc_dir)
    assert discovery.POLICY_BLOCKED == set()


def test_a_model_switch_hashes_the_project_once(project: Path, monkeypatch: pytest.MonkeyPatch):
    """The graph build reads every settings section, and each read asks for the project's trust."""
    from langchain_core.language_models import FakeListChatModel
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore

    from ziro.graph.graph import build_graph

    monkeypatch.setenv("OPENAI_API_KEY", "x")

    hashed = _spy_hashes(monkeypatch)
    build_graph(FakeListChatModel(responses=["x"]), InMemoryStore(), MemorySaver(), model="m", provider="openai")
    assert len(hashed) == 1


def test_a_trust_pass_ends_with_its_block(project: Path):
    import contextvars

    def edit(text: str) -> None:
        (project / ".ziro/settings.yaml").write_text(text, encoding="utf-8")

    with trust.one_trust_pass():
        assert trust.is_trusted(project)
        inside = contextvars.copy_context()  # what a task started here keeps for its whole life
        trust.revoke_trust(project)
        assert not trust.is_trusted(project)  # ziro's own change to the store counts at once
        trust.record_trust(project)
        assert trust.is_trusted(project)
    edit("a: 1\n")
    assert not trust.is_trusted(project)
    assert not inside.run(trust.is_trusted, project)


def test_the_hash_does_not_list_the_data_dir(project: Path, monkeypatch: pytest.MonkeyPatch):
    (project / ".ziro/data/scratch").mkdir(parents=True)
    (project / ".ziro/data/scratch/f").write_text("x", encoding="utf-8")
    (project / ".ziro/agents/data").mkdir(parents=True)
    (project / ".ziro/agents/data/f").write_text("x", encoding="utf-8")
    seen: list[Path] = []
    real = Path.is_file

    def spy(self: Path) -> bool:
        seen.append(self)
        return real(self)

    monkeypatch.setattr(Path, "is_file", spy)
    trust.config_hash(project)
    names = {p.relative_to(project / ".ziro").as_posix() for p in seen if p.is_relative_to(project / ".ziro")}
    assert names == {"agents", "agents/data", "agents/data/f"}


def test_an_ordinary_projects_hash_is_unchanged(tmp_path: Path):
    (tmp_path / ".ziro/data").mkdir(parents=True)
    (tmp_path / ".ziro/data/chat").write_bytes(b"skipped")
    (tmp_path / ".ziro/settings.yaml").write_bytes(b"a: 1\n")
    # computed by 0.4.3: another value makes every user trust every project again
    assert trust.config_hash(tmp_path) == "24e8dcacfa14dcfd9a9dae2f47039e7e129eef2c7f182bfcb1c4bfb59ef12d89"
