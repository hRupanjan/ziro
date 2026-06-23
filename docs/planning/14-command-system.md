# Command System (User Slash-Commands) Plan

> **Roadmap:** F14 · Track E (Interface & UX) · Wave 1 · Size M · Hard deps: none.
> **Foundation of Track E** — ships **first** in the track. F11 (`/voice`), F13
> (`/queue`), and F12 (command palette) all register into the same table this
> feature builds. No graph-topology change (no edit to `app/graph/graph.py`); the
> whole feature lives in the **driver loop**, upstream of `graph.ainvoke`.

## Context

DeepAgent's two CLI entry points already do **ad-hoc `/`-token handling** in the
driver loop, before the graph is ever invoked — but each one does it inline, by
hand, with no shared surface. There are two existing cases today:

**1. Exit handling** — a hard-coded string check in the interactive loop:

```python
# app/main.py:88-95 (interactive loop)
user_input = console.input("[bold green]You:[/bold green] ").strip()
...
if user_input.lower() in ("exit", "quit"):
    print("Goodbye.")
    break
```

**2. The `/img` inline directive** (shipped with F2 Multimodal) — a regex that
pulls `/img <path>` tokens out of the raw input *before* building the turn:

```python
# app/main.py:97-105 (interactive loop)
# F04: build the (possibly multimodal) human turn from text + attachments.
clean_text, inline_paths = parse_attachments(user_input)
paths = (attach or []) + inline_paths
attach = None  # one-shot --attach applies to the first turn only
# Allow a line that is only attachments (text empty, paths present).
if not clean_text and not paths:
    continue

human = build_human_message(clean_text, paths, active_model, attach_cfg)
```

`parse_attachments` ([`app/io/attachments.py:57-74`](../../app/io/attachments.py))
is, in effect, a **single hand-rolled command**: it recognises a leading `/img`
token, consumes its argument, mutates the turn, and never touches the LLM. The
exit check is another. Both are dispatched in the loop **before** the graph invoke
at [`app/main.py:118`](../../app/main.py).

### The enabling observation

**Command handling is already happening — it is just ad-hoc and un-unified.** The
loop already intercepts the user line, already special-cases `/img` and `exit`,
already short-circuits the turn (`continue`) without a model call. F14 does not
invent a new control point; it **generalises the one that exists**. Every `/x`
token becomes a lookup in a single dispatch table instead of another bespoke `if`
branch. `/img` stops being a regex baked into `parse_attachments` and becomes one
registered `Command` among many; `exit`/`quit` becomes `/quit`. This is the exact
analogue of how F09 generalised one-off subagent wiring into `ToolRegistry`, or how
the deferred-tool surface generalised tool discovery — **the mechanism is already
proven inline; we lift it into a registry so other features plug in cleanly.**

The second half of the feature is **full session control**, which the ad-hoc model
cannot express today. `/agent <id>`, `/thread <id>`, and `/model <id>` must mutate
the *live* session — swap the agent (rebuild profile → llm → registry → graph),
swap the resumable thread, or swap the model (rebuild the llm). Today `chat()`
([`app/main.py:22-132`](../../app/main.py)) is a **flat function**: it resolves a
profile once ([`:28`](../../app/main.py)), builds the llm once ([`:47`](../../app/main.py)),
builds the registry + graph once ([`:54-68`](../../app/main.py)), then loops
forever over that frozen set of objects. There is no seam to rebuild any of them
mid-session. The heart of this plan is refactoring that flat function into a
**mutable `ChatSession` object** whose `rebuild_*()` methods are exactly what the
session-control commands call.

## Goals / Non-Goals

**Goals**

- A first-class **user slash-command** surface, typed by the human and dispatched
  in the driver loop **before** the LLM — so control actions never cost a model
  call and never pollute the transcript (`messages`).
- A single declarative registry (`app/commands/registry.py`): a `Command`
  protocol/dataclass (`name`, `help`, `handler`) + a dispatch table, with a clean
  **registration API** that F11/F12/F13 plug into without touching `main.py`.
- Ship the built-in commands (`app/commands/builtins.py`): non-mutating utilities
  (`/help`, `/clear`, `/img`, `/save`, `/quit`) **and** the session-control trio
  (`/agent <id>`, `/thread <id>`, `/model <id>`).
- A **mutable `ChatSession`** that holds the live profile/llm/registry/graph/config
  and exposes `rebuild_for_agent()`, `switch_thread()`, `rebuild_for_model()` so a
  command can reconfigure the running session in place — refactoring the flat
  `chat()` into a session object is the central design work.
- **Subsume the F2 `/img` directive** into the registry as a registered command, so
  `parse_attachments`'s ad-hoc `/img` regex is no longer the only `/`-handler.
- **Share one registry** between `app/main.py` and `app/cli/chat_once.py` so the two
  entry points cannot drift; `chat_once` recognises the subset that makes sense for
  a single-shot, non-interactive run.
- Stay **dev-first** and backend-agnostic — pure driver-loop code, **zero graph
  change**, no `AgentState` field, no store/checkpointer change.

**Non-Goals (this iteration)**

- **No agent-invokable command files.** This is explicitly the **user** surface —
  commands the *human* types. Letting the *LLM* invoke command files overlaps the
  existing **skills system** (`search_skills` / `load_skill_ref`,
  [`app/rag/retriever.py`](../../app/rag/retriever.py)) and the deferred-tool
  surface; a model that wants a capability discovers a tool or a skill, not a
  slash-command. Slash-commands are dispatched **before** the LLM and are invisible
  to it. (Called out explicitly because the line is easy to blur.)
- **No graph-topology change** — `app/graph/graph.py`, the nodes, and the
  `AgentState` reducers are untouched. Session control is a *driver-loop* concern.
- **No new persistence.** `/thread` swaps a `thread_id` the existing checkpointer
  already knows how to resume ([`app/memory/checkpointer.py`](../../app/memory/checkpointer.py));
  `/save` writes a local transcript file, not a store record.
- **No TUI / palette.** F12 (CLI Revamp) renders a palette *over* this registry;
  here the surface is a plain typed `/command`. F11/F13 register their own commands
  later — F14 only guarantees the registration API exists.
- **No per-command permission model.** All built-ins are safe driver-loop actions.
  (A profile *may* hide commands; see Risks — optional, not required this wave.)

## Key Abstractions

Two pieces. The `Command` registry is the small declarative surface other features
plug into; the `ChatSession` is the mutable state object that makes "full session
control" possible at all. Neither touches the graph.

### `Command` + the dispatch registry (`app/commands/registry.py`)

A `Command` is a name, a one-line help string, and a handler. The handler receives
the live `ChatSession`, the raw argument string, and the `Console`, and returns a
`CommandResult` telling the loop what to do next.

```python
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Protocol, runtime_checkable

if TYPE_CHECKING:
    from rich.console import Console
    from app.commands.session import ChatSession


@dataclass
class CommandResult:
    """What the driver loop should do after a command runs.

    The loop NEVER invokes the graph for a recognised command — these flags only
    steer the loop itself.
    """
    handled: bool = True       # was this a recognised command? (False ⇒ treat as text)
    quit: bool = False         # should the loop exit?
    message: str | None = None # optional line to print (handlers may print directly too)


@runtime_checkable
class CommandHandler(Protocol):
    # session control + printing live behind this single call shape.
    def __call__(
        self, session: "ChatSession", arg: str, console: "Console"
    ) -> CommandResult: ...


@dataclass
class Command:
    name: str                       # canonical name WITHOUT the leading slash, e.g. "agent"
    help: str                       # one-line help shown by /help
    handler: CommandHandler
    usage: str = ""                 # e.g. "/agent <id>"
    aliases: tuple[str, ...] = ()   # e.g. ("quit",) → /q, /exit
    interactive_only: bool = False  # excluded from chat_once's recognised set


class CommandRegistry:
    """Declarative dispatch table. The single surface F11/F12/F13 register into."""

    def __init__(self) -> None:
        self._by_name: dict[str, Command] = {}

    def register(self, command: Command) -> None:
        """Register a command (and its aliases). Last registration wins, so a
        feature can override a built-in if it must."""
        self._by_name[command.name] = command
        for alias in command.aliases:
            self._by_name[alias] = command

    def get(self, name: str) -> Command | None:
        """Exact-match lookup. Returns None for an unregistered token so the loop
        can fall through and treat the line as plain text (see Risks)."""
        return self._by_name.get(name)

    def all(self) -> list[Command]:
        """De-duplicated command list (aliases collapse to their canonical entry),
        sorted by name — the order /help prints."""
        seen: dict[str, Command] = {}
        for cmd in self._by_name.values():
            seen[cmd.name] = cmd
        return sorted(seen.values(), key=lambda c: c.name)

    def dispatch(
        self, line: str, session: "ChatSession", console: "Console"
    ) -> CommandResult:
        """Parse `/name args...` and run it. The ONE entry point both CLIs call.

        - A line that does not start with '/' ⇒ handled=False (plain text).
        - A '/' line whose token is NOT a registered name ⇒ handled=False too
          (exact-match-or-text — a legit message starting with '/' is preserved).
        """
        if not line.startswith("/"):
            return CommandResult(handled=False)
        name, _, arg = line[1:].partition(" ")
        cmd = self.get(name.strip().lower())
        if cmd is None:
            return CommandResult(handled=False)  # caller decides: unknown vs. plain text
        return cmd.handler(session, arg.strip(), console)
```

> **Exact-match-or-text is the collision rule.** `dispatch` returns
> `handled=False` for *both* a non-slash line and a slash line whose token is not a
> registered command. The caller distinguishes the two: a `/`-prefixed line that
> *looks* like a command but isn't registered gets a friendly "unknown command, try
> /help"; a `/`-prefixed line that is legitimate prose (`"/etc/hosts is the file"`)
> is sent to the graph as text. The discriminator is simply *did the line start with
> a slash AND is the first token a known name* — see the loop sketch under
> Architecture.

### `ChatSession` — the mutable session object (`app/commands/session.py`)

The flat `chat()` body becomes a `ChatSession` that **owns** every object a turn
needs and can **rebuild** them when a command switches agent/model/thread. This is
the design pivot: today there is no place to put "the current llm" because it is a
local in `chat()`; now it is a field that `rebuild_for_model()` reassigns.

```python
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from langchain_core.runnables import RunnableConfig

if TYPE_CHECKING:
    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.store.base import BaseStore
    from app.core.agent_profiles import AgentProfile


@dataclass
class ChatSession:
    """Live, mutable state of one interactive run.

    Holds everything a turn needs (profile, llm, registry, graph, config) plus the
    long-lived deps (store, checkpointer) that survive a switch. The session-control
    commands mutate this object IN PLACE; the loop always reads `session.graph` /
    `session.config`, so a rebuild is transparent to the loop body.
    """

    user_id: str
    profile: "AgentProfile"
    thread_id: str
    # long-lived deps — opened once by the loop's `async with`, reused across switches
    store: "BaseStore"
    checkpointer: "BaseCheckpointSaver"
    langfuse_handler: object | None = None

    # rebuilt objects (reassigned on a switch)
    llm: object = None
    registry: object = None
    graph: object = None
    config: RunnableConfig = field(default_factory=dict)
    attach_cfg: object = None
    active_model: str | None = None

    # ---- builders (the heart of "full session control") ----

    def _make_config(self) -> RunnableConfig:
        """Rebuild the RunnableConfig from the current user/thread/agent."""
        cfg: RunnableConfig = {
            "configurable": {
                "thread_id": self.thread_id,
                "user_id": self.user_id,
                "agent_id": self.profile.agent_id,
            }
        }
        if self.langfuse_handler is not None:
            cfg["callbacks"] = [self.langfuse_handler]
            cfg["metadata"] = {
                "langfuse_user_id": self.user_id,
                "langfuse_session_id": self.thread_id,
            }
        return cfg

    def rebuild_llm_registry_graph(self) -> None:
        """Rebuild llm → registry (+MCP +subagents) → graph for the CURRENT profile.

        This is the exact sequence the flat chat() ran once at startup
        (app/main.py:47-68), now callable on demand. Called by both
        rebuild_for_agent() and rebuild_for_model().
        """
        from app.core.config import OPENROUTER_MODEL, get_agent_llm
        from app.graph.graph import build_graph
        from app.subagents.orchestrator import SpawnContext
        from app.tools.bootstrap import (
            build_local_registry,
            ingest_mcp_tools,
            register_subagent_tools,
        )

        self.llm = get_agent_llm(self.profile)
        self.attach_cfg = self.profile.load_attachment_config()
        self.active_model = self.profile.model or OPENROUTER_MODEL

        self.registry = build_local_registry(self.store, profile=self.profile)
        # NOTE: MCP ingestion is async; rebuild_for_agent (below) awaits it. The
        # synchronous slice here builds local tools + graph; the async wrapper folds
        # MCP tools in before building the graph. (Split shown for clarity.)

    async def rebuild_for_agent(self, agent_id: str) -> None:
        """/agent <id>: switch agent → new profile, llm, registry, graph, config."""
        from app.core.agent_profiles import get_agent_profile
        from app.core.config import OPENROUTER_MODEL, get_agent_llm
        from app.graph.graph import build_graph
        from app.subagents.orchestrator import SpawnContext
        from app.tools.bootstrap import (
            build_local_registry,
            ingest_mcp_tools,
            register_subagent_tools,
        )
        from app.tools.mcp_client import build_mcp_tools

        profile = get_agent_profile(agent_id)        # raises ValueError if unknown
        if not profile.enabled:
            raise ValueError(f"Agent '{agent_id}' is disabled.")
        self.profile = profile
        # A switch starts a FRESH thread for the new agent (memory is keyed by
        # agent_id; sharing one thread across agents would cross-contaminate state).
        self.thread_id = f"{self.user_id}_{profile.agent_id}_{_short_uuid()}"

        self.llm = get_agent_llm(profile)
        self.attach_cfg = profile.load_attachment_config()
        self.active_model = profile.model or OPENROUTER_MODEL

        self.registry = build_local_registry(self.store, profile=profile)
        mcp_tools = await build_mcp_tools(profile.load_mcp_config())
        ingest_mcp_tools(self.registry, mcp_tools)
        spawn_ctx = SpawnContext(
            llm=self.llm, store=self.store, checkpointer=self.checkpointer,
            registry=self.registry,
            parent_core=list(profile.load_tool_policy().get("core_tools", [])),
        )
        register_subagent_tools(self.registry, spawn_ctx, profile)
        self.graph = build_graph(
            self.llm, self.store, self.checkpointer,
            registry=self.registry, profile=profile,
        )
        self.config = self._make_config()

    async def rebuild_for_model(self, model: str) -> None:
        """/model <id>: change the model → rebuild the llm (and the graph that binds
        it). Registry/tools are unchanged; only the bound model differs."""
        from app.core.config import get_llm
        from app.compaction.window import resolve_output_budget
        from app.graph.graph import build_graph
        from app.subagents.orchestrator import SpawnContext
        from app.tools.bootstrap import register_subagent_tools

        # Mirror get_agent_llm's budget math, but for an OVERRIDE model id.
        cfg = self.profile.load_compaction_config()
        max_out = resolve_output_budget(model, cfg)
        self.llm = get_llm(model, max_tokens=max_out)
        self.active_model = model
        # Re-bind the subagent SpawnContext to the new llm, then rebuild the graph.
        spawn_ctx = SpawnContext(
            llm=self.llm, store=self.store, checkpointer=self.checkpointer,
            registry=self.registry,
            parent_core=list(self.profile.load_tool_policy().get("core_tools", [])),
        )
        register_subagent_tools(self.registry, spawn_ctx, self.profile)
        self.graph = build_graph(
            self.llm, self.store, self.checkpointer,
            registry=self.registry, profile=self.profile,
        )
        self.config = self._make_config()

    def switch_thread(self, thread_id: str) -> None:
        """/thread <id>: resume/switch a thread. The checkpointer already persists
        per-thread state; we only swap the id in the RunnableConfig — no rebuild of
        llm/registry/graph needed (same agent, same model)."""
        self.thread_id = thread_id
        self.config = self._make_config()

    def clear_thread(self) -> None:
        """/clear: start a fresh thread on the SAME agent/model (drops in-context
        history for the new turns; old checkpoints remain resumable by id)."""
        self.thread_id = f"{self.user_id}_{self.profile.agent_id}_{_short_uuid()}"
        self.config = self._make_config()
```

> `_short_uuid()` is `uuid.uuid4().hex[:8]`, the same id shape the flat loop uses
> at [`app/main.py:29`](../../app/main.py). The split between
> `rebuild_for_agent` (async — awaits MCP) and `rebuild_for_model` (sync deps, no
> MCP refetch) mirrors exactly what the flat `chat()` does today, lifted into
> methods. The loop body never holds a local `graph`/`config`; it always reads
> `session.graph` / `session.config`, so a mid-loop rebuild is transparent.

## Architecture

No graph edges change. The feature is a branch at the **top of the loop body**,
between reading the input line and building the human turn:

```
            ┌──────────────────────── driver loop (REFACTORED) ────────────────────────┐
 user line  │   line = console.input(...)                                               │
 ──────────►│        │                                                                  │
            │        ▼                                                                  │
            │   starts with '/'?  ──no──────────────────────────────┐                  │
            │        │ yes                                           │                  │
            │        ▼                                               │                  │
            │   registry.dispatch(line, session, console)            │                  │
            │        │                                               │                  │
            │   handled=True ?                                       │                  │
            │     │        └─ False (unknown /token) ─► "unknown cmd, try /help"        │
            │     │                                       └─► continue (NO graph call)   │
            │     ├─ quit=True  ─► break loop                                            │
            │     └─ else       ─► continue (NO graph call; session maybe mutated)       │
            │                                                        │                  │
            │     (a '/' line that is legit prose returns handled=False AND was not a    │
            │      known token ⇒ fall through to TEXT, same as a non-'/' line) ─────────►│
            │                                                        ▼                  │
            │                            build_human_message(...) ─► session.graph.ainvoke
            └───────────────────────────────────────────────────────────────────────────┘
                                                                     │
   START → [input_guard]? → [compaction]? → agent → … → [output_guard]? → END   (UNCHANGED)
```

The decisive subtlety is the **two meanings of `handled=False`**, resolved by the
loop:

```python
res = session.registry.dispatch(user_input, session, console)
if res.handled:
    if res.quit:
        break
    continue                       # recognised command ran; never call the graph
if user_input.startswith("/"):
    # looked like a command but no exact name matched → friendly nudge, no graph.
    name = user_input[1:].split(" ", 1)[0]
    console.print(f"[yellow]Unknown command: /{name}. Type /help.[/yellow]")
    continue
# else: plain text (incl. legit prose that happens to start with '/'... handled
# above only when it STARTED with '/'; non-'/' lines fall straight through here).
```

> Edge case nuance: a message that is genuine prose *and* starts with `/`
> (`"/usr/bin/python is where it lives"`) is rare but real. The exact-match rule
> means `dispatch` returns `handled=False`; the loop then prints the "unknown
> command" nudge rather than sending it as text. To let such prose through, the
> user escapes it (`//usr/bin/...` → strip one leading slash) or the loop can be
> configured to treat unknown `/tokens` as text. **Default = nudge** (safer: a
> typo'd command never silently becomes an LLM turn). The behaviour is documented
> and a single flag controls it (Risks).

## State changes

**None.** `AgentState` ([`app/graph/state.py`](../../app/graph/state.py)) is
**unchanged** — there is no new field and no new reducer. Session control
(`/agent`, `/thread`, `/model`) is a **driver-loop concern**, not graph state: it
mutates the `ChatSession` (a plain dataclass living in `app/main.py`'s `async with`
scope), swaps the `RunnableConfig`, or rebuilds the compiled graph. None of that is
carried in the checkpointed `messages` channel or any annotated state field.

This is deliberate and important: F14 is the one Track-A/E feature that **does not
touch the `state.py` coordination point** shared by F05/F06/F08/F09. It cannot
collide with their reducer additions because it adds nothing to the state schema.
The persisted artefact a command affects is the **thread id** (which the existing
checkpointer already keys on) — not the state shape.

## New / changed files

```
app/commands/
  __init__.py
  registry.py        # Command, CommandResult, CommandHandler, CommandRegistry
  session.py         # ChatSession (mutable session object + rebuild_* methods)
  builtins.py        # register_builtins(registry): /help /agent /thread /model
                     #                              /clear /img /save /quit
app/main.py          # CHANGED — flat chat() → ChatSession + dispatch hook at top of loop
app/cli/chat_once.py # CHANGED — shared registry; recognise the safe subset for single-shot
tests/test_commands.py   # NEW
```

### `app/commands/registry.py`

The `Command` protocol + dispatch table, shown in full under **Key Abstractions**.
It is pure stdlib + `dataclasses` + `typing` — no LangChain, no graph import. This
is what keeps it importable from both `main.py` and `chat_once.py` without dragging
in heavy deps, and what lets F11/F13 register a command from their own packages
with a one-liner.

### `app/commands/builtins.py`

One `register_builtins(registry)` that registers every shipped command. Each
handler is a small function over `(session, arg, console)`. Session-control
handlers call the `ChatSession.rebuild_*` methods; utility handlers print or write.

```python
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console

from app.commands.registry import Command, CommandRegistry, CommandResult
from app.commands.session import ChatSession
from app.core.agent_profiles import list_agent_profiles
from app.graph.state import extract_text
from app.io.attachments import build_human_message, parse_attachments


# ----- non-mutating utilities -----

def _help(session: ChatSession, arg: str, console: Console) -> CommandResult:
    console.print("[bold]Commands:[/bold]")
    for cmd in session.registry.all():            # registry reachable via session
        usage = cmd.usage or f"/{cmd.name}"
        console.print(f"  [cyan]{usage:<18}[/cyan] {cmd.help}")
    return CommandResult()


def _clear(session: ChatSession, arg: str, console: Console) -> CommandResult:
    session.clear_thread()                        # new thread id, same agent/model
    console.print(f"[dim]Started a fresh thread: {session.thread_id}[/dim]")
    return CommandResult()


def _img(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/img <path> [text]: subsumes the F2 inline directive as a real command.

    Builds the multimodal turn and INVOKES the graph (this is the one built-in that
    intentionally does cost a model call — it IS the turn). Returns handled=True so
    the loop does not also re-send the line as text.
    """
    # Reuse the exact F2 builder. `arg` is "<path> rest of the prompt".
    clean_text, paths = parse_attachments(f"/img {arg}")
    if not paths:
        console.print("[yellow]Usage: /img <path> [your question][/yellow]")
        return CommandResult()
    human = build_human_message(clean_text, paths, session.active_model, session.attach_cfg)
    # Hand back to the loop's invoke path via a sentinel; OR invoke inline. The
    # reference impl stashes the message on the session for the loop to send:
    session.pending_human = human                 # loop checks this after dispatch
    return CommandResult()


def _save(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/save [path]: dump the current thread's transcript to a local file.

    Reads the checkpointed messages for the live thread via the graph's state and
    writes them as JSON lines. No store schema change — a plain file export.
    """
    target = Path(arg.strip()) if arg.strip() else Path(
        f"./data/transcripts/{session.thread_id}.json"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    snapshot = session.graph.get_state(session.config)          # StateSnapshot
    msgs = snapshot.values.get("messages", []) if snapshot else []
    rows = [{"type": m.type, "content": extract_text(m.content)} for m in msgs]
    target.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    console.print(f"[dim]Saved {len(rows)} messages → {target}[/dim]")
    return CommandResult()


def _quit(session: ChatSession, arg: str, console: Console) -> CommandResult:
    console.print("Goodbye.")
    return CommandResult(quit=True)


# ----- session control (mutate the live session) -----

def _agent(session: ChatSession, arg: str, console: Console) -> CommandResult:
    if not arg:
        console.print("Available agents:")
        for p in list_agent_profiles():
            console.print(f"  [cyan]{p.agent_id}[/cyan] — {p.description}")
        console.print(f"[dim]Current: {session.profile.agent_id}[/dim]")
        return CommandResult()
    try:
        # rebuild_for_agent is async; the loop awaits a coroutine result (see main.py).
        session.pending_coro = session.rebuild_for_agent(arg)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        return CommandResult()
    console.print(f"[green]Switched to agent '{arg}'. New thread: pending.[/green]")
    return CommandResult()


def _thread(session: ChatSession, arg: str, console: Console) -> CommandResult:
    if not arg:
        console.print(f"[dim]Current thread: {session.thread_id}[/dim]")
        return CommandResult()
    session.switch_thread(arg)                     # synchronous: just swap the id
    console.print(f"[green]Resumed thread '{arg}'.[/green]")
    return CommandResult()


def _model(session: ChatSession, arg: str, console: Console) -> CommandResult:
    if not arg:
        console.print(f"[dim]Current model: {session.active_model}[/dim]")
        return CommandResult()
    session.pending_coro = session.rebuild_for_model(arg)   # async: rebuilds llm+graph
    console.print(f"[green]Model → '{arg}'.[/green]")
    return CommandResult()


def register_builtins(registry: CommandRegistry) -> None:
    registry.register(Command("help", "List commands.", _help, usage="/help", aliases=("h",)))
    registry.register(Command("agent", "Switch agent (rebuilds the session).", _agent,
                              usage="/agent <id>"))
    registry.register(Command("thread", "Switch / resume a thread.", _thread,
                              usage="/thread <id>"))
    registry.register(Command("model", "Switch the model (rebuilds the llm).", _model,
                              usage="/model <id>"))
    registry.register(Command("clear", "Start a fresh thread (same agent).", _clear,
                              usage="/clear"))
    registry.register(Command("img", "Attach an image to this turn.", _img,
                              usage="/img <path> [text]", interactive_only=True))
    registry.register(Command("save", "Save the transcript to a file.", _save,
                              usage="/save [path]"))
    registry.register(Command("quit", "Exit the session.", _quit, usage="/quit",
                              aliases=("exit", "q")))
```

> Two small loop-coordination fields on `ChatSession` keep the registry async-clean
> without making *every* handler async: `pending_coro` (an awaitable a handler wants
> the loop to `await` — used by `/agent` and `/model`) and `pending_human` (a turn
> the handler built that the loop should invoke — used by `/img`). The loop checks
> both after `dispatch` returns. This keeps the synchronous `dispatch`/`Protocol`
> shape while letting the two rebuild methods stay `async` (they must — MCP ingest
> is async). An equally valid design makes `dispatch` async and every handler
> `async`; the sketch keeps handlers sync for the common (printing) case.

### `app/main.py` — flat `chat()` → `ChatSession` + dispatch hook

The refactor replaces the local `config`/`llm`/`registry`/`graph` variables
([`app/main.py:33-68`](../../app/main.py)) with a single `ChatSession` built once,
then mutated by commands. The loop body's only new code is the dispatch branch at
the top.

```python
async def chat(
    user_id: str,
    thread_id: str | None = None,
    agent: str | None = None,
    attach: list[str] | None = None,
) -> None:
    from app.commands.builtins import register_builtins
    from app.commands.registry import CommandRegistry
    from app.commands.session import ChatSession

    profile = select_profile(agent, interactive=True)
    thread_id = thread_id or f"{user_id}_{profile.agent_id}_{uuid.uuid4().hex[:8]}"
    langfuse_handler = get_langfuse_handler()
    console = Console()

    registry_cmds = CommandRegistry()
    register_builtins(registry_cmds)               # F11/F13/F12 also register here

    async with get_checkpointer() as checkpointer:
        with get_store() as store:
            session = ChatSession(
                user_id=user_id, profile=profile, thread_id=thread_id,
                store=store, checkpointer=checkpointer,
                langfuse_handler=langfuse_handler,
            )
            session.registry = registry_cmds       # handlers reach it via session
            await session.rebuild_for_agent(profile.agent_id)  # builds llm/registry/graph/config

            print(f"DeepAgent | agent={session.profile.agent_id} | "
                  f"model={session.profile.model or 'env default'} | "
                  f"user={user_id} | session={session.thread_id}")
            print("Type /help for commands, /quit to exit.\n")

            while True:
                try:
                    user_input = console.input("[bold green]You:[/bold green] ").strip()
                except (EOFError, KeyboardInterrupt):
                    print("\nGoodbye.")
                    break
                if not user_input:
                    continue

                # ---- F14: command dispatch BEFORE the graph ----
                res = registry_cmds.dispatch(user_input, session, console)
                if res.handled:
                    if res.quit:
                        break
                    # a rebuild handler may have queued an awaitable; run it now.
                    if getattr(session, "pending_coro", None) is not None:
                        coro, session.pending_coro = session.pending_coro, None
                        await coro
                    # /img queued a turn to send; fall through to invoke it.
                    if getattr(session, "pending_human", None) is None:
                        continue
                    human = session.pending_human
                    session.pending_human = None
                else:
                    if user_input.startswith("/"):
                        name = user_input[1:].split(" ", 1)[0]
                        console.print(f"[yellow]Unknown command: /{name}. Type /help.[/yellow]")
                        continue
                    # plain text turn (incl. the old /img inline path, still works).
                    clean_text, inline_paths = parse_attachments(user_input)
                    paths = (attach or []) + inline_paths
                    attach = None
                    if not clean_text and not paths:
                        continue
                    human = build_human_message(
                        clean_text, paths, session.active_model, session.attach_cfg
                    )

                # ---- unchanged interrupt-aware invoke loop (app/main.py:116-127) ----
                invoke_input: "dict | Command" = {"messages": [human]}
                while True:
                    result = await session.graph.ainvoke(invoke_input, config=session.config)
                    interrupts = result.get("__interrupt__")
                    if not interrupts:
                        break
                    resume_map = {}
                    for intr in interrupts:
                        req = InterruptRequest(**intr.value)
                        resp = render_interactive(req, console)
                        resume_map[intr.id] = resp.model_dump()
                    invoke_input = Command(resume=resume_map)

                last_message = result["messages"][-1]
                console.print("\n[bold cyan]Agent:[/bold cyan]")
                console.print(Markdown(extract_text(last_message.content)))
                console.print()
```

The interrupt-aware invoke block ([`app/main.py:116-127`](../../app/main.py)) is
**byte-for-byte unchanged** except that `graph` → `session.graph` and `config` →
`session.config`. The old `exit`/`quit` string check ([`:93-95`](../../app/main.py))
is removed — `/quit` (alias `exit`, `q`) replaces it. The old `/img` inline parse
([`:97-110`](../../app/main.py)) still runs in the **plain-text branch** (so a
mid-sentence `/img` keeps working) *and* is additionally available as the explicit
`/img` command — both routes funnel through the same `parse_attachments` /
`build_human_message`.

### `app/cli/chat_once.py` — shared registry, single-shot recognition

`chat_once` is non-interactive and runs exactly one message, so most commands are
meaningless there (`/help` has no loop to return to; `/agent` would switch then
exit). But it must **share the same registry** to avoid drift, and it should
recognise the handful that make sense as a **prefix** of a single-shot message —
specifically the ones expressible as flags it already has. The pragmatic approach:
recognise a leading command token, honour the ones that map to existing single-shot
semantics (`/agent`, `/model`, `/thread` ≈ the `--agent`/`--thread` flags applied
to *this* message), and **strip-and-warn** on interactive-only ones (`/help`,
`/img` interactive form, `/clear`, `/save`, `/quit`).

```python
# app/cli/chat_once.py — inside run(), before building the human turn
from app.commands.registry import CommandRegistry
from app.commands.builtins import register_builtins

# Build the SAME registry the interactive loop uses (single source of truth).
_cmd_registry = CommandRegistry()
register_builtins(_cmd_registry)

# Single-shot: if the message is JUST a command, refuse cleanly; if it is prefixed
# by a session-control command, apply it then run the remaining text. We reuse the
# registry only for *recognition* (exact-match), not for the interactive handlers.
name, _, rest = (message[1:].partition(" ") if message.startswith("/") else ("", "", message))
cmd = _cmd_registry.get(name.lower()) if message.startswith("/") else None
if message.startswith("/") and cmd is None:
    return {"error": f"unknown command: /{name}", "thread_id": thread_id}
# (session-control prefixes like "/model x rest..." can be honoured here by
#  resolving the override before building the LLM; interactive-only commands are
#  reported as unsupported in single-shot. The point is SHARED recognition — the
#  exact-match table is identical, so the two entry points cannot drift.)
```

The crucial guarantee is **one registry definition** (`register_builtins`) imported
by both entry points — `chat_once` never re-lists command names, so adding `/voice`
in F11 surfaces in both surfaces from a single registration. The single-shot
behaviour for each command (apply / ignore / error) is a thin policy layer over the
shared table, not a second table.

## Integration points (exact file:line refs)

| Where | File:line (current) | Change |
|---|---|---|
| Interactive input read | [`app/main.py:88`](../../app/main.py) | **No change** to the read; insert the `registry.dispatch(...)` branch immediately after it (and the `not user_input: continue` guard). |
| Exit handling | [`app/main.py:93-95`](../../app/main.py) | **Removed.** `/quit` (aliases `exit`, `q`) replaces the hard-coded string check via the registry. |
| `/img` inline parse | [`app/main.py:97-110`](../../app/main.py) | **Kept** in the plain-text branch (mid-sentence `/img` still works) **and** mirrored as an explicit `/img` command; both call `parse_attachments` / `build_human_message`. |
| Graph invoke (interrupt loop) | [`app/main.py:116-127`](../../app/main.py) | **Logic unchanged**; `graph`→`session.graph`, `config`→`session.config`. |
| Session bootstrap | [`app/main.py:33-68`](../../app/main.py) | **Refactored** into `ChatSession` + `rebuild_for_agent(profile.agent_id)`; the local `config`/`llm`/`registry`/`graph` vars become session fields. |
| `/agent` rebuild | [`app/core/agent_profiles.py:249-263`](../../app/core/agent_profiles.py) (`get_agent_profile`), [`:317-352`](../../app/core/agent_profiles.py) (`select_profile`) | `rebuild_for_agent` calls `get_agent_profile(id)` (enforces enabled itself), then re-runs `build_local_registry` ([`app/tools/bootstrap.py:27`](../../app/tools/bootstrap.py)) + `build_mcp_tools` + `register_subagent_tools` + `build_graph` ([`app/graph/graph.py:198`](../../app/graph/graph.py)). |
| `/thread` swap | [`app/memory/checkpointer.py:7-20`](../../app/memory/checkpointer.py) | `switch_thread` only swaps `thread_id` in the `RunnableConfig` (`_make_config`); the checkpointer already resumes any thread by id — **no rebuild**. |
| `/model` rebuild | [`app/core/config.py:325-390`](../../app/core/config.py) (`get_llm` / `get_agent_llm`) | `rebuild_for_model` calls `get_llm(model, max_tokens=resolve_output_budget(model, cfg))` (the override path; `get_agent_llm` hard-codes `profile.model`), then re-binds the `SpawnContext` and rebuilds the graph. |
| Model precedence | [`app/core/config.py:347`](../../app/core/config.py) (`model or OPENROUTER_MODEL`) | `/model` overrides `profile.model` for the live session only; `active_model` (used by the attachment gate) is set to the override so `/img` capability-gates against the right model. |
| `chat_once` recognition | [`app/cli/chat_once.py:91-97`](../../app/cli/chat_once.py) | Build the **same** `CommandRegistry` via `register_builtins`; recognise a leading command token (exact-match); apply session-control prefixes / error on unknown / report interactive-only as unsupported. |
| Graph topology | [`app/graph/graph.py`](../../app/graph/graph.py) | **No change.** |
| `AgentState` | [`app/graph/state.py`](../../app/graph/state.py) | **No change** — no new field or reducer. |

## Dependencies

**No new runtime dependency.** The whole feature is stdlib (`dataclasses`,
`typing`, `uuid`, `json`, `pathlib`) plus things already in the stack:
`rich.console.Console` (already used in `main.py`), `langchain_core.runnables.RunnableConfig`,
and the existing builders (`build_local_registry`, `build_graph`, `get_agent_llm`,
`get_llm`, `build_mcp_tools`, `register_subagent_tools`, `select_profile` /
`get_agent_profile`). No `pyproject.toml` change.

| Dep | Type | Why |
|---|---|---|
| `app/core/agent_profiles` (`get_agent_profile`, `list_agent_profiles`) | Internal. **Shipped.** | `/agent` resolution + listing; enabled-flag enforcement. |
| `app/tools/bootstrap` (`build_local_registry`, `ingest_mcp_tools`, `register_subagent_tools`) | Internal. **Shipped.** | Rebuild the tool registry on an agent switch. |
| `app/graph/graph.build_graph` | Internal. **Shipped.** | Rebuild the compiled graph on agent/model switch. |
| `app/core/config` (`get_llm`, `get_agent_llm`, `OPENROUTER_MODEL`) | Internal. **Shipped.** | `/model` rebuilds the llm with the correct output budget. |
| `app/io/attachments` (`parse_attachments`, `build_human_message`) | Internal (F2). **Shipped.** | `/img` reuses the existing multimodal builder verbatim. |
| `app/memory/checkpointer` | Internal. **Shipped.** | `/thread` resumes any thread by id — no new code, just a config swap. |

F14 has **no hard dependency** on any other roadmap feature — it is the Track-E
foundation. F11/F13/F12 depend on *it* (they register commands), not the reverse.

## Risks & mitigations

| Risk | Mitigation |
|------|-----------|
| **`/`-prefixed real text collides with a command** — a message like `"/etc/hosts is the file"` or a code snippet gets eaten as a command. | **Exact-match-or-text.** `dispatch` only acts when the first token is a *registered* name; otherwise `handled=False`. The loop then prints "unknown command, try /help" for a slash-line (default — a typo never silently becomes an LLM turn) — and a single flag can flip unknown-`/token` to "treat as text" for users who paste paths often. `/help` lists exactly the recognised names so the surface is discoverable. |
| **`main.py` / `chat_once.py` drift** — the two entry points recognise different commands. | **Shared registry.** Both call the same `register_builtins(CommandRegistry())`; neither re-lists names. Adding a command (F11 `/voice`) surfaces in both from one registration. A test asserts the two entry points build the registry from the same function. |
| **Rebuild cost on a switch** — `/agent` re-runs `build_local_registry` + MCP ingest + `build_graph`; `/model` rebuilds the llm + graph. | **Acceptable and lazy.** A switch is a deliberate, infrequent human action (not per-turn). The cost equals one startup, which is already tolerated. MCP ingest is graceful on server failure (existing behaviour). `/thread` and `/clear` are *cheap* — they only swap the thread id, no rebuild. `/model` skips the MCP refetch (tools unchanged). |
| **State loss / surprise on `/agent` switch** — switching agents starts a fresh thread, so the conversation "resets". | **Documented + by design.** Long-term memory is keyed `("memory", user_id, agent_id)`, so each agent already has isolated facts; sharing one thread across agents would cross-contaminate `messages`. `/agent` starts a new thread (printed to the user); the *previous* thread remains resumable via `/thread <old_id>`. `/clear` is the explicit "reset this agent's thread" command. |
| **`/model` budget mismatch** — overriding the model without recomputing the output reservation could let a reasoning model exhaust its reply budget. | `rebuild_for_model` mirrors `get_agent_llm`'s math: `resolve_output_budget(model, compaction_cfg)` for the *override* model, so reserved and usable output stay in lock-step (the same invariant `get_agent_llm` guarantees at [`config.py:386-390`](../../app/core/config.py)). |
| **Async handler complexity** — rebuilds are async but the dispatch shape is sync. | Two `pending_*` fields (`pending_coro`, `pending_human`) let the loop `await` a rebuild / send a queued turn after a sync `dispatch`, keeping the common (printing) handler trivial. Documented; an all-async variant is noted as an equally valid alternative. |
| **`/save` reads checkpointed state** — relies on `graph.get_state(config)`. | Uses the standard LangGraph `get_state` over the live config; no store schema change, output is a plain JSON file under `./data/transcripts/`. Empty/locked thread → writes an empty list, never raises. |
| **A future feature overrides a built-in** (`register` is last-wins). | Intentional (lets F12 replace `/help` with a palette-aware version). A registration-order test + `registry.all()` de-dup guard catch accidental shadowing; `/help` always reflects the *effective* table. |

## Acceptance criteria

1. **`/help` lists commands.** Typing `/help` prints every registered command
   (name, usage, one-line help), de-duplicated across aliases, **without** an LLM
   call and without adding a message to the thread.
2. **`/agent <id>` switches with no LLM call.** It rebuilds profile → llm →
   registry (+MCP +subagents) → graph → config, starts a fresh thread, and the
   *next* turn runs under the new agent. An unknown / disabled id prints a clean
   error and leaves the session unchanged. No model call is made by the switch.
3. **`/thread <id>` switches/resumes with no LLM call.** It swaps only the
   `thread_id` in the `RunnableConfig`; the next turn resumes that thread's
   checkpointed history (no rebuild of llm/registry/graph).
4. **`/model <id>` switches with no LLM call.** It rebuilds the llm with the
   correct output budget and the graph that binds it; the next turn uses the new
   model; `active_model` (and therefore the `/img` capability gate) reflects it.
5. **Unknown command handled gracefully.** A `/x` that is not a registered name
   prints "Unknown command: /x. Type /help." and **does not** invoke the graph.
6. **Legit slash-prose is not mis-dispatched.** With the documented default, an
   unrecognised slash-token is nudged (not silently sent); the rule is exact-match,
   verified by a test that a registered name dispatches and a near-miss does not.
7. **`/img` subsumed.** `/img <path> [text]` builds the same multimodal
   `HumanMessage` as the F2 inline directive and the mid-sentence `/img` form still
   works through the plain-text branch — both via `parse_attachments` /
   `build_human_message`.
8. **`/clear`, `/save`, `/quit` work.** `/clear` starts a fresh thread on the same
   agent; `/save [path]` writes the live thread's transcript to a JSON file; `/quit`
   (alias `exit`, `q`) exits — replacing the old hard-coded `exit`/`quit` check.
9. **Other features register through the registry.** A stub feature can add a
   command with a single `registry.register(Command(...))` call and have it appear
   in `/help` and dispatch correctly — proving the F11/F13/F12 plug-in path.
10. **Shared registry, no drift.** `main.py` and `chat_once.py` build the command
    set from the same `register_builtins`; a test asserts identical recognised
    names across both entry points.
11. **No graph change.** `git diff` touches no file under `app/graph/`; `AgentState`
    is unchanged; `mypy .` is clean; existing graph/guardrail/compaction tests pass.

## Testing

`tests/test_commands.py` — all offline (no LLM call, no network); the rebuild paths
are tested with stubbed builders so no real graph/MCP is constructed:

- **Registry core** — `register` adds a command + aliases; `get` is exact-match and
  returns `None` for an unknown token; `all()` de-dups aliases and sorts by name;
  last-registration-wins override works.
- **`dispatch` parsing** — `/agent foo bar` parses name `agent`, arg `"foo bar"`; a
  non-slash line returns `handled=False`; a slash line with an unknown token returns
  `handled=False` (the loop's nudge is tested separately); empty arg handled.
- **Collision rule** — a registered name dispatches; a near-miss (`/agentt`,
  `/Agent` case-insensitively maps to `agent`) behaves per the exact-match +
  lowercase rule; a legit `/`-prose line is not consumed by any handler.
- **Built-in handlers (with a fake `ChatSession`)** — `/help` prints all commands;
  `/clear` calls `clear_thread` and changes `thread_id`; `/thread x` calls
  `switch_thread` and rebuilds `config` with the new id (no llm rebuild);
  `/agent x` queues `pending_coro` (a coroutine) and errors on unknown id;
  `/model x` queues `pending_coro` and sets `active_model`; `/quit` returns
  `quit=True`; `/img p.png hi` (with a temp PNG) queues `pending_human` as a
  list-content message.
- **`ChatSession` rebuilds (stubbed deps)** — `rebuild_for_agent` reassigns
  `profile`/`llm`/`registry`/`graph`/`config` and starts a new `thread_id`;
  `rebuild_for_model` reassigns `llm`/`graph` and sets `active_model`, leaving
  `registry` identity unchanged; `switch_thread`/`clear_thread` only touch
  `thread_id` + `config`. Use monkeypatched `build_local_registry`/`build_graph`/
  `get_agent_llm`/`build_mcp_tools` that record their calls.
- **`_make_config`** — produces the same `configurable` shape as the flat loop
  ([`app/main.py:33-39`](../../app/main.py)) and attaches the langfuse handler +
  metadata only when present.
- **Loop integration (mocked graph)** — drive `chat()` with a fake `console.input`
  feeding a script (`/help`, `/agent r`, a text turn, `/quit`) and a stub graph that
  records `ainvoke` calls; assert (a) `/help` and `/agent` make **zero** `ainvoke`
  calls, (b) the text turn makes exactly one, (c) `/agent` rebuilt the session, (d)
  `/quit` breaks the loop.
- **`chat_once` parity** — both entry points build the registry via the same
  `register_builtins`; a single-shot `/agent r actual question` applies the agent
  override then runs the remaining text; a bare `/help` single-shot returns the
  "unsupported in single-shot" / error contract; an unknown `/x` returns the error
  JSON. Assert the recognised-name set is identical to `main.py`'s.
- **No-regression** — `mypy .` clean; the existing graph/guardrail/compaction suites
  pass unchanged (proving zero graph-topology change). A manual smoke: switch agent,
  switch model, resume an old thread, attach an image, save, quit — all in one
  interactive session.

## Phased task checklist

- [ ] **Phase 1 — Registry + ChatSession skeleton (offline, no graph needed).**
  - [ ] `app/commands/__init__.py` + `app/commands/registry.py` — `Command`,
        `CommandResult`, `CommandHandler` Protocol, `CommandRegistry`
        (`register`/`get`/`all`/`dispatch`, exact-match-or-text).
  - [ ] `app/commands/session.py` — `ChatSession` dataclass with `_make_config`,
        `switch_thread`, `clear_thread` (the cheap, sync paths) + the async
        `rebuild_for_agent` / `rebuild_for_model` signatures.
  - [ ] `tests/test_commands.py` — registry core + dispatch parsing + collision
        rule + `_make_config`. `mypy .` clean.

- [ ] **Phase 2 — Built-ins + main.py refactor (the shippable slice).**
  - [ ] `app/commands/builtins.py` — `register_builtins` with `/help`, `/clear`,
        `/thread`, `/quit`, `/save`, `/img`, plus `/agent`, `/model`
        (queue `pending_coro` / `pending_human`).
  - [ ] Refactor `app/main.py`: flat `chat()` → `ChatSession` built once via
        `rebuild_for_agent(profile.agent_id)`; insert the dispatch branch at the top
        of the loop; remove the `exit`/`quit` string check; keep the interrupt-aware
        invoke loop unchanged (`graph`→`session.graph`, `config`→`session.config`).
  - [ ] Built-in handler tests (fake session) + loop-integration test (mocked
        graph; assert zero `ainvoke` for control commands).

- [ ] **Phase 3 — chat_once sharing + session-control polish.**
  - [ ] `app/cli/chat_once.py`: build the **same** registry via `register_builtins`;
        recognise a leading command token (exact-match); apply session-control
        prefixes, error on unknown, report interactive-only as unsupported.
  - [ ] `rebuild_for_model` budget math (`resolve_output_budget` for the override);
        `/agent` enabled-flag + unknown-id error paths; new-thread-on-switch +
        `/thread <old_id>` resumability documented.
  - [ ] Parity test (identical recognised-name set across entry points); manual
        smoke (switch agent/model, resume thread, `/img`, `/save`, `/quit`).

- [ ] **Phase 4 — Extension surface for the rest of Track E (registration API).**
  - [ ] Document `registry.register(Command(...))` as the plug-in contract; verify a
        stub feature command appears in `/help` and dispatches.
  - [ ] Optional per-profile command hiding (a profile may exclude commands from its
        `/help`/dispatch) — design hook only, off by default.
  - [ ] Hand-off notes for F11 (`/voice` toggle), F13 (`/queue`), F12 (palette over
        `registry.all()`); Langfuse span per command dispatch (handler already wired
        in [`app/main.py:40-45`](../../app/main.py)).
```
