"""Task 7 — TurnRunner + ChatSession mode state, cycle, and agent-switch reset.

Fully offline: a fake duck-typed profile (mirrors ``_FakeProfile`` in
tests/test_runner.py and tests/test_runner_coupling.py) stands in for
``AgentProfile``, and ``ziro.state.threads_index.index_path`` is sandboxed to a
tmp file (mirrors tests/test_modes_gate.py) so ``set_thread_mode``/``thread_mode``
never touch the real repo's ``data/threads.json``.

``_refresh_mode`` (the shared reload-on-switch helper both ``switch_agent``/
``rebuild_for_agent`` and ``switch_thread`` call) is exercised directly rather
than by driving the full async ``switch_agent``/``rebuild_for_agent`` — those
also rebuild the live tool registry + MCP manager, which is unrelated,
heavy machinery this task doesn't touch (mirrors how test_runner_coupling.py
tests ``_resolve_provider_model`` directly instead of always going through
``switch_provider``).
"""

from __future__ import annotations

from dataclasses import dataclass

from ziro.modes.models import ModeSpec, ModesConfig
from ziro.core.agent_models import ToolPolicy
from ziro.tools.mcp_models import McpSelector


def _modes(names: list[str], default: str | None = None, enabled: bool = True) -> ModesConfig:
    return ModesConfig(
        enabled=enabled,
        default=default or (names[0] if names else ""),
        modes=[ModeSpec(name=n) for n in names],
    )


@dataclass
class _FakeProfile:
    """Mirrors tests/test_runner.py's ``_FakeProfile`` + a ``load_modes_config``
    (defaulting to disabled, matching the real loader's missing-file default).
    The separate ``getattr``-missing-method fallback (a profile double with NO
    ``load_modes_config`` at all) is already covered by the pre-existing
    ``_FakeProfile``/``_Profile`` fakes in test_runner.py / test_runner_coupling.py,
    whose suites are required to stay green and pin that path."""

    agent_id: str = "fake"
    model: str | None = None
    enabled: bool = True
    provider: str | None = None
    _modes_config: ModesConfig | None = None

    def load_attachment_config(self):
        from ziro.io.attachments import AttachmentConfig

        return AttachmentConfig()

    def load_compaction_config(self):
        return {}

    def load_tool_policy(self):
        return ToolPolicy()

    def load_mcp_config(self):
        return McpSelector()

    def load_fs_config(self):
        from ziro.fs.models import FsConfig

        return FsConfig()

    def load_modes_config(self) -> ModesConfig:
        return self._modes_config if self._modes_config is not None else ModesConfig(enabled=False)


def _sandbox_index(monkeypatch, tmp_path) -> None:
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")


def _make_runner(monkeypatch, tmp_path, *, profile=None):
    _sandbox_index(monkeypatch, tmp_path)
    import ziro.core.agent_profiles as ap
    import ziro.runtime.runner as runner_mod

    prof = profile or _FakeProfile()
    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: prof)
    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: prof)

    from ziro.runtime.runner import TurnRunner

    return TurnRunner("u", agent=None, thread_id="t1", interactive=False)


def _make_session(profile):
    from ziro_cli.commands.session import ChatSession

    return ChatSession(
        user_id="u1", profile=profile, thread_id="t1", store=object(), checkpointer=object(),
    )


# --------------------------------------------------------------------------- #
# TurnRunner
# --------------------------------------------------------------------------- #


def test_runner_set_mode_persists(monkeypatch, tmp_path):
    import ziro.state.threads_index as ti

    r = _make_runner(monkeypatch, tmp_path, profile=_FakeProfile(_modes_config=_modes(["normal", "plan"])))
    r.set_mode("plan")
    assert r.mode == "plan"
    assert ti.thread_mode(r.thread_id) == "plan"


def test_runner_sync_mode_from_thread_picks_up_external_change(monkeypatch, tmp_path):
    """``exit_plan_mode`` persists a mode transition by writing the thread's
    stored mode DIRECTLY (``set_thread_mode``), bypassing ``runner.mode``. The
    TUI badge reads ``runner.mode``, so it would stay stale until something
    re-reads the thread. ``sync_mode_from_thread`` is that re-read: it pulls the
    thread's mode into ``self.mode`` and reports whether it changed."""
    import ziro.state.threads_index as ti

    r = _make_runner(monkeypatch, tmp_path, profile=_FakeProfile(_modes_config=_modes(["plan", "ask"])))
    r.set_mode("plan")
    assert r.mode == "plan"

    # Simulate exit_plan_mode's side effect: the thread now holds "ask", but
    # runner.mode is untouched (the tool never called set_mode).
    ti.set_thread_mode(r.thread_id, "ask")
    assert r.mode == "plan"  # still stale

    assert r.sync_mode_from_thread() is True
    assert r.mode == "ask"
    assert r.sync_mode_from_thread() is False  # idempotent — nothing more to pull


def test_runner_cycle_mode_wraps(monkeypatch, tmp_path):
    r = _make_runner(
        monkeypatch, tmp_path, profile=_FakeProfile(_modes_config=_modes(["normal", "plan", "auto"]))
    )
    assert r.mode == "normal"
    assert r.cycle_mode() == "plan"
    assert r.cycle_mode() == "auto"
    assert r.cycle_mode() == "normal"  # wraps back


def test_runner_cycle_mode_noop_when_disabled(monkeypatch, tmp_path):
    r = _make_runner(monkeypatch, tmp_path, profile=_FakeProfile())  # no modes → disabled
    assert r.modes_config.enabled is False
    before = r.mode
    assert r.cycle_mode() == before
    assert r.mode == before


def test_runner_agent_switch_resets_mode_absent_from_new_agent(monkeypatch, tmp_path):
    import ziro.state.threads_index as ti

    r = _make_runner(monkeypatch, tmp_path, profile=_FakeProfile(_modes_config=_modes(["normal", "plan"])))
    r.set_mode("plan")
    assert r.mode == "plan"

    # Simulate an /agent switch: a new profile whose modes don't define "plan".
    r.profile = _FakeProfile(_modes_config=_modes(["normal", "auto"]))
    r._refresh_mode()
    assert r.mode == "normal"
    assert ti.thread_mode(r.thread_id) == "normal"


def test_runner_agent_switch_keeps_mode_still_valid(monkeypatch, tmp_path):
    """A switch to an agent that DOES define the stored mode must not reset it."""
    import ziro.state.threads_index as ti

    r = _make_runner(monkeypatch, tmp_path, profile=_FakeProfile(_modes_config=_modes(["normal", "plan"])))
    r.set_mode("plan")
    r.profile = _FakeProfile(_modes_config=_modes(["normal", "plan", "auto"]))
    r._refresh_mode()
    assert r.mode == "plan"
    assert ti.thread_mode(r.thread_id) == "plan"


def test_runner_new_thread_resets_mode_to_normal(monkeypatch, tmp_path):
    r = _make_runner(monkeypatch, tmp_path, profile=_FakeProfile(_modes_config=_modes(["normal", "plan"])))
    r.set_mode("plan")
    r.new_thread()
    assert r.mode == "normal"


def test_runner_headless_explicit_mode_lands_in_configurable(monkeypatch, tmp_path):
    """A headless ``mode=`` pin is put into ``configurable['mode']`` explicitly
    (deterministic for a one-shot run); the interactive path never carries it
    (the live gate re-reads ``thread_mode()`` instead, so Shift+Tab mid-turn
    takes effect on the next tool-eval)."""
    _sandbox_index(monkeypatch, tmp_path)
    import ziro.core.agent_profiles as ap
    import ziro.runtime.runner as runner_mod

    prof = _FakeProfile(_modes_config=_modes(["normal", "plan"]))
    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: prof)
    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: prof)

    from ziro.runtime.runner import TurnRunner

    headless = TurnRunner("u", agent=None, thread_id="t2", interactive=False, mode="plan")
    assert headless.mode == "plan"
    assert headless._config["configurable"].get("mode") == "plan"

    interactive = TurnRunner("u", agent=None, thread_id="t3", interactive=True, mode="plan")
    assert interactive.mode == "plan"
    assert "mode" not in interactive._config["configurable"]


# --------------------------------------------------------------------------- #
# ChatSession
# --------------------------------------------------------------------------- #


def test_session_set_mode_persists(monkeypatch, tmp_path):
    _sandbox_index(monkeypatch, tmp_path)
    import ziro.state.threads_index as ti

    s = _make_session(_FakeProfile(_modes_config=_modes(["normal", "plan"])))
    s.set_mode("plan")
    assert s.mode == "plan"
    assert ti.thread_mode(s.thread_id) == "plan"


def test_session_cycle_mode_noop_when_disabled(monkeypatch, tmp_path):
    _sandbox_index(monkeypatch, tmp_path)
    s = _make_session(_FakeProfile())
    assert s.modes_config.enabled is False
    before = s.mode
    assert s.cycle_mode() == before
    assert s.mode == before


def test_session_cycle_mode_wraps(monkeypatch, tmp_path):
    _sandbox_index(monkeypatch, tmp_path)
    s = _make_session(_FakeProfile(_modes_config=_modes(["normal", "plan", "auto"])))
    assert s.mode == "normal"
    assert s.cycle_mode() == "plan"
    assert s.cycle_mode() == "auto"
    assert s.cycle_mode() == "normal"


def test_session_agent_switch_resets_mode_absent_from_new_agent(monkeypatch, tmp_path):
    _sandbox_index(monkeypatch, tmp_path)
    import ziro.state.threads_index as ti

    s = _make_session(_FakeProfile(_modes_config=_modes(["normal", "plan"])))
    s.set_mode("plan")

    s.profile = _FakeProfile(_modes_config=_modes(["normal", "auto"]))
    s._refresh_mode()
    assert s.mode == "normal"
    assert ti.thread_mode(s.thread_id) == "normal"


def test_session_clear_thread_resets_mode_to_normal(monkeypatch, tmp_path):
    _sandbox_index(monkeypatch, tmp_path)
    s = _make_session(_FakeProfile(_modes_config=_modes(["normal", "plan"])))
    s.set_mode("plan")
    s.clear_thread()
    assert s.mode == "normal"


def test_new_thread_starts_in_the_agents_default_mode(monkeypatch, tmp_path):
    import ziro.state.threads_index as ti

    cfg = _modes(["livecheck", "normal"], default="livecheck")
    r = _make_runner(monkeypatch, tmp_path, profile=_FakeProfile(_modes_config=cfg))
    assert r.mode == "livecheck"
    r._refresh_mode()
    assert r.mode == "livecheck"
    r.set_mode("normal")  # a stored mode is never overridden by the default
    r._refresh_mode()
    assert r.mode == "normal" and ti.thread_mode("t1") == "normal"
