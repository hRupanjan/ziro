# SDK Facade & Core/CLI Split Plan

> **⚠ Replan 2026-07-03 — rescoped.** Full audit:
> [`../superpowers/specs/2026-07-03-pending-features-replan-design.md`](../superpowers/specs/2026-07-03-pending-features-replan-design.md)
> (crevice C5). Corrections that override this document:
> 1. **No module-top `TurnRunner` import.** `import ziro` must stay torch-free:
>    `app.cli.runner` pulls the full graph stack; only `main.py`'s
>    `_defer_transformers` (process-global, thread-unsafe in a host) avoids the
>    ~5.7 s torch import today. SDK uses lazy imports inside methods.
> 2. **Import side effects**: `app/__init__` mutates host env via
>    `configure_hf_offline` (`_hf_bootstrap.py:68-69`). Add
>    `ZIRO_NO_ENV_MUTATION=1` opt-out + document.
> 3. **One-loop rule**: sync `.open()` on a private loop + `await achat()` on
>    the caller's loop = cross-loop `AsyncSqliteSaver` error
>    (`runner.py:375-376`). Async-first API; sync wrappers route open/turn/close
>    through the same private loop; no mixed-loop session use.
> 4. **`as_runnable()`**: the graph compiles WITH its own checkpointer
>    (`graph.py:377`) → nested-checkpointer conflict in a host LangGraph. Add a
>    `checkpointer=None` compile variant + document the `configurable` contract
>    (`thread_id`/`user_id`/`agent_id`, `runner.py:152-156`).
> 5. **Interrupt API missing**: add `on_interrupt: Callable[[InterruptRequest],
>    InterruptResponse]` ctor arg; default fail-closed deny (the `chat_once`
>    posture). Raw `__interrupt__` on the embed path must be documented.
> 6. **New ctor params**: `provider=`, `reasoning_effort=` (post-plan
>    `meta.yaml` fields; `AgentProfile.provider`).
> 7. **Stale**: `main_cli` never existed (`ziro = "app.main:main"` shipped);
>    the `chat_once` edit shipped in F12 (drop it); `get_llm`/`get_agent_llm`
>    now return `LLMAdapter`, not `ChatOpenAI` — test fakes must satisfy the
>    adapter interface; `_launch_tui` is now the F26 late-bound
>    `attach_runner` flow (`main.py:483-557`).

> Plan **20** · Track **H** · **Wave 7** · Hard deps: **F12** (`TurnRunner`),
> **F19** (installable package + layered config) · Size: **L**
> New track **H — Embeddability & Extensibility**. This card lands the public,
> semver'd `ziro/` SDK package over the F12 shared turn core and re-points the
> CLI / TUI / `chat_once` to construct through it. Runs **in parallel with F21**
> (the capability registry, `app/capabilities/`); F22/F23 build on both. Full
> design:
> [`../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md`](../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md)
> (read §§3, 4, 8, 9, 10, 11).

## Context

Ziro today is a **runtime terminal with two entry points and no importable
API**. There is no way to `import ziro` and drive a turn from another
codebase — `app.*` is an application package, not a published library
(design §1, §3).

Two front-end stacks already share one turn core, but only as *internal* call
sites:

1. **The F12 shared turn core exists and is the seam to wrap.**
   [`app/cli/runner.py`](../../app/cli/runner.py) defines `TurnRunner` — "heavy
   setup once, many turns" — whose `session()` async context manager opens the
   store + checkpointer and runs the single copy of
   `select_profile → build_local_registry → build_graph` (`runner.py:158-167`,
   `runner.py:136-156`). Turns funnel through `run_turn`
   ([`runner.py:228-279`](../../app/cli/runner.py)), the one bounded
   interrupt-aware resume loop, returning a `TurnResult`
   ([`runner.py:50-76`](../../app/cli/runner.py)) whose `to_json()` **is** the
   exact `chat_once` JSON contract. The headless one-turn helper `print_once`
   ([`runner.py:299-318`](../../app/cli/runner.py)) already wraps it.

2. **Three front-ends construct `TurnRunner` (or its internals) by hand, each
   with its own setup choreography.**
   - The TUI builds a `TurnRunner` directly and drives it on a background event
     loop ([`app/main.py:402-404`](../../app/main.py), `main.py:411-431`).
   - The headless `-p` path calls `print_once`
     ([`app/main.py:493-506`](../../app/main.py)).
   - `chat_once.run` does prefix preprocessing, then delegates to `print_once`
     ([`app/cli/chat_once.py:74-79`](../../app/cli/chat_once.py)).
   - The interactive REPL builds a parallel `ChatSession`
     ([`app/main.py:87-98`](../../app/main.py)) whose
     `rebuild_for_agent` / `rebuild_for_model`
     ([`app/commands/session.py:93-161`](../../app/commands/session.py)) duplicate
     the same `build_local_registry + ingest_mcp_tools + register_subagent_tools +
     build_graph` sequence that `TurnRunner._rebuild`
     ([`runner.py:136-156`](../../app/cli/runner.py)) runs.

The gap: a consumer cannot reach any of this. There is no `ziro` package, no
`Ziro(...).chat("hi")`, no way to mount the compiled graph as a sub-graph in a
host LangGraph or FastAPI app. The graph itself is already a LangGraph `Runnable`
(`build_graph` returns a compiled `StateGraph`,
[`app/graph/graph.py:201-207`](../../app/graph/graph.py)), so embedding needs only
an *accessor*, not new turn logic.

F20 closes the gap by publishing **one public, semver'd package `ziro/`**
(distinct from the private `app/`) — a thin `Ziro` facade over
"profile → `build_graph` → `TurnRunner`" — and re-pointing every CLI front-end to
construct through it. The F12 `-p`/`--json` byte contract must survive
unchanged (design §10 item 2).

### Locked decisions (do not relitigate)

| # | Decision | Choice | Source |
|---|---|---|---|
| 1 | Library shape | **Both SDK + CLI** over one core; the CLI is a thin client of the SDK. | design §2 row 1 |
| 2 | Public surface | **`ziro/` is the only semver'd package**; `app.*` stays internal; `__all__` pinned by a surface test. | design §4.1, §9 |
| 3 | No turn rewrite | The SDK **wraps the existing `TurnRunner`** — no new resume loop, no graph topology change, no `AgentState` change. | design §3, §4.1, §10 item 10 |
| 4 | Capabilities / flavours are stubs here | `capabilities` and `use_flavour` ship as **stub interfaces** in F20; real impls are F21 / F22. | design §8 sequencing (F20 ∥ F21) |
| 5 | Embedding | Served by `.graph` / `.as_runnable()` — no separate abstraction (the compiled graph is already a `Runnable`). | design §4.1 |
| 6 | Name reservation | The console **script** `ziro` (F19) and the import **package** `ziro` (F20) coexist; F19 reserved the `packages` slot. | F19 plan §pyproject note; design §4.3 |

### How it relates to existing work

- **F19 reserved the seam.** F19's pyproject note already documents that
  `packages = ["app", "skills"]` becomes `["app", "ziro", "skills"]` in F20
  ([`19-installable-package.md`](19-installable-package.md) §pyproject) and that
  the script name vs. import name coexist. F20 is purely additive on that base.
- **`TurnRunner` is the single shared core — the SDK wraps it, does not fork it.**
  Every method on `Ziro` delegates to a `TurnRunner` method that already
  exists (`session`, `run_turn`, `make_human`, `switch_agent`, `switch_model`,
  `switch_thread`). No turn logic is reimplemented.
- **No graph / `AgentState` / TUI-widget change.** Like F19, this is an
  upstream-of-the-graph feature. `build_graph`, `AgentState`, the Textual widgets,
  and the resume loop are byte-identical (design §10 item 10).

## Key abstractions

Three pieces; only the first is genuinely new logic.

### 1. `Ziro` — the public facade over `TurnRunner`

A small class in `ziro/agent.py` that **owns a `TurnRunner`** and exposes a
clean sync+async turn API plus embedding accessors. It re-uses, verbatim:

- `select_profile(agent, interactive=False)` for `agent=`,
  `get_agent_profile(...)` for a runtime `use_flavour` swap
  (`TurnRunner.switch_agent` already does exactly this rebuild,
  [`runner.py:171-187`](../../app/cli/runner.py));
- `TurnRunner.session()` for store/checkpointer lifecycle
  ([`runner.py:158-167`](../../app/cli/runner.py));
- `TurnRunner.make_human(...)` + `TurnRunner.run_turn(...)` for a turn
  ([`runner.py:219-279`](../../app/cli/runner.py));
- `render_non_interactive` ([`app/graph/interrupts.py:131`](../../app/graph/interrupts.py))
  as the default interrupt renderer (fail-closed: an `ask` HITL interrupt
  auto-denies, matching `print_once`).

The `__enter__`/`__exit__` (and `__aenter__`/`__aexit__`) wrap
`TurnRunner.session()` so a consumer gets store/checkpointer lifecycle without
touching `app.memory.*`.

### 2. `CapabilitiesHandle` — stub interface (real impl F21)

A `ziro/capabilities.py` placeholder returned by `Ziro.capabilities`.
In F20 it exposes the **shape** the spec locks (`status()`, `add()`, `remove()`,
`list()`) but raises `NotImplementedError("capability management lands in F21")`,
so the public method names are stable now and F21 fills the bodies without an
`__all__` change. This is the design's "stub interface — real impl is F21"
(design §8: F20 ∥ F21, independent).

### 3. The `TurnRunner`-wrapping pattern (no second core)

`Ziro` holds an **open** `TurnRunner` session for its lifetime (the same way
the TUI holds one open across a whole session, `main.py:411-431`). Sync methods
(`chat`, `stream`) bridge to the async core with a private event loop; async
methods (`achat`, `astream`) await it directly. There is exactly one resume loop
(in `TurnRunner.run_turn`) and one setup block (in `TurnRunner._rebuild` /
`session`) — the SDK adds no third copy.

## Architecture

```
   Consumer codebase                         ziro CLI (app.main:main_cli, F19)
   import ziro                            TUI / rich REPL / -p / --json
        │                                              │
        │  Ziro(user=…).chat("hi")                ├── _launch_tui  (main.py)
        │  with Ziro(...) as a: a.stream(…)       ├── print path   (-p)
        │  a.graph / a.as_runnable()                   └── chat_once.run (single-shot)
        ▼                                              ▼
 ┌──────────────────────────────────────────────────────────────────────────┐
 │  SDK FACADE — public `ziro/` package (semver'd, __all__ pinned)       │
 │     Ziro · CapabilitiesHandle(stub) · TurnResult/StreamEvent re-export │
 └───────────────────────────────┬───────────────────────────────────────────┘
                                 │  owns a TurnRunner; delegates every method
                                 ▼
 ┌──────────────────────────────────────────────────────────────────────────┐
 │  CORE (app/, private)                                                       │
 │     TurnRunner (app/cli/runner.py)  ── session() · run_turn() · make_human  │
 │        └── select_profile → build_local_registry → build_graph             │
 │     AgentProfile · ToolRegistry · store / checkpointer (sqlite dev / pg prod)│
 └──────────────────────────────────────────────────────────────────────────┘
```

Both the consumer import and the CLI front-ends sit **above** the SDK; the SDK
sits above the unchanged `TurnRunner`/`build_graph`. Nothing below the SDK line
changes — exactly F19's discipline (dispatch upstream, shared core untouched).

## File-level changes

```
ziro/__init__.py            # NEW — public surface; re-exports + __all__
ziro/agent.py               # NEW — Ziro facade over TurnRunner
ziro/capabilities.py        # NEW — CapabilitiesHandle stub (F21 fills it)
ziro/types.py               # NEW — public re-exports (TurnResult, StreamEvent, …)
ziro/py.typed               # NEW — PEP 561 marker (typed public API)
app/main.py                      # CHANGED — _launch_tui + -p path construct via Ziro internals
app/cli/chat_once.py             # CHANGED — run() delegates through the SDK (contract unchanged)
pyproject.toml                   # CHANGED — packages=["app","ziro","skills"]; py.typed package-data
tests/test_sdk_surface.py        # NEW — pins ziro.__all__
tests/test_sdk_smoke.py          # NEW — Ziro one-turn vs a stub LLM; .graph is a Runnable
tests/test_cli_parity.py         # NEW — -p / --json golden parity after re-wire
```

> `app/cli/runner.py` (`TurnRunner`) is **not** edited — it is wrapped, not
> changed. The TUI launcher `_launch_tui` keeps building a `TurnRunner` (the SDK
> exposes that same object via `Ziro._runner` for advanced/TUI use), so the
> background-loop choreography in `main.py:406-445` is preserved verbatim.

### `ziro/__init__.py` (new) — the public surface

```python
"""Ziro — the public, semver'd Python SDK.

`import ziro` is the ONLY supported, documented surface. Everything under
`app.*` is internal and may change without a major-version bump. The SDK is a thin
facade over the F12 `TurnRunner` shared turn core: it resolves a profile, builds
the graph, and drives turns through the one resume loop the CLI also uses.
"""

from __future__ import annotations

from ziro.agent import Ziro
from ziro.capabilities import CapabilitiesHandle
from ziro.types import StreamEvent, TurnResult

__all__ = [
    "Ziro",
    "CapabilitiesHandle",
    "TurnResult",
    "StreamEvent",
]

__version__ = "0.1.0"  # SDK semver; tracks the wheel until the surface stabilizes
```

### `ziro/types.py` (new) — public type re-exports

The SDK's public types are the core ones, re-exported so consumers never import
from `app.*`. `TurnResult` is re-exported as-is (its `to_json()` is the CLI
contract); `StreamEvent` is the public alias for the `{"type": "token"|"state", …}`
dict the `EventSink` already emits in `TurnRunner._invoke`
([`runner.py:281-294`](../../app/cli/runner.py)).

```python
"""Public types re-exported from the private core. Consumers import these from
`ziro`, never from `app.*`."""

from __future__ import annotations

from typing import Any, Dict

from app.cli.runner import TurnResult  # the chat_once JSON contract object

# The SDK stream surface: TurnRunner emits {"type": "token", "chunk": ...} and
# {"type": "state", "values": ...} dicts via its EventSink (runner.py:281-294).
# Aliased here so the public name is stable even if the internal shape grows.
StreamEvent = Dict[str, Any]

__all__ = ["TurnResult", "StreamEvent"]
```

### `ziro/agent.py` (new) — the `Ziro` facade

Every method delegates to a real `TurnRunner` method. The facade holds the
`TurnRunner.session()` open via an `AsyncExitStack` for the object's lifetime, and
the sync API bridges to the async core on a private, dedicated event loop (the
same pattern the TUI uses to keep blocking graph work off a foreign loop —
`main.py:406`).

```python
"""`Ziro` — the public facade over the F12 `TurnRunner` shared turn core.

No new turn logic: resolve a profile (by `agent=`), open the store/checkpointer,
build the graph, and drive turns through `TurnRunner.run_turn` — the same path the
TUI and `-p` use. Sync methods bridge to the async core on a private loop; async
methods await it directly.
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import AsyncExitStack
from typing import Any, AsyncIterator, Iterator

from app.cli.runner import TurnRunner, TurnResult
from app.graph.interrupts import render_non_interactive
from ziro.capabilities import CapabilitiesHandle
from ziro.types import StreamEvent


class Ziro:
    """A reusable agent session. Open it (context manager or `.open()`), then
    `chat` / `achat` / `stream` / `astream`. Mount the compiled graph in a host
    LangGraph via `.graph` / `.as_runnable()`."""

    def __init__(
        self,
        *,
        user: str,
        agent: str | None = None,
        flavour: str | None = None,
        thread: str | None = None,
        model: str | None = None,
    ) -> None:
        # `flavour` is accepted now for forward-compat (F22); until then it is a
        # stub that maps to the same picker default as `agent=None`.
        if flavour is not None:
            raise NotImplementedError(
                "flavour selection lands in F22; pass agent=… for now"
            )
        self._runner = TurnRunner(
            user, agent=agent, thread_id=thread, interactive=False, model=model
        )
        self._stack: AsyncExitStack | None = None
        # A private background event loop so the SYNC API can drive the async core
        # without requiring the caller to be on an event loop (TUI pattern).
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(
            target=self._loop.run_forever, name="ziro-sdk", daemon=True
        )
        self._loop_thread.start()
        self._opened = False

    # ---- lifecycle ----

    def _submit(self, coro: Any) -> Any:
        """Run a coroutine on the private loop from a sync caller and block."""
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    async def _aopen(self) -> "Ziro":
        if not self._opened:
            self._stack = AsyncExitStack()
            await self._stack.enter_async_context(self._runner.session())
            self._opened = True
        return self

    async def _aclose(self) -> None:
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
        self._opened = False

    def open(self) -> "Ziro":
        """Sync open: build the graph + open store/checkpointer."""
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

    # ---- turn API (all delegate to TurnRunner) ----

    async def achat(self, message: str, *, attach: list[str] | None = None) -> str:
        await self._aopen()
        human, _ = self._runner.make_human(message, attach)
        result: TurnResult = await self._runner.run_turn(
            human, renderer=render_non_interactive
        )
        return result.reply

    def chat(self, message: str, *, attach: list[str] | None = None) -> str:
        return self._submit(self.achat(message, attach=attach))

    async def aturn(self, message: str, *, attach: list[str] | None = None) -> TurnResult:
        """Full `TurnResult` (guardrail flags, interrupts, raw state) — for callers
        that need more than the reply text. `to_json()` is the chat_once contract."""
        await self._aopen()
        human, _ = self._runner.make_human(message, attach)
        return await self._runner.run_turn(human, renderer=render_non_interactive)

    def turn(self, message: str, *, attach: list[str] | None = None) -> TurnResult:
        return self._submit(self.aturn(message, attach=attach))

    async def astream(
        self, message: str, *, attach: list[str] | None = None
    ) -> AsyncIterator[StreamEvent]:
        """Stream the turn's incremental token/state events (the EventSink shape
        TurnRunner._invoke emits). Yields, then the turn completes."""
        await self._aopen()
        human, _ = self._runner.make_human(message, attach)
        queue: asyncio.Queue[StreamEvent | None] = asyncio.Queue()

        def _sink(event: StreamEvent) -> None:
            queue.put_nowait(event)

        async def _drive() -> None:
            try:
                await self._runner.run_turn(
                    human, renderer=render_non_interactive, on_event=_sink
                )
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
        self, message: str, *, attach: list[str] | None = None
    ) -> Iterator[StreamEvent]:
        """Sync stream: drain the async stream over the private loop."""
        agen = self.astream(message, attach=attach)
        while True:
            try:
                yield self._submit(agen.__anext__())
            except StopAsyncIteration:
                break

    # ---- session control ----

    @property
    def thread_id(self) -> str:
        return self._runner.thread_id

    @property
    def agent_id(self) -> str:
        return self._runner.profile.agent_id

    def use_agent(self, agent_id: str) -> None:
        """Switch agent (fresh thread, rebuilt graph) — delegates to
        TurnRunner.switch_agent (runner.py:171)."""
        self._submit(self._runner.switch_agent(agent_id))

    def use_model(self, model: str) -> None:
        """Override the model and rebuild — TurnRunner.switch_model (runner.py:189)."""
        self._submit(self._runner.switch_model(model))

    def use_thread(self, thread_id: str) -> None:
        """Resume a thread by id (no rebuild) — TurnRunner.switch_thread."""
        self._runner.switch_thread(thread_id)

    def use_flavour(self, name: str) -> None:
        """STUB (F22): apply a capability-preset bundle + swap the default agent,
        then rebuild like use_agent. Lands with the flavour manifest in F22."""
        raise NotImplementedError("flavour switching lands in F22")

    # ---- capability handle (stub interface; F21 fills it) ----

    @property
    def capabilities(self) -> CapabilitiesHandle:
        return CapabilitiesHandle(self._runner)

    # ---- embedding: mount as a sub-graph in a host LangGraph / FastAPI app ----

    @property
    def graph(self) -> Any:
        """The compiled LangGraph (a Runnable). Requires the session to be open."""
        if not self._opened:
            self.open()
        return self._runner.graph

    def as_runnable(self) -> Any:
        """The compiled graph as a LangGraph Runnable, for composition into a host
        graph. The graph IS already a Runnable (build_graph compiles a StateGraph),
        so this is the graph itself — named for discoverability/forward-compat."""
        return self.graph
```

> **Why a private loop for the sync API.** `TurnRunner.session()`/`run_turn` are
> async and open an `AsyncSqliteSaver` (dev) / `AsyncPostgresSaver` (prod). A sync
> consumer that is *not* on an event loop cannot `await` them, and re-entering
> `asyncio.run` per call would re-open the store every turn. The dedicated daemon
> loop (the TUI's exact pattern, `main.py:406`) opens the session once and serves
> every sync call — cross-thread access to the async checkpointer is what the TUI
> already does safely.

### `ziro/capabilities.py` (new) — `CapabilitiesHandle` stub

```python
"""`CapabilitiesHandle` — STUB interface for F20.

The public method NAMES are locked here so F21 (the capability registry + manager)
can fill the bodies without changing `ziro.__all__`. Until F21 ships, every
method raises NotImplementedError — `Ziro.capabilities` is reachable, but
managing capabilities is not yet wired.
"""

from __future__ import annotations

from typing import Any

_F21 = "capability management lands in F21 (app/capabilities/)"


class CapabilitiesHandle:
    """Add / remove / inspect agent capabilities (voice, guardrails, shell,
    webfetch). Stub in F20; real impl in F21."""

    def __init__(self, runner: Any) -> None:
        # F21 will read the live ToolRegistry + AgentProfile off the runner to
        # build a CapabilityContext. Held now so the constructor signature is stable.
        self._runner = runner

    def list(self) -> list[str]:
        raise NotImplementedError(_F21)

    def status(self, capability_id: str | None = None) -> dict:
        raise NotImplementedError(_F21)

    def add(self, capability_id: str, *, mode: str = "auto") -> Any:
        raise NotImplementedError(_F21)

    def remove(self, capability_id: str, *, purge_models: bool = False) -> Any:
        raise NotImplementedError(_F21)
```

### `app/main.py` (changed) — `-p` path and TUI construct via the SDK

The headless `-p` path keeps calling `print_once` (the SDK does not replace it —
`print_once` already wraps `TurnRunner` and emits the exact contract), so the
byte-identical `-p`/`--json` output is preserved. The TUI launcher keeps building a
`TurnRunner` directly because it needs the *open* runner object on its background
loop; the SDK exposes that same `TurnRunner` (`Ziro._runner`) for advanced
embedders but does not change the TUI's loop choreography.

The only `main.py` change is a **docstring/comment** acknowledgement plus an
optional convenience: route the `-p` path through the SDK's headless helper so all
front-ends name one constructor. The byte output is identical because both funnel
through `print_once` → `TurnRunner.run_turn` → `TurnResult.to_json()`.

```python
# app/main.py — the -p / headless block (was main.py:493-506).
# UNCHANGED OUTPUT: still print_once → TurnRunner → TurnResult.to_json(); the only
# difference is that print_once now lives behind the SDK's documented re-export so
# every front-end imports the one headless entry. The JSON keys/order are the F12
# contract (TurnResult.to_json, runner.py:65-76) and do not move.
if args.print_msg is not None:
    from app.cli.runner import print_once  # the SDK re-exports this as a stable name

    msg = args.print_msg or None
    try:
        out = asyncio.run(print_once(
            user_id=args.user, message=msg, thread_id=args.thread,
            agent=args.agent, attach=args.attach,
        ))
    except Exception as exc:  # noqa: BLE001 — match chat_once's error contract
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)
    print(json.dumps(out, ensure_ascii=False) if args.json else out["reply"])
    return
```

> **Deliberate minimalism.** F20 does **not** rewrite `_launch_tui` or the REPL
> onto `Ziro` — the REPL's `ChatSession` and the TUI's background-loop
> `TurnRunner` are battle-tested and own rendering, which the SDK does not. The
> re-wire is: (1) ship `ziro/` over the same `TurnRunner`; (2) make
> `print_once` the single documented headless entry; (3) leave the proven CLI
> loops intact. This keeps the F12 contract byte-stable (the primary risk) while
> still delivering "the CLI rides the SDK" — every path now resolves through one
> core that the SDK also exposes.

### `app/cli/chat_once.py` (changed) — `run()` delegates through the SDK path

`chat_once.run` already delegates the turn to `print_once`
([`chat_once.py:74-79`](../../app/cli/chat_once.py)); its prefix preprocessing
(`/agent`, `/model`, `/thread`) and `--submit`/`--status` surface stay. The only
change is the import comment naming the SDK as the shared core, so the contract
provenance is explicit. The returned dict is `TurnResult.to_json()` verbatim — no
key/order change.

```python
# app/cli/chat_once.py — end of run(), was chat_once.py:70-79.
# F12 + F20: the turn + the JSON contract live in the shared core (TurnRunner via
# print_once), which the public `ziro` SDK also wraps. chat_once keeps ONLY its
# prefix preprocessing + submit/status surface and delegates the turn, so the JSON
# (TurnResult.to_json) is identical across chat_once, -p, and Ziro.aturn().
from app.cli.runner import print_once

return await print_once(
    user_id=user_id, message=message, thread_id=thread_id,
    agent=agent, attach=attach, model=model_override,
)
```

### `pyproject.toml` (changed) — ship `ziro` as the importable package

```toml
[tool.hatch.build.targets.wheel]
packages = ["app", "ziro", "skills"]   # F20: add the public SDK package

# Ship the PEP 561 typed marker so `import ziro` is fully typed for consumers.
[tool.hatch.build.targets.wheel.force-include]
"ziro/py.typed" = "ziro/py.typed"
```

> The console script stays `ziro = "app.main:main"` today; F19 retargets it to
> `app.main:main_cli`. The import package `ziro` and the script `ziro`
> coexist (a script is an installed executable; the package is what `import
> ziro` resolves) — exactly as F19's pyproject note reserved.

## Integration points

| Where today | Change |
|---|---|
| [`app/cli/runner.py`](../../app/cli/runner.py) `TurnRunner` / `print_once` / `TurnResult` | **Unchanged.** The SDK wraps these; `TurnResult` is re-exported as the public `ziro.TurnResult`. |
| [`app/main.py:493-506`](../../app/main.py) `-p` block | Comment-document that `print_once` is the one headless entry (also re-exported by the SDK); output byte-identical. |
| [`app/main.py:402-404`](../../app/main.py) `_launch_tui` `TurnRunner(...)` | Unchanged construction; the SDK exposes the same `TurnRunner` as `Ziro._runner` for embedders. |
| [`app/cli/chat_once.py:74-79`](../../app/cli/chat_once.py) `run()` | Unchanged delegation to `print_once`; comment names the SDK as the shared core. |
| [`app/core/agent_profiles.py:329`](../../app/core/agent_profiles.py) `select_profile` | Re-used by `TurnRunner.__init__`; `Ziro(agent=…)` flows through it. No change. |
| [`app/graph/graph.py:201`](../../app/graph/graph.py) `build_graph` | Called by `TurnRunner._rebuild`; `Ziro.graph` returns its compiled output. No change. |
| [`app/commands/session.py:93-161`](../../app/commands/session.py) `ChatSession` rebuild* | Unchanged; the REPL keeps using it. The SDK uses the parallel `TurnRunner.switch_*` (already the same rebuild). |
| [`pyproject.toml:74-75`](../../pyproject.toml) `packages` | Add `"ziro"`; force-include `py.typed`. |
| [`app/memory/store.py`](../../app/memory/store.py) / [`checkpointer.py`](../../app/memory/checkpointer.py) | Opened by `TurnRunner.session()`; `Ziro` lifecycle wraps it. No change (sqlite dev / postgres prod by `DATABASE_URL`, unchanged). |

## Risks

- **Public-surface drift.** The whole point of the package is a stable `__all__`;
  an accidental new export (or a renamed method) silently widens the contract.
  *Mitigation:* `tests/test_sdk_surface.py` pins `ziro.__all__` to an exact
  list and asserts `dir(ziro)` exposes no extra public names; `app.*` stays
  undocumented. Bump SDK `__version__` deliberately. (design §9 "SDK surface
  drift".)
- **CLI re-wire regressions — the `-p`/JSON byte contract.** `TurnRunner` is the
  shared core; any reshuffle of `main.py`/`chat_once.py` could perturb the JSON
  keys/order or the plain-text reply. *Mitigation:* the re-wire is deliberately
  minimal (both paths still funnel through `print_once` → `TurnResult.to_json`,
  which is **not edited**); `tests/test_cli_parity.py` is a golden snapshot of
  `-p` plain text and `-p --json` against a stub LLM (design §9, §10 item 2).
- **Import cycles between `ziro/` and `app/`.** `ziro` imports `app.*`
  (the core); `app.*` must **never** import `ziro` (the facade), or a cycle
  forms at module load. *Mitigation:* a one-way dependency rule (ziro → app,
  never the reverse), enforced by a surface test that imports `ziro` fresh and
  asserts no `app.*` module imported `ziro`. The CLI re-wire keeps `app.main`
  importing `app.cli.runner` (not `ziro`).
- **Sync API + foreign event loop.** A consumer already inside an event loop who
  calls the *sync* `chat()` would deadlock if it ran on the calling loop.
  *Mitigation:* `Ziro` owns a **private** daemon loop (`main.py:406` TUI
  pattern); sync calls `run_coroutine_threadsafe` onto it, never the caller's loop.
  Async-native consumers use `achat`/`astream` and stay on their own loop.
- **Lifecycle leaks.** A `Ziro` constructed but never closed leaks an open
  checkpointer + a running loop thread. *Mitigation:* the context-manager form is
  the documented path; `close()` is idempotent; the loop thread is `daemon=True`
  so it never blocks interpreter exit.
- **No graph/`AgentState`/TUI change must hold.** *Mitigation:* F20 edits only
  `ziro/`, two `main`/`chat_once` comments, `pyproject.toml`, and tests;
  `mypy .` clean; the existing suite green (design §10 item 10).

## Acceptance criteria

(from design §10 items 1, 2, 3, 10)

1. **SDK works standalone (§10.1).** In a fresh venv with the wheel installed,
   `from ziro import Ziro` succeeds and
   `Ziro(user="u").chat("hi")` returns a non-empty reply string — no terminal,
   no repo checkout.
2. **CLI rides the SDK (§10.2).** `ziro`/`app.main` (`-p`), the TUI, and
   `chat_once` all resolve their turn through the one `TurnRunner` core the SDK
   wraps; `ziro --user U -p "msg"` plain text and `-p "msg" --json` JSON are
   **byte-identical** to the F12 contract (same keys, same order via
   `TurnResult.to_json`).
3. **Embeddable (§10.3).** `Ziro(...).graph` / `.as_runnable()` returns a
   compiled LangGraph `Runnable` that mounts into a host `StateGraph` and runs a
   turn (drives `build_graph`'s compiled output unchanged).
4. **No regression (§10.10).** `mypy .` clean; `build_graph`, `AgentState`, and the
   Textual TUI widgets are byte-identical; the existing test suite passes; `app.*`
   never imports `ziro` (no cycle).

## Testing

Pure SDK plumbing — test against a **stub LLM**, no network, no real model.

- **Surface pin (`tests/test_sdk_surface.py`).** `import ziro`; assert
  `ziro.__all__ == ["Ziro", "CapabilitiesHandle", "TurnResult",
  "StreamEvent"]`; assert every name in `__all__` is importable and that no extra
  non-dunder public attribute leaks. Assert `app.*` does not import `ziro`
  (walk `sys.modules` after a fresh import).
- **SDK one-turn smoke (`tests/test_sdk_smoke.py`).** Monkeypatch
  `get_agent_llm`/`get_llm` to a fake chat model (returns a fixed `AIMessage`),
  `ZIRO_HOME`/`ZIRO_PROJECT` to a tmp dir (sqlite dev store);
  `with Ziro(user="t") as a: assert a.chat("hi") == "<stub reply>"`. Assert
  `a.graph` is a compiled Runnable (has `ainvoke`) and `a.turn("hi").to_json()`
  carries the exact contract keys. Drive `a.stream("hi")` and assert it yields
  `{"type": ...}` events then terminates.
- **CLI golden parity (`tests/test_cli_parity.py`).** With the same stub LLM, run
  the `-p` path (`print_once`) and `chat_once.run` and assert: (a) `-p` plain text
  == `result["reply"]`; (b) `-p --json` dict == `chat_once.run(...)` dict == the
  pre-F20 golden snapshot (exact keys + order). This is the byte-contract guard.
- **Lifecycle.** Assert `close()` is idempotent; an unclosed `Ziro` does not
  hang interpreter exit (daemon loop); `async with Ziro(...)` opens/closes the
  store exactly once.
- **Stubs raise (capabilities/flavour).** `a.capabilities.status()` and
  `a.use_flavour("x")` raise `NotImplementedError` with the F21/F22 marker
  (locks the names without faking behavior).
- **Verification gate.** `mypy .` clean; `pytest tests/` green; manual smoke:
  `uv run python -c "from ziro import Ziro; print(Ziro(user='u').chat('hi'))"`.

## Phased task checklist

- [ ] **Phase 1 — `ziro/` package + `Ziro` over `TurnRunner` + tests
      (no CLI change yet).**
  - [ ] `ziro/__init__.py` — re-export `Ziro`, `CapabilitiesHandle`,
        `TurnResult`, `StreamEvent`; pin `__all__`; `__version__`.
  - [ ] `ziro/types.py` — re-export `TurnResult` from `app.cli.runner`;
        define `StreamEvent` alias.
  - [ ] `ziro/capabilities.py` — `CapabilitiesHandle` stub
        (`list/status/add/remove` raise the F21 marker).
  - [ ] `ziro/agent.py` — `Ziro` with the private-loop bridge,
        `__enter__`/`__exit__` + `__aenter__`/`__aexit__` over
        `TurnRunner.session()`, `chat`/`achat`/`turn`/`aturn`/`stream`/`astream`
        delegating to `make_human` + `run_turn`, `use_agent`/`use_model`/
        `use_thread` over `switch_*`, `use_flavour` stub, `.graph`/`.as_runnable()`,
        `.capabilities`.
  - [ ] `ziro/py.typed` — empty PEP 561 marker.
  - [ ] `tests/test_sdk_smoke.py` — stub-LLM one turn, `.graph` Runnable,
        `.turn().to_json()` keys, stream yields then stops, lifecycle idempotent,
        capability/flavour stubs raise.
  - [ ] Gate: `mypy .` clean; new tests green; `app.*` does not import `ziro`.

- [ ] **Phase 2 — CLI / TUI / `chat_once` re-wire keeping the `-p` contract.**
  - [ ] `app/main.py` — document `print_once` as the single headless entry in the
        `-p` block; confirm `_launch_tui` keeps its `TurnRunner` + background loop
        unchanged; no output change.
  - [ ] `app/cli/chat_once.py` — keep the `print_once` delegation; comment the SDK
        provenance; confirm `--submit`/`--status` + prefix preprocessing intact.
  - [ ] `tests/test_cli_parity.py` — golden snapshot: `-p` plain text, `-p --json`
        dict, and `chat_once.run` dict all match the pre-F20 contract against the
        stub LLM (exact keys + order).
  - [ ] Gate: `mypy .` clean; parity tests green; manual `ziro --user u -p "hi"`
        and `-p "hi" --json` diff-clean vs. a saved baseline.

- [ ] **Phase 3 — `.graph`/`.as_runnable()` embedding + packaging + surface test.**
  - [ ] Embedding test — mount `Ziro(...).as_runnable()` as a node in a tiny
        host `StateGraph`, run one turn, assert the reply flows through.
  - [ ] `pyproject.toml` — `packages = ["app", "ziro", "skills"]`; force-include
        `ziro/py.typed`.
  - [ ] `tests/test_sdk_surface.py` — pin `ziro.__all__`; assert no extra public
        names leak; assert the one-way `ziro → app` import rule
        (no `app.*` imports `ziro`).
  - [ ] Packaging smoke — build the wheel, install into a clean venv (base extras
        only), `python -c "from ziro import Ziro; Ziro(user='ci').chat('hi')"`
        returns a reply (acceptance §10.1).
  - [ ] Gate: `mypy .` clean; full `pytest tests/` green; `build_graph`/`AgentState`/
        TUI widgets byte-identical.
