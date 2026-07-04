"""F28 — the pure launch-flow decision function.

Both renderers (Textual screens, console prompts) run the same loop:
``compute_steps(state)`` → present the FIRST step → fold the answer into the
state → recompute — until no steps remain, then ``finalize`` yields the
``(user, agent, thread)`` trio the engine build needs.

Torch-free and config-free (see the package docstring)."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Final

# B2: the shared "go back one step" sentinel. Screens/console prompts dismiss/
# return this; renderers (ZiroTUI._advance_flow, run_flow_console) interpret it
# to pop the last snapshot off their own history stack and re-present. Chosen as
# a str (not a distinct type) so it slots into the SAME `str | None` dismiss
# channel the pickers already use — user ids are charset-validated
# ([A-Za-z0-9_-]) and thread/agent ids come from real registries, so neither can
# ever collide with this sentinel.
BACK: Final[str] = "__back__"


class Step(str, Enum):
    WIZARD = "wizard"
    USER = "user"
    THREAD = "thread"
    AGENT = "agent"


@dataclass
class FlowState:
    # CLI flags (pre-resolutions)
    user_flag: str | None
    agent_flag: str | None
    thread_flag: str | None
    setup_forced: bool = False  # `ziro setup` — cleared by the wizard on completion
    # environment
    key_present: bool = False
    # progressively resolved
    user_id: str | None = None
    thread_id: str | None = None
    new_thread: bool = False
    agent_id: str | None = None
    # counts for the resolved user / install
    thread_count: int = 0
    agent_count: int = 1


def compute_steps(state: FlowState) -> list[Step]:
    """The remaining steps, in order. Pure — recompute after each answer."""
    steps: list[Step] = []
    if state.setup_forced or not state.key_present:
        steps.append(Step.WIZARD)
    if state.user_id is None:
        steps.append(Step.USER)
        return steps  # thread/agent depend on WHO the user is
    if state.thread_id is None and not state.new_thread and state.thread_count > 0:
        steps.append(Step.THREAD)
    starts_new = state.new_thread or (state.thread_id is None and state.thread_count == 0)
    if state.agent_id is None and starts_new and state.agent_count >= 2:
        steps.append(Step.AGENT)
    return steps


def _refresh_thread_count(state: FlowState) -> None:
    from app.onboarding.threads_index import threads_for

    state.thread_count = len(threads_for(state.user_id)) if state.user_id else 0


def apply_user(state: FlowState, user_id: str) -> None:
    """Fold a resolved user in: touch the registry, refresh their threads."""
    from app.onboarding.users import touch_user

    touch_user(user_id)
    state.user_id = user_id
    from app.onboarding.threads_index import backfill_if_missing

    backfill_if_missing()
    _refresh_thread_count(state)


def apply_thread_choice(state: FlowState, thread_id: str | None) -> None:
    """``None`` ⇒ '+ New thread'; else resume + auto-resolve its agent."""
    if thread_id is None:
        state.new_thread = True
        return
    state.thread_id = thread_id
    if state.agent_id is None:
        from app.onboarding.threads_index import load_index

        entry = load_index().get(thread_id)
        if isinstance(entry, dict) and entry.get("agent"):
            state.agent_id = entry["agent"]


def build_initial_state(
    *, user_flag: str | None, agent_flag: str | None, thread_flag: str | None,
    setup_forced: bool = False,
) -> FlowState:
    """Gather everything cheap + torch-free: env layers, registry, agent count.
    Flags pre-resolve their steps; last_user auto-applies (spec: remember last).

    An explicit ``--user`` is validated BEFORE it is applied: ``touch_user``
    raises ``ValueError`` on a legacy pre-F28 id (e.g. dotted usernames), which
    would otherwise surface as a raw traceback on the two interactive call
    sites (TUI launch, REPL fallback). ``last_user()`` never needs this check —
    only ``touch_user`` ever writes it, and that write is already validated."""
    from app.onboarding.env_store import api_key_present
    from app.onboarding.users import last_user, validate_user_id

    if user_flag is not None and not validate_user_id(user_flag):
        import sys

        print(
            f"error: invalid user id {user_flag!r} — use 1-64 chars of "
            "[A-Za-z0-9_-] (pre-F28 ids with other characters still work with "
            "the headless -p/ziro-once paths)",
            file=sys.stderr,
        )
        raise SystemExit(1)

    state = FlowState(
        user_flag=user_flag, agent_flag=agent_flag, thread_flag=thread_flag,
        setup_forced=setup_forced, key_present=api_key_present(),
    )
    if agent_flag:
        state.agent_id = agent_flag
    try:
        from app.core.agent_profiles import list_agent_profiles

        state.agent_count = max(1, len(list_agent_profiles()))
    except Exception:  # noqa: BLE001 — a broken agent layer must not kill launch
        state.agent_count = 1
    resolved_user = user_flag or last_user()
    if resolved_user:
        apply_user(state, resolved_user)
    if thread_flag:
        apply_thread_choice(state, thread_flag)
    return state


def finalize(state: FlowState) -> tuple[str, str, str | None]:
    """The trio the engine build needs. ``thread_id=None`` means TurnRunner /
    ChatSession mints a fresh one (exactly today's default)."""
    assert state.user_id, "flow finalized without a resolved user"
    agent = state.agent_id
    if agent is None:
        from app.core.agent_profiles import select_profile

        agent = select_profile(None, interactive=False).agent_id
    return state.user_id, agent, state.thread_id
