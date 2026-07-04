"""F28 — console-prompt fallback drives the same flow as the TUI screens."""
from __future__ import annotations

import pytest


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)  # dev-checkout load_dotenv() reads .env from CWD
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path


def test_console_flow_first_run(iso, monkeypatch):
    """Wizard key prompt (getpass) → user prompt → agent pick → done.
    (3 bundled agents ship enabled, so the agent step runs.)"""
    from app.onboarding import prompts
    from app.onboarding.flow import build_initial_state

    async def fake_check(key, *, transport=None):
        return "ok"

    monkeypatch.setattr(prompts, "check_openrouter_key", fake_check)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "sk-or-console")
    # Enter skips the model prompt; "ribhu" = user id; "1" = first agent.
    answers = iter(["", "ribhu", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    user, agent, thread = prompts.run_flow_console(state)
    assert user == "ribhu" and thread is None and agent

    from app.onboarding.env_store import read_env_file

    assert read_env_file()["OPENROUTER_API_KEY"] == "sk-or-console"


def test_console_flow_thread_pick(iso, monkeypatch):
    from app.onboarding import prompts, threads_index as ti, users
    from app.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    users.touch_user("u")
    ti.record_turn("u_default_aaaa0001", "u", "default", "old chat")
    answers = iter(["1"])  # pick thread #1 (0 = new)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    user, agent, thread = prompts.run_flow_console(state)
    assert thread == "u_default_aaaa0001" and agent == "default"


def test_console_flow_eof_exits_cleanly(iso, monkeypatch):
    """stdin closing mid-flow (realistic on this no-TTY fallback path) must exit
    with code 1 and a message — never a raw EOFError traceback."""
    from app.onboarding import prompts
    from app.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")

    def _eof(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", _eof)

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    with pytest.raises(SystemExit) as exc_info:
        prompts.run_flow_console(state)  # first-run: the USER step hits input()
    assert exc_info.value.code == 1


def test_console_flow_back_then_forward_again(iso, monkeypatch):
    """B2: walk forward past the USER step, 'b' at the AGENT step returns to the
    USER prompt, then walking forward again reaches a well-defined final trio.
    (0 threads for a fresh user + 3 bundled agents ⇒ USER then AGENT, no THREAD
    step in between — the simplest 2-step sequence to exercise back+forward.)"""
    from app.core.agent_profiles import list_agent_profiles
    from app.onboarding import prompts
    from app.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")  # skip the wizard step
    # USER prompt "alice" (forward) → AGENT prompt "b" (back to USER) →
    # USER prompt "alice" again (forward) → AGENT prompt "2" (forward, done).
    answers = iter(["alice", "b", "alice", "2"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    user, agent, thread = prompts.run_flow_console(state)

    profiles = list_agent_profiles()
    assert user == "alice" and thread is None
    assert agent == profiles[1].agent_id


def test_console_flow_back_at_first_step_is_noop(iso, monkeypatch):
    """B2: 'b' at the very first prompt (empty history) re-presents the SAME
    prompt instead of erroring or looping forever."""
    from app.onboarding import prompts
    from app.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    answers = iter(["b", "alice"])  # "b" is a no-op, then a real user id
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    # 1 bundled agent registered is enough to skip the AGENT step here — pin
    # agent_flag so only the USER step (the one under test) is exercised.
    state.agent_id = "default"
    user, agent, thread = prompts.run_flow_console(state)
    assert user == "alice" and agent == "default" and thread is None


def test_console_wizard_blank_enter_keeps_existing_key(iso, monkeypatch):
    """`ziro setup` re-run parity with the TUI wizard: a key already saved in the
    user env file → blank Enter keeps it, skipping validation entirely (the
    validator stub fails the test if called)."""
    from app.onboarding import prompts, users
    from app.onboarding.env_store import persist_env, read_env_file
    from app.onboarding.flow import build_initial_state

    persist_env({"OPENROUTER_API_KEY": "sk-or-old1234"})
    users.touch_user("ribhu")  # last_user auto-applies → no USER step

    async def boom(key, *, transport=None):
        raise AssertionError("validator must not run when keeping the saved key")

    monkeypatch.setattr(prompts, "check_openrouter_key", boom)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "")

    state = build_initial_state(
        user_flag=None, agent_flag="default", thread_flag=None, setup_forced=True,
    )
    user, agent, thread = prompts.run_flow_console(state)
    assert user == "ribhu" and agent == "default" and thread is None
    assert read_env_file()["OPENROUTER_API_KEY"] == "sk-or-old1234"
