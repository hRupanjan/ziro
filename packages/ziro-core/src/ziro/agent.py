"""``Ziro`` — the public facade over the F12 ``TurnRunner`` shared turn core.

No new turn logic: resolve a profile (by ``agent=``), open the store/checkpointer,
build the graph, and drive turns through ``TurnRunner.run_turn`` — the same path
the TUI and ``-p`` use. Sync methods bridge to the async core on a private daemon
loop; async methods await it directly.

**One-loop rule (replan C5).** A single ``Ziro`` instance is either driven all-sync
(``chat``/``stream``/``open``/``close``) or all-async (``achat``/``astream`` under
``async with``) — never mixed. The sync API funnels *everything* (open, turn,
close) through one private loop; the async API stays on the caller's loop. Mixing
them would use the async ``AsyncSqliteSaver`` checkpointer across two event loops,
which raises. A guard below fails loudly instead of corrupting state.

**Torch-free import.** Heavy imports (``TurnRunner``, the graph stack → torch) are
done inside methods, so ``import ziro`` / ``import ziro.agent`` pull no torch until
you actually construct or drive a ``Ziro``.
"""
from __future__ import annotations

import asyncio
import threading
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, Iterator, Optional

from ziro.capabilities.handle import CapabilitiesHandle
from ziro.types import StreamEvent

if TYPE_CHECKING:
    from ziro.runtime.runner import TurnResult, TurnRunner
    from ziro.graph.interrupts import InterruptRequest, InterruptResponse

    InterruptHandler = Callable[[InterruptRequest], InterruptResponse]


class Ziro:
    """A reusable agent session. Open it (context manager or ``.open()``), then
    ``chat`` / ``achat`` / ``stream`` / ``astream``. Mount the compiled graph into a
    host LangGraph via ``.graph`` / ``.as_runnable()``.

    Args:
        user: user id (scopes long-term memory).
        agent: agent id to run (None → the manifest/picker default, non-interactive).
        flavour: reserved (F22); passing it now raises NotImplementedError.
        thread: resume a thread by id (None → a fresh thread).
        model: OpenRouter model override (None → the agent's meta / env default).
        provider: reserved (set the provider in the agent's meta.yaml for now).
        reasoning_effort: high|medium|low|off (None → env / meta default).
        on_interrupt: called for a mid-turn HITL interrupt (permission ``ask`` /
            handoff / clarify). Default = fail-closed deny (the ``chat_once`` posture).
    """

    def __init__(
        self,
        *,
        user: str,
        agent: Optional[str] = None,
        flavour: Optional[str] = None,
        thread: Optional[str] = None,
        model: Optional[str] = None,
        provider: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        on_interrupt: "Optional[InterruptHandler]" = None,
    ) -> None:
        if flavour is not None:
            raise NotImplementedError("flavour selection lands in F22; pass agent=… for now")
        if provider is not None:
            raise NotImplementedError(
                "per-instance provider override is not wired yet — set `provider:` in "
                "the agent's meta.yaml"
            )
        from ziro.runtime.runner import TurnRunner  # lazy: pulls the graph stack (torch)

        self._runner: "TurnRunner" = TurnRunner(
            user,
            agent=agent,
            thread_id=thread,
            interactive=False,
            model=model,
            reasoning_effort=reasoning_effort,
        )
        self._on_interrupt = on_interrupt
        self._stack: Optional[AsyncExitStack] = None
        self._opened = False
        # A private daemon loop so the SYNC API can drive the async core without the
        # caller being on an event loop (the TUI's pattern).
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(
            target=self._loop.run_forever, name="ziro-sdk", daemon=True
        )
        self._loop_thread.start()
        # The loop the session was opened on — the one-loop guard compares against it.
        self._session_loop: Optional[asyncio.AbstractEventLoop] = None

    # ---- interrupt renderer ------------------------------------------------

    def _renderer(self) -> "InterruptHandler":
        if self._on_interrupt is not None:
            return self._on_interrupt
        from ziro.graph.interrupts import render_non_interactive  # fail-closed deny

        return render_non_interactive

    # ---- lifecycle ---------------------------------------------------------

    def _submit(self, coro: Any) -> Any:
        """Run a coroutine on the private loop from a sync caller and block."""
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    def _check_loop(self) -> None:
        """One-loop guard: a turn must run on the same loop that opened the session."""
        if not self._opened:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._session_loop is not None and running is not self._session_loop:
            raise RuntimeError(
                "Ziro was opened on a different event loop. Use one instance either "
                "all-sync (chat/stream) or all-async (async with … achat/astream), "
                "never both."
            )

    async def _aopen(self) -> "Ziro":
        if not self._opened:
            self._session_loop = asyncio.get_running_loop()
            self._stack = AsyncExitStack()
            await self._stack.enter_async_context(self._runner.session())
            self._opened = True
        return self

    async def _aclose(self) -> None:
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
        self._opened = False
        self._session_loop = None

    def open(self) -> "Ziro":
        """Sync open: build the graph + open store/checkpointer on the private loop."""
        self._submit(self._aopen())
        return self

    def close(self) -> None:
        if self._opened:
            self._submit(self._aclose())
        self._loop.call_soon_threadsafe(self._loop.stop)

    def __enter__(self) -> "Ziro":
        return self.open()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    async def __aenter__(self) -> "Ziro":
        return await self._aopen()

    async def __aexit__(self, *exc: Any) -> None:
        await self._aclose()
        self._loop.call_soon_threadsafe(self._loop.stop)

    # ---- turn API (all delegate to TurnRunner) -----------------------------

    async def achat(self, message: str, *, attach: Optional[list[str]] = None) -> str:
        result = await self.aturn(message, attach=attach)
        return result.reply

    def chat(self, message: str, *, attach: Optional[list[str]] = None) -> str:
        return self._submit(self.achat(message, attach=attach))

    async def aturn(self, message: str, *, attach: Optional[list[str]] = None) -> "TurnResult":
        """Full ``TurnResult`` (guardrail flags, interrupts, raw state).
        ``to_json()`` is the exact chat_once contract."""
        await self._aopen()
        self._check_loop()
        human, _ = self._runner.make_human(message, attach)
        return await self._runner.run_turn(human, renderer=self._renderer())

    def turn(self, message: str, *, attach: Optional[list[str]] = None) -> "TurnResult":
        return self._submit(self.aturn(message, attach=attach))

    async def astream(
        self, message: str, *, attach: Optional[list[str]] = None
    ) -> AsyncIterator[StreamEvent]:
        """Stream the turn's incremental token/state events, then complete."""
        await self._aopen()
        self._check_loop()
        human, _ = self._runner.make_human(message, attach)
        queue: "asyncio.Queue[Optional[StreamEvent]]" = asyncio.Queue()

        def _sink(event: StreamEvent) -> None:
            queue.put_nowait(event)

        async def _drive() -> None:
            try:
                await self._runner.run_turn(human, renderer=self._renderer(), on_event=_sink)
            finally:
                queue.put_nowait(None)  # sentinel: turn done

        task = asyncio.ensure_future(_drive())
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
        finally:
            await task

    def stream(
        self, message: str, *, attach: Optional[list[str]] = None
    ) -> Iterator[StreamEvent]:
        """Sync stream: drain the async stream over the private loop."""
        agen = self.astream(message, attach=attach)
        while True:
            try:
                yield self._submit(agen.__anext__())
            except StopAsyncIteration:
                break

    # ---- session control ---------------------------------------------------

    @property
    def thread_id(self) -> str:
        return self._runner.thread_id

    @property
    def agent_id(self) -> str:
        return self._runner.profile.agent_id

    def use_agent(self, agent_id: str) -> None:
        """Switch agent (fresh thread, rebuilt graph) — TurnRunner.switch_agent."""
        self._submit(self._runner.switch_agent(agent_id))

    def use_model(self, model: str) -> None:
        """Override the model and rebuild — TurnRunner.switch_model."""
        self._submit(self._runner.switch_model(model))

    def use_thread(self, thread_id: str) -> None:
        """Resume a thread by id (no rebuild) — TurnRunner.switch_thread."""
        self._runner.switch_thread(thread_id)

    def use_flavour(self, name: str) -> None:
        """STUB (F22): apply a capability-preset bundle + swap the default agent."""
        raise NotImplementedError("flavour switching lands in F22")

    # ---- capability handle (stub interface; F21 fills it) ------------------

    @property
    def capabilities(self) -> CapabilitiesHandle:
        return CapabilitiesHandle(self._runner)

    # ---- embedding: mount as a sub-graph in a host LangGraph / FastAPI app --

    @property
    def graph(self) -> Any:
        """The live compiled LangGraph (a Runnable) — includes THIS session's
        checkpointer. Requires the session to be open. For mounting inside a host
        graph that owns its own persistence, prefer ``as_runnable()``."""
        if not self._opened:
            self.open()
        return self._runner.graph

    def as_runnable(self) -> Any:
        """A compiled LangGraph Runnable with **no checkpointer**, for composition
        into a host graph that provides its own persistence (avoids a
        nested-checkpointer conflict). The host must supply the ``configurable``
        keys the graph reads: ``thread_id`` / ``user_id`` / ``agent_id``."""
        if not self._opened:
            self.open()
        from ziro.graph.graph import build_graph

        r = self._runner
        assert r._store is not None  # open() ran session(), which sets the store
        return build_graph(
            r._build_llm(), r._store, None, registry=r._registry, profile=r.profile
        )
