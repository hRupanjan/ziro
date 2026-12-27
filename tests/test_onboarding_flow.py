"""F28 — compute_steps decision matrix + state transitions (the feature's heart)."""
from __future__ import annotations

import pytest


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)  # dev-checkout load_dotenv() reads .env from CWD
    for key in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def _state(**kw):
    from ziro_cli.onboarding.flow import FlowState

    base = dict(user_flag=None, agent_flag=None, thread_flag=None,
                setup_forced=False, key_present=True, user_id=None,
                thread_id=None, new_thread=False, agent_id=None,
                thread_count=0, agent_count=1)
    base.update(kw)
    return FlowState(**base)


def test_matrix():
    from ziro_cli.onboarding.flow import Step, compute_steps

    # first run, nothing anywhere → wizard then user (thread/agent wait on user)
    assert compute_steps(_state(key_present=False)) == [Step.WIZARD, Step.USER]
    # key ok, no user resolved → user only
    assert compute_steps(_state()) == [Step.USER]
    # user resolved, no threads, one agent → done
    assert compute_steps(_state(user_id="u")) == []
    # user resolved, threads exist → thread step
    assert compute_steps(_state(user_id="u", thread_count=3)) == [Step.THREAD]
    # new thread chosen + 2 agents → agent step
    assert compute_steps(_state(user_id="u", new_thread=True, agent_count=2)) == [Step.AGENT]
    # no threads at all + 2 agents → agent step (a new thread is implied)
    assert compute_steps(_state(user_id="u", agent_count=2)) == [Step.AGENT]
    # resumed thread → no agent step even with many agents
    assert compute_steps(_state(user_id="u", thread_id="t", agent_count=5)) == []
    # agent flag pre-resolved → no agent step
    assert compute_steps(_state(user_id="u", new_thread=True, agent_id="default",
                                agent_count=5)) == []
    # setup forced → wizard even with a key present
    assert compute_steps(_state(setup_forced=True, user_id="u")) == [Step.WIZARD]


def test_build_initial_state_resolves_flags_and_last_user(iso):
    from ziro_cli.onboarding import users
    from ziro_cli.onboarding.flow import build_initial_state

    s = build_initial_state(user_flag="cli-user", agent_flag=None, thread_flag=None)
    assert s.user_id == "cli-user"          # flag applied + registry touched
    assert users.last_user() == "cli-user"

    s2 = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    assert s2.user_id == "cli-user"         # last_user auto-applies


def test_apply_thread_choice_resolves_agent_from_index(iso):
    from ziro_cli.onboarding import threads_index as ti
    from ziro_cli.onboarding.flow import apply_thread_choice

    ti.record_turn("u_researcher_aaaa0001", "u", "researcher", "hi")
    s = _state(user_id="u", thread_count=1)
    apply_thread_choice(s, "u_researcher_aaaa0001")
    assert s.thread_id == "u_researcher_aaaa0001"
    assert s.agent_id == "researcher"
    s2 = _state(user_id="u", thread_count=1)
    apply_thread_choice(s2, None)
    assert s2.new_thread is True and s2.thread_id is None


def test_finalize_defaults_agent(iso):
    from ziro_cli.onboarding.flow import finalize

    user, flavour, agent, thread = finalize(_state(user_id="u"))
    assert user == "u" and thread is None and flavour is None
    assert isinstance(agent, str) and agent  # manifest default resolves


def test_flavour_step_inserted_after_user_when_multiple(iso):
    from ziro_cli.onboarding.flow import Step, FlowState, compute_steps

    s = FlowState(user_flag=None, agent_flag=None, thread_flag=None,
                  key_present=True, user_id="u", flavour=None, flavour_count=3)
    assert compute_steps(s)[0] == Step.FLAVOUR
    # one flavour → skipped
    s.flavour_count = 1
    assert Step.FLAVOUR not in compute_steps(s)
    # resolved → skipped
    s.flavour_count = 3
    s.flavour = "chat"
    assert Step.FLAVOUR not in compute_steps(s)


def test_flavour_forced_shows_step_even_when_resolved(iso):
    """`ziro flavour` (flavour_forced) re-opens the picker for a returning user
    who already has a remembered flavour; once answered (flag cleared) it's gone."""
    from ziro_cli.onboarding.flow import Step, FlowState, compute_steps

    s = FlowState(user_flag=None, agent_flag=None, thread_flag=None,
                  key_present=True, user_id="u", flavour="chat", flavour_count=3,
                  flavour_forced=True)
    assert compute_steps(s)[0] == Step.FLAVOUR  # forced despite a resolved flavour
    # a single flavour is still nothing to choose → skipped even when forced
    s.flavour_count = 1
    assert Step.FLAVOUR not in compute_steps(s)
    # the flavour step handler clears the flag once answered → not re-asked
    s.flavour_count = 3
    s.flavour_forced = False
    assert Step.FLAVOUR not in compute_steps(s)


def test_build_initial_state_threads_flavour_forced(iso):
    from ziro_cli.onboarding.flow import build_initial_state

    s = build_initial_state(user_flag="u", agent_flag=None, thread_flag=None,
                            flavour_forced=True)
    assert s.flavour_forced is True


def test_finalize_returns_flavour(iso):
    from ziro_cli.onboarding.flow import FlowState, finalize

    s = FlowState(user_flag=None, agent_flag=None, thread_flag=None,
                  key_present=True, user_id="u", flavour="chat", agent_id="default")
    user, flavour, agent, thread = finalize(s)
    assert (user, flavour, agent) == ("u", "chat", "default")


def test_apply_flavour_choice_activates_and_refreshes_agent_count(iso):
    """apply_flavour_choice sets the process-wide active flavour (so downstream
    policy overlays/agent filtering see it) and refreshes agent_count to that
    flavour's OWN member-agent count, not the full agent tally."""
    from ziro.core import flavour_runtime as fr
    from ziro_cli.onboarding.flow import apply_flavour_choice

    s = _state(user_id="u", agent_count=5)  # pretend the unfiltered tally was 5
    apply_flavour_choice(s, "research")
    assert s.flavour == "research"
    assert fr.active_flavour() is not None and fr.active_flavour().name == "research"
    assert s.agent_count == 3  # research ships [researcher, analyst, writer]


def test_apply_flavour_choice_scopes_thread_count(iso):
    """flavour-core (Phase C): apply_flavour_choice also refreshes thread_count
    to that flavour's OWN threads — a thread recorded under a different
    flavour must not count, so the THREAD step is never offered/skipped on a
    stale, unfiltered tally."""
    from ziro_cli.onboarding.flow import apply_flavour_choice
    from ziro.state.threads_index import record_turn

    record_turn("u_default_aaaa0001", "u", "default", "hi", flavour="chat")
    record_turn("u_researcher_bbbb0002", "u", "researcher", "hi", flavour="research")

    s = _state(user_id="u", thread_count=99)  # stale, unfiltered tally
    apply_flavour_choice(s, "chat")
    assert s.thread_count == 1  # only the chat-flavour thread counts


def test_apply_flavour_choice_persists_last_flavour(iso):
    """Regression: a flavour chosen at LAUNCH must be remembered so the returning
    user skips the flavour step. Previously only the in-chat /flavour command
    persisted it, so ``apply_flavour_choice`` (the launch-flow path) re-asked
    every time."""
    from ziro_cli.onboarding.flow import apply_flavour_choice
    from ziro.state.users import last_flavour

    s = _state(user_id="u")
    apply_flavour_choice(s, "research")
    assert last_flavour("u") == "research"


def test_apply_flavour_choice_skips_persist_without_user(iso):
    """Guard: no user id ⇒ nothing to key the pref on (build_initial_state can
    apply a flavour flag before a user is resolved) — must not raise."""
    from ziro_cli.onboarding.flow import apply_flavour_choice

    s = _state(user_id=None)
    apply_flavour_choice(s, "research")  # no user ⇒ no persist, no crash
    assert s.flavour == "research"


def test_back_sentinel_is_a_stable_string():
    """B2: pin the exact value — screens/console prompts and the flow
    controller/console loop must all agree on this literal."""
    from ziro_cli.onboarding.flow import BACK

    assert BACK == "__back__"


def test_build_initial_state_rejects_invalid_user_flag(iso, capsys):
    """Regression: an invalid --user (e.g. a legacy dotted pre-F28 id) used to
    propagate touch_user's raw ValueError as a traceback on both interactive
    call sites. build_initial_state must validate BEFORE applying and fail
    fast with a clean stderr message + exit code 1."""
    from ziro_cli.onboarding.flow import build_initial_state

    with pytest.raises(SystemExit) as exc:
        build_initial_state(user_flag="john.doe", agent_flag=None, thread_flag=None)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "invalid user id 'john.doe'" in err
    assert "A-Za-z0-9_-" in err
