"""The ``request_handoff`` core tool — agent-initiated escalation to a human.

Registered like ``save_memory`` (``app/tools/bootstrap.py``) under the ``handoff``
namespace. Unlike ``save_memory`` it does not synthesise a string result up front:
it raises the shared F02 HITL interrupt (``kind="handoff"``) and, on resume,
returns the human operator's authored reply so the ``DynamicToolNode`` wraps it as
the ``ToolMessage`` — the next agent turn already has the human's words in history.

The ``config`` injection mirrors ``save_memory`` exactly
(``Annotated[RunnableConfig, InjectedToolArg]`` + ``config["configurable"]``).
"""

from __future__ import annotations

from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool

from ziro.handoff.models import HandoffConfig


def make_handoff_tools(cfg: HandoffConfig | None = None) -> list:
    """Build the ``request_handoff`` core tool bound to ``cfg`` (for the fallback)."""
    hcfg = cfg or HandoffConfig()

    @tool
    def request_handoff(
        reason: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Escalate this conversation to a human operator when it needs human
        judgement (sensitive personal, financial, legal, or safety matters, or an
        action you must not take alone). Provide a short reason. The human's reply
        is delivered back to the user verbatim."""
        # Imported lazily so a stubbed ``ziro.graph.interrupts.interrupt`` (tests /
        # monkeypatch) and the F02 contract stay the single source of truth.
        from ziro.graph.interrupts import request_handoff as raise_handoff

        thread_id = config.get("configurable", {}).get("thread_id", "")
        # Suspends the graph here; resume value is the operator's InterruptResponse.
        resp = raise_handoff(
            reason,
            {"category": "agent_request", "thread_id": thread_id},
            config=config,
        )
        action = (resp.action or "").strip()
        # Non-interactive auto-resolve parks with the "__queue__" sentinel; blank
        # reply means the operator dismissed. Either way serve the fallback so the
        # user gets a usable message and automation never surfaces a bare sentinel.
        if not action or action == "__queue__":
            return hcfg.fallback_message
        return action

    return [request_handoff]
