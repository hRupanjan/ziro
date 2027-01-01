"""Tests for F15 — Thinking Effort Switch.

Fully offline: no real LLM, graph, or network. The LLM build is inspected by
monkeypatching ``ChatOpenAI`` (in ``ziro.core.config``'s function-local import) to
capture its kwargs; ``supports_parameter`` is monkeypatched to drive each gate
branch (True / False / None). Session/runner rebuilds stub out ``build_graph`` /
``register_subagent_tools`` / ``get_llm``.

Covered:
- ``get_llm`` effort resolution matrix (arg > env, off ⇒ omit, supports gate).
- ``get_agent_llm`` precedence (override > meta default > env).
- ``get_summary_llm`` / ``get_reflection_llm`` immunity (never carry reasoning).
- ``AgentProfile.reasoning_effort`` loaded from meta.yaml.
- ``ChatSession.rebuild_for_effort`` + compose order with /model and /agent.
- ``_think`` handler (validate / warn / queue).
- ``TurnRunner.switch_effort`` + ``_build_llm`` threading + preserve on swap.
- footer / banner render.
"""

from __future__ import annotations

import types

import pytest
from ziro.core.agent_models import ToolPolicy


# ---------------------------------------------------------------------------
# Helpers: capture ChatOpenAI kwargs without a real client
# ---------------------------------------------------------------------------


class _FakeChatOpenAI:
    """Records the kwargs it was built with (so tests can assert extra_body)."""

    instances: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        _FakeChatOpenAI.instances.append(self)

    def with_retry(self, **kwargs):
        return self


def _patch_chatopenai(monkeypatch):
    """Patch the langchain_openai.ChatOpenAI symbol the config functions import."""
    import langchain_openai

    _FakeChatOpenAI.instances = []
    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FakeChatOpenAI)
    return _FakeChatOpenAI


def _patch_supports(monkeypatch, value):
    """Force ``supports_parameter`` to a fixed verdict (True/False/None)."""
    import ziro.llm.providers.openrouter.catalog as ms

    monkeypatch.setattr(ms, "supports_parameter", lambda model, param: value)


@pytest.fixture(autouse=True)
def _clear_reasoning_effort_env(monkeypatch):
    """``get_reasoning_effort_default()`` (config.py) now re-reads
    ``OPENROUTER_REASONING_EFFORT``/``ZIRO_REASONING_EFFORT`` from the real
    process environment at call time, so a real ``OPENROUTER_REASONING_EFFORT``
    set in the repo's ``.env`` (loaded by ``config._load_env()`` at import) would
    otherwise win over these tests' ``monkeypatch.setattr(config,
    "OPENROUTER_REASONING_EFFORT", ...)`` module-constant patches, which rely on
    no real env var being set so the frozen-constant fallback in
    ``get_reasoning_effort_default`` is reached. Clearing both real env vars here
    restores that isolation for every test in this module.
    """
    monkeypatch.delenv("OPENROUTER_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("ZIRO_REASONING_EFFORT", raising=False)


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """provider↔model coupling: TurnRunner.__init__/switch_model now read/write
    the threads index (``thread_llm``/``set_thread_llm``) for the runner's
    thread_id. The ``_make_runner*`` helpers below all use the generic
    ``thread_id="t"`` with no per-test monkeypatch of the index — without this,
    a real switch (e.g. ``test_runner_switch_model_preserves_effort``) writes an
    actual entry to the dev checkout's ``data/threads.json`` under key "t",
    which then leaks into every later run's ``thread_llm("t")`` read (a
    resolved-pair-becomes-sticky order-dependent flake). Point the workspace/user
    roots at a tmp dir so this module never touches real state."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


# ===========================================================================
# get_llm — effort resolution matrix
# ===========================================================================


def test_get_llm_explicit_effort_supported(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    import ziro.core.config as config

    config.get_llm("some/model", reasoning_effort="high")
    built = cap.instances[-1]
    assert built.kwargs.get("extra_body") == {"reasoning": {"effort": "high"}}


def test_get_llm_off_omits_reasoning(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    import ziro.core.config as config

    config.get_llm("some/model", reasoning_effort="off")
    built = cap.instances[-1]
    assert "extra_body" not in built.kwargs


def test_get_llm_empty_string_omits_reasoning(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    import ziro.core.config as config

    config.get_llm("some/model", reasoning_effort="")
    built = cap.instances[-1]
    assert "extra_body" not in built.kwargs


def test_get_llm_none_falls_back_to_env(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    import ziro.core.config as config

    monkeypatch.setattr(config, "OPENROUTER_REASONING_EFFORT", "medium")
    config.get_llm("some/model", reasoning_effort=None)
    built = cap.instances[-1]
    assert built.kwargs.get("extra_body") == {"reasoning": {"effort": "medium"}}


def test_get_llm_arg_overrides_env(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    import ziro.core.config as config

    monkeypatch.setattr(config, "OPENROUTER_REASONING_EFFORT", "low")
    config.get_llm("some/model", reasoning_effort="high")
    built = cap.instances[-1]
    assert built.kwargs.get("extra_body") == {"reasoning": {"effort": "high"}}


def test_get_llm_unsupported_model_omits(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, False)  # model definitively does NOT reason
    import ziro.core.config as config

    config.get_llm("some/model", reasoning_effort="high")
    built = cap.instances[-1]
    assert "extra_body" not in built.kwargs


def test_get_llm_catalog_miss_is_permissive(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, None)  # unknown model → permissive
    import ziro.core.config as config

    config.get_llm("some/model", reasoning_effort="high")
    built = cap.instances[-1]
    assert built.kwargs.get("extra_body") == {"reasoning": {"effort": "high"}}


def test_get_llm_no_effort_no_env_omits(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    import ziro.core.config as config

    monkeypatch.setattr(config, "OPENROUTER_REASONING_EFFORT", "")
    config.get_llm("some/model")
    built = cap.instances[-1]
    assert "extra_body" not in built.kwargs


def test_get_llm_normalises_case_and_whitespace(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    import ziro.core.config as config

    config.get_llm("some/model", reasoning_effort="  HIGH ")
    built = cap.instances[-1]
    assert built.kwargs.get("extra_body") == {"reasoning": {"effort": "high"}}


# ===========================================================================
# get_agent_llm — precedence
# ===========================================================================


class _FakeProfile:
    def __init__(self, model=None, reasoning_effort=None):
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.provider = None

    def load_compaction_config(self):
        from ziro.compaction.models import CompactionConfig

        return CompactionConfig()

    def load_retry_config(self):
        from ziro.core.retry import RetryConfig

        return RetryConfig()


def _patch_output_budget(monkeypatch):
    import ziro.compaction.window as window

    monkeypatch.setattr(
        window, "resolve_output_budget", lambda model, cfg, provider=None: 1000
    )


def test_get_agent_llm_override_wins(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    _patch_output_budget(monkeypatch)
    import ziro.core.config as config

    config.get_agent_llm(_FakeProfile(model="m", reasoning_effort="low"),
                         reasoning_effort="high")
    built = cap.instances[-1]
    assert built.kwargs.get("extra_body") == {"reasoning": {"effort": "high"}}


def test_get_agent_llm_meta_default_used(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    _patch_output_budget(monkeypatch)
    import ziro.core.config as config

    config.get_agent_llm(_FakeProfile(model="m", reasoning_effort="medium"))
    built = cap.instances[-1]
    assert built.kwargs.get("extra_body") == {"reasoning": {"effort": "medium"}}


def test_get_agent_llm_falls_back_to_env(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    _patch_supports(monkeypatch, True)
    _patch_output_budget(monkeypatch)
    import ziro.core.config as config

    monkeypatch.setattr(config, "OPENROUTER_REASONING_EFFORT", "low")
    config.get_agent_llm(_FakeProfile(model="m", reasoning_effort=None))
    built = cap.instances[-1]
    assert built.kwargs.get("extra_body") == {"reasoning": {"effort": "low"}}


# ===========================================================================
# Summary / reflection LLM immunity (CRITICAL invariant)
# ===========================================================================


class _SummaryCfg:
    summary_model = None
    summary_max_tokens = 512
    reflect_model = None
    reflect_max_tokens = 512


def test_get_summary_llm_never_carries_reasoning(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    # Even with the env enabling reasoning:
    import ziro.core.config as config

    monkeypatch.setattr(config, "OPENROUTER_REASONING_EFFORT", "high")
    config.get_summary_llm(_SummaryCfg(), model="m")
    built = cap.instances[-1]
    assert "extra_body" not in built.kwargs
    assert "reasoning" not in built.kwargs


def test_get_reflection_llm_never_carries_reasoning(monkeypatch):
    cap = _patch_chatopenai(monkeypatch)
    import ziro.core.config as config

    monkeypatch.setattr(config, "OPENROUTER_REASONING_EFFORT", "high")
    config.get_reflection_llm(_SummaryCfg(), model="m")
    built = cap.instances[-1]
    assert "extra_body" not in built.kwargs
    assert "reasoning" not in built.kwargs


# ===========================================================================
# AgentProfile.reasoning_effort from meta.yaml
# ===========================================================================


def test_profile_loads_reasoning_effort(tmp_path):
    import yaml

    from ziro.core.agent_profiles import _load_profile_dir

    agent_dir = tmp_path / "myagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(
        yaml.dump({"name": "X", "reasoning_effort": "medium"})
    )
    profile = _load_profile_dir(agent_dir)
    assert profile.reasoning_effort == "medium"


def test_profile_reasoning_effort_absent_is_none(tmp_path):
    import yaml

    from ziro.core.agent_profiles import _load_profile_dir

    agent_dir = tmp_path / "myagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(yaml.dump({"name": "X"}))
    profile = _load_profile_dir(agent_dir)
    assert profile.reasoning_effort is None


# ===========================================================================
# ChatSession.rebuild_for_effort + compose order
# ===========================================================================


def _make_session(monkeypatch, *, active_model=None, profile_model="prof/model"):
    """A ChatSession with the rebuild dependencies stubbed."""
    from ziro_cli.commands.session import ChatSession

    class _Prof:
        agent_id = "a"
        model = profile_model
        provider = None
        reasoning_effort = None

        def load_compaction_config(self):
            from ziro.compaction.models import CompactionConfig

            return CompactionConfig()

        def load_tool_policy(self):
            return ToolPolicy()

        def load_retry_config(self):
            from ziro.core.retry import RetryConfig

            return RetryConfig()

    sess = ChatSession(
        user_id="u", profile=_Prof(), thread_id="t",
        store=object(), checkpointer=object(),
    )
    sess.active_model = active_model
    sess.tool_registry = object()

    calls: dict = {"get_llm": [], "get_agent_llm": [], "build_graph": 0,
                   "register": 0}

    import ziro_cli.commands.session as sess_mod
    import ziro.core.config as config
    import ziro.tools.bootstrap as bootstrap
    import ziro.compaction.window as window

    monkeypatch.setattr(
        window, "resolve_output_budget", lambda model, cfg, provider=None: 1000
    )

    def fake_get_llm(model=None, max_tokens=None, reasoning_effort=None, provider=None,
                      retry_cfg=None, secret_store=None):
        calls["get_llm"].append((model, reasoning_effort))
        return "LLM"

    def fake_get_agent_llm(profile, reasoning_effort=None, secret_store=None):
        calls["get_agent_llm"].append(reasoning_effort)
        return "AGENT_LLM"

    monkeypatch.setattr(config, "get_llm", fake_get_llm)
    monkeypatch.setattr(config, "get_agent_llm", fake_get_agent_llm)
    monkeypatch.setattr(sess_mod, "build_graph",
                        lambda *a, **k: calls.__setitem__("build_graph",
                                                          calls["build_graph"] + 1) or "GRAPH")
    monkeypatch.setattr(bootstrap, "register_subagent_tools",
                        lambda *a, **k: calls.__setitem__("register",
                                                          calls["register"] + 1))

    class _Ctx:
        def __init__(self, **k):
            pass

    import ziro.subagents.orchestrator as orch
    monkeypatch.setattr(orch, "SpawnContext", _Ctx)

    return sess, calls


async def test_rebuild_for_effort_sets_field_and_rebinds(monkeypatch):
    sess, calls = _make_session(monkeypatch)
    reg_before = sess.tool_registry

    await sess.rebuild_for_effort("high")

    assert sess.reasoning_effort == "high"
    assert sess.llm == "LLM"
    assert sess.graph == "GRAPH"
    # tool registry identity unchanged
    assert sess.tool_registry is reg_before
    # get_llm called with profile model + effort
    assert calls["get_llm"][-1] == ("prof/model", "high")


async def test_rebuild_for_effort_respects_active_model(monkeypatch):
    sess, calls = _make_session(monkeypatch, active_model="override/model")
    await sess.rebuild_for_effort("low")
    # /think after /model must re-bind the OVERRIDE model
    assert calls["get_llm"][-1] == ("override/model", "low")


async def test_rebuild_for_model_preserves_effort(monkeypatch):
    sess, calls = _make_session(monkeypatch)
    sess.reasoning_effort = "high"
    await sess.rebuild_for_model("new/model")
    # /model after /think threads the current effort into the new model
    assert calls["get_llm"][-1] == ("new/model", "high")


# ===========================================================================
# _think handler
# ===========================================================================


class _FakeConsole:
    def __init__(self):
        self.lines: list = []

    def print(self, *args, **kwargs):
        self.lines.append(" ".join(str(a) for a in args))


class _ThinkSession:
    def __init__(self):
        self.reasoning_effort = None
        self.pending_coro = None
        self.active_model = None
        self.active_provider = "openrouter"

        class _P:
            model = "prof/model"

        self.profile = _P()

    async def rebuild_for_effort(self, effort):
        self.reasoning_effort = effort


def test_think_bare_prints_current(monkeypatch):
    from ziro_cli.commands.builtins import _think

    sess = _ThinkSession()
    console = _FakeConsole()
    res = _think(sess, "", console)
    assert sess.pending_coro is None
    assert any("reasoning effort" in line.lower() for line in console.lines)
    assert res.handled


def test_think_valid_queues_coro(monkeypatch):
    import ziro.llm.providers.openrouter.catalog as ms

    monkeypatch.setattr(ms, "supports_parameter", lambda model, param: True)
    from ziro_cli.commands.builtins import _think

    sess = _ThinkSession()
    console = _FakeConsole()
    _think(sess, "high", console)
    assert sess.pending_coro is not None
    # it is a coroutine; close it to avoid a "never awaited" warning
    sess.pending_coro.close()


def test_think_invalid_does_not_queue(monkeypatch):
    from ziro_cli.commands.builtins import _think

    sess = _ThinkSession()
    console = _FakeConsole()
    _think(sess, "bogus", console)
    assert sess.pending_coro is None
    assert any("bogus" in line.lower() or "unknown" in line.lower()
               for line in console.lines)


def test_think_unsupported_model_warns_but_queues(monkeypatch):
    import ziro.llm.providers.openrouter.catalog as ms

    monkeypatch.setattr(ms, "supports_parameter", lambda model, param: False)
    from ziro_cli.commands.builtins import _think

    sess = _ThinkSession()
    console = _FakeConsole()
    _think(sess, "high", console)
    # warn, but still queue (warn don't block)
    assert sess.pending_coro is not None
    assert any("does not support" in line.lower() for line in console.lines)
    sess.pending_coro.close()


def test_think_registered():
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    reg = CommandRegistry()
    register_builtins(reg)
    assert reg.get("think") is not None


# ===========================================================================
# TurnRunner.switch_effort + _build_llm threading
# ===========================================================================


def _make_runner(monkeypatch, *, model=None, profile_model=None,
                 profile_effort=None):
    import ziro.core.agent_profiles as ap
    import ziro.runtime.runner as runner_mod

    class _Prof:
        agent_id = "fake"
        model = profile_model
        reasoning_effort = profile_effort
        enabled = True
        provider = None

        def load_attachment_config(self):
            return object()

        def load_compaction_config(self):
            from ziro.compaction.models import CompactionConfig

            return CompactionConfig()

        def load_retry_config(self):
            from ziro.core.retry import RetryConfig

            return RetryConfig()

        def load_fs_config(self):
            from ziro.fs.models import FsConfig

            return FsConfig()

    prof = _Prof()
    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: prof)
    monkeypatch.setattr(runner_mod, "select_profile",
                        lambda agent, interactive: prof)

    from ziro.runtime.runner import TurnRunner

    return TurnRunner("u", agent=None, thread_id="t", interactive=False,
                      model=model)


def test_runner_build_llm_threads_effort_override_path(monkeypatch):
    r = _make_runner(monkeypatch, model="override/model")
    r.reasoning_effort = "high"

    captured: dict = {}
    import ziro.core.config as config
    import ziro.compaction.window as window

    monkeypatch.setattr(
        window, "resolve_output_budget", lambda model, cfg, provider=None: 1000
    )

    def fake_get_llm(model=None, max_tokens=None, reasoning_effort=None,
                     provider=None, retry_cfg=None, secret_store=None, on_usage=None):
        captured["model"] = model
        captured["effort"] = reasoning_effort
        captured["provider"] = provider
        captured["retry_cfg"] = retry_cfg
        return "LLM"

    monkeypatch.setattr(config, "get_llm", fake_get_llm)
    r._build_llm()
    # provider↔model coupling: an OpenRouter-shaped override ("vendor/slug")
    # threads provider="openrouter" through to get_llm — the missing link that
    # used to send an overridden model to the wrong API.
    assert captured["model"] == "override/model"
    assert captured["effort"] == "high"
    assert captured["provider"] == "openrouter"
    # the override path must also thread the agent's retry policy through, not
    # silently drop it (get_llm's default RetryConfig would mask a misconfigured
    # per-agent retry policy).
    assert captured["retry_cfg"] == r.profile.load_retry_config()


def test_runner_build_llm_threads_effort_agent_path(monkeypatch):
    r = _make_runner(monkeypatch)  # no override
    r.reasoning_effort = "low"

    captured: dict = {}
    import ziro.runtime.runner as runner_mod  # get_agent_llm is imported by name here

    def fake_get_agent_llm(profile, reasoning_effort=None, secret_store=None, on_usage=None):
        captured["effort"] = reasoning_effort
        return "AGENT_LLM"

    monkeypatch.setattr(runner_mod, "get_agent_llm", fake_get_agent_llm)
    r._build_llm()
    assert captured == {"effort": "low"}


async def test_runner_switch_effort_sets_field_and_rebuilds(monkeypatch):
    r = _make_runner(monkeypatch)
    rebuilt: dict = {"n": 0}

    # Effort takes the LIGHT graph-only rebuild (no MCP reconnect) — a full
    # _rebuild would tear down + reconnect every server and can hang on OAuth.
    def fake_rebuild_graph():
        rebuilt["n"] += 1

    monkeypatch.setattr(r, "_rebuild_graph", fake_rebuild_graph)
    await r.switch_effort("medium")
    assert r.reasoning_effort == "medium"
    assert rebuilt["n"] == 1


async def test_runner_switch_effort_does_not_reconnect_mcp(monkeypatch):
    """Regression (F15/F18): /think must not go through the full _rebuild, whose
    MCP teardown + reconnect can re-trigger OAuth and hang the switch."""
    r = _make_runner(monkeypatch)

    async def fail_rebuild():
        raise AssertionError("switch_effort must not call the full _rebuild")

    monkeypatch.setattr(r, "_rebuild", fail_rebuild)
    monkeypatch.setattr(r, "_rebuild_graph", lambda: None)
    await r.switch_effort("medium")
    assert r.reasoning_effort == "medium"


async def test_runner_switch_model_preserves_effort(monkeypatch):
    r = _make_runner(monkeypatch)
    r.reasoning_effort = "high"

    monkeypatch.setattr(r, "_rebuild_graph", lambda: None)
    await r.switch_model("new/model")
    assert r.reasoning_effort == "high"  # not reset


def test_runner_initial_effort_from_constructor(monkeypatch):
    r = _make_runner(monkeypatch)
    assert r.reasoning_effort is None
    r2 = _make_runner_with_effort(monkeypatch, "high")
    assert r2.reasoning_effort == "high"


def _make_runner_with_effort(monkeypatch, effort):
    import ziro.core.agent_profiles as ap
    import ziro.runtime.runner as runner_mod

    class _Prof:
        agent_id = "fake"
        model = None
        reasoning_effort = None
        enabled = True
        provider = None

        def load_attachment_config(self):
            return object()

        def load_compaction_config(self):
            from ziro.compaction.models import CompactionConfig

            return CompactionConfig()

        def load_fs_config(self):
            from ziro.fs.models import FsConfig

            return FsConfig()

    prof = _Prof()
    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: prof)
    monkeypatch.setattr(runner_mod, "select_profile",
                        lambda agent, interactive: prof)
    from ziro.runtime.runner import TurnRunner

    return TurnRunner("u", agent=None, thread_id="t", interactive=False,
                      reasoning_effort=effort)


# ===========================================================================
# Footer / banner render
# ===========================================================================


async def test_footer_renders_effort():
    from ziro_cli.tui.widgets import StatusFooter

    async def body():
        from textual.app import App, ComposeResult

        class _App(App):
            def compose(self) -> ComposeResult:
                yield StatusFooter(id="footer")

        app = _App()
        async with app.run_test() as pilot:
            footer = app.query_one(StatusFooter)
            footer.set_session(agent="a", thread="t", model="m", effort="high")
            assert "think: high" in footer.last_text

    await body()


def test_banner_includes_effort():
    from ziro_cli.main import render_banner

    out = render_banner("agent1", "model1", "user1", "thread1", effort="high")
    text = "".join(seg.text if hasattr(seg, "text") else str(seg)
                   for seg in out.renderables)
    assert "high" in text


def test_banner_omits_effort_when_none():
    from ziro_cli.main import render_banner

    out = render_banner("agent1", "model1", "user1", "thread1")
    text = "".join(seg.text if hasattr(seg, "text") else str(seg)
                   for seg in out.renderables)
    assert "think:" not in text


# ===========================================================================
# TUI cycle keybinding + /think command (integration via the fake runner)
# ===========================================================================


def _tui_app():
    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.app import ZiroTUI

    return ZiroTUI(_FakeRunner())


async def test_tui_cycle_think_advances():
    async def body():
        app = _tui_app()
        async with app.run_test() as pilot:
            await pilot.pause()
            # off → low
            app.action_cycle_think()
            await pilot.pause()
            assert ("effort", "low") in app.runner.switches
            assert app.runner.reasoning_effort == "low"
            # low → medium
            app.action_cycle_think()
            await pilot.pause()
            assert app.runner.reasoning_effort == "medium"

    await body()


async def test_tui_think_command_switches():
    async def body():
        app = _tui_app()
        async with app.run_test() as pilot:
            await pilot.pause()
            handled = await app._handle_command("/think high")
            await pilot.pause()
            assert handled is True
            assert ("effort", "high") in app.runner.switches

    await body()


async def test_tui_think_command_rejects_bogus():
    async def body():
        app = _tui_app()
        async with app.run_test() as pilot:
            await pilot.pause()
            handled = await app._handle_command("/think bogus")
            await pilot.pause()
            assert handled is True
            # no effort switch was queued for an invalid value
            assert not any(s[0] == "effort" for s in app.runner.switches)

    await body()
