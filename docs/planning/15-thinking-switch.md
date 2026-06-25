# Thinking Effort Switch Plan

> Plan **15** · Track **E** · **Wave 5** · Hard deps: none · Size: **M**
> Soft (relied on, never blocking): [`12-cli-revamp.md`](12-cli-revamp.md) (the
> shared `TurnRunner` core + the TUI footer this plan extends) and
> [`14-command-system.md`](14-command-system.md) (the `/`-command registry this
> plan registers `/think` into). Both are **shipped**.
> Roadmap card: [`../../ROADMAP.md`](../../ROADMAP.md) **F15** (Track E, Wave 5).

## Context

DeepAgent already speaks to OpenRouter's reasoning surface — it just does so
**once, at startup, from an environment variable, and never again**. The reasoning
effort is read into a module constant at import time
([`app/core/config.py:13`](../../app/core/config.py)):

```python
# app/core/config.py:13
OPENROUTER_REASONING_EFFORT = os.getenv("OPENROUTER_REASONING_EFFORT", "")
```

and baked into every agent LLM inside `get_llm()`
([`app/core/config.py:403-407`](../../app/core/config.py)):

```python
# app/core/config.py:403-407  (inside get_llm)
if (
    OPENROUTER_REASONING_EFFORT
    and supports_parameter(resolved_model, "reasoning") is not False
):
    kwargs["extra_body"] = {"reasoning": {"effort": OPENROUTER_REASONING_EFFORT}}
```

That is the whole story today. There is **no way to change reasoning effort
without editing `.env` and restarting the process** — the constant is captured at
the top of the module and `get_llm` closes over it. A user who realises mid-session
that a hard sub-problem deserves `high` effort, or that a long chatty stretch is
wasting tokens on `high` when `low` would do, has exactly one option: quit, edit
the environment, relaunch, and lose the thread context they were mid-way through.

This is the same shape of problem F14 solved for the **model** (`/model <id>` swaps
the bound model live) and F12 solved for the **TUI** (a long-lived `TurnRunner`
session that rebuilds its graph in place). Reasoning effort is simply the *one
remaining startup-frozen LLM knob* that has no live switch.

### The enabling observation

**Reasoning effort flows into the LLM through exactly one chokepoint, and that
chokepoint is already parameterised for everything except reasoning.** `get_llm()`
already takes `model` and `max_tokens` as runtime arguments and gates each against
the model's advertised capabilities via `supports_parameter`
([`app/core/model_specs.py:136-146`](../../app/core/model_specs.py)). The only
reason reasoning is *not* a runtime argument is historical: it was added as a
global because, at the time, nothing needed to vary it per call. Promoting it from
"closed-over constant" to "function parameter with the env value as the default"
is a **one-line signature change plus a one-line precedence rule** — and once
`get_llm` accepts it, the session-rebuild machinery F14/F12 already built carries
it the rest of the way.

Look at how `profile.model` reaches the live LLM today. In the REPL it travels
`AgentProfile.model → get_agent_llm(profile) → get_llm(profile.model, ...)`
([`app/core/config.py:421-433`](../../app/core/config.py)); a live `/model` swap
goes `ChatSession.rebuild_for_model(model) → get_llm(model, max_tokens=...)`
([`app/commands/session.py:136-161`](../../app/commands/session.py)). In the TUI it
is `TurnRunner.model_override → TurnRunner._build_llm() → get_llm(override, ...)`
([`app/cli/runner.py:124-134`](../../app/cli/runner.py)), and a live `/model` swap
is `TurnRunner.switch_model(model) → _rebuild()`
([`app/cli/runner.py:189-193`](../../app/cli/runner.py)). **Reasoning effort rides
the identical rails.** F15 adds a `reasoning_effort` field next to `model_override`
on each session object, threads it into the `get_llm` call those rebuild paths
already make, and adds a `/think` command (plus a TUI keybinding) that mutates that
field and re-runs the same rebuild — exactly as `/model` does.

### Why this is a clean, small feature

The graph never changes. `AgentState` never changes. The checkpoint shape never
changes. The summary LLM — which must stay reasoning-OFF for correctness — already
goes through a *separate* builder (`get_summary_llm`,
[`app/core/config.py:343-362`](../../app/core/config.py)) that never reads the
reasoning knob, so it is immune by construction. The whole feature is: a new
optional argument on one builder, a session field + rebuild on two existing session
objects, one slash-command, one TUI keybinding, and one footer indicator. The
risk surface is the *boundary* (apply at the next clean turn, never mid-stream) and
the *graceful-degrade* (a model that does not support reasoning must say so, not
400) — both of which the existing `supports_parameter` gate and the existing
"rebuild between turns" discipline already handle.

## Goals / Non-Goals

**Goals**

1. **Reasoning effort becomes a runtime parameter.** `get_llm()` gains
   `reasoning_effort: str | None = None`; when supplied it overrides
   `OPENROUTER_REASONING_EFFORT` for that one LLM build, gated by the same
   `supports_parameter(model, "reasoning")` check.
2. **A live `/think <high|medium|low|off>` command** (registered into the F14
   registry) that mutates the session's reasoning effort and rebuilds the bound LLM
   + graph **exactly like `/model`** — no restart, no env edit.
3. **A TUI keybinding** that **cycles** reasoning effort
   (`off → low → medium → high → off`) and triggers the same rebuild.
4. **Changes apply at a clean turn boundary** — the next turn runs at the new
   effort; an in-flight turn is never mutated mid-stream.
5. **Graceful degrade on unsupported models.** If the active model does not
   advertise `reasoning`, `/think` prints a clear notice instead of producing an
   HTTP 400 on the next turn.
6. **The summary / reflection LLMs stay reasoning-OFF regardless** — they go
   through `get_summary_llm` / `get_reflection_llm`, which never touch the knob;
   F15 leaves them untouched and adds a test that proves it.
7. **A live footer indicator** showing the current effort (REPL banner-on-switch
   notice + TUI `StatusFooter`/`HeaderBar`).
8. **An optional per-agent default** in `meta.yaml` (`reasoning_effort:`) that seeds
   the session value at startup; the switch remains a session-runtime override on
   top of it.

**Non-Goals**

- **No graph-topology change.** `app/graph/graph.py`, the nodes, and `AgentState`
  are untouched. This is a driver-layer + config-layer feature, exactly like F14.
- **No `AgentState` field, no reducer, no checkpoint change.** Reasoning effort is
  not conversation state; it is a build-time knob on the LLM, mutated on the live
  session object (a plain dataclass / `TurnRunner` field) outside the checkpoint.
- **No mid-stream re-binding.** We do **not** try to change effort during an
  in-flight turn; the switch takes effect on the next `ainvoke`/`astream`.
- **No per-message effort.** F15 is a session-level dial, not a per-turn tag the
  user attaches inline (that would be a separate, larger feature).
- **No new dependency.** Pure stdlib + the existing `langchain-openai` /
  `model_specs` plumbing.
- **No change to the Responses-API decision.** The `extra_body={"reasoning": …}`
  path on Chat Completions ([`config.py:395-407`](../../app/core/config.py)) is
  preserved verbatim — only the *value* of `effort` becomes runtime-variable.

## Key abstractions

Three small pieces, none of which is new machinery — each extends an existing one.

### 1. `reasoning_effort` as a `get_llm` parameter (`app/core/config.py`)

The single chokepoint. `get_llm` already resolves `model`, gates `max_tokens` and
`reasoning` against `supports_parameter`, and stays permissive on a catalog miss.
F15 adds one argument and one precedence line.

```python
# app/core/config.py — get_llm (CHANGED signature + reasoning resolution)

# A small whitelist so a typo'd /think value can't reach the provider.
VALID_REASONING_EFFORTS = ("high", "medium", "low", "off", "")


def get_llm(
    model: str | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,   # NEW — runtime override of the env default
):
    """Build the chat LLM.

    Args:
        ...
        reasoning_effort: per-build reasoning effort ("high"/"medium"/"low"/"off").
            When None, falls back to the ``OPENROUTER_REASONING_EFFORT`` env var.
            "off" (or "") disables reasoning for this build even if the env enables
            it. Sent only when the model advertises ``reasoning`` support.
    """
    from langchain_openai import ChatOpenAI
    from app.core.model_specs import supports_parameter

    resolved_model = model or OPENROUTER_MODEL
    kwargs: dict = {}
    if max_tokens and supports_parameter(resolved_model, "max_tokens") is not False:
        kwargs["max_completion_tokens"] = max_tokens

    # Effort precedence: explicit arg > env default. "off"/"" ⇒ omit reasoning.
    effort = reasoning_effort if reasoning_effort is not None else OPENROUTER_REASONING_EFFORT
    effort = (effort or "").strip().lower()
    if effort in ("off",):
        effort = ""
    if effort and supports_parameter(resolved_model, "reasoning") is not False:
        kwargs["extra_body"] = {"reasoning": {"effort": effort}}

    return ChatOpenAI(
        model=resolved_model,
        api_key=SecretStr(OPENROUTER_API_KEY),
        base_url=OPENROUTER_BASE_URL,
        default_headers=OPENROUTER_HEADERS,
        **kwargs,
    )
```

> The body is byte-for-byte the existing one at
> [`config.py:382-418`](../../app/core/config.py) except: (a) the new parameter,
> (b) `effort = reasoning_effort if reasoning_effort is not None else
> OPENROUTER_REASONING_EFFORT` replacing the bare `OPENROUTER_REASONING_EFFORT`
> reference, and (c) the `"off"` → `""` normalisation so the switch has an explicit
> *disable* value. `None` (the default) reproduces today's behaviour exactly, so
> every existing caller is unaffected.

`get_agent_llm` ([`config.py:421-433`](../../app/core/config.py)) gains a matching
optional pass-through so the agent-LLM path can carry a per-agent default or a live
override:

```python
# app/core/config.py — get_agent_llm (CHANGED: optional effort pass-through)
def get_agent_llm(profile, reasoning_effort: str | None = None):
    from app.compaction.window import resolve_output_budget
    cfg = profile.load_compaction_config()
    max_out = resolve_output_budget(profile.model or OPENROUTER_MODEL, cfg)
    # Precedence: explicit override > the agent's meta.yaml default > env (handled in get_llm).
    effort = reasoning_effort if reasoning_effort is not None else profile.reasoning_effort
    return get_llm(profile.model, max_tokens=max_out, reasoning_effort=effort)
```

> `profile.reasoning_effort` is the new optional `meta.yaml` field (see Config
> examples). It defaults to `None`, so `get_llm`'s env fallback still wins when the
> agent does not pin one — preserving today's behaviour.

### 2. The session reasoning-effort field + rebuild (the two session objects)

There are **two** live-session surfaces today, and `/model` is implemented on both
— F15 mirrors that pairing exactly.

**REPL — `ChatSession`** ([`app/commands/session.py`](../../app/commands/session.py)).
Add a field next to `active_model` and a `rebuild_for_effort` method that mirrors
`rebuild_for_model` ([`session.py:136-161`](../../app/commands/session.py)) — the
tool registry is unchanged; only the bound LLM (and the graph that binds it)
differs:

```python
# app/commands/session.py — ChatSession (NEW field + method)

    active_model: str | None = None
    reasoning_effort: str | None = None     # NEW — live reasoning effort (None ⇒ env/meta default)

    async def rebuild_for_effort(self, effort: str) -> None:
        """/think <high|medium|low|off>: re-bind the LLM at a new reasoning effort
        and rebuild the graph that binds it. Tool-registry unchanged (mirrors
        rebuild_for_model)."""
        from app.compaction.window import resolve_output_budget
        from app.core.config import OPENROUTER_MODEL, get_llm
        from app.graph.graph import build_graph
        from app.subagents.orchestrator import SpawnContext
        from app.tools.bootstrap import register_subagent_tools

        self.reasoning_effort = effort
        model = self.active_model or self.profile.model or OPENROUTER_MODEL
        max_out = resolve_output_budget(model, self.profile.load_compaction_config())
        self.llm = get_llm(model, max_tokens=max_out, reasoning_effort=effort)
        # Re-bind the subagent SpawnContext to the new llm, then rebuild the graph.
        spawn_ctx = SpawnContext(
            llm=self.llm, store=self.store, checkpointer=self.checkpointer,
            registry=self.tool_registry,
            parent_core=list(self.profile.load_tool_policy().get("core_tools", [])),
        )
        register_subagent_tools(self.tool_registry, spawn_ctx, self.profile)
        self.graph = build_graph(
            self.llm, self.store, self.checkpointer,
            registry=self.tool_registry, profile=self.profile,
        )
        self.config = self._make_config()
```

> Note the model-resolution line: `self.active_model or self.profile.model or
> OPENROUTER_MODEL`. A prior `/model` override set `active_model`, so `/think` must
> re-bind *that* model, not the agent's pinned one — `/think` and `/model` compose.
> Symmetrically, `rebuild_for_model` and `rebuild_for_agent`
> ([`session.py:93-161`](../../app/commands/session.py)) must thread the current
> `self.reasoning_effort` into their own `get_llm` / `get_agent_llm` calls so a
> model/agent swap *preserves* the chosen effort (see Integration points).

**TUI — `TurnRunner`** ([`app/cli/runner.py`](../../app/cli/runner.py)). Add a
`reasoning_effort` field next to `model_override`
([`runner.py:99-100`](../../app/cli/runner.py)), thread it through `_build_llm`
([`runner.py:124-134`](../../app/cli/runner.py)), and add `switch_effort` mirroring
`switch_model` ([`runner.py:189-193`](../../app/cli/runner.py)):

```python
# app/cli/runner.py — TurnRunner (NEW field + _build_llm threading + switch_effort)

    def __init__(self, user_id, *, agent, thread_id, interactive,
                 model=None, reasoning_effort=None):                 # NEW arg
        ...
        self.model_override = model
        self.reasoning_effort = reasoning_effort                     # NEW
        ...

    def _build_llm(self) -> Any:
        if self.model_override:
            from app.compaction.window import resolve_output_budget
            from app.core.config import get_llm
            max_out = resolve_output_budget(
                self.model_override, self.profile.load_compaction_config())
            return get_llm(self.model_override, max_tokens=max_out,
                           reasoning_effort=self.reasoning_effort)    # NEW
        from app.core.config import get_agent_llm
        return get_agent_llm(self.profile, reasoning_effort=self.reasoning_effort)  # NEW

    async def switch_effort(self, effort: str) -> None:
        """/think <effort>: change reasoning effort and rebuild the graph that binds
        the LLM. Mirrors switch_model (registry/tools unchanged)."""
        self.reasoning_effort = effort
        await self._rebuild()
```

> `_rebuild` ([`runner.py:136-156`](../../app/cli/runner.py)) already calls
> `_build_llm()`, so once `_build_llm` honours `self.reasoning_effort` the rebuild
> needs no further change — `switch_effort` just sets the field and re-rebuilds,
> identical to `switch_model`. `switch_agent`
> ([`runner.py:171-187`](../../app/cli/runner.py)) should **not** clear
> `reasoning_effort` (effort is orthogonal to which agent runs) unless the new
> agent pins its own `meta.yaml` default — design choice covered under Risks.

### 3. `/think` command + the cycle keybinding

`/think` is a registered F14 `Command` ([`app/commands/builtins.py`](../../app/commands/builtins.py)),
shaped exactly like `_model` ([`builtins.py:132-138`](../../app/commands/builtins.py)) —
it validates the arg, then queues `session.rebuild_for_effort(effort)` on
`session.pending_coro` for the loop to await (rebuilds are async; the loop already
drains `pending_coro` at [`main.py:172-178`](../../app/main.py)):

```python
# app/commands/builtins.py — /think handler + registration

_EFFORTS = ("high", "medium", "low", "off")

def _think(session: ChatSession, arg: str, console: Console) -> CommandResult:
    if not arg:
        console.print(f"[dim]Current reasoning effort: "
                      f"{session.reasoning_effort or 'env default'}. "
                      f"Use /think <high|medium|low|off>.[/dim]")
        return CommandResult()
    effort = arg.strip().lower()
    if effort not in _EFFORTS:
        console.print(f"[yellow]Unknown effort: {effort}. "
                      f"Choose one of: {', '.join(_EFFORTS)}.[/yellow]")
        return CommandResult()
    # Graceful degrade: warn (don't block) when the live model can't reason.
    from app.core.model_specs import supports_parameter
    model = session.active_model or session.profile.model
    if effort != "off" and supports_parameter(model, "reasoning") is False:
        console.print(f"[yellow]Model '{model}' does not support reasoning; "
                      f"/think {effort} will have no effect on this model.[/yellow]")
    session.pending_coro = session.rebuild_for_effort(effort)
    console.print(f"[green]Reasoning effort → '{effort}'.[/green]")
    return CommandResult()

# in register_builtins(...):
registry.register(
    Command("think", "Set reasoning effort (high|medium|low|off).", _think,
            usage="/think <high|medium|low|off>")
)
```

The **TUI keybinding** cycles effort. The TUI does not use `ChatSession`; it drives
`TurnRunner.switch_effort` directly through its existing `_switch` worker helper
([`app/tui/app.py:438-462`](../../app/tui/app.py)), exactly as `/model` does
([`app/tui/app.py:276-282`](../../app/tui/app.py)):

```python
# app/tui/app.py — BINDINGS (add) + the cycle action

    BINDINGS = [
        ...
        Binding("ctrl+t", "cycle_think", "Reasoning effort", show=False),
    ]

    _THINK_CYCLE = ("off", "low", "medium", "high")

    def action_cycle_think(self) -> None:
        cur = (self.runner.reasoning_effort or "off")
        nxt = self._THINK_CYCLE[(self._THINK_CYCLE.index(cur) + 1) % len(self._THINK_CYCLE)
                                ] if cur in self._THINK_CYCLE else "low"
        self._switch(self.runner.switch_effort(nxt), f"reasoning → {nxt}", clear=False)
```

> `_switch` runs the coroutine in an exclusive worker on the graph loop, shows the
> loader, then calls `_refresh_footer()` and prints a notice
> ([`app/tui/app.py:438-462`](../../app/tui/app.py)) — so the effort cycle reuses
> the same "switch at a clean boundary + repaint footer" path `/model` and `/agent`
> already use. The TUI's slash-command branch `_handle_command`
> ([`app/tui/app.py:228-291`](../../app/tui/app.py)) gains a `think` case mirroring
> the `model` case so typed `/think <effort>` works alongside the keybinding.

## Architecture

No graph edges change. The flow is "mutate a session field → rebuild the bound LLM
+ graph between turns → the next turn carries the new `extra_body.reasoning`".

```
   user types /think low                       user presses Ctrl+T (TUI)
   (or  /model x, which preserves effort)              │
            │                                          ▼
            ▼                                  action_cycle_think → runner.switch_effort(next)
   registry.dispatch → _think                          │
            │ sets session.reasoning_effort            │ sets runner.reasoning_effort
            │ queues session.rebuild_for_effort        │
            ▼                                          ▼
   loop drains pending_coro (CLEAN BOUNDARY)   _switch worker (CLEAN BOUNDARY, between turns)
            │                                          │
            └──────────────┬───────────────────────────┘
                           ▼
        get_llm(model, max_tokens=…, reasoning_effort=effort)
             │  effort gated by supports_parameter(model,"reasoning")
             │  "off"/"" ⇒ no extra_body ⇒ reasoning disabled
             ▼
        ChatOpenAI(... extra_body={"reasoning":{"effort": effort}})
             │
             ▼
        build_graph(llm, …)  →  session.graph / runner.graph reassigned
             │
             ▼
   NEXT turn:  graph.ainvoke / astream  →  reply at the new effort
   footer/banner shows the live effort value

   Graph (UNCHANGED):  START → [input_guard]? → [compaction]? → agent ↔ tools → [output_guard]? → END
   Summary LLM (UNCHANGED): get_summary_llm — reasoning never set, immune by construction
```

The decisive property is the **clean-boundary guarantee**, which falls out of the
existing design for free:

- **REPL** — `/think` only *queues* `pending_coro`; the loop awaits it at
  [`main.py:172-178`](../../app/main.py), which runs **between** turns (the
  inflight buffer drains one line per turn boundary,
  [`main.py:247-262`](../../app/main.py)). A turn already in its `ainvoke`/resume
  sub-loop ([`main.py:213-224`](../../app/main.py)) finishes on the *old* graph;
  the rebuilt graph is picked up on the *next* `_process`.
- **TUI** — `_switch` sets `self._busy` and runs in an `exclusive=True` worker
  ([`app/tui/app.py:438-462`](../../app/tui/app.py)); `on_input_submitted` and
  `_start_turn` both early-return while `_busy` ([`app/tui/app.py:216`,
  `:481-484`](../../app/tui/app.py)), so a turn cannot start until the rebuild
  completes, and a rebuild cannot start mid-turn. Same machinery `/model` uses.

Neither path ever swaps the LLM that an in-flight `astream`/`ainvoke` is holding —
the rebuild reassigns `session.graph` / `runner.graph`, and the running turn keeps
its own bound reference until it returns.

## State changes

**None in `AgentState`** ([`app/graph/state.py`](../../app/graph/state.py)) — no
field, no reducer, no checkpoint-shape change. Reasoning effort is not conversation
state; it is a build-time LLM knob held on the live session object
(`ChatSession.reasoning_effort` / `TurnRunner.reasoning_effort`), which lives
outside the checkpointed `messages` channel. A `--thread` resume restores the
conversation exactly as before; the effort is whatever the (re)launched session
resolves (env / `meta.yaml` default), not a persisted per-thread value.

This is deliberate and matches F14: F15 is a **driver-loop + config-layer** feature
that does not touch the high-contention `state.py` coordination point shared by
F05/F06/F08/F09. It cannot collide with their reducers because it adds nothing to
the schema.

## File-level changes

```
app/core/config.py        # CHANGED — get_llm(+reasoning_effort), get_agent_llm pass-through,
                          #           VALID_REASONING_EFFORTS; get_summary_llm UNCHANGED
app/core/agent_profiles.py# CHANGED — AgentProfile.reasoning_effort field + meta.yaml load
app/commands/session.py   # CHANGED — ChatSession.reasoning_effort + rebuild_for_effort;
                          #           rebuild_for_model/rebuild_for_agent thread current effort
app/commands/builtins.py  # CHANGED — _think handler + register Command("think", …)
app/cli/runner.py         # CHANGED — TurnRunner.reasoning_effort + _build_llm threading +
                          #           switch_effort; switch_model/switch_agent preserve effort
app/tui/app.py            # CHANGED — Ctrl+T cycle binding + action_cycle_think + /think case
app/tui/widgets.py        # CHANGED — StatusFooter/HeaderBar show the live effort
app/main.py               # CHANGED (small) — REPL banner shows effort; optional --think flag
app/cli/chat_once.py      # CHANGED (small) — optional one-shot effort recognition (parity)
tests/test_thinking.py    # NEW
```

### `app/core/config.py`

The heart of the feature, shown in full under **Key abstractions (1)**. Two edits:
the `get_llm` signature + effort-resolution lines (replacing the bare
`OPENROUTER_REASONING_EFFORT` reference at
[`config.py:404`](../../app/core/config.py)), and the `get_agent_llm`
pass-through. `get_summary_llm` ([`config.py:343-362`](../../app/core/config.py))
and `get_reflection_llm` ([`config.py:300-317`](../../app/core/config.py)) are
**explicitly not edited** — they construct `ChatOpenAI` directly and never set
`extra_body.reasoning`, so they remain reasoning-off no matter what the session
effort is. This is the correctness invariant from the docstring at
[`config.py:343-352`](../../app/core/config.py) ("reasoning off") and F15 preserves
it by *not* routing those builders through `get_llm`.

### `app/core/agent_profiles.py`

`AgentProfile` gains an optional `reasoning_effort: str | None = None` field, loaded
from `meta.yaml` alongside `model` in `_load_profile_dir`
([`agent_profiles.py:230-237`](../../app/core/agent_profiles.py)):

```python
# app/core/agent_profiles.py — _load_profile_dir (add one kwarg)
return AgentProfile(
    agent_id=agent_id,
    name=meta.get("name", agent_id),
    description=meta.get("description", ""),
    config_dir=agent_dir,
    enabled=bool(meta.get("enabled", True)),
    model=(meta.get("model") or None),
    reasoning_effort=(meta.get("reasoning_effort") or None),   # NEW — optional per-agent default
)
```

The single-file subagent loader (`*.agent.md` frontmatter) can mirror this with a
`reasoning_effort` frontmatter key if desired, but that is optional — a subagent
inherits effort through the parent's rebuilt LLM only when explicitly wired, and the
default `None` keeps the env fallback. Out of scope for the core feature; noted for
completeness.

### `app/commands/session.py`

The `reasoning_effort` field + `rebuild_for_effort` (full sketch in **Key
abstractions (2)**), plus two surgical threadings so a `/model` or `/agent` switch
does not silently reset the user's chosen effort:

```python
# rebuild_for_model — thread the CURRENT effort into the new model's LLM:
self.llm = get_llm(model, max_tokens=max_out, reasoning_effort=self.reasoning_effort)

# rebuild_for_agent — thread it into get_agent_llm (which falls back to the new
# agent's meta.yaml default when self.reasoning_effort is None):
self.llm = get_agent_llm(profile, reasoning_effort=self.reasoning_effort)
```

### `app/commands/builtins.py`

The `_think` handler + registration (full sketch in **Key abstractions (3)**).
Registered as a non-`interactive_only` command so `chat_once` can recognise it for
parity (it maps to the optional `--think` flag semantics). It follows the `_model`
pattern of queueing `pending_coro` rather than awaiting inline, keeping the sync
`dispatch`/`Protocol` shape.

### `app/cli/runner.py`

The `reasoning_effort` field, the `_build_llm` threading, and `switch_effort` (full
sketch in **Key abstractions (2)**). `print_once`
([`runner.py:299-318`](../../app/cli/runner.py)) gains an optional `reasoning_effort`
parameter threaded into the `TurnRunner(...)` constructor, so the headless `-p`
path can pin an effort for its single turn (used by the optional `--think` flag).

### `app/tui/app.py`

The `Ctrl+T` binding + `action_cycle_think` + a `think` case in `_handle_command`
(full sketch in **Key abstractions (3)**). All three reuse the existing `_switch`
worker + `_refresh_footer` path, so the effort switch inherits the TUI's
clean-boundary discipline and footer repaint for free.

### `app/tui/widgets.py`

`StatusFooter.set_session` ([`widgets.py:333-335`](../../app/tui/widgets.py)) and
`HeaderBar.set_session` ([`widgets.py:33-40`](../../app/tui/widgets.py)) gain an
optional `effort` argument so the live value renders in the footer/header strip:

```python
# app/tui/widgets.py — StatusFooter.set_session (CHANGED: add effort)
def set_session(self, *, agent: str, thread: str, model: str,
                effort: str | None = None) -> None:
    eff = f"  |  think: {effort or 'default'}"
    self._session_line = f"agent: {agent}  |  thread: {thread}  |  model: {model}{eff}"
    self._set(self._session_line)
```

`_refresh_footer` ([`app/tui/app.py:166-174`](../../app/tui/app.py)) passes
`effort=self.runner.reasoning_effort or "default"` so every switch repaints it.

### `app/main.py`

Two small REPL touches: (a) `render_banner`
([`main.py:39-51`](../../app/main.py)) gains an `effort` line (or appends it to the
`agent / model` head), and (b) an optional `--think` CLI flag
([`main.py:452-490`](../../app/main.py)) that seeds the session's
`reasoning_effort` at startup (threaded into the `ChatSession` constructor and into
`_launch_tui`'s `TurnRunner(...)` at [`main.py:402-404`](../../app/main.py)). The
flag is optional; omitting it preserves today's env-default behaviour.

### `app/cli/chat_once.py`

For F14 parity, recognise a leading `/think <effort>` prefix (or honour a `--think`
flag) on the single-shot message and thread it into `print_once(...,
reasoning_effort=...)`. This is a thin policy layer over the shared registry, not a
second table — same discipline F14 used for `/model`/`/agent` recognition.

## Config examples

A per-agent default in `meta.yaml` (optional — omit for the env default). The
runtime `/think` switch overrides this for the live session:

```yaml
# app/agents/researcher/meta.yaml
name: Researcher
description: A factual research aide.
enabled: true
model: anthropic/claude-3.7-sonnet
# Optional per-agent reasoning default. high|medium|low|off. Omit / null ⇒ the
# OPENROUTER_REASONING_EFFORT env default. /think overrides this at runtime.
reasoning_effort: medium
```

Environment default (unchanged — still the fallback when neither `meta.yaml` nor
`/think` sets a value):

```bash
# .env
OPENROUTER_REASONING_EFFORT=low
```

Precedence, lowest to highest: **env (`OPENROUTER_REASONING_EFFORT`)** → **agent
`meta.yaml reasoning_effort`** → **runtime `/think` / `--think` / `Ctrl+T`**.

## Integration points

| Where | File:line (current) | Change |
|---|---|---|
| Reasoning baked from env | [`app/core/config.py:13`](../../app/core/config.py), [`:403-407`](../../app/core/config.py) | `get_llm` gains `reasoning_effort`; the bare env reference becomes `arg ?? env`, with `"off"/""` ⇒ omit. `None` reproduces today. |
| Effort capability gate | [`app/core/model_specs.py:136-146`](../../app/core/model_specs.py) | Reused unchanged — `supports_parameter(model,"reasoning")` gates the `extra_body` send (permissive on catalog miss) **and** drives the `/think` graceful-degrade notice. |
| Agent-LLM build | [`app/core/config.py:421-433`](../../app/core/config.py) | `get_agent_llm(profile, reasoning_effort=None)` — precedence: override > `profile.reasoning_effort` > env. |
| Summary LLM stays off | [`app/core/config.py:343-362`](../../app/core/config.py) | **No change** — never routed through `get_llm`, never sets `extra_body.reasoning`. A test asserts no `reasoning` in its build. |
| Reflection LLM stays off | [`app/core/config.py:300-317`](../../app/core/config.py) | **No change** — same as summary. |
| Per-agent default | [`app/core/agent_profiles.py:230-237`](../../app/core/agent_profiles.py) | `AgentProfile.reasoning_effort` loaded from `meta.yaml` (default `None`). |
| REPL live switch | [`app/commands/session.py:136-161`](../../app/commands/session.py) | New `rebuild_for_effort` mirroring `rebuild_for_model`; `rebuild_for_model`/`rebuild_for_agent` thread `self.reasoning_effort`. |
| `/think` command | [`app/commands/builtins.py:132-138`](../../app/commands/builtins.py), [`:169-205`](../../app/commands/builtins.py) | New `_think` handler (validates, warns on unsupported, queues `pending_coro`) + `register_builtins` registration. |
| REPL loop drains it | [`app/main.py:172-178`](../../app/main.py) | **No change** — the existing `pending_coro` drain runs `rebuild_for_effort` at the clean turn boundary. |
| TUI live switch | [`app/cli/runner.py:99-100`,`:124-134`,`:189-193`](../../app/cli/runner.py) | New `reasoning_effort` field; `_build_llm` threads it; new `switch_effort` mirroring `switch_model`. `switch_model`/`switch_agent` preserve effort. |
| TUI keybinding | [`app/tui/app.py:42-52`](../../app/tui/app.py), [`:276-282`](../../app/tui/app.py), [`:438-462`](../../app/tui/app.py) | `Ctrl+T` → `action_cycle_think` → `_switch(runner.switch_effort(next), …)`; `/think` case in `_handle_command`. |
| Footer indicator | [`app/tui/widgets.py:33-40`,`:333-335`](../../app/tui/widgets.py), [`app/tui/app.py:166-174`](../../app/tui/app.py) | `set_session(effort=…)`; `_refresh_footer` passes the live value. |
| REPL banner | [`app/main.py:39-51`](../../app/main.py) | Banner shows the effort. |
| `-p` headless effort | [`app/cli/runner.py:299-318`](../../app/cli/runner.py) | `print_once(reasoning_effort=None)` threaded into the `TurnRunner`. |
| Graph topology | [`app/graph/graph.py`](../../app/graph/graph.py) | **No change.** |
| `AgentState` | [`app/graph/state.py`](../../app/graph/state.py) | **No change** — no field/reducer. |

## Risks

| Risk | Mitigation |
|------|-----------|
| **Mid-stream switch** — flipping effort while a turn is streaming could leave a half-streamed reply at one effort and the rest at another, or rebuild the graph under a running `astream`. | **Clean-boundary by construction.** REPL: `/think` only queues `pending_coro`, drained between turns ([`main.py:172-178`,`:247-262`](../../app/main.py)). TUI: `_switch` runs in an `exclusive=True` worker gated by `_busy` ([`app/tui/app.py:438-462`,`:216`](../../app/tui/app.py)), so no turn starts during a rebuild and no rebuild starts during a turn. The in-flight turn keeps its own bound LLM reference until it returns; the rebuilt graph is picked up next turn. |
| **Unsupported model → HTTP 400** — sending `reasoning` to a model that rejects it. | The existing `supports_parameter(model,"reasoning") is not False` gate ([`config.py:403-405`](../../app/core/config.py)) means an *unsupported* model never receives `extra_body.reasoning`. `/think` additionally **warns** up front when `supports_parameter(...) is False` (the model is known not to reason), so the user gets a clear message instead of a silent no-op or a 400. Catalog miss (`None`) stays permissive — same convention as `max_tokens`. |
| **Summary/reflection LLM inheriting effort** — a reasoning-configured summary LLM can emit tool calls / waste latency and is explicitly meant to be off. | F15 **never** routes `get_summary_llm`/`get_reflection_llm` through `get_llm`; they build `ChatOpenAI` directly with no `extra_body` ([`config.py:343-362`,`:300-317`](../../app/core/config.py)). A regression test asserts the summary build carries no `reasoning` key regardless of session effort. |
| **`/model` or `/agent` resetting effort** — a model swap could silently drop the user's chosen `high`. | `rebuild_for_model`/`switch_model` thread `self.reasoning_effort` into the new build; `rebuild_for_agent`/`switch_agent` thread it too, falling back to the *new* agent's `meta.yaml` default only when the session value is `None`. Documented + tested (compose order: `/think high` then `/model x` ⇒ still `high`). |
| **Invalid `/think` value** reaching the provider. | `_think` validates against `("high","medium","low","off")` before any rebuild; `get_llm` re-normalises (`strip().lower()`, `"off"→""`) as a backstop. A near-miss prints the valid set, no rebuild. |
| **Effort not persisted across restart** — a `--thread` resume loses the chosen effort. | **By design** — effort is a session knob, not thread state (no `AgentState` change). The per-agent `meta.yaml` default + `--think` flag give a startup-time seed; the runtime switch is intentionally ephemeral. Documented under State changes. |
| **Footer drift** — the indicator shows a stale value after a swap. | `_refresh_footer` is already called on every `/model`/`/agent` switch ([`app/tui/app.py:438-462`](../../app/tui/app.py)); `action_cycle_think` routes through the same `_switch`, so the footer repaints with the live effort on every change. |

## Acceptance criteria

1. **`/think low` then a turn runs at low.** Typing `/think low` rebuilds the LLM
   with `extra_body={"reasoning":{"effort":"low"}}` (on a reasoning-capable model)
   and the **next** turn carries it; no LLM call is made by the switch itself; no
   message is added to the thread.
2. **`/think off` disables reasoning.** `/think off` (and `/think` with `""`)
   rebuilds with **no** `reasoning` in `extra_body`, even when the env enables it.
3. **Footer reflects it.** After any `/think` / `Ctrl+T` change, the TUI footer (and
   the REPL banner on switch) shows the current effort; cycling `Ctrl+T` advances
   `off → low → medium → high → off`.
4. **Persists across turns.** The chosen effort holds for every subsequent turn in
   the session until changed; `/model x` and `/agent y` **preserve** the chosen
   effort (a swap does not silently reset it).
5. **Unsupported model degrades gracefully.** On a model with
   `supports_parameter(model,"reasoning") is False`, `/think high` prints a clear
   "model does not support reasoning" notice and the next turn runs **without** a
   400 (no `reasoning` is sent); a catalog-miss model stays permissive.
6. **Summary LLM stays off.** With session effort set to `high`, the
   summary/reflection LLM build carries no `reasoning` key.
7. **No restart, no env edit.** All of the above happen in a live session with no
   process restart and no `.env` change.
8. **Clean boundary.** A `/think` issued during an in-flight turn (REPL inflight
   buffer / TUI `_busy`) takes effect on the **next** turn, never mid-stream.
9. **Back-compat.** `get_llm()` / `get_agent_llm(profile)` called with no
   `reasoning_effort` behave **identically** to today (env default honoured);
   `mypy .` clean; existing config/graph/command/TUI tests pass unchanged.
10. **Per-agent default.** An agent with `reasoning_effort: medium` in `meta.yaml`
    starts at `medium` (when no `--think` / `/think` overrides it), via
    `get_agent_llm`'s precedence.

## Testing

`tests/test_thinking.py` — all offline (no LLM call, no network); LLM builds are
inspected by capturing the `ChatOpenAI` kwargs (monkeypatch `ChatOpenAI` to record
`extra_body`) and `supports_parameter` is monkeypatched to return `True`/`False`/
`None` to exercise each gate branch:

- **`get_llm` effort resolution** — `reasoning_effort="high"` on a supported model
  ⇒ `extra_body={"reasoning":{"effort":"high"}}`; `reasoning_effort="off"` ⇒ no
  `extra_body`; `reasoning_effort=None` falls back to `OPENROUTER_REASONING_EFFORT`
  (monkeypatched); an unsupported model (`supports_parameter → False`) ⇒ no
  `extra_body` regardless; a catalog miss (`None`) ⇒ permissive (effort sent).
- **`get_agent_llm` precedence** — explicit override > `profile.reasoning_effort` >
  env; a profile with no default + no override ⇒ env value.
- **`get_summary_llm` / `get_reflection_llm` immunity** — built with any session
  effort, the recorded kwargs carry **no** `reasoning`/`extra_body` key.
- **`ChatSession.rebuild_for_effort`** (stubbed `get_llm`/`build_graph`/
  `register_subagent_tools`) — sets `reasoning_effort`, re-binds `llm` + `graph`,
  leaves `tool_registry` identity unchanged, rebuilds `config`; resolves the model
  as `active_model or profile.model or env`.
- **Compose order** — `/think high` then `rebuild_for_model("x")` ⇒ the new model's
  `get_llm` is called with `reasoning_effort="high"`; `rebuild_for_agent` threads it
  too (or the new agent's `meta.yaml` default when session effort is `None`).
- **`_think` handler (fake session)** — bare `/think` prints the current value and
  queues nothing; a valid effort queues `pending_coro` (a coroutine) and sets the
  green notice; an invalid effort prints the valid set and queues nothing; an
  unsupported-model effort prints the warning **and still** queues the rebuild
  (warn, don't block).
- **`TurnRunner.switch_effort`** (stubbed `_rebuild`) — sets `reasoning_effort` and
  re-rebuilds; `_build_llm` threads the field into `get_llm` (override path) and
  `get_agent_llm` (agent path); `switch_model`/`switch_agent` preserve the effort.
- **TUI cycle** — `action_cycle_think` advances `off → low → medium → high → off`
  and calls `_switch(runner.switch_effort(next), …)` (assert via a recording
  `_switch`/`switch_effort` stub); the footer is repainted with the new value.
- **Footer/banner render** — `StatusFooter.set_session(effort="high")` includes
  `think: high` in `last_text`; `render_banner` includes the effort line.
- **`meta.yaml` load** — a profile dir with `reasoning_effort: medium` ⇒
  `AgentProfile.reasoning_effort == "medium"`; absent ⇒ `None`.
- **No-regression** — `mypy .` clean; the existing graph/guardrail/compaction/
  command suites pass unchanged (proving no graph/state change). Manual smoke:
  launch, `/think high`, run a turn (verify higher latency / reasoning trace),
  `/think off`, run a turn, `Ctrl+T` cycle in the TUI, `/model` swap keeps the
  effort, on an unsupported model `/think` warns and the turn still succeeds.

## Phased task checklist

- [ ] **Phase 1 — Config parameter (the chokepoint; no UI).**
  - [ ] `app/core/config.py` — add `reasoning_effort` to `get_llm` (arg ?? env,
        `"off"/""` ⇒ omit, gated by `supports_parameter`); `VALID_REASONING_EFFORTS`;
        `get_agent_llm(profile, reasoning_effort=None)` pass-through with the
        meta-default precedence. Confirm `get_summary_llm`/`get_reflection_llm`
        untouched.
  - [ ] `app/core/agent_profiles.py` — `AgentProfile.reasoning_effort` field +
        `meta.yaml` load in `_load_profile_dir`.
  - [ ] `tests/test_thinking.py` — `get_llm` resolution matrix + `get_agent_llm`
        precedence + summary/reflection immunity + `meta.yaml` load. `mypy .` clean.

- [ ] **Phase 2 — Session rebuild + `/think` command (the shippable REPL slice).**
  - [ ] `app/commands/session.py` — `ChatSession.reasoning_effort` +
        `rebuild_for_effort`; thread the current effort through
        `rebuild_for_model`/`rebuild_for_agent`.
  - [ ] `app/commands/builtins.py` — `_think` handler (validate + warn + queue
        `pending_coro`) + `register_builtins` registration.
  - [ ] `app/cli/runner.py` — `TurnRunner.reasoning_effort` + `_build_llm`
        threading + `switch_effort`; preserve effort in `switch_model`/`switch_agent`;
        `print_once(reasoning_effort=…)`.
  - [ ] Handler + session-rebuild + compose-order tests (fake/stubbed deps).

- [ ] **Phase 3 — TUI footer + keybinding.**
  - [ ] `app/tui/widgets.py` — `StatusFooter`/`HeaderBar` `set_session(effort=…)`.
  - [ ] `app/tui/app.py` — `Ctrl+T` binding + `action_cycle_think` + `/think` case
        in `_handle_command`; `_refresh_footer` passes the live effort.
  - [ ] `app/main.py` — banner shows effort; optional `--think` flag seeding the
        `ChatSession`/`TurnRunner`; `app/cli/chat_once.py` one-shot recognition.
  - [ ] TUI cycle + footer-render tests.

- [ ] **Phase 4 — Polish, degrade paths, docs.**
  - [ ] Verify the graceful-degrade message on a non-reasoning model end-to-end
        (no 400); confirm catalog-miss permissiveness.
  - [ ] Manual smoke across REPL + TUI (switch, persist across turns, `/model`
        composition, `Ctrl+T` cycle); `mypy .` + full suite green.
  - [ ] CLAUDE.md / `meta.yaml` docs note the new `reasoning_effort` field +
        `/think` command + `Ctrl+T` keybinding + the env→meta→runtime precedence.
```