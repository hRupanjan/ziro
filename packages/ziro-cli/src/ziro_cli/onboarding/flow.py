"""F28 — the pure launch-flow decision function.

Both renderers (Textual screens, console prompts) run the same loop:
``compute_steps(state)`` → present the FIRST step → fold the answer into the
state → recompute — until no steps remain, then ``finalize`` yields the
``(user, flavour, agent, thread)`` 4-tuple the engine build needs.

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

# 2026-07-15: the shared "start a fresh thread" sentinel. ThreadPickerScreen
# dismisses this when its "+ New thread" row is chosen; each consumer maps it to
# its own meaning (the launch flow → apply_thread_choice(None); in-chat → mint a
# fresh thread). It exists because the row and Esc previously BOTH dismissed
# None, so an in-chat consumer could not tell "start fresh" from "cancel" — two
# opposite intents. Same plain-str rationale as BACK: it slots into the existing
# `str | None` dismiss channel, and no real thread id can collide with it (ids
# are minted as `{user}_{agent}_{uuid4hex[:8]}`).
NEW: Final[str] = "__new__"


class Step(str, Enum):
    WIZARD = "wizard"
    USER = "user"
    FLAVOUR = "flavour"
    THREAD = "thread"
    AGENT = "agent"


@dataclass
class FlowState:
    # CLI flags (pre-resolutions)
    user_flag: str | None
    agent_flag: str | None
    thread_flag: str | None
    setup_forced: bool = False  # `ziro setup` — cleared by the wizard on completion
    flavour_forced: bool = False  # `ziro flavour` — cleared by the flavour step on completion
    # environment
    key_present: bool = False
    # progressively resolved
    user_id: str | None = None
    # flavour-core: the selected flavour (None ⇒ unresolved, or fewer than 2
    # configured — see compute_steps' skip-when-trivial gate).
    flavour: str | None = None
    thread_id: str | None = None
    new_thread: bool = False
    agent_id: str | None = None
    # counts for the resolved user / install
    thread_count: int = 0
    agent_count: int = 1
    flavour_count: int = 1


def compute_steps(state: FlowState) -> list[Step]:
    """The remaining steps, in order. Pure — recompute after each answer."""
    steps: list[Step] = []
    if state.setup_forced or not state.key_present:
        steps.append(Step.WIZARD)
    if state.user_id is None:
        steps.append(Step.USER)
        return steps  # thread/agent depend on WHO the user is
    # Shown when unresolved, OR forced by `ziro flavour` (re-scope a returning user
    # who already has a remembered flavour). Either way needs ≥2 to be a real choice.
    if (state.flavour_forced or state.flavour is None) and state.flavour_count >= 2:
        steps.append(Step.FLAVOUR)
        return steps  # thread/agent counts are flavour-scoped, like USER above
    if state.thread_id is None and not state.new_thread and state.thread_count > 0:
        steps.append(Step.THREAD)
    starts_new = state.new_thread or (state.thread_id is None and state.thread_count == 0)
    if state.agent_id is None and starts_new and state.agent_count >= 2:
        steps.append(Step.AGENT)
    return steps


def _refresh_thread_count(state: FlowState) -> None:
    from ziro.state.threads_index import threads_for

    state.thread_count = (
        len(threads_for(state.user_id, state.flavour)) if state.user_id else 0
    )


def apply_user(state: FlowState, user_id: str) -> None:
    """Fold a resolved user in: touch the registry, refresh their threads."""
    from ziro.state.users import touch_user

    touch_user(user_id)
    state.user_id = user_id
    from ziro.state.threads_index import backfill_if_missing

    backfill_if_missing()
    _refresh_thread_count(state)


def apply_flavour_choice(state: FlowState, name: str) -> None:
    """Fold a resolved flavour in: set it on the state, activate it process-wide
    (``flavour_runtime`` — so downstream policy overlays AND this same flow's
    agent/thread counts are flavour-scoped from here on), refresh
    ``agent_count`` to that flavour's own member-agent tally, and refresh
    ``thread_count`` to that flavour's own threads (flavour-core, Phase C —
    ``threads_for`` filters by flavour)."""
    from ziro.core.agent_profiles import flavour_agents, get_flavour
    from ziro.core.flavour_runtime import set_active_flavour

    state.flavour = name
    set_active_flavour(get_flavour(name))
    state.agent_count = max(1, len(flavour_agents(name)))
    _refresh_thread_count(state)
    # Remember the pick so a returning user skips the flavour step (spec: remember
    # last flavour). Only the /flavour command persisted this before, so a flavour
    # chosen at LAUNCH was re-asked every time — persist it here too.
    if state.user_id:
        from ziro.state.users import set_last_flavour

        set_last_flavour(state.user_id, name)


def apply_thread_choice(state: FlowState, thread_id: str | None) -> None:
    """``None`` ⇒ '+ New thread'; else resume + auto-resolve its agent."""
    if thread_id is None:
        state.new_thread = True
        return
    state.thread_id = thread_id
    if state.agent_id is None:
        from ziro.state.threads_index import load_index

        entry = load_index().get(thread_id)
        if isinstance(entry, dict) and entry.get("agent"):
            state.agent_id = entry["agent"]


def build_initial_state(
    *, user_flag: str | None, agent_flag: str | None, thread_flag: str | None,
    setup_forced: bool = False, flavour_flag: str | None = None,
    flavour_forced: bool = False,
) -> FlowState:
    """Gather everything cheap + torch-free: env layers, registry, agent count.
    Flags pre-resolve their steps; last_user auto-applies (spec: remember last).

    An explicit ``--user`` is validated BEFORE it is applied: ``touch_user``
    raises ``ValueError`` on a legacy pre-F28 id (e.g. dotted usernames), which
    would otherwise surface as a raw traceback on the two interactive call
    sites (TUI launch, REPL fallback). ``last_user()`` never needs this check —
    only ``touch_user`` ever writes it, and that write is already validated."""
    from ziro.core.ui_prefs import setup_pending
    from ziro.state.env_store import api_key_present
    from ziro.state.users import last_user, validate_user_id

    if user_flag is not None and not validate_user_id(user_flag):
        import sys

        print(
            f"error: invalid user id {user_flag!r}. Use 1-64 chars of "
            "[A-Za-z0-9_-] (pre-F28 ids with other characters still work with "
            "the headless -p/ziro-once paths)",
            file=sys.stderr,
        )
        raise SystemExit(1)

    state = FlowState(
        user_flag=user_flag, agent_flag=agent_flag, thread_flag=thread_flag,
        setup_forced=setup_forced or setup_pending(), flavour_forced=flavour_forced,
        key_present=api_key_present(),
    )
    if agent_flag:
        state.agent_id = agent_flag
    try:
        from ziro.core.agent_profiles import list_agent_profiles

        state.agent_count = max(1, len(list_agent_profiles()))
    except Exception:  # noqa: BLE001 — a broken agent layer must not kill launch
        state.agent_count = 1
    try:
        from ziro.core.agent_profiles import all_flavours

        state.flavour_count = max(1, len(all_flavours()))
    except Exception:  # noqa: BLE001 — a broken flavour layer must not kill launch
        state.flavour_count = 1
    resolved_user = user_flag or last_user()
    if resolved_user:
        apply_user(state, resolved_user)
    # flavour resolution runs AFTER the user is known: an explicit --flavour
    # always wins; the per-user remembered flavour is only checked once we
    # actually have a user id to look it up against.
    resolved_flavour = flavour_flag
    if resolved_flavour is None and state.user_id is not None:
        from ziro.state.users import last_flavour

        resolved_flavour = last_flavour(state.user_id)
    if resolved_flavour:
        apply_flavour_choice(state, resolved_flavour)
    if thread_flag:
        apply_thread_choice(state, thread_flag)
    return state


def finalize(state: FlowState) -> tuple[str, str | None, str, str | None]:
    """The quartet the engine build needs: (user, flavour, agent, thread).
    ``thread_id=None`` means TurnRunner / ChatSession mints a fresh one (exactly
    today's default). ``flavour`` may be ``None`` when fewer than 2 flavours are
    configured (the FLAVOUR step is skipped as trivial) — agent resolution then
    falls straight to ``select_profile``, matching pre-flavour behavior."""
    assert state.user_id, "flow finalized without a resolved user"
    agent = state.agent_id
    if agent is None:
        if state.flavour:
            from ziro.core.agent_profiles import get_flavour

            agent = get_flavour(state.flavour).default_agent
        else:
            from ziro.core.agent_profiles import select_profile

            agent = select_profile(None, interactive=False).agent_id
    return state.user_id, state.flavour, agent, state.thread_id
