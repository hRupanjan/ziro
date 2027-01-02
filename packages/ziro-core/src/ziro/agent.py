"""``Agent`` — the public facade over the F12 ``TurnRunner`` shared turn core.

No new turn logic: resolve a profile (by ``agent=`` YAML id, or an injected
``AgentSpec`` via ``create_agent``), open the store/checkpointer, build the
graph, and drive turns through ``TurnRunner.run_turn`` — the same path the TUI
and ``-p`` use. Sync methods bridge to the async core on a private daemon
loop; async methods await it directly.

**One-loop rule (replan C5).** A single ``Agent`` instance is either driven all-sync
(``chat``/``stream``/``open``/``close``) or all-async (``achat``/``astream`` under
``async with``) — never mixed. The sync API funnels *everything* (open, turn,
close) through one private loop; the async API stays on the caller's loop. Mixing
them would use the async ``AsyncSqliteSaver`` checkpointer across two event loops,
which raises. A guard below fails loudly instead of corrupting state.

**Torch-free import.** Heavy imports (``TurnRunner``, the graph stack → torch) are
done inside methods, so ``import ziro`` / ``import ziro.agent`` pull no torch until
you actually construct (with a ``user=``) or drive an ``Agent``.
"""
from __future__ import annotations

import asyncio
import threading
import warnings
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncIterator,
    Callable,
    Iterator,
    Optional,
    Sequence,
    Union,
    cast,
)

from ziro.capabilities.handle import CapabilitiesHandle
from ziro.spec import AgentSpec, Guardrails, PluginConfig, ToolConfig
from ziro.types import StreamEvent

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool
    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.store.base import BaseStore
    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener

    from ziro.compaction.models import CompactionConfig
    from ziro.agents_md import AgentsMdConfig
    from ziro.context import ContextProvider
    from ziro.hooks.events import EventChannel
    from ziro.hooks.models import Hook, HooksConfig, HookSpec
    from ziro.llm.adapter import LLMAdapter
    from ziro.memory.extract import ExtractFn
    from ziro.memory.models import MemoryConfig
    from ziro.memory.provider import MemoryProvider
    from ziro.permissions.models import PermissionPolicy
    from ziro.queue.models import QueuedJob
    from ziro.queue.session import TurnSteers
    from ziro.queue.worker import JobRegistry, WorkerPool
    from ziro.runtime.runner import TurnResult, TurnRunner
    from ziro.graph.interrupts import InterruptRequest, InterruptResponse
    from ziro.graph.approvals import PendingRequest
    from ziro.sources import SkillDiscovery, Source
    from ziro.subagents.models import SpawnPolicy

    InterruptHandler = Callable[[InterruptRequest], InterruptResponse]


class Agent:
    """A reusable agent session over an ``AgentSpec`` (code-first) or a YAML
    agent id. ``user`` binds at construction OR on the first turn
    (``agent.chat("hi", user="alice")``); one instance = one user.

    ``use_agent()`` switches to a YAML-registry agent even on a spec-driven
    instance (that is what the underlying switch does).

    Args:
        spec: an ``AgentSpec`` (code-first, via ``create_agent``), or ``None``
            for the YAML-registry path (``agent=``/``model=``).
        user: user id (scopes long-term memory). May be omitted here and
            supplied on the first ``chat``/``turn``/``stream`` call instead.
        agent: agent id to run (None → the manifest/picker default, non-interactive).
        flavour: reserved (F22); passing it now raises NotImplementedError.
        thread: resume a thread by id (None → a fresh thread).
        model: OpenRouter model override (None → the agent's meta / env default).
        provider: reserved (set the provider in the agent's meta.yaml for now).
        reasoning_effort: high|medium|low|off (None → env / meta default).
        on_interrupt: called for a mid-turn HITL interrupt (permission ``ask`` /
            handoff / clarify). If a handler answers automatically rather than from a
            person, return ``InterruptResponse(source="policy")`` so session grants
            cannot be written. Default = fail-closed deny (the ``chat_once`` posture).
    """

    def __init__(
        self,
        spec: AgentSpec | None = None,
        *,
        user: Optional[str] = None,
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
                "per-instance provider override is not wired yet: set `provider:` in "
                "the agent's meta.yaml (or build a custom LLMAdapter and pass llm=)"
            )
        if spec is not None and (agent is not None or model is not None):
            raise ValueError("pass either spec= (code-first) or agent=/model= (YAML), not both")
        self._spec = spec
        self._agent_arg = agent
        self._model_arg = model
        self._effort_arg = reasoning_effort
        self._thread_arg = thread
        self._user = user
        self._runner: "TurnRunner | None" = None
        self._approval_consumer: asyncio.Task[None] | None = None
        self._turns: set[asyncio.Future[Any]] = set()  # running turns: aclose settles them first
        from ziro.hooks.events import EventChannel  # light: no torch

        self._events = EventChannel()
        self._on_interrupt = on_interrupt
        self._stack: Optional[AsyncExitStack] = None
        self._opened = False
        # F58: the SDK's own steers-only session queue. A steer the running turn
        # takes lands in that turn; one it never takes is handed back at turn end
        # (``TurnResult.undelivered_steers``), because the SDK has no consumer for a
        # late steer and must never send a message by itself.
        from ziro.queue.session import SessionQueue  # light: no torch

        self._steer_queue = SessionQueue()
        #: The handles of the turns running now (guarded by ``_steer_lock``); a steer
        #: is accepted only while one is open, and may come from any thread.
        self._steer_turns: set["TurnSteers"] = set()
        self._steer_lock = threading.Lock()
        # Background jobs (3.2): one lazily built worker pool + its registry, and
        # the host-job handles this Agent registered (dropped at close).
        self._pool: "WorkerPool | None" = None
        self._jobs: "JobRegistry | None" = None
        self._handles: set[str] = set()
        # A private daemon loop so the SYNC API can drive the async core without the
        # caller being on an event loop (the TUI's pattern).
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(
            target=self._loop.run_forever, name="ziro-sdk", daemon=True
        )
        self._loop_thread.start()
        # The loop the session was opened on — the one-loop guard compares against it.
        self._session_loop: Optional[asyncio.AbstractEventLoop] = None
        if user is not None:
            self._ensure_runner()

    # ---- runner construction (lazy — this is where torch loads) -----------

    def _ensure_runner(self) -> "TurnRunner":
        if self._runner is not None:
            return self._runner
        if self._user is None:
            raise RuntimeError(
                "no user bound: pass user= to the constructor or to the first "
                "chat/turn/stream call"
            )
        from ziro.runtime.runner import TurnRunner  # lazy: pulls the graph stack (torch)

        extra: dict = {}
        effort = self._effort_arg
        if self._spec is not None:
            from langgraph.store.base import BaseStore

            from ziro.profiles.spec_profile import SpecProfile

            spec = self._spec
            extra["profile"] = SpecProfile(spec)
            if spec.llm is not None and not isinstance(spec.llm, str):
                extra["llm"] = spec.llm
            # Only a BaseStore is THE long-term store. A MemoryProvider stays with
            # the profile (SpecProfile.host_memory_provider) and the session opens
            # its own store for everything else; a MemoryConfig is pure policy.
            if isinstance(spec.memory, BaseStore):
                extra["store"] = spec.memory
            if spec.checkpointer is not None:
                extra["checkpointer"] = spec.checkpointer
            effort = effort or spec.reasoning_effort
            extra["secret_store"] = spec.secret_store
            extra["on_usage"] = spec.on_usage
        self._runner = TurnRunner(
            self._user,
            agent=self._agent_arg,
            thread_id=self._thread_arg,
            interactive=False,
            model=self._model_arg,
            reasoning_effort=effort,
            events=self._events,
            **extra,
        )
        return self._runner

    def _bind_user(self, user: Optional[str]) -> None:
        if user is not None:
            if self._user is None:
                self._user = user
            elif user != self._user:
                raise RuntimeError(
                    f"this Agent instance is bound to user '{self._user}'; "
                    "create another instance (or a gateway session) for a second user"
                )
        self._ensure_runner()

    # ---- interrupt renderer ------------------------------------------------

    def _renderer(self) -> "InterruptHandler":
        if self._on_interrupt is not None:
            return self._on_interrupt
        from ziro.graph.interrupts import render_non_interactive  # fail-closed deny

        return render_non_interactive

    # ---- approval polling (F45 phase 3) -------------------------------------

    def requests(self) -> "list[PendingRequest]":
        """List the approval queue's pending requests, a frozen view each
        (``seq``, ``req``, ``depth``, ``lineage``). For hosts that poll instead of
        passing ``on_interrupt``; answer one with :meth:`answer`."""
        from ziro.graph.approvals import PendingRequest

        queue = self._ensure_runner().queue
        return [
            PendingRequest(seq=p.seq, req=p.req, depth=p.depth, lineage=p.lineage)
            for p in queue.items()
        ]

    def answer(self, seq: int, resp: "InterruptResponse") -> bool:
        """Answer the queued request with sequence ``seq``; ``False`` when it is
        already gone (answered or cancelled)."""
        return self._ensure_runner().queue.answer(seq, resp)

    # ---- F58: steering a running turn ---------------------------------------

    def steer(self, text: str) -> bool:
        """Send ``text`` into the turn that is running now.

        ``True`` only while ``aturn`` / ``achat`` / ``astream`` is running: the text
        is queued for that turn, which takes it at its next safe point (before its
        next model call) and carries on with the task instead of restarting.
        ``False`` when no turn is running; nothing is queued then, because the SDK
        never sends a message by itself: use ``chat`` / ``aturn`` for that.

        Safe from any thread (a host thread steering while the turn runs on the
        event loop is the normal case). A steer that arrives after the turn's last
        model call is handed back rather than dropped: in
        ``TurnResult.undelivered_steers`` for ``aturn``, and as one last
        ``{"type": "undelivered_steers", "steers": [...]}`` event for ``astream``.
        ``achat``/``chat`` return only the reply, so a late steer there cannot be
        handed back: it is dropped and a warning is logged. Use ``aturn`` or
        ``astream`` when late steers matter. A turn that raises returns nothing
        to hand a steer back in either, so ``aturn``/``achat`` drop its leftover
        steers and log a warning naming how many.
        """
        with self._steer_lock:
            if not self._steer_turns:
                return False
            self._steer_queue.put("steer", text)
        return True

    def _begin_steer_turn(self) -> "TurnSteers":
        """Open a steer handle for the turn about to run and make it the graph's source.

        The handle goes on the runner before the graph is invoked, so ``agent_node``
        takes this turn's steers through it and no other turn's.
        """
        runner = self._ensure_runner()
        handle = self._steer_queue.begin_turn()
        with self._steer_lock:
            self._steer_turns.add(handle)
            runner.steer_source = handle
        return handle

    def _finish_steer_turn(self, handle: "TurnSteers") -> list[str]:
        """Close a turn's handle, settle it, and hand back the steers it never took.

        The close comes first, so a step that outlives the turn cannot take a steer
        after this point; then the settle keeps what the turn's state recorded as
        delivered and restores the rest. Only when no other turn is running are the
        leftovers removed and returned. Idempotent: a stream its consumer abandoned
        settles once, and a second call for the same handle does nothing.
        """
        runner = self._runner
        tokens: set[str] = set()
        undelivered: list[str] = []
        try:
            try:
                self._steer_queue.close_turn(handle)
                if runner is not None:
                    tokens = set(getattr(runner, "last_delivered_tokens", ()) or ())
            finally:
                self._steer_queue.settle(handle, tokens)
        finally:
            with self._steer_lock:
                was_running = handle in self._steer_turns
                self._steer_turns.discard(handle)
                if runner is not None and runner.steer_source is handle:
                    runner.steer_source = None
                if was_running and not self._steer_turns:
                    undelivered = self._take_waiting_steers()
        return undelivered

    def _take_waiting_steers(self) -> list[str]:
        """Remove every steer still waiting and return its text, oldest first.

        Callers hold ``_steer_lock``, so no turn can start (and no steer can be
        queued for one) between the last turn's end and this removal."""
        texts: list[str] = []
        for item in self._steer_queue.items():
            if item.kind != "steer" or item.in_flight:
                continue
            if isinstance(item.payload, str) and self._steer_queue.drop_item(item.id):
                texts.append(item.payload)
        return texts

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
                "Agent was opened on a different event loop. Use one instance either "
                "all-sync (chat/stream) or all-async (async with … achat/astream), "
                "never both."
            )

    async def _aopen(self) -> "Agent":
        if not self._opened:
            runner = self._ensure_runner()
            self._session_loop = asyncio.get_running_loop()
            self._events.bind_turn_loop(self._session_loop)
            self._stack = AsyncExitStack()
            await self._stack.enter_async_context(runner.session())
            self._opened = True
            open_session = getattr(runner, "open_session", None)
            if open_session is not None:
                self._approval_consumer = await open_session(self._renderer())
        return self

    def _track(self, turn: "asyncio.Future[Any]") -> "asyncio.Future[Any]":
        self._turns.add(turn)
        turn.add_done_callback(self._turns.discard)
        return turn

    async def _aclose(self) -> None:
        turns = list(self._turns)
        for turn in turns:  # a prompt still open: its TurnScope must unwind before the stores close
            turn.cancel()
        await asyncio.gather(*turns, return_exceptions=True)
        queue = getattr(self._runner, "queue", None)
        if queue is not None:
            queue.close()
        if self._approval_consumer is not None:
            self._approval_consumer.cancel()
            with suppress(asyncio.CancelledError):
                await self._approval_consumer
            self._approval_consumer = None
        if self._pool is not None:
            await self._pool.stop()
            self._pool = None
            self._jobs = None
        if self._handles:
            from ziro.queue.host_jobs import drop_host_job

            for handle in self._handles:
                drop_host_job(handle)
            self._handles.clear()
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
        self._opened = False
        self._session_loop = None

    def open(self) -> "Agent":
        """Sync open: build the graph + open store/checkpointer on the private loop."""
        self._submit(self._aopen())
        return self

    def close(self) -> None:
        if self._opened:
            self._submit(self._aclose())
        self._loop.call_soon_threadsafe(self._loop.stop)

    def __enter__(self) -> "Agent":
        return self.open()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    async def __aenter__(self) -> "Agent":
        return await self._aopen()

    async def __aexit__(self, *exc: Any) -> None:
        await self._aclose()
        self._loop.call_soon_threadsafe(self._loop.stop)

    # ---- turn API (all delegate to TurnRunner) -----------------------------

    async def achat(
        self, message: str, *, attach: Optional[list[str]] = None, user: Optional[str] = None
    ) -> str:
        result = await self.aturn(message, attach=attach, user=user)
        if result.undelivered_steers:
            from loguru import logger

            logger.warning(
                "{} steer(s) arrived after the turn's last model call and were dropped "
                "(achat returns only the reply; use aturn or astream to get them back)",
                len(result.undelivered_steers),
            )
        return result.reply

    def chat(
        self, message: str, *, attach: Optional[list[str]] = None, user: Optional[str] = None
    ) -> str:
        return self._submit(self.achat(message, attach=attach, user=user))

    async def aturn(
        self, message: str, *, attach: Optional[list[str]] = None, user: Optional[str] = None
    ) -> "TurnResult":
        """Full ``TurnResult`` (guardrail flags, interrupts, raw state).
        ``to_json()`` is the exact chat_once contract.
        ``undelivered_steers`` lists any :meth:`steer` text the turn never took.

        Raises ``ziro.runtime.turns.TurnBusy`` when another ziro process is running a turn on this
        thread (it holds the thread's lease): nothing ran and the other turn is untouched. Wait and
        retry, or use another thread."""
        self._bind_user(user)
        await self._aopen()
        self._check_loop()
        runner = self._ensure_runner()
        human, _ = runner.make_human(message, attach)
        handle = self._begin_steer_turn()
        undelivered: list[str] = []
        completed = False
        try:
            result = await self._track(
                asyncio.ensure_future(runner.run_turn(human, renderer=self._renderer()))
            )
            completed = True
        finally:
            undelivered = self._finish_steer_turn(handle)
            if not completed and undelivered:
                # The turn raised: there is no result to hand the steers back
                # in, so the drop is logged rather than silent.
                from loguru import logger

                logger.warning(
                    "{} steer(s) were dropped because the turn raised before taking them",
                    len(undelivered),
                )
        result.undelivered_steers = undelivered
        return result

    def turn(
        self, message: str, *, attach: Optional[list[str]] = None, user: Optional[str] = None
    ) -> "TurnResult":
        """Blocking ``aturn``; raises ``ziro.runtime.turns.TurnBusy`` under the same condition."""
        return self._submit(self.aturn(message, attach=attach, user=user))

    async def aresume_cut_off(self, *, user: Optional[str] = None) -> "TurnResult | None":
        """Explicitly offer to continue a turn left open by a dead process."""
        self._bind_user(user)
        await self._aopen()
        self._check_loop()
        runner = self._ensure_runner()
        return await self._track(asyncio.ensure_future(runner.resume_pending(self._renderer())))

    def resume_cut_off(self, *, user: Optional[str] = None) -> "TurnResult | None":
        return self._submit(self.aresume_cut_off(user=user))

    async def astream(
        self, message: str, *, attach: Optional[list[str]] = None, user: Optional[str] = None
    ) -> AsyncIterator[StreamEvent]:
        """Stream the turn's incremental token/state events, then complete."""
        self._bind_user(user)
        await self._aopen()
        self._check_loop()
        runner = self._ensure_runner()
        human, _ = runner.make_human(message, attach)
        queue: "asyncio.Queue[Optional[StreamEvent]]" = asyncio.Queue()

        def _sink(event: StreamEvent) -> None:
            queue.put_nowait(event)

        async def _drive() -> None:
            try:
                await runner.run_turn(human, renderer=self._renderer(), on_event=_sink)
            finally:
                queue.put_nowait(None)  # sentinel: turn done

        handle = self._begin_steer_turn()
        task = self._track(asyncio.ensure_future(_drive()))
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
            undelivered = self._finish_steer_turn(handle)
            if undelivered:
                yield {"type": "undelivered_steers", "steers": undelivered}
        finally:
            try:
                await task
            finally:
                # A closed or abandoned stream still settles; its leftovers have
                # no event left to ride, so the drop is logged rather than silent.
                dropped = self._finish_steer_turn(handle)
                if dropped:
                    from loguru import logger

                    logger.warning(
                        "{} steer(s) were dropped because the stream ended before taking them",
                        len(dropped),
                    )

    def stream(
        self, message: str, *, attach: Optional[list[str]] = None, user: Optional[str] = None
    ) -> Iterator[StreamEvent]:
        """Sync stream: drain the async stream over the private loop."""
        agen = self.astream(message, attach=attach, user=user)
        while True:
            try:
                yield self._submit(agen.__anext__())
            except StopAsyncIteration:
                break

    # ---- background jobs (embeddable sources 3.2) ---------------------------

    async def asubmit(self, prompt: str, *, thread: str | None = None) -> str:
        """Enqueue ``prompt`` as a durable background job and return its job id.

        Opens the session first and lazily builds ONE worker pool. A spec-driven
        agent (any ``create_agent``) always submits a HOST job carrying its own
        profile/llm/libraries: a spec agent has no config identity a restart could
        resolve. A YAML agent (``agent=``) submits a config job.
        ``QueueConfig.enabled`` is not consulted: calling submit is the host's
        opt-in."""
        await self._aopen()
        runner = self._ensure_runner()
        user = self._user or "default"
        if self._pool is None or self._jobs is None:
            from ziro.queue.worker import JobRegistry, WorkerPool

            store = cast("BaseStore", runner._store)
            self._jobs = JobRegistry(store)
            self._pool = WorkerPool(
                runner.profile.load_queue_config(),
                self._jobs,
                store=store,
                checkpointer=cast("BaseCheckpointSaver", runner._checkpointer),
            )
            await self._pool.start(user, reserve=1, keep_thread=thread)  # a slot for the job submitted below
        # One provider/model pair for the job (the runner's own llm resolution).
        host_handle: str | None = None
        agent_id = runner.profile.agent_id
        if self._spec is not None:
            from ziro.queue.host_jobs import HostJobBinding, register_host_job

            host_handle = register_host_job(
                HostJobBinding(
                    skill_library=runner.profile.skill_library,
                    subagent_library=runner.profile.subagent_library,
                    profile=runner.profile,
                    llm=runner._build_llm(),
                    secret_store=runner.secret_store,
                    on_usage=runner.on_usage,
                )
            )
            self._handles.add(host_handle)
        elif self._agent_arg is not None:
            agent_id = self._agent_arg
        job = await self._pool.submit(
            user_id=user,
            agent_id=agent_id,
            message=prompt,
            thread_id=thread,
            workspace=runner._build_config()["configurable"].get("workspace"),
            host_handle=host_handle,
        )
        return job.job_id

    def submit(self, prompt: str, *, thread: str | None = None) -> str:
        """Sync ``asubmit`` over the private loop."""
        return self._submit(self.asubmit(prompt, thread=thread))

    def job(self, job_id: str) -> "QueuedJob | None":
        """The job record for ``job_id`` under this agent's user, or ``None``."""
        if self._jobs is None:
            return None
        return self._jobs.get(self._user or "default", job_id)

    # ---- session control -----------------------------------------------------

    @property
    def thread_id(self) -> str:
        return self._ensure_runner().thread_id

    @property
    def agent_id(self) -> str:
        return self._ensure_runner().profile.agent_id

    def use_agent(self, agent_id: str) -> None:
        """Switch agent (fresh thread, rebuilt graph) — TurnRunner.switch_agent."""
        self._submit(self._ensure_runner().switch_agent(agent_id))

    def use_model(self, model: str) -> None:
        """Override the model and rebuild — TurnRunner.switch_model.

        No-op on a spec-driven agent whose spec injected an ``LLMAdapter``
        object as ``llm``: the injected adapter keeps winning on rebuild
        (``_build_llm``'s short-circuit), so this call has no effect —
        construct a new ``Agent`` with a different spec instead.
        """
        self._submit(self._ensure_runner().switch_model(model))

    def use_thread(self, thread_id: str) -> None:
        """Resume a thread by id (no rebuild) — TurnRunner.switch_thread."""
        self._ensure_runner().switch_thread(thread_id)

    def use_flavour(self, name: str) -> None:
        """STUB (F22): apply a capability-preset bundle + swap the default agent."""
        raise NotImplementedError("flavour switching lands in F22")

    @property
    def events(self) -> "EventChannel":
        """The lifecycle channel (D28): ``subscribe`` to observe or decide, ``stream`` to iterate."""
        return self._events

    # ---- capability handle (stub interface; F21 fills it) ------------------

    @property
    def capabilities(self) -> CapabilitiesHandle:
        return CapabilitiesHandle(self._ensure_runner())

    # ---- embedding: mount as a sub-graph in a host LangGraph / FastAPI app --

    @property
    def graph(self) -> Any:
        """The live compiled LangGraph (a Runnable) — includes THIS session's
        checkpointer. Requires the session to be open. For mounting inside a host
        graph that owns its own persistence, prefer ``as_runnable()``.

        ``plugin_gate`` is pre-bound at build from this agent's resolved plugin
        policy (``SpecProfile``/``AgentProfile`` → off-by-default for a code-first
        agent) — the host must **not** supply it; a host-supplied ``thread_id`` /
        ``user_id`` / ``agent_id`` still merges in normally alongside it."""
        if not self._opened:
            self.open()
        from ziro.plugins.discovery import _resolve_plugin_gate

        r = self._ensure_runner()
        assert r.graph is not None  # self.open() above ran session(), which builds it
        gate = _resolve_plugin_gate(r.profile)
        return r.graph.with_config(
            {"configurable": _bound_configurable(r.profile, gate, events=self._events)})

    def as_runnable(self) -> Any:
        """A compiled LangGraph Runnable with **no checkpointer**, for composition
        into a host graph that provides its own persistence (avoids a
        nested-checkpointer conflict). The host must supply the ``configurable``
        keys the graph reads: ``thread_id`` / ``user_id`` / ``agent_id``.
        ``plugin_gate`` is pre-bound at build from this agent's resolved plugin
        policy — the host does not (and must not) supply it, so an embedded
        code-first agent stays hermetic (zero plugins unless ``plugins=`` asked
        for them) regardless of what configurable keys the host passes."""
        if not self._opened:
            self.open()
        from ziro.graph.graph import build_graph
        from ziro.plugins.discovery import _resolve_plugin_gate

        r = self._ensure_runner()
        assert r._store is not None  # open() ran session(), which sets the store
        gate = _resolve_plugin_gate(r.profile)
        graph = build_graph(
            r._build_llm(), r._store, None, registry=r._registry, profile=r.profile,
            model=r.active_model, provider=r.active_provider,
            hook_runner=getattr(r, "_hook_runner", None), secret_store=r.secret_store, on_usage=r.on_usage,
        )
        return graph.with_config(
            {"configurable": _bound_configurable(r.profile, gate, events=self._events)})


def _bound_configurable(profile: object, gate: object, events: "EventChannel | None" = None) -> dict:
    """The configurable keys this agent pre-binds on a mounted graph: the plugin
    gate (the host must not supply it), the lifecycle channel when given, and the
    profile's skill library when it has one (test doubles and bare profiles fall
    back to the default singleton in the skill tools)."""
    from ziro.sources.skills import SkillLibrary

    configurable: dict = {"plugin_gate": gate}
    if events is not None:
        configurable["event_channel"] = events
    library = getattr(profile, "skill_library", None)
    if isinstance(library, SkillLibrary):
        configurable["skill_library"] = library
    return configurable


def _normalize_plugins(
    plugins: "Union[PluginConfig, bool, Sequence[str], None]",
) -> "PluginConfig | None":
    """Normalize the ``plugins=`` shorthand to a ``PluginConfig``, mirroring how
    ``tools=`` normalizes to ``ToolConfig``. ``None`` stays None so ``SpecProfile``
    can apply the SDK's default-off surface default."""
    if plugins is None or isinstance(plugins, PluginConfig):
        return plugins
    if isinstance(plugins, bool):
        return PluginConfig(enabled=plugins)
    if isinstance(plugins, (str, bytes)):
        raise TypeError(
            "plugins= expects a sequence of plugin ids (e.g. ['cc/x']), not a bare "
            f"str/bytes; got {plugins!r}. Wrap it in a list: plugins=[{plugins!r}]"
        )
    allow = tuple(plugins)
    if not allow:
        # An empty sequence means "no plugins" — must stay distinguishable from
        # plugins=True (all installed) and must NOT produce enabled=True with an
        # empty allow, since the gate treats empty allow as "no allowlist, all pass".
        return PluginConfig(enabled=False)
    return PluginConfig(enabled=True, allow=allow)


def create_agent(
    *,
    spec: AgentSpec | None = None,
    llm: "Union[LLMAdapter, str, None]" = None,
    system_prompt: Optional[str] = None,
    soul_prompt: Optional[str] = None,
    tools: "Union[ToolConfig, Sequence[Union[str, BaseTool]], None]" = None,
    guardrails: Optional[Guardrails] = None,
    memory: "Union[BaseStore, MemoryConfig, MemoryProvider, None]" = None,
    checkpointer: "Optional[BaseCheckpointSaver]" = None,
    compaction: "Optional[CompactionConfig]" = None,
    permissions: "Optional[PermissionPolicy]" = None,
    subagents: "Union[SpawnPolicy, Sequence[str], None]" = None,
    mcp_servers: Optional[dict] = None,
    hooks: "Union[HooksConfig, Sequence[HookSpec | Hook], None]" = None,
    reasoning_effort: Optional[str] = None,
    plugins: "Union[PluginConfig, bool, Sequence[str], None]" = None,
    context: "Sequence[ContextProvider] | None" = None,
    extractor: "ExtractFn | None" = None,
    agents_md: "AgentsMdConfig | None" = None,
    sources: "Sequence[Source] | None" = None,
    skills: "Sequence[str | Path] | None" = None,
    agents: "Sequence[AgentSpec | str | Path] | None" = None,
    skill_discovery: "SkillDiscovery | None" = None,
    skill_catalog_limits: tuple[int, int] | None = None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
    name: str = "custom",
    description: str = "",
    user: Optional[str] = None,
    thread: Optional[str] = None,
    on_interrupt: "Optional[InterruptHandler]" = None,
) -> Agent:
    """Build an :class:`Agent` from pluggable objects. Everything omitted keeps
    today's defaults (env model, sqlite store/checkpointer, library policies).
    ``memory=`` takes a ``BaseStore`` (the long-term store for the default
    provider), a ``MemoryConfig`` (memory policy), or a ``MemoryProvider`` (a
    host memory backend). A host provider receives and must return
    scope-qualified ids (``kind:key``); it owns ranking, deduplication and the
    accept policy; ziro validates drafts first. ``extractor=`` replaces the default
    LLM fact extractor; it runs only when ``MemoryConfig.extract`` is true.
    ``sources=`` takes ``Source`` objects and ``skills=`` / ``agents=`` take
    directory paths (``agents=`` also takes ``AgentSpec`` objects); the three are
    concatenated in that order and, when any is given, form the agent's FULL
    skill/subagent set (``ZiroDefaults()`` is the only way to include the ambient
    layers). ``skill_discovery=`` picks the catalog delivery mode
    (legacy|auto|catalog|search) and ``skill_catalog_limits=`` its ``auto``
    bounds; both ``None`` keep the spec defaults (``"legacy"``, ``(30, 6000)``).
    ``create_agent(spec=spec)`` accepts a prebuilt :class:`AgentSpec` directly
    (mutually exclusive with the per-field kwargs). ``secret_store=`` is where every
    API key this agent reads comes from (main model, summarizer, reflection, titles,
    guardrails, hook prompts, subagents); when given, the process env is not read
    for keys. ``None`` uses the process default store (env unless the host set one
    with ``ziro.secrets.set_default_secret_store``). ``on_usage=`` receives one
    event per finished model call and overrides the process default listener."""
    field_kwargs = (
        llm, system_prompt, soul_prompt, tools, guardrails, memory, checkpointer,
        compaction, permissions, subagents, mcp_servers, hooks, reasoning_effort,
        plugins, context, extractor, agents_md, sources, skills, agents, skill_discovery,
        skill_catalog_limits, secret_store, on_usage,
    )
    if spec is not None:
        if any(v is not None for v in field_kwargs) or name != "custom" or description:
            raise ValueError("pass either spec= or per-field kwargs, not both")
    else:
        if tools is None:
            tool_cfg = ToolConfig()
        elif isinstance(tools, ToolConfig):
            tool_cfg = tools
        else:
            tool_cfg = ToolConfig(core=tuple(tools))
        spawn = subagents
        if spawn is not None and not hasattr(spawn, "allowed_children"):
            from ziro.subagents.models import SpawnPolicy

            spawn = SpawnPolicy(allowed_children=list(spawn))
        hooks_cfg = hooks
        code_hooks: tuple["Hook", ...] = ()
        if hooks_cfg is not None and not hasattr(hooks_cfg, "hooks"):
            from ziro.hooks.models import Hook, HooksConfig

            items = list(hooks_cfg)
            code_hooks = tuple(h for h in items if isinstance(h, Hook))
            specs = [h for h in items if not isinstance(h, Hook)]
            hooks_cfg = HooksConfig(hooks=specs) if specs else None
        spec = AgentSpec(
            name=name, description=description, llm=llm,
            system_prompt=system_prompt, soul_prompt=soul_prompt,
            tools=tool_cfg, guardrails=guardrails, memory=memory,
            checkpointer=checkpointer, compaction=compaction,
            permissions=permissions, subagents=cast("SpawnPolicy | None", spawn),
            mcp_servers=mcp_servers, hooks=cast("HooksConfig | None", hooks_cfg), code_hooks=code_hooks,
            reasoning_effort=reasoning_effort,
            plugins=_normalize_plugins(plugins),
            context=tuple(context or ()), extractor=extractor, agents_md=agents_md,
            sources=tuple(sources) if sources is not None else None,
            skills=tuple(skills) if skills is not None else None,
            agents=tuple(agents) if agents is not None else None,
            skill_discovery=skill_discovery if skill_discovery is not None else "legacy",
            skill_catalog_limits=(
                skill_catalog_limits if skill_catalog_limits is not None else (30, 6000)
            ),
            secret_store=secret_store,
            on_usage=on_usage,
        )
    _validate_sources(spec)
    return Agent(spec, user=user, thread=thread, on_interrupt=on_interrupt)


def _validate_sources(spec: AgentSpec) -> None:
    """Fail fast on a bad host-source argument (2.3, 5.2): the shorthands take
    directory paths, ``sources=`` takes ``Source`` objects, and a missing
    directory is an error here rather than a silently empty library later."""
    from ziro.sources.impl import DirectorySource

    for source in spec.sources or ():
        if isinstance(source, (str, Path)):
            raise TypeError(
                "sources= takes Source objects; pass directory paths via skills= or agents="
            )
        if isinstance(source, DirectorySource) and not source.root.is_dir():
            raise ValueError(f"source directory does not exist: {source.root}")
    for path in spec.skills or ():
        if not isinstance(path, (str, Path)):
            raise TypeError(
                "skills= takes directory paths (str or Path); pass Source objects via sources="
            )
        if not Path(path).is_dir():
            raise ValueError(f"source directory does not exist: {path}")
    for child in spec.agents or ():
        if isinstance(child, AgentSpec):
            continue
        if not isinstance(child, (str, Path)):
            raise TypeError(
                "agents= takes AgentSpec objects or directory paths (str or Path)"
            )
        if not Path(child).is_dir():
            raise ValueError(f"source directory does not exist: {child}")
    if spec.skill_discovery not in ("legacy", "auto", "catalog", "search"):
        raise ValueError(
            "skill_discovery must be one of legacy, auto, catalog, search; got "
            + repr(spec.skill_discovery)
        )
    limits = spec.skill_catalog_limits
    if (
        not isinstance(limits, (tuple, list))
        or len(limits) != 2
        or any(not isinstance(v, int) or isinstance(v, bool) or v <= 0 for v in limits)
    ):
        raise ValueError(
            "skill_catalog_limits must be two positive ints (max skills, max chars)"
        )


class Ziro(Agent):
    """Deprecated F20 facade name — use :func:`create_agent` / :class:`Agent`.
    Survives one release."""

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
        warnings.warn(
            "ziro.Ziro is deprecated; use ziro.create_agent(...) / ziro.Agent",
            DeprecationWarning,
            stacklevel=2,
        )
        super().__init__(
            user=user, agent=agent, flavour=flavour, thread=thread, model=model,
            provider=provider, reasoning_effort=reasoning_effort,
            on_interrupt=on_interrupt,
        )
