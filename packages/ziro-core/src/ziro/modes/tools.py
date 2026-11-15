"""The ``exit_plan_mode`` core tool — the plan-gate escape hatch.

Registered like ``request_handoff``/``ask_user_question`` (``ziro/tools/bootstrap.py``)
under the ``mode`` namespace, but ONLY when the agent's ``ModesConfig`` has a
plan-gate mode (``ModesConfig.has_plan_gate()``) — an agent with no plan-gate
mode never sees this tool at all.

The ``config`` injection mirrors ``request_handoff`` exactly
(``Annotated[RunnableConfig, InjectedToolArg]`` + ``config["configurable"]``).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolArg, tool
from loguru import logger

from ziro.modes.models import ModesConfig
from ziro.permissions.mode import resolve_spec


def _plan_title(plan: str) -> str:
    """First non-empty line of the plan, stripped of a leading Markdown ``#``,
    as the human-readable plan name. Empty plan → ``"plan"``."""
    for line in plan.splitlines():
        s = line.strip().lstrip("#").strip()
        if s:
            return s
    return "plan"


def _slug(name: str) -> str:
    """Filesystem-safe stem, bounded to keep the path well under MAX_PATH."""
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-").lower()
    return (s[:50].strip("-") or "plan")


def save_approved_plan(plan: str, *, workspace: Path | None = None) -> Path:
    """Persist an approved plan to ``~/.ziro/projects/<key>/plans/`` as
    ``<UTC-timestamp>-<slug(title)>.md``. Returns the written path.

    ponytail: second-resolution timestamp — two approved plans with the same
    title in the same second collide (last wins). Rare; add microseconds if it
    ever bites.
    """
    from ziro.core.paths import resolve_project_dir
    from ziro.state.fileio import atomic_write_text

    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = resolve_project_dir(workspace) / "plans" / f"{ts}-{_slug(_plan_title(plan))}.md"
    atomic_write_text(path, plan if plan.endswith("\n") else plan + "\n")
    return path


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

        resp = request_plan_approval(plan, config)
        if (resp.action or "").strip().lower() != "approve":
            return "Plan rejected. Keep refining the plan in Plan mode."

        # Side effect runs only after the interrupt returns (raise_interrupt's
        # docstring: code before it re-runs on every resume).
        assert modes_config is not None  # plan_gate=True implies a real ModesConfig
        exec_mode = spec.exec_mode or modes_config.default_name()
        configurable = config.get("configurable") or {}
        thread_id = configurable.get("thread_id", "")
        if thread_id:
            from ziro.state.threads_index import set_thread_mode

            set_thread_mode(thread_id, exec_mode)

        saved = ""
        try:
            ws = configurable.get("workspace")
            path = save_approved_plan(plan, workspace=Path(ws) if ws else None)
            saved = f"\nSaved to: {path}"
        except OSError as exc:  # a write failure must not abort an approved plan
            logger.warning("could not persist approved plan: {}", exc)
        return f"Plan approved, proceeding in {exec_mode}:\n{plan}{saved}"

    return [exit_plan_mode]
