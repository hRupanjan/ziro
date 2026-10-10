# tests/test_workspace_in_config.py
"""The turn config must carry an explicit `workspace` so memory/scratch resolve
per-workspace under a gateway rather than reading process cwd (Task 7).

Real behavioral coverage (not source-text grepping): each test builds an
ACTUAL config object from a real ``ChatSession``/``TurnRunner`` and asserts
``configurable["workspace"]`` equals the LIVE ``resolve_workspace_root()``
value. Setting ``ZIRO_WORKSPACE`` to a fresh ``tmp_path`` after import (and
before the config is built) proves the value tracks a live call rather than an
import-time snapshot — a hardcoded/stale/removed workspace key fails these
assertions.
"""
from __future__ import annotations

from dataclasses import dataclass
from ziro.core.agent_models import ToolPolicy
from ziro.tools.mcp_models import McpSelector


@dataclass
class _FakeProfile:
    """Minimal profile duck-type — mirrors tests/test_runner.py's _FakeProfile,
    the established pattern for building a real TurnRunner without touching
    select_profile/graph machinery."""

    agent_id: str = "fake"
    model: str | None = None
    enabled: bool = True
    provider: str | None = None

    def load_attachment_config(self):
        class _Cfg:
            pass

        return _Cfg()

    def load_compaction_config(self):
        return {}

    def load_tool_policy(self):
        return ToolPolicy()

    def load_mcp_config(self):
        return McpSelector()

    def load_fs_config(self):
        from ziro.fs.models import FsConfig

        return FsConfig()


def test_chat_session_config_carries_live_workspace(monkeypatch, tmp_path):
    """ChatSession._make_config() must set configurable['workspace'] to the
    CURRENT resolve_workspace_root() value, proven against a real built config
    object (not source text)."""
    from ziro_cli.commands.session import ChatSession
    from ziro.core.paths import resolve_workspace_root

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))

    sess = ChatSession(
        user_id="u",
        profile=_FakeProfile(),
        thread_id="t",
        store=object(),
        checkpointer=object(),
    )
    cfg = sess._make_config()

    assert cfg["configurable"]["workspace"] == str(resolve_workspace_root())
    assert cfg["configurable"]["workspace"] == str(tmp_path.resolve())


def test_turn_runner_config_carries_live_workspace(monkeypatch, tmp_path):
    """TurnRunner._build_config() (built once in __init__) must carry the same
    live workspace value. Mirrors tests/test_runner.py's _make_runner helper:
    select_profile is monkeypatched on both modules that hold a reference to
    it (ziro.core.agent_profiles and ziro.runtime.runner)."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))

    import ziro.core.agent_profiles as ap
    import ziro.runtime.runner as runner_mod
    from ziro.core.paths import resolve_workspace_root

    prof = _FakeProfile()
    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: prof)
    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: prof)

    from ziro.runtime.runner import TurnRunner

    r = TurnRunner("u", agent=None, thread_id="t", interactive=False)

    assert r._config["configurable"]["workspace"] == str(resolve_workspace_root())
    assert r._config["configurable"]["workspace"] == str(tmp_path.resolve())
