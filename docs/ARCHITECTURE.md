# Architecture

How ziro fits together at runtime, from the TUI down to the engine. For the
on-disk layout see [folder-architecture.md](folder-architecture.md); for the
per-subsystem map and gotchas see [AGENTS.md](../AGENTS.md).

Two Python packages, one-way dependency:

- **`ziro-core`** (`packages/ziro-core/src/ziro/`, import package `ziro`): the engine.
- **`ziro_cli`** (`packages/ziro-cli/src/ziro_cli/`, publishes as `ziro`): the front-end.

`ziro-core` never imports `ziro_cli`, so a new front-end can depend on the engine alone.

## 1. The big picture

```mermaid
flowchart TB
    subgraph CLI["ziro_cli (front-end package)"]
        main["main.py<br/>entry, arg parsing"]
        onboard["onboarding/<br/>wizard + pickers<br/>(no torch, no config)"]
        tui["tui/<br/>Textual app"]
        repl["REPL loop<br/>(plain console)"]
        cmds["commands/<br/>slash-command registry"]
        session["commands/session.py<br/>ChatSession"]
        clicmds["cli/<br/>chat_once, plugin, init,<br/>upgrade, check..."]
    end

    subgraph CORE["ziro (engine package, ziro-core)"]
        runner["runtime/runner.py<br/><b>TurnRunner</b><br/>(turn core for TUI, -p, chat_once)"]
        graphmod["graph/<br/>LangGraph state machine"]
        llm["llm/<br/>adapter + provider registry"]
        tools["tools/<br/>ToolRegistry + MCP"]
        policy["permissions / hooks / guardrails / modes"]
        mem["memory / compaction / context"]
        state["state/ + store + checkpointer"]
        sdk["agent.py / spec.py<br/>create_agent() code-first API"]
    end

    main --> onboard --> tui
    main --> repl
    main -- "-p (print_once)" --> runner
    main --> clicmds
    tui --> cmds
    repl --> cmds
    tui -- "run_turn(on_event, approve)" --> runner
    repl --> session
    session -- "graph.ainvoke" --> graphmod
    clicmds -- "chat_once (no sink)" --> runner
    sdk --> runner
    runner --> graphmod
    graphmod --> llm & tools & policy & mem
    runner --> state
    session --> state
```

The TUI, `-p` and `chat_once` go through `TurnRunner`. They differ only in two
callbacks:

- **`on_event`**: the TUI passes a stream sink and gets incremental updates
  (`graph.astream`). With no sink the runner waits for the full result (`ainvoke`).
- **`approve`**: how a human-in-the-loop (HITL) prompt is shown. The TUI opens a
  modal; `-p` and `chat_once` deny automatically.

The plain REPL is older and still drives the graph itself through `ChatSession`
(section 7). `TurnRunner` copies the `ChatSession` attribute names, so both
front-ends share the same slash-command handlers.

### 1a. A chat session from start to finish

One picture of what happens between typing `ziro` and quitting. The numbered
sections below zoom into each part.

```mermaid
flowchart TB
    launch(["ziro"]) --> pick["Onboarding: user, flavour, agent, thread<br/>new thread or resume an old one"]
    pick --> open["runner.session()<br/>open checkpointer and store"]
    open --> build["_rebuild()<br/>model, tools, plugins, graph"]
    build --> ready["Input is live"]
    build -. "background" .-> mcp["MCP servers connect"]

    ready --> type["User types a line"]
    type --> kind{"What is it?"}
    kind -- "/command" --> cmd["Command handler<br/>may switch model, agent or thread (3e)"]
    cmd --> ready
    kind -- "message while a turn runs" --> queue["SessionQueue<br/>waits, or steers the running turn"]
    queue --> turn
    kind -- "message" --> turn["TurnRunner.run_turn()"]

    mcp -. "a turn waits until every server<br/>connected or gave up" .-> turn
    turn --> load["Load this thread's history<br/>from the checkpointer"]
    load --> prep["Input guard, @file refs, compaction,<br/>AGENTS.md and memories"]
    prep --> model["Model call"]
    model -- "tool calls" --> gate{"Hooks, permissions, mode"}
    gate -- "ask" --> human["Approval shown to the user"]
    human -- "allowed" --> tool["Run the tool"]
    human -- "denied" --> back["Result goes back to the model"]
    gate -- "allow" --> tool
    gate -- "deny" --> back
    tool --> back --> model
    model -- "answer" --> guard["Output guard"]
    guard --> show["Reply shown, thread indexed and titled"]
    show --> ready
    guard -. "background" .-> learn["Memories extracted and tidied up<br/>(nobody waits for these model calls)"]

    turn -. "every graph step is saved" .-> cp[("Checkpointer<br/>one history per thread_id")]
    load -. "reads" .-> cp
    learn -.-> st[("Store<br/>memories per user, workspace, flavour")]
    prep -. "reads" .-> st

    ready -- "/quit" --> close["Stop monitors and LSP, finish memory extraction,<br/>session_end hook, close shells and MCP"]
    close --> done(["Exit, prints ziro --resume &lt;id&gt;"])
```

The thread id is what makes a chat continue: the graph, model and tools can all
be rebuilt mid-session, and the next turn still reads the same history.

## 2. The TUI side

### 2a. Threads and startup

The TUI paints a usable shell before the heavy, torch-dependent engine is even
imported (F26, F28).

```mermaid
sequenceDiagram
    participant M as main.py (main thread)
    participant UI as ZiroTUI (UI event loop)
    participant F as Onboarding flow
    participant G as ziro-graph thread (graph_loop)
    participant R as TurnRunner

    M->>M: silence console logging, make stdout encoding-safe
    M->>M: start import-prewarm thread (if pickers will show)
    M->>UI: ZiroTUI(graph_loop, flow_state, on_flow_complete).run()
    UI->>F: show wizard and pickers on the same screen
    F-->>UI: resolved user, flavour, agent, thread
    UI->>G: on_flow_complete starts the daemon thread
    G->>G: join prewarm, import TurnRunner (heavy)
    G->>R: TurnRunner(...) + async with runner.session()
    R-->>G: graph built, store and checkpointer open
    G->>UI: call_from_thread(attach_runner, runner)
    Note over UI: input typed before this point was queued,<br/>now commands register and turns can run
    G->>G: idle on graph_loop until stop
```

### 2b. One turn crossing the two event loops

```mermaid
sequenceDiagram
    participant U as User
    participant UI as UI loop (Textual)
    participant G as graph_loop thread
    participant R as TurnRunner
    participant LG as LangGraph

    U->>UI: submit prompt
    UI->>G: run_coroutine_threadsafe(runner.run_turn(...))
    G->>R: run_turn(on_event=_on_event_cross, approve=_approve_cross)
    R->>LG: graph.astream(...)
    loop each chunk
        LG-->>R: token or state chunk
        R-->>G: on_event(ev)
        G-)UI: loop.call_soon_threadsafe(_on_event, ev), non-blocking
        UI->>UI: TurnStream to LiveTurn deltas, tool_start and tool_end
    end
    opt HITL interrupt (permission, clarify, handoff)
        LG-->>R: interrupt
        R->>G: approve(req)
        G->>UI: run_coroutine_threadsafe(_approve(req))
        UI->>U: ApprovalModal or QuestionModal
        U-->>UI: answer
        UI-->>R: InterruptResponse
        R->>LG: Command(resume=...)
    end
    LG-->>R: final state
    R-->>UI: TurnResult
    UI->>UI: _finalize_turn commits spans to TranscriptLog
```

Stream events use `call_soon_threadsafe`, which does not wait, instead of
`call_from_thread`, which does. A blocking call can deadlock against Textual's
bounded writer queue and freeze the TUI. For the same reason the graph thread
must never write to stdout or stderr.

### 2c. TUI internal structure

```mermaid
flowchart LR
    ev["runner events<br/>(token/state)"]
    ts["ziro/io/turn_stream.py<br/>TurnStream (pure, shared)"]
    subgraph TUI["ziro_cli/tui"]
        app["app.py ZiroTUI<br/>(controller)"]
        msgs["messages.py<br/>SessionSwitched, BusyChanged,<br/>StateChanged, UsageChanged,<br/>ThemeChanged, PluginsChanged, LspChanged"]
        store["store.py UIStore<br/>(single source of truth)"]
        w["widgets.py<br/>LiveTurn, TranscriptLog,<br/>ContextMeter, mode badge, side pane"]
        modals["modals.py<br/>ApprovalModal, QuestionModal"]
        panels["mcp_panel / plugin_panel /<br/>skills_panel"]
        screens["screens/<br/>pickers, wizard, info, voice"]
        theme["theme.py + themes/"]
    end
    cmds["ziro_cli/commands<br/>/mode /agent /compact /mcp /stop ..."]

    ev --> app --> ts --> app
    app -- "posts only these" --> msgs --> store
    store -- "read-only _bind_store" --> w & panels
    app --> modals & screens
    app --> cmds
    theme --> w
```

Only the messages in `messages.py` can change `UIStore`. Widgets bind to it
read-only, so state flows in one way and out one way.

## 3. The core side

### 3a. Inside `TurnRunner`

```mermaid
flowchart TB
    runner["TurnRunner"]
    prof["core/agent_profiles.py<br/>AgentProfile (+ flavour, subagents)"]
    cfg["core/config.py<br/>policy YAML loaders, .env"]
    llmreg["llm/registry.py<br/>build_adapter(provider, model)<br/>openrouter | anthropic | openai | custom"]
    treg["tools/registry.py ToolRegistry<br/>(+ MCP via McpManager, LSP tools,<br/>plugin tools, deferred discovery)"]
    bg["build_graph()"]
    store["Store + Checkpointer<br/>dev: SQLite + FAISS<br/>prod (DATABASE_URL): Postgres + PGVector"]
    sess["session(): MCP connect, plugin monitors,<br/>scratch GC, LSP sync"]
    ops["switch_agent / switch_model /<br/>switch_provider / switch_thread / set_mode"]

    runner --> prof --> cfg
    runner --> llmreg
    runner --> treg
    runner --> bg
    runner --> store
    runner --> sess
    runner --> ops
    bg -. uses .-> llmreg & treg & prof
```

Provider and model always resolve together as one pair, never independently.

### 3b. The agent loop (`ziro/graph/graph.py`)

```mermaid
flowchart TD
    S([START]) --> IG{"input_guard<br/>(if enabled)"}
    S -. "over budget at entry" .-> C
    IG -- blocked --> E([END: refusal])
    IG -- ok --> X["expand_refs<br/>@path pre-read as a synthetic tool round"]
    X --> C{"compaction<br/>(if enabled)"}
    C --> CTX{"context<br/>AGENTS.md, skills, turn context"}
    CTX -- blocked --> E2([END])
    CTX --> A["agent<br/>persona + memories + summary<br/>to LLM with tools"]
    A -- tool calls --> T["tools (DynamicToolNode)<br/>pre_tool hook, permissions gate,<br/>git overlay, run, post_tool"]
    T -- "request over trigger" --> C
    T --> A
    A -- empty reply --> RP[reprompt] --> A
    A -- still empty --> RF[reply_fallback]
    A -- done --> OG{"output_guard<br/>(if enabled)"}
    RF --> OG
    OG --> MP["memory_post<br/>(background memory extraction)"]
    MP --> E3([END])
```

Conditional nodes are toggled by policy YAML: `guardrails_policy.yaml`,
`compaction_policy.yaml`, `memory_policy.yaml`. Without an output guard,
`reply_fallback` goes straight to END.

### 3c. Cross-cutting subsystems around a tool call

```mermaid
flowchart LR
    call["LLM tool call"] --> hooks["hooks/ (hooks.yaml)<br/>pre_tool event"]
    hooks --> perm["permissions/<br/>allow | deny | ask"]
    perm -- ask --> intr["graph/interrupts.py<br/>raise_interrupt, front-end approve()"]
    perm --> mode["modes/ overlay<br/>(plan / auto / ...)"]
    mode --> git["permissions/git.py<br/>destructive git always asks"]
    git --> exec{tool kind}
    exec --> fs["fs / fs_write<br/>(+ tmp:// scratch)"]
    exec --> sh["shell (off by default)<br/>run_shell / read_shell / kill_shell"]
    exec --> sub["subagents/orchestrator.py<br/>spawn_subagent: fresh build_graph<br/>on parent::sub::id::n"]
    exec --> mcp["MCP servers"]
    exec --> web["webfetch / websearch"]
    exec --> lsp["lsp/ diagnostics after edit"]
    sub -. "child checks its OWN permission policy" .-> perm
```

A subagent runs its own `build_graph` with its own persona, empty history and a
restricted toolset, and returns one compact `ToolMessage` to the parent. It
checks its own permission policy, so a HITL-gated parent must not allow a child
that can run shell commands or write files.

### 3d. Code-first entry (no CLI)

```mermaid
flowchart LR
    yaml["profiles.load(id or path)"] --> spec["spec.py<br/>frozen AgentSpec tree"]
    code["create_agent(LLMAdapter, tools,<br/>GuardrailBackend, BaseStore...)"] --> spec
    spec --> sp["SpecProfile<br/>(acts like an AgentProfile)"] --> bg2["build_graph()"]
```

SDK agents are hermetic: no project config layers, no flavours, and plugins and
project memory are off by default.

### 3e. What a switch rebuilds, and where trust is checked

```mermaid
flowchart LR
    m["/model, /think,<br/>provider"] --> light["_rebuild_graph()<br/>new model client + graph"]
    t["/thread, resume"] -- "only if the model differs" --> light
    a["/agent"] --> full["_rebuild()<br/>new tools and plugins, McpManager.rebind()<br/>(shared servers stay connected), then the graph"]
    full --> wire
    light --> wire["_wire_graph()<br/>hooks, subagents, build_graph()"]
    wire --> pass
    disc["discover_plugins()"] --> pass
    subgraph pass["trust.one_trust_pass()"]
        read["about 80 settings reads"] --> ask{"is this folder trusted?"}
        ask -- "first time in this pass" --> hash["hash the project .ziro<br/>(never data/, never the user root)"]
        ask -- "again" --> memo["same answer, no disk read"]
    end
    pass -. "discarded when the pass ends, so an<br/>edited config revokes trust at the next one" .-> gone([" "])
```

The live tool registry and MCP connections survive a light rebuild. Every
settings read asks whether the project folder is trusted, and an answer means
reading the whole project `.ziro`, so one rebuild proves it once. The home
folder is never a trusted project: its `.ziro` is the user root, which holds
the installed versions of ziro.

Plugins have their own trust check, which hashes the plugin folder. Building the
hook list may reuse the last answer while the folder's names, sizes and dates
are the same; right before a hook runs the check is made again, and on Windows
(where dates can be forged) that one always reads the whole folder.

## 4. Plugins (`ziro/plugins/`)

Ziro reads Claude Code plugins. A plugin is a folder with a manifest plus any of:
skills, subagents, slash commands, MCP servers, hooks, LSP servers, monitors,
output styles, themes and a `bin/` directory. Anything that can run third-party
code stays inert until the user trusts the plugin.

### 4a. Lifecycle

```mermaid
flowchart LR
    subgraph Sources
        mkt["marketplace.py<br/>marketplaces.json"]
        git["fetchers.py<br/>github / url / git / local"]
        cc["Claude Code installs<br/>.claude/skills, enabledPlugins"]
        inline["inline.py<br/>--plugin-dir, ZIRO_PLUGIN_DIRS<br/>(session only)"]
    end
    mkt --> stage
    git --> stage
    stage["installer.stage()"] --> consent["consent.py<br/>ConsentManifest<br/>install | safe_only | cancel"]
    consent --> commit["installer.commit()<br/>ledger: plugins/installed.json<br/>+ node_deps.py (npm/bun)"]
    commit --> disc
    cc --> disc
    inline --> disc
    disc["discovery.py<br/>manifest.py + import_claude_code.py<br/>→ Plugin + components"] --> reg["PluginRegistry"]
    reg --> active{"active in this thread?<br/>thread override → plugins_state.json<br/>→ CC enabledPlugins → defaultEnabled"}
    active --> gate{"plugin_config.yaml<br/>allow / deny per agent"}
    gate --> trust{"core/trust.py<br/>trusted at current content hash?"}
    trust -- "no: safe parts only" --> safe["skills, commands,<br/>http/sse MCP"]
    trust -- yes --> all["+ stdio MCP, hooks, LSP,<br/>monitors, bin/, shell blocks,<br/>agent tool grants"]
```

Installation and trust are global; activation is per thread. Trust is keyed on
`plugin_id + content hash`, so editing any file in the plugin tree revokes it.
`ZIRO_STRICT_SECURITY` and unattended queue jobs force everything dangerous off.

### 4b. Where components surface

```mermaid
flowchart TB
    plugin["active plugin"] --> skills["skills<br/>SkillLibrary (native shadows plugin)"]
    plugin --> agents["subagents<br/>plugin:sub:name, spawn-only<br/>tool_map.py / model_map.py"]
    plugin --> cmds["commands + skills under #<br/>invocables.py, shell_blocks.py"]
    plugin --> mcp["MCP servers<br/>merge_plugin_mcp_servers → McpManager"]
    plugin --> hooks["hooks<br/>hooks/cc.py CC event map<br/>folded in graph.py"]
    plugin --> lsp["LSP servers<br/>lsp/ LspManager"]
    plugin --> mon["monitors<br/>monitors.py, spawned via<br/>shell.spawn_with_config"]
    plugin --> extras["output styles, themes (cc_theme.py),<br/>bin/ on run_shell PATH"]
    skills & agents & mcp & hooks & lsp --> agentgraph["running agent graph"]
    cmds & mon & extras --> fe["front-end<br/>(TUI panel, /plugins, ziro plugin CLI)"]
```

Plugin components are namespaced `<plugin-seg>:<name>`. The management surfaces
are `/plugins` (TUI and REPL), the TUI `PluginPanel`, and `ziro plugin` on the
command line (`ziro_cli/cli/plugin.py`).

## 5. Voice (`ziro/voice/`, `voice_policy.yaml`)

Push-to-talk speech in and speech out around a normal turn. Off by default;
a missing or disabled policy makes the whole surface invisible.

```mermaid
flowchart LR
    key["TUI: Ctrl+R<br/>REPL: --voice / /voice"] --> rec["pipeline.py<br/>Recorder / capture_audio<br/>(sounddevice)"]
    rec --> stt{"STTBackend"}
    stt --> fw["FasterWhisperSTT<br/>(voice-local extra)"]
    stt --> cstt["CloudSTT (httpx)"]
    fw & cstt --> text["transcript"] --> turn["normal turn<br/>(same as typed input)"]
    turn --> reply["reply text<br/>(after output_guard)"] --> tts{"TTSBackend"}
    tts --> piper["PiperTTS<br/>(voice-local extra)"]
    tts --> ctts["CloudTTS (httpx)"]
    piper & ctts --> play["play_audio"]
```

`VoiceSession.build(cfg)` pairs one STT and one TTS backend picked by config.
Every audio and model import is function-local, so a text-only install never
needs PortAudio or the model weights. Recording and playback run off the event
loop (`asyncio.to_thread`).

## 6. Chat queue (`ziro/queue/`, `queue_policy.yaml`)

Two levels with different lifetimes.

```mermaid
flowchart TB
    subgraph A["Level a: SessionQueue (in memory, per session)"]
        typed["input typed during a turn"] --> q["one ordered queue<br/>steer, message, reinvoke, wake"]
        q -- "a steer: the running turn, at its next safe point" --> turn["the turn"]
        q -- "a typed line: the turn boundary<br/>(deliver_when: turn_end | all_idle)" --> next["next turn"]
    end
    subgraph B["Level b: WorkerPool (durable, opt-in)"]
        sub["ziro-once --submit<br/>Agent.submit() (SDK)"] --> pool["WorkerPool<br/>bounded worker threads"]
        pool --> regy["JobRegistry<br/>store namespace (jobs, user_id)"]
        pool --> bg["build_graph() headless turn<br/>(same as chat_once)"]
        status["ziro-once --status"] --> regy
        restart["process restart"] -. "pool.start() recovers orphans" .-> regy
        host["host_jobs.py<br/>SDK agents: in-process handle,<br/>fails explicitly after restart"] --> pool
    end
```

The REPL and the TUI both run on one `SessionQueue` (`ziro/queue/session.py`):
a steer reaches the turn that is already running, a typed line waits for the
turn boundary, and re-invokes and monitor wakes follow it. `max_messages` (from
`inflight_max_depth`) bounds the typed lines, and `deliver_when: all_idle` holds
a line typed mid-turn until the thread's background subagents finish. The TUI
drains the queue from its own thread, the REPL from its consumer task.
Background jobs are headless: plugin subagents spawn with no tools,
and plugin hooks, stdio MCP servers and LSP servers stay off.

## 7. The plain REPL (`ziro_cli/main.py::chat`)

Used when stdout is not a terminal, with `--no-tui` or `--voice`, or when
Textual cannot be imported.

```mermaid
sequenceDiagram
    participant P as producer task
    participant B as SessionQueue
    participant L as chat loop
    participant C as CommandRegistry
    participant S as ChatSession
    participant G as LangGraph

    Note over L,S: onboarding/prompts.run_flow_console resolves user, agent, thread first
    loop until exit
        P->>P: repl_input.aread_chat_line() or VoiceSession.listen()
        P->>B: put(line)
        L->>B: pop_next() at the turn boundary
        alt starts with /
            L->>C: dispatch(line, session, console)
            C-->>L: handled, or a queued prompt macro or message
        end
        L->>L: build_turn (@refs, --attach) to HumanMessage
        loop until no __interrupt__
            L->>G: session.graph.ainvoke(input, session.config)
            G-->>L: result
            opt HITL interrupt
                L->>L: render_interactive(req) on the console
                L->>G: Command(resume=...)
            end
        end
        L->>L: collect_turn_reply, print, record_turn, maybe_title_thread
    end
```

`ChatSession` (`commands/session.py`) owns the user, profile, thread, store,
checkpointer and compiled graph for the run, and rebuilds the graph on
`/agent`, `/model` and similar switches. The REPL calls `ainvoke`, not
`astream`, so replies arrive whole rather than token by token.
