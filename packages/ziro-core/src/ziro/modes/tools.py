"""The ``exit_plan_mode`` core tool — the plan-gate escape hatch.

Registered like ``request_handoff``/``ask_user_question`` (``ziro/tools/bootstrap.py``)
under the ``mode`` namespace, but ONLY when the agent's ``ModesConfig`` has a
plan-gate mode (``ModesConfig.has_plan_gate()``) — an agent with no plan-gate
mode never sees this tool at all.

The ``config`` injection mirrors ``request_handoff`` exactly
(``Annotated[RunnableConfig, InjectedToolArg]`` + ``config["configurable"]``).
"""

from __future__ import annotations

from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolArg, tool

from ziro.modes.models import ModesConfig
from ziro.permissions.mode import resolve_spec


def make_mode_tools(modes_config: ModesConfig | None = None) -> list[BaseTool]:
    """Build the ``exit_plan_mode`` core tool bound to ``modes_config``.

    ``modes_config=None`` (the unit-test / no-modes default) makes every call
    resolve to the passthrough spec, so the tool always returns the guard
    message rather than crashing.
    """

    @tool
    def exit_plan_mode(
        plan: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Present your plan for human approval before leaving Plan mode to
        execute it. Only available in Plan mode — call this once you have a
        complete plan ready for review, not for ordinary tool use."""
        spec = resolve_spec(config, modes_config)
        if not spec.plan_gate:
            return "exit_plan_mode is only available in Plan mode."

        # Imported lazily so a stubbed ``ziro.graph.interrupts.interrupt`` (tests /
        # monkeypatch) stays the single source of truth.
        from ziro.graph.interrupts import request_plan_approval

        resp = request_plan_approval(plan)
        if (resp.action or "").strip().lower() != "approve":
            return "Plan rejected — keep refining the plan in Plan mode."

        # Side effect runs only after the interrupt returns (raise_interrupt's
        # docstring: code before it re-runs on every resume).
        assert modes_config is not None  # plan_gate=True implies a real ModesConfig
        exec_mode = spec.exec_mode or modes_config.default_name()
        thread_id = (config.get("configurable") or {}).get("thread_id", "")
        if thread_id:
            from ziro.state.threads_index import set_thread_mode

            set_thread_mode(thread_id, exec_mode)
        return f"Plan approved — proceeding in {exec_mode}:\n{plan}"

    return [exit_plan_mode]
