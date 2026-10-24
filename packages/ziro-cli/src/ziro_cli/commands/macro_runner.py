"""Finish a queued ``#`` plugin macro before its turn: run trusted shell blocks and
``context: fork`` skills, then hand the front-end the message to drive (or ``None``).

Shared by the TUI and the REPL, which differ only in how they approve a block, how
they marshal a coroutine onto the graph loop and how they print a notice. Nothing
here writes stdout or stderr itself: ``notify`` is the front-end's channel."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Protocol, TypeVar

if TYPE_CHECKING:
    from langchain_core.messages import HumanMessage

    from ziro.plugins.invocables import PendingMacro
    from ziro.plugins.shell_blocks import ApproveFn
    from ziro.subagents.fork import ForkOutcome

T = TypeVar("T")


class Submit(Protocol):
    """Runs a coroutine where the graph lives (the TUI's graph loop, or inline in the REPL)."""

    def __call__(self, coro: Coroutine[object, object, T]) -> Awaitable[T]: ...


async def finish_pending_macro(
    session: object,
    macro: "PendingMacro",
    *,
    approve: "ApproveFn",
    submit: Submit,
    notify: Callable[[str], None],
) -> "HumanMessage | None":
    from langchain_core.messages import HumanMessage

    from ziro.core import trust
    from ziro.graph.state import TURN_OVERRIDES_KEY
    from ziro.plugins import shell_blocks
    from ziro.plugins.invocables import fill_shell_outputs, turn_overrides
    from ziro.subagents import fork

    inv, rendered = macro.invocable, macro.rendered
    name = inv.name
    tags: dict[str, object] = {"ziro_plugin_command": name, "ziro_plugin_args": macro.args, "ziro_plugin_id": inv.plugin_id}
    config = getattr(session, "config", None) or {}
    try:
        text = rendered.text
        if rendered.commands:
            headless = (config.get("configurable") or {}).get("plugins_headless", True) is not False
            outputs = await shell_blocks.run_shell_blocks(
                rendered.commands,
                plugin_id=inv.plugin_id,
                session=session,  # type: ignore[arg-type]
                approve=approve,
                submit=submit,
                trusted=await asyncio.to_thread(  # a tree hash stays off the UI loop
                    trust.plugin_dangerous_allowed,
                    inv.plugin_id, inv.plugin_root, headless=headless, entry=inv.trust_entry),
            )
            text = fill_shell_outputs(rendered, outputs)
        if inv.frontmatter.context == "fork":
            outcome = await submit(_fork(session, macro, text))
            if outcome.handle is not None:
                notify(f"#{name} started in the background as {outcome.handle}; its result arrives as a subagent notice")
                return None
            return HumanMessage(content=fork.render_fork_result(name, outcome), additional_kwargs=tags)
    except shell_blocks.MacroAborted as exc:
        notify(f"#{name} aborted: {exc.message}")
        return None
    if (overrides := turn_overrides(inv)) is not None:
        tags[TURN_OVERRIDES_KEY] = overrides
    return HumanMessage(content=text, additional_kwargs=tags)


async def _fork(session: object, macro: "PendingMacro", text: str) -> "ForkOutcome":
    from ziro.subagents import fork

    state: dict[str, object] = {}
    graph = getattr(session, "graph", None)
    if graph is not None:
        try:
            state = dict((await graph.aget_state(session.config)).values)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - no state means no spawn ledger to pad
            state = {}
    return await fork.run_skill_fork(
        macro.invocable,
        text,
        spawn_ctx=getattr(session, "spawn_ctx", None),
        config=session.config,  # type: ignore[attr-defined]
        parent_profile=session.profile,  # type: ignore[attr-defined]
        state=state,
    )
