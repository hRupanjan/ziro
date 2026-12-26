"""F28 — console-prompt fallback drives the same flow as the TUI screens."""
from __future__ import annotations

from ziro_cli.secrets_store import default_store

import pytest


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)  # dev-checkout load_dotenv() reads .env from CWD
    for key in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    # persist_env() writes straight to os.environ (bypassing monkeypatch's own
    # tracking) so a provider persisted mid-test would otherwise leak into
    # every later test in the session — see test_onboarding_screens.py's same
    # note for ZIRO_LLM_PROVIDER.
    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    return tmp_path


def test_wizard_console_persists_provider_key_model(iso, monkeypatch):
    """Console-wizard provider parity: provider → key → model, provider-aware
    persistence (mirrors WizardScreen's provider/key/model section order)."""
    import os

    from ziro_cli.onboarding import env_store, prompts
    from ziro_cli.onboarding.flow import FlowState

    inputs = iter(["anthropic", "sk-ant", "claude-sonnet-5"])
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))
    monkeypatch.setattr(prompts.getpass, "getpass", lambda *a: next(inputs))

    async def _ok(provider, key, *, transport=None):
        return "ok"
    monkeypatch.setattr(prompts, "check_provider_key", _ok)
    monkeypatch.setattr(prompts, "_load_console_models", lambda p: ["claude-sonnet-5"])

    state = FlowState(user_flag=None, agent_flag=None, thread_flag=None)
    try:
        prompts._wizard_console(state)

        env = env_store.read_env_file()
        assert env["ZIRO_LLM_PROVIDER"] == "anthropic"
        assert default_store().get("ANTHROPIC_API_KEY") == "sk-ant"
        assert env["ANTHROPIC_MODEL"] == "claude-sonnet-5"
    finally:
        os.environ.pop("ZIRO_LLM_PROVIDER", None)
        os.environ.pop("ANTHROPIC_API_KEY", None)
        os.environ.pop("ANTHROPIC_MODEL", None)


def test_wizard_console_custom_provider_branch(iso, monkeypatch):
    """Task 6: typing 'custom' at the provider prompt opens the custom-provider
    form and calls the SAME shared helper the TUI uses (commit_custom_provider)
    — then drops straight to the model prompt without re-asking for a key
    (the helper already saved one), mirroring WizardScreen._submit_custom_form
    dropping "key" from its remaining sections."""
    import os

    import ziro.llm.registry as registry
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import FlowState

    inputs = iter([
        "custom",                 # provider prompt -> open the custom form
        "openai",                 # style
        "acme",                   # label
        "https://api.acme/v1",    # base_url
        "",                       # extra_headers (blank ok)
        "acme-lg,acme-sm",        # models (first is default)
        "acme-lg",                # model prompt confirms the default
    ])
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))
    monkeypatch.setattr(prompts.getpass, "getpass", lambda *a: "sk-acme")

    state = FlowState(user_flag=None, agent_flag=None, thread_flag=None)
    try:
        went_back = prompts._wizard_console(state)
        assert went_back is False

        from ziro.state.env_store import read_env_file

        env = read_env_file()
        assert env["ZIRO_LLM_PROVIDER"] == "acme"
        assert default_store().get("ACME_API_KEY") == "sk-acme"
        assert env["ACME_MODEL"] == "acme-lg"
        assert "acme" in registry.available_providers()
        assert state.key_present is True
    finally:
        registry._PROVIDERS.pop("acme", None)
        for var in ("ZIRO_LLM_PROVIDER", "ACME_API_KEY", "ACME_MODEL"):
            os.environ.pop(var, None)


def test_wizard_console_custom_provider_reprompts_on_bad_form(iso, monkeypatch):
    """A ValueError from commit_custom_provider (e.g. an empty label) prints
    the message and re-prompts the whole form, rather than crashing — mirrors
    the TUI form staying open with the error shown in its status line."""
    import os

    import ziro.llm.registry as registry
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import FlowState

    inputs = iter([
        "custom",                 # provider prompt -> open the custom form
        "openai", "", "https://api.acme/v1", "", "acme-lg",   # 1st attempt: empty label -> ValueError
        "openai", "acme2", "https://api.acme/v1", "", "acme-lg",  # 2nd attempt: succeeds
        "acme-lg",                 # model prompt
    ])
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))
    monkeypatch.setattr(prompts.getpass, "getpass", lambda *a: "sk-acme2")

    state = FlowState(user_flag=None, agent_flag=None, thread_flag=None)
    try:
        went_back = prompts._wizard_console(state)
        assert went_back is False

        from ziro.state.env_store import read_env_file

        assert read_env_file()["ZIRO_LLM_PROVIDER"] == "acme2"
        assert "acme2" in registry.available_providers()
    finally:
        registry._PROVIDERS.pop("acme2", None)
        for var in ("ZIRO_LLM_PROVIDER", "ACME2_API_KEY", "ACME2_MODEL"):
            os.environ.pop(var, None)


def test_console_flow_first_run(iso, monkeypatch):
    """Wizard provider/key prompt (getpass) → user prompt → flavour pick →
    agent pick → done. (Picking the "research" flavour keeps >=2 agents in
    play, so the agent step still runs — "chat"/"safe" would skip it, having
    only 1.)"""
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import build_initial_state

    async def fake_check(provider, key, *, transport=None):
        return "ok"

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)  # conftest's placeholder: any key skips the wizard
    monkeypatch.setattr(prompts, "check_provider_key", fake_check)
    monkeypatch.setattr(prompts, "_load_console_models", lambda p: [])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "sk-or-console")
    # Enter keeps the default "openrouter" provider; Enter skips the model
    # prompt; "ribhu" = user id; "4" = the "research" flavour (chat,
    # development, engineering, research, safe — alphabetical); "1" = first agent.
    answers = iter(["", "", "ribhu", "4", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    user, flavour, agent, thread = prompts.run_flow_console(state)
    assert user == "ribhu" and thread is None and agent and flavour == "research"

    from ziro.state.env_store import read_env_file

    assert default_store().get("OPENROUTER_API_KEY") == "sk-or-console"


def test_console_flow_thread_pick(iso, monkeypatch):
    from ziro_cli.onboarding import prompts, threads_index as ti, users
    from ziro_cli.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    users.touch_user("u")
    # flavour-core (Phase C): the THREAD step's list is flavour-scoped, and the
    # FLAVOUR step runs BEFORE it — so a thread must carry the SAME flavour
    # ("chat") that gets picked below, or it would be filtered out of the list.
    ti.record_turn("u_default_aaaa0001", "u", "default", "old chat", flavour="chat")
    answers = iter(["1", "1"])  # 1st: pick the "chat" flavour; 2nd: thread #1 (0=new)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    user, flavour, agent, thread = prompts.run_flow_console(state)
    assert thread == "u_default_aaaa0001" and agent == "default" and flavour == "chat"


def test_console_flow_eof_exits_cleanly(iso, monkeypatch):
    """stdin closing mid-flow (realistic on this no-TTY fallback path) must exit
    with code 1 and a message — never a raw EOFError traceback."""
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")

    def _eof(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", _eof)

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    with pytest.raises(SystemExit) as exc_info:
        prompts.run_flow_console(state)  # first-run: the USER step hits input()
    assert exc_info.value.code == 1


def test_console_flow_back_then_forward_again(iso, monkeypatch):
    """B2: walk forward past the USER step, 'b' at the FLAVOUR step returns to
    the USER prompt, then walking forward again reaches a well-defined final
    trio. (0 threads for a fresh user ⇒ USER then FLAVOUR, no THREAD step in
    between — the simplest 2-step sequence to exercise back+forward.)

    The agent is pinned so only USER and FLAVOUR — the steps under test — run,
    keeping this focused on back/forward navigation and robust to a flavour's
    member-agent count (``chat`` gained a 2nd agent, which would otherwise add an
    AGENT step). Mirrors ``test_console_flow_back_at_first_step_is_noop``."""
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")  # skip the wizard step
    # USER prompt "alice" (forward) → FLAVOUR prompt "b" (back to USER) →
    # USER prompt "alice" again (forward) → FLAVOUR prompt "1" (forward, done).
    answers = iter(["alice", "b", "alice", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    state.agent_id = "default"  # pin the agent → AGENT step skipped (see docstring)
    user, flavour, agent, thread = prompts.run_flow_console(state)

    assert user == "alice" and thread is None
    assert flavour == "chat" and agent == "default"


def test_console_flow_back_at_first_step_is_noop(iso, monkeypatch):
    """B2: 'b' at the very first prompt (empty history) re-presents the SAME
    prompt instead of erroring or looping forever."""
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    # "b" is a no-op at the (first) USER prompt, then a real user id; "1" then
    # picks the (only remaining) FLAVOUR step ("chat").
    answers = iter(["b", "alice", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    # Pin the agent so only USER (and now FLAVOUR) — the steps under test — run.
    state.agent_id = "default"
    user, flavour, agent, thread = prompts.run_flow_console(state)
    assert user == "alice" and agent == "default" and thread is None
    assert flavour == "chat"


def test_console_wizard_blank_enter_keeps_existing_key(iso, monkeypatch):
    """`ziro setup` re-run parity with the TUI wizard: a key already saved in the
    user env file → blank Enter keeps it, skipping validation entirely (the
    validator stub fails the test if called)."""
    from ziro_cli.onboarding import prompts, users
    from ziro.state.env_store import persist_env, read_env_file
    from ziro_cli.onboarding.flow import build_initial_state

    persist_env({"OPENROUTER_API_KEY": "sk-or-old1234"})
    users.touch_user("ribhu")  # last_user auto-applies → no USER step

    async def boom(provider, key, *, transport=None):
        raise AssertionError("validator must not run when keeping the saved key")

    monkeypatch.setattr(prompts, "check_provider_key", boom)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "")
    # Enter keeps the default "openrouter" provider (matches the saved key's
    # provider); the blank-key shortcut returns before any model prompt.
    monkeypatch.setattr("builtins.input", lambda prompt="": "")

    # flavour_flag pins the flavour (like agent_flag pins the agent) so the
    # FLAVOUR step — unresolved for a brand-new "ribhu" — doesn't need a
    # console answer here; it's covered by the dedicated flavour prompt tests.
    state = build_initial_state(
        user_flag=None, agent_flag="default", thread_flag=None, setup_forced=True,
        flavour_flag="chat",
    )
    user, flavour, agent, thread = prompts.run_flow_console(state)
    assert user == "ribhu" and agent == "default" and thread is None and flavour == "chat"
    assert default_store().get("OPENROUTER_API_KEY") == "sk-or-old1234"


def test_console_flavour_prompt_picks_by_number(iso, monkeypatch):
    """B3: the flavour console prompt (mirrors _agent_console) numbers
    all_flavours() and applies the pick via apply_flavour_choice."""
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    # "alice" resolves the USER step; "4" picks the "research" flavour
    # (chat, development, engineering, research, safe — alphabetical); pinned agent skips the AGENT step.
    answers = iter(["alice", "4"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag="default", thread_flag=None)
    user, flavour, agent, thread = prompts.run_flow_console(state)
    assert user == "alice" and flavour == "research" and agent == "default"


def test_console_flavour_prompt_back_returns_to_user(iso, monkeypatch):
    """B3: 'b' at the flavour prompt returns to the USER prompt (mirrors the
    agent step's back-nav test)."""
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    answers = iter(["alice", "b", "alice", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag="default", thread_flag=None)
    user, flavour, agent, thread = prompts.run_flow_console(state)
    assert user == "alice" and flavour == "chat" and agent == "default"


def test_thread_console_filters_to_state_flavour(iso, monkeypatch, capsys):
    """flavour-core (Phase C): the thread console prompt lists only the
    CURRENT flavour's threads — a thread recorded under a different flavour
    is never offered."""
    from ziro_cli.onboarding import prompts, threads_index as ti
    from ziro_cli.onboarding.flow import FlowState

    ti.record_turn("u_default_aaaa0001", "u", "default", "chat thread", flavour="chat")
    ti.record_turn("u_researcher_bbbb0002", "u", "researcher", "research thread",
                    flavour="research")
    monkeypatch.setattr("builtins.input", lambda prompt="": "0")  # "+ New thread"
    state = FlowState(user_flag=None, agent_flag=None, thread_flag=None,
                       key_present=True, user_id="u", flavour="chat")
    went_back = prompts._thread_console(state)
    assert went_back is False
    out = capsys.readouterr().out
    assert "chat thread" in out
    assert "research thread" not in out


def test_agent_console_filters_to_active_flavour(iso, monkeypatch, capsys):
    """flavour-core invariant: the agent console prompt lists ONLY the active
    flavour's member agents, and the resolved pick is always one of them —
    an out-of-flavour agent is never offered."""
    from ziro.core.agent_profiles import get_flavour
    from ziro.core.flavour_runtime import set_active_flavour
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import FlowState

    set_active_flavour(get_flavour("research"))
    monkeypatch.setattr("builtins.input", lambda prompt="": "1")
    state = FlowState(user_flag=None, agent_flag=None, thread_flag=None,
                      key_present=True, user_id="u", flavour="research")
    went_back = prompts._agent_console(state)
    assert went_back is False
    out = capsys.readouterr().out
    assert "(researcher)" in out and "(analyst)" in out
    assert "(default)" not in out  # out-of-flavour agent never listed
    assert state.agent_id in {"researcher", "analyst", "writer"}
