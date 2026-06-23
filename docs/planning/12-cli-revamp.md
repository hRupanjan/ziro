# CLI Revamp (TUI + `-p` Headless) Plan

> Plan **12** · Track **E** · **Wave 3** · Hard deps: none · Size: **L**
> Soft (rendered, never blocking): [`05-self-improving-memory.md`](05-self-improving-memory.md),
> [`02-hitl-interrupt-plumbing.md`](02-hitl-interrupt-plumbing.md) (the approval
> modal renders its `InterruptRequest`), `08-task-execution-todo.md` (the todo
> pane), F11 Voice (mic indicator), F13 Queue (depth), F14 Commands (palette).
> Roadmap card: [`../../ROADMAP.md`](../../ROADMAP.md) **F12** (Track E, Wave 3).

## Context

DeepAgent has **two front doors that have quietly converged on the same shape**.
The interactive REPL ([`app/main.py`](../../app/main.py)) reads a line, builds a
multimodal turn, runs an interrupt-aware resume loop, and prints the tail. The
single-shot JSON driver ([`app/cli/chat_once.py`](../../app/cli/chat_once.py))
does the *same* thing once and emits one JSON line. They were written separately
(02 added the resume loop to both; 04 added attachments to both), and they have
drifted into near-duplicates of one another.

Look at the two driver loops side by side. The interactive one
([`app/main.py:111-132`](../../app/main.py)):

```python
# app/main.py:116-132  (interactive REPL — human present)
invoke_input: "dict | Command" = {"messages": [human]}
while True:
    result = await graph.ainvoke(invoke_input, config=config)
    interrupts = result.get("__interrupt__")
    if not interrupts:
        break
    resume_map = {}
    for intr in interrupts:
        req = InterruptRequest(**intr.value)
        resp = render_interactive(req, console)         # ← asks the human
        resume_map[intr.id] = resp.model_dump()
    invoke_input = Command(resume=resume_map)

last_message = result["messages"][-1]
console.print("\n[bold cyan]Agent:[/bold cyan]")
console.print(Markdown(extract_text(last_message.content)))
```

and the headless one ([`app/cli/chat_once.py:104-138`](../../app/cli/chat_once.py)):

```python
# app/cli/chat_once.py:104-138  (single-shot — no human present)
invoke_input: "dict | Command" = {"messages": [human]}
interrupt_log: list[dict] = []
result: dict = {}
for _ in range(MAX_INTERRUPT_ROUNDS):                    # ← bounded, no human
    result = await graph.ainvoke(invoke_input, config=config)
    interrupts = result.get("__interrupt__")
    if not interrupts:
        break
    resume_map = {}
    for intr in interrupts:
        req = InterruptRequest(**intr.value)
        resp = render_non_interactive(req)              # ← auto-deny / queue
        interrupt_log.append({...})
        resume_map[intr.id] = resp.model_dump()
    invoke_input = Command(resume=resume_map)

last = result["messages"][-1]
return {"thread_id": thread_id, "agent_id": profile.agent_id,
        "reply": extract_text(last.content), ...}
```

**The enabling observation:** both functions are, structurally,

```
select_profile → build config → get_agent_llm → (checkpointer + store) →
  build_local_registry + ingest_mcp_tools + register_subagent_tools →
  build_graph → build_human_message → [interrupt-aware ainvoke loop] → render
```

The *only* differences are (a) `select_profile(interactive=True|False)`, (b) the
banner print + `console.input` loop that wraps `main.py`, (c)
`render_interactive` vs `render_non_interactive` inside the loop, and (d) the
output: a `rich.Markdown` print vs a JSON dict. Everything from
`build_local_registry` ([`main.py:54`](../../app/main.py),
[`chat_once.py:75`](../../app/cli/chat_once.py)) through the resume loop is copied
almost line for line — including the F09 `SpawnContext` second-pass registration
([`main.py:58-66`](../../app/main.py),
[`chat_once.py:79-87`](../../app/cli/chat_once.py)).

That duplication is the debt this plan pays down, and the lever it uses to build
the TUI. **If both paths call one shared core, the TUI is just a third front-end
over the same core** — and `-p` headless is the *existing* `chat_once` behavior,
relocated.

### What `claude -p` actually means here (locked design)

| # | Decision | Choice |
|---|---|---|
| 1 | Entry points | **ONE.** `python -m app.main` → full **Textual TUI** by default; `-p`/`--print` flips the *same* program to **headless print**. |
| 2 | TUI framework | **Textual** (full async TUI: panes, widgets, modals, CSS; snapshot-testable). A **new dependency.** |
| 3 | Headless input | `-p "msg"` (arg) **or** `-p` + piped **stdin**; one turn; print text (or `--json`); exit. |
| 4 | Shared core | New `app/cli/runner.py` — the run-one-turn logic extracted from `chat_once.run`. Both front-ends are thin wrappers. |
| 5 | Back-compat | `app/cli/chat_once.py` becomes a **thin alias over `main -p`**; the `-p --json` path reproduces `chat_once`'s **exact** JSON contract. |
| 6 | Flag matrix | bare → TUI; `-p "msg"` → headless; `-p` + stdin → pipe; `--user`/`--agent`/`--thread`/`--attach` work in **both** modes. |
| 7 | Degrade | A plain (`rich`-only) fallback for dumb terminals / no-TTY / `--no-tui`. |

### How it relates to existing work

- **HITL interrupts (F02/F05, shipped)** — the TUI does not re-invent the resume
  loop. It runs the *same* `ainvoke → __interrupt__ → Command(resume=...)` loop the
  drivers already run ([`main.py:117-127`](../../app/main.py)); the difference is
  the renderer. `render_interactive` becomes an **approval modal**; `-p` keeps
  `render_non_interactive` ([`interrupts.py:131`](../../app/graph/interrupts.py)).
- **Todos (F08, shipped)** + **active_tools** — the TUI's status pane is a *read*
  of `AgentState.todos` ([`state.py:88`](../../app/graph/state.py)) and
  `active_tools` ([`state.py:81`](../../app/graph/state.py)). No state change; the
  TUI is a viewer.
- **Multimodal input (F04, shipped)** — both front-ends call the *same*
  `parse_attachments` / `build_human_message`
  ([`app/io/attachments.py`](../../app/io/attachments.py)); the TUI adds `/img`
  parsing to its input box, identical to the REPL today
  ([`main.py:98-105`](../../app/main.py)).
- **No graph change.** Topology, nodes, and `build_graph` are untouched. This is a
  driver-layer feature, exactly as F02 was.

## Goals / Non-Goals

**Goals**

1. **One entry point.** `python -m app.main` launches the TUI; `-p` flips the same
   program to headless print. No second binary.
2. **A shared run-one-turn core** (`app/cli/runner.py`) that all three front-ends
   (TUI, `-p`, the back-compat `chat_once` alias) call — kill the duplication.
3. **A Textual TUI** that renders: a scrollback transcript (assistant markdown +
   reasoning blocks), a side pane bound to `todos` + `active_tools`, an **approval
   modal** rendering the shared `InterruptRequest`, and a **status footer** (agent,
   thread, model, token/cost).
4. **Exact `-p` back-compat.** `-p --json` reproduces the current `chat_once` JSON
   line byte-for-byte (same keys, same order of resolution) so existing automation
   keeps working.
5. **Flag parity** across modes (`--user`/`--agent`/`--thread`/`--attach`), plus a
   plain fallback for non-TTY/dumb terminals.

**Non-Goals**

- **No `AgentState` change.** The TUI only *reads* state. (Explicitly called out
  under State changes.)
- **No graph topology change** — no new nodes, no edge rewiring.
- **Not the hard owner of F11/F13/F14.** It *renders* their surfaces if present
  and degrades to nothing if absent; it does not implement them.
- **No new persistence.** Token/cost in the footer is computed from what the
  stream/usage metadata already carries; no new store schema.
- **No web/remote UI.** Terminal only.

## Key Abstraction: the shared `app/cli/runner.py` core + the front-end split

A single async generator-style core owns *everything between* profile resolution
and the rendered turn. The front-ends differ only in **how they read input**, **how
they render output**, and **which interrupt renderer they inject**.

```
                         app/cli/runner.py  (the shared core — built once)
   ┌─────────────────────────────────────────────────────────────────────────┐
   │ TurnRunner:                                                               │
   │   .__aenter__()  → select_profile, get_agent_llm, open checkpointer+store,│
   │                    build registry (local + MCP + subagent), build_graph    │
   │   .run_turn(human, *, renderer, on_event=None) -> TurnResult              │
   │        └─ the interrupt-aware ainvoke/resume loop (the ONE copy)          │
   │   .__aexit__()   → close store/checkpointer                               │
   └─────────────────────────────────────────────────────────────────────────┘
        ▲                         ▲                              ▲
        │ renderer=modal          │ renderer=non_interactive     │ renderer=non_interactive
        │ on_event=tui_sink       │ on_event=None                │ on_event=None
        │                         │                              │
   app/tui/app.py            app/cli/runner.print_once()    app/cli/chat_once.py
   (Textual front-end)        (the -p front-end)             (thin alias → main -p)
```

The core exposes two things:

- **`TurnRunner`** — an async context manager that does the heavy setup
  (`select_profile → graph`) **once** and can run **many** turns (the TUI is a
  long-lived session; `-p` runs exactly one). This is what lets the TUI hold an
  open store/checkpointer across an entire session while `-p` opens and closes for
  a single turn.
- **`run_turn(human, *, renderer, on_event)`** — the **single** copy of the
  interrupt-aware resume loop ([`main.py:117-127`](../../app/main.py) /
  [`chat_once.py:107-125`](../../app/cli/chat_once.py)). `renderer` is the injected
  interrupt resolver (`render_interactive` / a TUI modal / `render_non_interactive`);
  `on_event` is an optional callback the TUI uses to receive incremental
  stream/state updates. It returns a `TurnResult` carrying everything both the JSON
  contract and the TUI need.

The **front-end is now thin**: the TUI is "read from a Textual `Input`, call
`run_turn` with a modal renderer + an event sink, paint the result"; the `-p`
front-end is "read from arg/stdin, call `run_turn` with `render_non_interactive`,
print the result or JSON". `chat_once.py` collapses to "call the `-p` path".

This is the same composition discipline the rest of the codebase uses: F09
subagents reuse `build_graph` verbatim rather than reinvent a loop; here the three
front-ends reuse `TurnRunner.run_turn` verbatim.

## Architecture

The dispatch happens in `argparse` land, *before* any graph work. `main.py` is
reduced to an arg parser + a two-way branch.

```
  python -m app.main [flags] [--print "msg"]
            │
            ▼
   ┌──────────────────────────────────────────────────────────────────┐
   │  app/main.py :: main()  — argparse + dispatch                      │
   │     -p/--print present? ──yes──► PRINT FRONT-END (headless)        │
   │             │ no                                                   │
   │             ▼                                                      │
   │     TTY + textual importable + not --no-tui? ──no──► PLAIN FALLBACK│
   │             │ yes                                                  │
   │             ▼                                                      │
   │           TUI FRONT-END (Textual)                                 │
   └──────────────────────────────────────────────────────────────────┘
            │                       │                        │
            ▼                       ▼                        ▼
   app/tui/app.py          app/cli/runner.print_once  app/main.chat()  (rich-only)
   DeepAgentTUI(App)         (one turn, plain/JSON)     legacy REPL, degraded
            │                       │                        │
            └───────────────┬───────┴────────────────────────┘
                            ▼
                 app/cli/runner.TurnRunner          (the shared core)
                            │
                            ▼
        select_profile → get_agent_llm → checkpointer + store →
        build_local_registry → ingest_mcp_tools → register_subagent_tools →
        build_graph
                            │
                            ▼
        run_turn(human, renderer, on_event):
              while/for:  result = await graph.ainvoke(invoke_input, config)
                          "__interrupt__"? ──► renderer(req) ──► Command(resume=…)
                          else break
              └─ (TUI only) astream events → on_event(...)  incremental paint
                            │
                            ▼
                       TurnResult  →  {transcript update | JSON line}

   Graph (UNCHANGED):  START → [input_guard]? → [compaction]? → agent ↔ tools → [output_guard]? → END
                       (interrupt fires inside a node; compiled with checkpointer at graph.py:354)
```

The TUI adds **one** capability the print path does not use: incremental
rendering. Instead of `await graph.ainvoke(...)` (one shot, render the tail), the
TUI uses `graph.astream(..., stream_mode=["messages", "values"])` so it can paint
tokens as they arrive and refresh the todo/tool panes from each `values` update.
`run_turn` accepts an `on_event` callback precisely so the **resume-loop logic
stays in one place** while the rendering differs: the print path passes
`on_event=None` (fall back to `ainvoke`), the TUI passes a sink that pushes events
onto the Textual message queue.

## State changes

**None in `AgentState`.** This is load-bearing and deliberate. The TUI is a pure
**reader** of state that the graph already produces:

- transcript ← `result["messages"]` / streamed `messages` events;
- todo pane ← `AgentState.todos` ([`state.py:88`](../../app/graph/state.py));
- tool pane ← `AgentState.active_tools` ([`state.py:81`](../../app/graph/state.py));
- running-summary indicator ← `AgentState.running_summary`
  ([`state.py:84`](../../app/graph/state.py));
- approval modal ← the runtime `__interrupt__` payload (an `InterruptRequest`,
  whose telemetry mirror is `AgentState.pending_interrupt`
  ([`state.py:98`](../../app/graph/state.py))).

No field is added, no reducer is touched, no checkpoint shape changes. A
`--thread` resume in the TUI shows exactly the state the checkpoint already holds.
The high-contention `state.py` file (per the README coordination note) is **not**
edited by this plan.

## New / changed files

```
app/cli/runner.py        # NEW — TurnRunner (shared core) + print_once (the -p front-end)
app/tui/__init__.py      # NEW — package marker + run_tui() launcher
app/tui/app.py           # NEW — DeepAgentTUI(textual.App): layout, session loop, event wiring
app/tui/widgets.py       # NEW — TranscriptLog, StatusFooter, SidePane (todos + active_tools)
app/tui/modals.py        # NEW — ApprovalModal(ModalScreen) rendering an InterruptRequest
app/tui/styles.tcss      # NEW — Textual CSS (panes, footer, modal)
app/main.py              # REWRITTEN — argparse → dispatch {TUI | -p | plain fallback}
app/cli/chat_once.py     # SLIMMED — thin alias delegating to runner.print_once (back-compat)
pyproject.toml           # CHANGED — add `textual` dependency
tests/test_runner.py     # NEW — shared-core + JSON-contract parity
tests/test_tui.py        # NEW — Textual snapshot + modal/pane behavior
```

### `app/cli/runner.py` (new) — the shared core

The extraction of `chat_once.run` ([`chat_once.py:46-138`](../../app/cli/chat_once.py))
and the `main.chat` setup ([`main.py:28-68`](../../app/main.py)) into one place.

```python
"""Shared run-one-turn core for every DeepAgent front-end (TUI, -p headless,
the chat_once alias). Owns the single copy of: profile resolve → build graph →
interrupt-aware ainvoke/resume loop. Front-ends inject an interrupt *renderer*
and (optionally) an *event sink* and consume a TurnResult."""
from __future__ import annotations

import sys
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from app.graph.graph import build_graph
from app.graph.interrupts import (
    MAX_INTERRUPT_ROUNDS, InterruptRequest, InterruptResponse,
    render_non_interactive,
)
from app.graph.state import extract_text
from app.io.attachments import build_human_message, parse_attachments
from app.core.agent_profiles import select_profile
from app.core.config import OPENROUTER_MODEL, get_agent_llm, get_langfuse_handler
from app.memory.checkpointer import get_checkpointer
from app.memory.store import get_store
from app.tools.bootstrap import build_local_registry, ingest_mcp_tools

# An interrupt renderer maps a request → a response. Sync (render_interactive /
# render_non_interactive) or async (the TUI modal awaits a human button press).
Renderer = Callable[[InterruptRequest], "InterruptResponse | Awaitable[InterruptResponse]"]
EventSink = Callable[[dict], None]   # TUI-only: incremental stream/state events


@dataclass
class TurnResult:
    """Everything any front-end needs from one turn — superset of the chat_once
    JSON contract plus the message tail the TUI paints."""
    thread_id: str
    agent_id: str
    reply: str
    guardrail_blocked: bool = False
    guardrail_reason: Optional[str] = None
    guardrail_category: Optional[str] = None
    interrupted: bool = False
    interrupts: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict)   # the final graph result (TUI reads todos/tools)

    def to_json(self) -> dict:
        """The EXACT chat_once contract (same keys, same order). Back-compat."""
        return {
            "thread_id": self.thread_id,
            "agent_id": self.agent_id,
            "reply": self.reply,
            "guardrail_blocked": self.guardrail_blocked,
            "guardrail_reason": self.guardrail_reason,
            "guardrail_category": self.guardrail_category,
            "interrupted": self.interrupted,
            "interrupts": self.interrupts,
        }


class TurnRunner:
    """Async context manager: heavy setup once, many turns. The TUI holds it open
    for a whole session; -p opens it for exactly one turn."""

    def __init__(self, user_id: str, *, agent: str | None, thread_id: str | None,
                 interactive: bool):
        self.user_id = user_id
        self.interactive = interactive
        self.profile = select_profile(agent, interactive=interactive)
        self.thread_id = thread_id or f"{user_id}_{self.profile.agent_id}_{uuid.uuid4().hex[:8]}"
        self.active_model = self.profile.model or OPENROUTER_MODEL
        self.attach_cfg = self.profile.load_attachment_config()
        self._config = self._build_config()
        self._cm = None
        self.graph = None

    def _build_config(self) -> RunnableConfig:
        cfg: RunnableConfig = {"configurable": {
            "thread_id": self.thread_id, "user_id": self.user_id,
            "agent_id": self.profile.agent_id}}
        h = get_langfuse_handler()
        if h:
            cfg["callbacks"] = [h]
            cfg["metadata"] = {"langfuse_user_id": self.user_id,
                               "langfuse_session_id": self.thread_id}
        return cfg

    @asynccontextmanager
    async def session(self):
        """Open checkpointer + store, build registry + graph. One copy of the
        main.py:51-68 / chat_once.py:73-89 setup block."""
        llm = get_agent_llm(self.profile)
        async with get_checkpointer() as checkpointer:
            with get_store() as store:
                registry = build_local_registry(store, profile=self.profile)
                mcp_tools = await build_mcp_tools(self.profile.load_mcp_config())
                ingest_mcp_tools(registry, mcp_tools)
                # F09: second-pass subagent registration (identical to both drivers).
                from app.subagents.orchestrator import SpawnContext
                from app.tools.bootstrap import register_subagent_tools
                spawn_ctx = SpawnContext(
                    llm=llm, store=store, checkpointer=checkpointer, registry=registry,
                    parent_core=list(self.profile.load_tool_policy().get("core_tools", [])))
                register_subagent_tools(registry, spawn_ctx, self.profile)
                self.graph = build_graph(llm, store, checkpointer,
                                         registry=registry, profile=self.profile)
                yield self

    def make_human(self, raw_text: str, attach: list[str] | None):
        """F04 multimodal turn — the same parse/build both front-ends used."""
        clean_text, inline_paths = parse_attachments(raw_text)
        paths = (attach or []) + inline_paths
        return build_human_message(clean_text, paths, self.active_model, self.attach_cfg), paths

    async def run_turn(self, human, *, renderer: Renderer,
                       on_event: EventSink | None = None) -> TurnResult:
        """THE single copy of the interrupt-aware resume loop. Bounded for safety
        (it was unbounded in main.py — the TUI inherits the chat_once bound)."""
        invoke_input: "dict | Command" = {"messages": [human]}
        interrupt_log: list[dict] = []
        result: dict = {}
        for _ in range(MAX_INTERRUPT_ROUNDS):
            result = await self._invoke(invoke_input, on_event)
            interrupts = result.get("__interrupt__")
            if not interrupts:
                break
            resume_map = {}
            for intr in interrupts:
                req = InterruptRequest(**intr.value)
                resp = renderer(req)
                if hasattr(resp, "__await__"):       # async TUI modal
                    resp = await resp
                interrupt_log.append({"kind": req.kind.value, "reason": req.reason,
                                      "action": resp.action, "source": resp.source})
                resume_map[intr.id] = resp.model_dump()
            invoke_input = Command(resume=resume_map)

        last = result["messages"][-1]
        return TurnResult(
            thread_id=self.thread_id, agent_id=self.profile.agent_id,
            reply=extract_text(last.content),
            guardrail_blocked=result.get("guardrail_blocked", False),
            guardrail_reason=result.get("guardrail_reason") or None,
            guardrail_category=result.get("guardrail_category") or None,
            interrupted=bool(interrupt_log), interrupts=interrupt_log, raw=result)

    async def _invoke(self, invoke_input, on_event):
        """ainvoke when no sink; astream (incremental) when the TUI wants events."""
        if on_event is None:
            return await self.graph.ainvoke(invoke_input, config=self._config)
        final: dict = {}
        async for mode, chunk in self.graph.astream(
                invoke_input, config=self._config, stream_mode=["messages", "values"]):
            if mode == "values":
                final = chunk            # latest full state (todos, active_tools, messages)
                on_event({"type": "state", "values": chunk})
            else:                        # ("messages", (msg, metadata)) token stream
                on_event({"type": "token", "chunk": chunk})
        return final


# ---- the -p / chat_once front-end (one turn, plain or JSON) ----

async def print_once(*, user_id: str, message: str | None, thread_id: str | None,
                     agent: str | None, attach: list[str] | None, as_json: bool) -> dict:
    """Headless single turn. message=None → read stdin (the `-p` + pipe path)."""
    if message is None:
        message = sys.stdin.read().strip()
    runner = TurnRunner(user_id, agent=agent, thread_id=thread_id, interactive=False)
    async with runner.session():
        human, _ = runner.make_human(message, attach)
        res = await runner.run_turn(human, renderer=render_non_interactive)
    return res.to_json()
```

> One subtlety: `main.py`'s loop was **unbounded** (`while True`) because a human
> can keep approving; `chat_once`'s was bounded by `MAX_INTERRUPT_ROUNDS`. The
> shared `run_turn` is bounded for **all** callers — a runaway re-interrupt can no
> longer wedge even the TUI, and a human who hits the bound simply re-sends. The
> import of `build_mcp_tools` rides at module top alongside the others (elided in
> the sketch for brevity).

### `app/tui/app.py` (new) — the Textual application

```python
"""DeepAgent terminal UI (Textual). A thin front-end over runner.TurnRunner:
read input → run_turn(modal renderer, event sink) → paint transcript + panes."""
from __future__ import annotations

import asyncio

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Input

from app.cli.runner import TurnRunner
from app.graph.interrupts import InterruptRequest, InterruptResponse
from app.graph.state import extract_text
from app.tui.modals import ApprovalModal
from app.tui.widgets import SidePane, StatusFooter, TranscriptLog


class DeepAgentTUI(App):
    CSS_PATH = "styles.tcss"
    BINDINGS = [("ctrl+c", "quit", "Quit"), ("ctrl+l", "clear", "Clear")]

    def __init__(self, runner: TurnRunner):
        super().__init__()
        self.runner = runner
        self._busy = False

    def compose(self) -> ComposeResult:
        with Horizontal():
            with Vertical(id="main"):
                yield TranscriptLog(id="transcript")
                yield Input(placeholder="Message (use /img <path> to attach)…", id="prompt")
            yield SidePane(id="side")          # todos + active_tools
        yield StatusFooter(id="footer")

    def on_mount(self) -> None:
        f = self.query_one(StatusFooter)
        f.set_session(agent=self.runner.profile.agent_id, thread=self.runner.thread_id,
                      model=self.runner.profile.model or "env default")
        self.query_one(Input).focus()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text or self._busy:
            return
        event.input.value = ""
        human, paths = self.runner.make_human(text, attach=None)
        self.query_one(TranscriptLog).add_user(text)
        self._busy = True
        self.run_worker(self._drive(human), exclusive=True)  # off the UI thread

    async def _drive(self, human) -> None:
        try:
            res = await self.runner.run_turn(
                human, renderer=self._approve, on_event=self._on_event)
            self.query_one(TranscriptLog).add_agent(res.reply)
        finally:
            self._busy = False

    def _on_event(self, ev: dict) -> None:
        """Stream sink → incremental paint. Marshalled onto the UI thread."""
        if ev["type"] == "token":
            self.call_from_thread(self.query_one(TranscriptLog).stream_token, ev["chunk"])
        elif ev["type"] == "state":
            v = ev["values"]
            self.call_from_thread(self.query_one(SidePane).update_state,
                                  v.get("todos", []), v.get("active_tools", []))
            self.call_from_thread(self.query_one(StatusFooter).update_usage, v)

    async def _approve(self, req: InterruptRequest) -> InterruptResponse:
        """The interrupt renderer: push a modal, await the human's button."""
        return await self.push_screen_wait(ApprovalModal(req))


def run_tui(runner: TurnRunner) -> None:
    DeepAgentTUI(runner).run()
```

`_approve` is the async renderer the shared loop accepts (`run_turn` awaits it):
the modal *is* `render_interactive`, rendered as a screen instead of a console
prompt. The session is held open by the caller (`async with runner.session()`)
around `app.run()`.

### `app/tui/widgets.py` (new) — transcript / footer / panes

```python
"""Read-only render widgets. None of them mutate AgentState — they paint what
the stream/result already produced."""
from textual.widgets import RichLog, Static
from rich.markdown import Markdown


class TranscriptLog(RichLog):
    """Scrollback. Assistant turns render as markdown; reasoning blocks rendered
    dimmed (extract_text already strips them for the plain reply)."""
    def add_user(self, text: str) -> None:
        self.write(f"[bold green]You:[/bold green] {text}")

    def add_agent(self, text: str) -> None:
        self.write("[bold cyan]Agent:[/bold cyan]")
        self.write(Markdown(text))

    def stream_token(self, chunk) -> None:
        ...  # append token deltas to the in-progress assistant line


class SidePane(Static):
    """Bound to AgentState.todos (state.py:88) + active_tools (state.py:81)."""
    def update_state(self, todos: list, active_tools: list[str]) -> None:
        lines = ["[b]Todos[/b]"]
        for t in todos:
            mark = {"completed": "x", "in_progress": "~"}.get(t.get("status"), " ")
            lines.append(f"  [{mark}] {t.get('content', '')}")
        lines += ["", "[b]Active tools[/b]", *(f"  • {n}" for n in active_tools)]
        self.update("\n".join(lines))


class StatusFooter(Static):
    """agent · thread · model · tokens/cost. Usage from stream metadata; cost
    via the model_specs catalog already fetched per process."""
    def set_session(self, *, agent: str, thread: str, model: str) -> None: ...
    def update_usage(self, values: dict) -> None: ...
```

### `app/tui/modals.py` (new) — the approval modal

The HITL surface. It renders **the same `InterruptRequest`** the console prompt
renders ([`interrupts.py:107-128`](../../app/graph/interrupts.py)), but as a modal
screen returning an `InterruptResponse` — fully reusing the F02 contract.

```python
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from app.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse


class ApprovalModal(ModalScreen[InterruptResponse]):
    """Renders an InterruptRequest; dismisses with the chosen InterruptResponse.
    Permission → option buttons (allow/deny/allow_always); handoff → text reply."""
    def __init__(self, req: InterruptRequest):
        super().__init__()
        self.req = req

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Static(f"⏸  {self.req.kind.value} — action required", id="title")
            yield Static(self.req.reason, id="reason")
            if self.req.payload:
                yield Static(str(self.req.payload), id="detail")
            for opt in (self.req.options or [self.req.default_action or "deny"]):
                yield Button(opt, id=f"opt-{opt}")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        action = event.button.id.removeprefix("opt-")
        self.dismiss(InterruptResponse(action=action, source="human"))
```

`push_screen_wait(ApprovalModal(req))` (in `app.py`) blocks the worker — not the
UI — until a button is pressed, mirroring `console.input("Decision:")`. A handoff
`kind` swaps the buttons for an `Input` whose submit becomes the free-text reply
(the same branch `render_interactive` takes at
[`interrupts.py:120-122`](../../app/graph/interrupts.py)).

### `app/main.py` (rewritten) — the dispatcher

```python
"""Single front door. Bare → Textual TUI; -p/--print → headless; no-TTY/--no-tui
→ plain rich fallback. All flags work in every mode."""
import argparse, asyncio, json, sys

from app.cli.runner import TurnRunner, print_once


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="DeepAgent — LangGraph conversational agent")
    p.add_argument("--user", required=True, help="User ID (scopes long-term memory)")
    p.add_argument("--thread", default=None, help="Thread ID to resume a previous session")
    p.add_argument("--agent", default=None, help="Agent ID (omit for the interactive picker)")
    p.add_argument("--attach", action="append", default=None, help="Image path (repeatable)")
    # The claude -p flip. nargs='?' → `-p "msg"` (arg) OR bare `-p` (read stdin).
    p.add_argument("-p", "--print", dest="print_msg", nargs="?", const="",
                   default=None, help="Headless: run one turn and print, then exit.")
    p.add_argument("--json", action="store_true", help="With -p: emit the chat_once JSON line.")
    p.add_argument("--no-tui", action="store_true", help="Force the plain fallback REPL.")
    return p


def main() -> None:
    args = _build_parser().parse_args()

    # 1) HEADLESS — the -p path (back-compat with chat_once).
    if args.print_msg is not None:
        msg = args.print_msg or None      # "" (bare -p) → read stdin in print_once
        out = asyncio.run(print_once(
            user_id=args.user, message=msg, thread_id=args.thread,
            agent=args.agent, attach=args.attach, as_json=args.json))
        print(json.dumps(out, ensure_ascii=False) if args.json else out["reply"])
        return

    # 2) TUI — default, when we have a real terminal and Textual is importable.
    want_tui = sys.stdout.isatty() and not args.no_tui
    if want_tui:
        try:
            from app.tui import run_tui
        except ImportError:
            want_tui = False
        else:
            runner = TurnRunner(args.user, agent=args.agent, thread_id=args.thread,
                                interactive=True)
            asyncio.run(_tui_session(runner))   # opens runner.session() around app.run()
            return

    # 3) PLAIN FALLBACK — the legacy rich REPL for dumb terminals / no-TTY.
    from app.main_plain import chat   # the old chat() loop, preserved verbatim
    asyncio.run(chat(user_id=args.user, thread_id=args.thread,
                     agent=args.agent, attach=args.attach))
```

> The legacy `chat()` REPL ([`main.py:22-132`](../../app/main.py)) is **preserved**
> as `app/main_plain.py` so the dumb-terminal fallback is the proven code path, not
> a new one. `_tui_session` is a tiny coroutine that does
> `async with runner.session(): run_tui(runner)`.

### `app/cli/chat_once.py` (slimmed) — thin alias over `main -p`

The whole `run()` body ([`chat_once.py:46-138`](../../app/cli/chat_once.py)) is
gone — it now lives in `runner.print_once`. The module survives **only** for the
documented `python -m app.cli.chat_once` invocation and any import of `run`.

```python
"""Back-compat shim. The single-shot logic moved to app.cli.runner.print_once;
this module preserves the `python -m app.cli.chat_once ... --message` entry point
and the exact JSON output contract."""
from __future__ import annotations
import argparse, asyncio, json, sys
from app.cli.runner import print_once


async def run(user_id, message, thread_id, agent=None, attach=None) -> dict:
    """Preserved signature — delegates to the shared core. Returns the SAME dict."""
    return await print_once(user_id=user_id, message=message, thread_id=thread_id,
                            agent=agent, attach=attach, as_json=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="DeepAgent — single-shot invocation")
    parser.add_argument("--user", required=True)
    parser.add_argument("--thread", default=None)
    parser.add_argument("--message", required=True)
    parser.add_argument("--agent", default=None)
    parser.add_argument("--attach", action="append", default=None)
    args = parser.parse_args()
    try:
        out = asyncio.run(run(args.user, args.message, args.thread, args.agent, args.attach))
        print(json.dumps(out, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)
```

The `run()` signature, the `--message`/`--user`/`--thread`/`--agent`/`--attach`
flags, the single-JSON-line stdout, the `{"error": ...}` stderr + exit 1 on
failure — all preserved exactly. Existing scripts calling
`python -m app.cli.chat_once` **do not change**.

## Integration points (exact `file:line` refs)

| Where | Today | Change |
|---|---|---|
| [`app/main.py:135-165`](../../app/main.py) `main()` | argparse → `asyncio.run(chat(...))` | rewrite to dispatch `{ -p print_once \| TUI \| plain fallback }` |
| [`app/main.py:22-132`](../../app/main.py) `chat()` | the full interactive REPL | move verbatim to `app/main_plain.py` (the dumb-terminal fallback) |
| [`app/main.py:51-68`](../../app/main.py) setup block | checkpointer/store/registry/graph build | extract → `TurnRunner.session()` (one copy) |
| [`app/main.py:117-127`](../../app/main.py) resume loop | unbounded `while True` interrupt loop | extract → `TurnRunner.run_turn` (bounded; `renderer` injected) |
| [`app/cli/chat_once.py:46-138`](../../app/cli/chat_once.py) `run()` | the headless turn + JSON | move → `runner.print_once`; `chat_once.run` becomes a 1-line delegate |
| [`app/cli/chat_once.py:107-125`](../../app/cli/chat_once.py) | bounded `render_non_interactive` loop | this IS `run_turn` with `renderer=render_non_interactive` |
| [`app/cli/chat_once.py:127-138`](../../app/cli/chat_once.py) | the JSON contract dict | becomes `TurnResult.to_json()` — identical keys/order |
| [`app/graph/interrupts.py:107-128`](../../app/graph/interrupts.py) `render_interactive` | console prompt | the TUI `ApprovalModal` is its modal equivalent; both return `InterruptResponse` |
| [`app/graph/interrupts.py:131-143`](../../app/graph/interrupts.py) `render_non_interactive` | fail-closed default | reused unchanged as the `-p` renderer |
| [`app/io/attachments.py`](../../app/io/attachments.py) `build_human_message` / `parse_attachments` | called by both drivers | called once by `TurnRunner.make_human` (TUI `/img` + `-p --attach`) |
| [`app/graph/state.py:81,84,88,98`](../../app/graph/state.py) | `active_tools` / `running_summary` / `todos` / `pending_interrupt` | **read only** — the TUI panes/footer/modal bind to these; no edit |
| [`app/graph/graph.py:354`](../../app/graph/graph.py) `graph.compile(checkpointer=..., store=...)` | compiled with checkpointer | **no change** — same graph; the TUI just `astream`s it |
| [`app/graph/graph.py:198`](../../app/graph/graph.py) `build_graph(...)` | the builder | **no change** — `TurnRunner` calls it identically |
| [`pyproject.toml:41`](../../pyproject.toml) (`rich>=13.0`) | rich present | add `textual` beside it; reuse rich (Textual depends on rich) |

**The interactive-vs-headless fork is now one line**: which `renderer` you pass to
`run_turn`. Everything else — setup, loop, result shape — is shared.

## Dependencies

| Dep | Type | Why |
|---|---|---|
| **`textual`** | **NEW (TUI only)** | The async TUI: `App`, `ModalScreen`, widgets, CSS, snapshot testing. Pulls in `rich` (already pinned, [`pyproject.toml:41`](../../pyproject.toml)) — no rich version bump. |
| **`pytest-textual-snapshot`** | NEW (dev/test) | SVG snapshot tests for the TUI (the README's "snapshot-test" mitigation). Dev-group only. |
| `rich>=13.0` | Present | Markdown rendering in the transcript + the plain fallback; Textual builds on it. |
| `langgraph` (`ainvoke`/`astream`/`Command`/`interrupt`) | Present | `astream(stream_mode=["messages","values"])` powers incremental TUI render; `ainvoke` powers `-p`. No version change. |
| `app.graph.interrupts` (F02) | Present, shipped | `InterruptRequest`/`Response`, `render_*`, `MAX_INTERRUPT_ROUNDS` — reused by the modal + `-p`. |

`textual` is the only runtime addition, and it is **import-guarded**: if it is
absent (or the terminal is not a TTY), `main.py` falls back to the plain `rich`
REPL, so the headless `-p` path has **zero** new hard dependency.

## Risks & mitigations

- **Windows console quirks.** This project is Windows-primary (PowerShell) with a
  Bash tool. Textual runs on the modern Windows Terminal but degrades on legacy
  `conhost`/`cmd.exe` (limited ANSI, truecolor, mouse). *Mitigation:* the
  `sys.stdout.isatty()` + import-guard + `--no-tui` triple gate always has the
  plain `rich` REPL as a fallback; document "use Windows Terminal for the TUI".
  Headless `-p` is unaffected (no curses/alt-screen).
- **TUI vs. the streaming render path fighting.** `ainvoke` (print) and `astream`
  (TUI) must produce the *same* `TurnResult`. *Mitigation:* `run_turn` owns the
  loop; `_invoke` is the only fork, and the `astream` branch reconstructs the
  final `values` state so `TurnResult.raw` matches the `ainvoke` result. A parity
  test asserts `ainvoke`-built and `astream`-built `TurnResult`s are equal for a
  no-interrupt turn.
- **Resume re-runs the node from the top (F02 idempotency).** Unchanged from F02 —
  the modal renderer returns an `InterruptResponse` exactly like the console
  renderer; the loop's `Command(resume=...)` shape is identical. No new exposure.
- **Modal blocks the UI thread.** A naive `await` on a console prompt would freeze
  Textual. *Mitigation:* the turn runs in a Textual **worker** (`run_worker(...,
  exclusive=True)`); the modal uses `push_screen_wait`, which yields to the event
  loop. Stream events marshal back via `call_from_thread`.
- **Back-compat of `-p` JSON.** Any drift in keys/order breaks automation.
  *Mitigation:* `TurnResult.to_json()` is the single source of the contract; a
  golden test diffs `-p --json` output against the pre-refactor `chat_once`
  snapshot (same keys, same null-vs-absent semantics, additive F02 keys preserved).
- **Testability.** A TUI is hard to assert on. *Mitigation:* all logic lives in
  `runner.py` (plain async, unit-testable) and stateless widgets; only the thin
  Textual wiring is snapshot-tested via `pytest-textual-snapshot`.
- **Scope creep.** The footer's cost, the palette (F14), voice indicator (F11),
  queue depth (F13) could balloon the surface. *Mitigation (locked):* ship
  **transcript + footer + approval modal first**, then the todo/tool **pane**;
  treat F11/F13/F14 surfaces as optional render hooks that no-op when the feature
  is absent. The plan's acceptance criteria stop at panes.
- **Profile picker in the TUI.** `select_profile(interactive=True)` may prompt on
  the console *before* the alt-screen TUI starts. *Mitigation:* resolve the
  profile in `TurnRunner.__init__` (pre-TUI), so any picker prompt happens on the
  normal terminal before `app.run()` takes the screen; or pass `--agent` to skip
  it.

## Acceptance criteria

1. **Bare → TUI.** `python -m app.main --user U` (on a TTY with Textual present)
   launches the Textual app: an input box, a scrollback transcript rendering
   assistant **markdown**, a side pane, and a status footer.
2. **Streaming render.** Assistant text appears incrementally (token stream), and
   the side pane updates live as `todos` / `active_tools` change mid-turn.
3. **Approval modal.** A turn that raises a `tool_permission` interrupt pops a
   modal rendering the `InterruptRequest` (reason + payload + option buttons);
   choosing `allow`/`deny`/`allow_always` resumes the **same thread** and the
   transcript reflects the outcome. A `handoff` interrupt offers a free-text reply.
4. **Status footer.** Shows `agent`, `thread`, `model`, and a running token/cost
   readout sourced from stream usage metadata.
5. **`-p "msg"` headless.** `python -m app.main --user U -p "hello"` runs one turn
   and prints the reply text, then exits 0. With `--json`, it prints the **exact**
   JSON line the old `chat_once` produced (same keys/order, incl. the F02
   `interrupted`/`interrupts` keys).
6. **`-p` + stdin pipe.** `echo "hello" | python -m app.main --user U -p` reads the
   message from stdin and behaves like (5).
7. **Shared core.** Both front-ends and the `chat_once` alias call
   `runner.TurnRunner.run_turn`; there is exactly **one** copy of the
   interrupt-aware resume loop and **one** setup block.
8. **Back-compat.** `python -m app.cli.chat_once --user U --message "hi"` still
   prints the same single JSON line and the same `{"error": ...}` + exit 1 on
   failure; `chat_once.run(...)` keeps its signature and return dict.
9. **Flags in both modes.** `--user`/`--agent`/`--thread`/`--attach` work in TUI
   **and** `-p`; `--thread T` resumes a prior session in both.
10. **Graceful degrade.** No TTY, `--no-tui`, or Textual not installed → the plain
    `rich` REPL (TUI mode) / plain print (`-p` mode); no crash, no hard dep on
    `textual` for the headless path.
11. **No state change.** `AgentState` is byte-identical to pre-plan; the TUI only
    reads it; `mypy .` clean.

## Testing

`tests/test_runner.py` (logic) + `tests/test_tui.py` (snapshot), mirroring the
existing entry points (`mypy .`, [`app/cli/run_scenarios.py`](../../app/cli/run_scenarios.py)).
Use an `InMemorySaver`-backed tiny graph + a stub LLM so turns are deterministic.

- **Shared-core unit (`runner.py`):** `TurnRunner.session()` builds a graph;
  `run_turn` with a stub renderer completes a no-interrupt turn and returns a
  `TurnResult`; an interrupt turn calls the injected renderer and resumes with
  `Command(resume={id: resp})`.
- **JSON-contract parity (golden):** `print_once(..., as_json=True)["to_json"]`
  equals a frozen snapshot of the pre-refactor `chat_once` output for the same
  input — same keys, same order, same null semantics, F02 keys present.
- **`-p` input modes:** arg (`message="hi"`), bare-`-p` stdin
  (`message=None` → reads a patched `sys.stdin`), and `--attach` flow through
  `make_human` identically to the REPL.
- **ainvoke/astream parity:** for a no-interrupt turn, the `TurnResult` built via
  `_invoke(on_event=None)` (ainvoke) equals the one built via a sink (astream).
- **Non-interactive bound:** a node that re-interrupts on deny terminates within
  `MAX_INTERRUPT_ROUNDS` (inherited from F02) and flags `interrupted: true`.
- **TUI snapshot (`pytest-textual-snapshot`):** initial layout (transcript +
  input + pane + footer); after one stubbed turn (transcript shows user + agent
  markdown); side pane after a `values` event carrying `todos` + `active_tools`.
- **Modal behavior:** pushing `ApprovalModal(req)` and pressing the `allow` button
  dismisses with `InterruptResponse(action="allow", source="human")`; a `handoff`
  req renders the text-reply variant.
- **Dispatch unit (`main.py`):** `-p "x"` → headless branch (no Textual import);
  bare + non-TTY → plain fallback; bare + TTY + Textual present → TUI branch
  (mock `run_tui`); `--no-tui` forces fallback.
- **Verification gate:** `mypy .` clean; manual smoke on **Windows Terminal**
  (TUI) and a piped `-p` run on both a POSIX shell and PowerShell; confirm a
  legacy `cmd.exe` falls back cleanly.

## Phased task checklist

- [ ] **Phase 1 — Shared core (no UI, kills duplication).**
  - [ ] `app/cli/runner.py` — `TurnRunner` (`session()` setup; `make_human`;
        bounded `run_turn` with injected `renderer` + optional `on_event`);
        `TurnResult` + `to_json()`; `print_once` (arg/stdin, plain/JSON).
  - [ ] `app/cli/chat_once.py` — slim to a thin alias delegating to `print_once`
        (preserve `run()` signature + JSON contract + `--message` entry point).
  - [ ] `tests/test_runner.py` — shared-core unit + **JSON-contract golden parity**.

- [ ] **Phase 2 — Dispatcher + plain fallback (no Textual yet).**
  - [ ] `app/main_plain.py` — move the legacy `chat()` REPL
        ([`main.py:22-132`](../../app/main.py)) verbatim (the dumb-terminal path).
  - [ ] `app/main.py` — rewrite `main()`: `-p` → `print_once`; bare + TTY → TUI
        (import-guarded, stub for now); else → plain fallback; `--no-tui`/`--json`.
  - [ ] Dispatch unit tests (`-p`, stdin, fallback, branch selection).

- [ ] **Phase 3 — Textual TUI: transcript + footer + modal (ship first).**
  - [ ] `pyproject.toml` — add `textual` (+ dev `pytest-textual-snapshot`).
  - [ ] `app/tui/__init__.py` (`run_tui`), `app/tui/app.py` (`DeepAgentTUI`,
        worker-driven turn, `astream` sink), `app/tui/styles.tcss`.
  - [ ] `app/tui/widgets.py` — `TranscriptLog` (markdown + token stream),
        `StatusFooter` (agent/thread/model/usage).
  - [ ] `app/tui/modals.py` — `ApprovalModal` rendering `InterruptRequest` →
        `InterruptResponse` (permission buttons + handoff text variant).
  - [ ] `tests/test_tui.py` — snapshot (layout, one turn) + modal behavior.

- [ ] **Phase 4 — Panes + soft-surface render hooks (ship second).**
  - [ ] `app/tui/widgets.py` — `SidePane` bound to `todos`
        ([`state.py:88`](../../app/graph/state.py)) + `active_tools`
        ([`state.py:81`](../../app/graph/state.py)); live updates from `values`.
  - [ ] Optional render hooks that no-op when absent: F11 voice mic indicator,
        F13 queue depth, F14 command palette entry point (footer/keybinding).
  - [ ] `running_summary` ([`state.py:84`](../../app/graph/state.py)) "compacted"
        indicator in the footer.
  - [ ] Snapshot tests for the pane + a Windows-Terminal manual smoke; `mypy .`.
