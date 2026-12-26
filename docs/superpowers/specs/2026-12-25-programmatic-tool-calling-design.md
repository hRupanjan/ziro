# Programmatic tool calling: the agent writes code that calls the tools (F60)

Status: draft for approval (2026-12-25). Decisions 1, 2 and 4 were made by the owner on 2026-12-25.
Issue: [#296](https://github.com/hRupanjan/ziro/issues/296).
Related: F46 ([dynamic subagents](2026-12-25-dynamic-subagents-design.md)), which shares this runtime;
prompt caching ([#209](https://github.com/hRupanjan/ziro/issues/209)); F51 (classifier); F57 (redaction).
Plan: [2026-12-25-f60-programmatic-tool-calling.md](../plans/2026-12-25-f60-programmatic-tool-calling.md).

Paths are under `packages/ziro-core/src/ziro/`. "Measured" means run on 2026-12-25 on Linux x86_64,
Python 3.12, `pydantic-monty` 1.7.0.

## 1. Goal

Today the model calls each tool itself. Every call costs a model turn, and every result enters the context even
when one line of it matters. With F60 the agent writes a short piece of Python, and **that code runs the tool
calls**: it can loop, run calls side by side, filter, and return only what the agent needs.

```python
import asyncio
hits = await grep(pattern="TODO", path="src")
files = sorted({line.split(":")[0] for line in hits["text"].splitlines()})
bodies = await asyncio.gather(*[read_file(path=f) for f in files])
[f for f, b in zip(files, bodies) if b["ok"] and "deprecated" in b["text"]]
```

Four or more model turns become one, and the file contents never reach the context.

## 2. Requirements

- **R1** One new tool, `run_code(code)`. The code calls ziro's tools as async functions.
- **R2** The feature is optional. The user switches it on and chooses how far it goes: `off`, `mixed` (code or direct calls), or `only` (eligible tools can be
  called from code and not directly).
- **R3** A call from code passes **every** check a direct call passes: mode, permission rules, grants, approval prompt,
  git overlay, hooks, turn exclusions, the child's lease. There is one implementation of those checks, not two. The user
  can choose to answer the approval prompt once per script (5.5).
- **R4** Code can call only what the agent could call directly in that turn.
- **R5** The code itself reaches no file, network, environment or process. Tools are its only way out.
- **R6** The user sees each tool call as it happens, and what each approval is for.
- **R7** A crash and restart never repeats a call that already ran.
- **R8** `/stop` ends the code and the calls in flight. A runaway script cannot freeze ziro.
- **R9** With `off`, the bound tools and the prompt are byte-identical to today. The runtime is an optional extra.

**Non-goals:** a data-science notebook; pip packages; state kept between two `run_code` calls; saved scripts; running
code the user or a file supplies; the providers' hosted versions (section 4).

**Anti-goals (failure even if it works):**

- A tool runs from code that would have been denied when called directly, or that would have asked, without the user
  having approved the call or, where they chose that, the script.
- A failed call is hidden because the script ignored it.
- An approval covers more than its prompt says.
- The agent spends more tokens on code than it saves on results.

## 3. What exists today

| Fact | Where |
|---|---|
| All checks and the call itself live in one nested function | `make_dynamic_tool_node`, `graph/nodes.py:1243` |
| Names bound this turn, with their qualified names | `bound_tools`, `graph/nodes.py:77` |
| Mode, policy, grants and git verdict for one call | `_f06_verdict`, `graph/nodes.py:1170` |
| A round is judged first, then run in order, one call at a time | gate pass and run pass, same function |
| Prompts wait in place on a queue, so code can wait too | `graph/approvals.py` |
| A finished call returns its saved result after a crash | `CallJournal`, `graph/journal.py` |
| Tools that may re-run after a crash | `REATTACH_TOOLS`, `graph/journal.py:35` |
| The screen learns of tool calls from messages only | `io/turn_stream.py:131` |
| The TUI is fed by `on_event` from two stream modes, `messages` and `values`. `event_channel` is for SDK hosts and is unset in the TUI, REPL and `-p` | `runtime/runner.py:317`, `:1852` |
| Grants given earlier in the same round count only for hook-changed calls, so parallel direct calls each prompt (tested: five calls, five prompts) | `_f06_verdict`, `graph/nodes.py:1179` |
| The shell loop guards count `run_shell` calls found in messages | `hooks/guards.py:77` |
| The base prompt tells the model to call `write_file` and `run_shell` directly | `BASE_SYSTEM`, `graph/nodes.py:104` |

The first row is the main cost of this feature. The checks close over the round's state, so a script cannot reuse them
until they are pulled out.

## 4. Approaches

| | Approach | Trade-off |
|---|---|---|
| **A** | **Our own `run_code` tool on `pydantic-monty` (recommended)** | Works with every provider and with ziro's permissions. Needs the check code pulled out, and an optional extra |
| B | The providers' own feature (Anthropic `allowed_callers`; OpenAI has one too) | Less to build. Works per provider only, code and results go through their container, and Anthropic's is not eligible for zero data retention. ziro would still need the checks |
| C | Real Python under the F53 sandbox, calling back over a pipe | Full language. No Windows backend, slower start, and a bridge to write. The code could also reach files directly, around the file tools' rules |
| D | Tell the model to write scripts and use `run_shell` | Nothing to build. The script cannot call ziro's tools, and one shell approval covers everything in it |

A is the same runtime F46 chose, for the same reasons (its section 4). It adds one that matters more here: the runtime
**type-checks the code against the tool signatures before it runs**. Measured: `read_file(pth="a")` and `r["txt"]` were
both rejected with a precise message and no tool had run.

B can be added later as a transport for the same checks.

## 5. Design

### 5.1 One path for every call

The gate and the call move out of the tool node into `graph/tool_call.py`:

- `RoundContext` holds what the nested helpers read today: policy, grants, journal, hooks, notices, state update.
- `judge(call) -> Refused | Planned` is today's gate pass for one call.
- `execute(planned) -> CallOutcome` is today's run pass for one call.

The tool node loops over them and behaves as before. `run_code` uses the same two functions. This move lands first,
alone, with no behaviour change and every existing test unedited.

### 5.2 What the code can call

Each function has the name the tool is bound under this turn, with characters Python does not allow replaced by `_`.
Arguments are keyword-only, with types from the tool's schema. Every function returns the same shape:

```python
{"ok": bool, "text": str, "data": Any}   # data: the result parsed when it is JSON of at most 100 KB, else None
```

A refusal or an error is `ok: False` with the reason in `text`. That includes failures that ziro's tools report as text
(`[error: ...]`, `[refused: ...]`), a shell exit code other than 0 and an MCP error. It is a value, not an exception, because the runtime
cannot return exceptions from `gather`, so one failure would end the whole script. Code can also catch an exception and
carry on (measured), so nothing that must stop the script relies on one: the bridge records a stop and refuses every
later call. Three things stop it: `/stop`, a child that lost its lease (raised again once the script has ended, so the
child stops as today), and the denial limit.

**Direct only, never from code:**

- prompts to the user: `ask_user_question`, `request_handoff`, `exit_plan_mode`;
- tool discovery: `search_tools`, `load_tools`, `list_tools`, `unload_tools`;
- tools that change the turn's state: `write_todos`, `update_todo`, `submit_result`;
- `load_skill` and `load_skill_ref`: their text is instructions the model must read;
- `spawn_subagent` and `dispatch_subagents`: F46 adds `task()` for this;
- `run_code` itself.

A tool outside this list that returns a state update still works. Its message becomes the function's `text`, never a
message of its own, since no model call has its id. Its state change, and every grant given to nested calls, travels in
`run_code`'s own result, so a crash after the script loses neither.
Images and other media are not passed to code; `text` says so, and the model sees them after the script, as it does after a direct
call. Without that, `only` mode could not look at an image.

### 5.3 The three settings

| Setting | Bound tools | Good for |
|---|---|---|
| `off` | as today | |
| `mixed` | as today, plus `run_code` | trying it; models choose per task |
| `only` | direct-only tools plus `run_code` | what this feature is for: actions go through code |

In `only`, a direct call to an eligible tool is refused with one line that says to call it from `run_code`. Models do
make such calls: Anthropic documents its own setting as guidance, not a hard block.

`mixed` gives the model two ways to do one thing. Anthropic advises choosing one per tool. It is the safe first step,
and the user chooses per agent. The eval in section 7 informs any later change of default.

### 5.4 How the model learns the functions

- Signatures of the agent's core tools are in `run_code`'s description, in a fixed order, so the text is stable.
- Tools loaded later: the reply of `load_tools` contains their signatures. The description does not change.
- After compaction removes such a reply, one note at the end of the context lists the loaded signatures again.
- In `only`, the base prompt and the text of `load_tools` say to call tools from code. Today both tell the model to call
  them directly, which would contradict the setting. In `off` both are unchanged.

In `only`, loading a tool therefore **no longer changes the bound tool list**, which is the main cause of cache loss in
#209.

### 5.5 Approvals

The user sets how often a script may stop to ask: `approvals: call` or `approvals: script`.

| | `call` (default) | `script` |
|---|---|---|
| Prompts | one per tool that needs approval | one per script, at the first call that needs approval |
| The prompt shows | that call's real arguments | the whole code, uncut, the call that triggered it, and any secrets the shell is granted |
| "Allow" covers | that tool for the rest of the thread, as today | every call in **this script** that a rule would ask about; nothing after it |
| "Deny" | that call returns `ok: False` | the script ends |
| Best for | seeing each action | fewer interruptions |

A script that needs no approval raises no prompt in either setting. Neither do tools the user already allowed, nor
anything in `auto` mode.

**`script` does not loosen these.** Deny rules, read-only modes, turn exclusions and hooks apply to every call. Four
things still ask on their own: destructive git, a hook that asks for confirmation, a tool that must always ask (creating
a schedule, F55), and a call the classifier flags (F51).

**What `script` gives up.** The user approves code, not final arguments. In `write_file(path=p)`, `p` may come from a
file the script read a moment earlier. The prompt says so in one line.

The script approval is saved with the script's own call, so a restart does not ask again, and it never becomes a thread,
session or permanent grant.

With `call`:

- Each call asks for itself, with its real arguments, exactly as a direct call does. The prompt adds "called from code".
- Calls are judged one at a time in the order the code made them, and a grant given in this script counts for its later
  calls. So twenty parallel calls to one `ask` tool raise one prompt. This differs from a direct round, where each
  parallel call prompts, but the grant is the same: "allow" already covers the tool for the rest of the thread.
  Destructive git asks each time.
- A denial returns `ok: False` and the script goes on. Three denials in one script end it, so a loop cannot nag.

In both settings:

- With nobody to ask, `ask` becomes a denial, as today. `run_code` needs the approval queue; a host without one does
  not get the tool.
- `run_code` itself is allowed unless a `deny` or `ask` rule names `code:` explicitly. It has no power of its own, and
  a general rule such as `ask: ["*"]` still applies to each nested call.

### 5.6 Order and parallelism

Read-only built-ins (`fs`, `rag`, `webfetch`, `websearch`, `lsp`, `system`) run side by side, at most 8 at once.
Everything else (writes, shell, memory, every MCP tool) runs one at a time, in the order called. Writes in a `gather`
are therefore safe and simply not faster.

### 5.7 What comes back

One tool message, under the usual size cap:

1. the value of the last expression, as JSON when possible;
2. what the code printed;
3. one line per call: name, short arguments, `ok` or the reason. **Every failed or refused call is listed**, whatever
   the code did with it. Successful calls past 20 are counted instead;
4. text that hooks and language servers attached to calls, so the model still sees it.

Results passed to code are not cut to the message cap, only to 1 MB each and 16 MB per script, because the script has 64 MB of memory. That is the point of the feature. Each tool's
own limits still apply.

Secrets are redacted **before** a result reaches the code (F57). Otherwise code could encode a key and the filter on the
final message would miss it. A tool-output guard, once built, checks the final message.

**Arguments** of nested calls pass the same output guard as the arguments of direct calls (local guardrails, `check_tool_calls`).
That check sits in the agent node, which only sees the script, so the bridge runs it for each call.

### 5.8 Restart

After a crash the tool call runs again from the top. A nested call is found by its content: a hash of tool and
arguments plus a count for repeats, as in F46. A finished call returns its saved result. A call that was cut off
returns `ok: False` with today's "may be partial" text. It is not run again. Children started by `task()` (F46) are the
exception: they are found again and continue. Saved nested results stay until the thread's next round. Deleting them when
the script ends would be unsafe, because saving the script's own result can fail silently.

The clock and random numbers would make the second run build different arguments, and so repeat a write. Both work in
the runtime today (measured). They are fixed per tool call: the time is the call's start, and the seed comes from
its id. Both are saved in the journal. Task 1 confirms the runtime's own options can do this.

What remains: if a file changed between the runs, the code can take another branch. The calls it already made are still
not repeated.

### 5.9 Limits

| Limit | Value | Set by |
|---|---|---|
| Tool calls per script | `max_calls`, default 50, at most 200 | policy |
| Denials per script | 3 | constant |
| Running time, waiting excluded | 10 s | constant |
| Memory | 64 MB | constant |
| Code length | 32 KB | constant |
| Printed output | 100 KB, then cut | constant |

A script counts as one tool round for the round budgets. At the hard budget `run_code` stays in the
tool list and cannot be called, like every other tool (prompt caching R4): removing it would drop the cached prefix.
There is no limit on total time: each tool has its own, and `/stop` always works.

### 5.10 Children, hooks and the screen

- `run_code` belongs to each agent's own setting, not to the rights a parent hands down, because it adds no right. A
  subagent gets it when its own agent file enables it, and its code reaches only the child's tools. An untrusted
  project can lower `mode` and `max_calls` and turn `script` into `call`, never the reverse.
- `PreToolUse` and `PostToolUse` hooks fire for each nested call under the tool's real name, so a hook that blocks
  `run_shell` still blocks it. `PostToolBatch` sees `run_code` once.
- Guards that read history must see nested calls too, or the shipped shell loop guards never trip. Each `run_code` result
  carries its call records (tool, arguments, short result), and the guards read those as well as messages.
- F51 checks nested calls because it sits in the shared path.
- Nested calls are not messages, so they reach the screen as LangGraph `custom` stream events through the existing
  `on_event` path, and show indented under `run_code`. The code is shown collapsed. Nothing writes to stdout.

### 5.11 Configuration

```yaml
code:
  mode: off          # off | mixed | only
  approvals: call    # call | script
  max_calls: 50
```

The extra is `ziro[code]`. With the setting on and the extra missing, tools stay bound as today, also under `only`,
and one notice names the command to install it.

### 5.12 Relation to F46

F60 owns the runtime, the extra and the tool. F46 adds one more function, `task()`, to the same code, under its own
setting. With only F46 enabled, `run_code` exists and `task()` is all it can call. One tool to learn, one spike, one
restart rule.

## 6. Protects, and does not

| Protects | Does not |
|---|---|
| Files, network and environment from the code itself | Against what permitted tools do |
| ziro from loops and memory bombs | Against a flaw in a young runtime (separate worker process, pinned version) |
| Every deny rule, mode and hook, per call | Against text in a tool result steering later calls in the same script |

On the last row: no model turn sits between two calls, so the model cannot notice something odd halfway. Code also
does not obey instructions hidden in a result, as a model might. Tool rules and prompts still apply.

## 7. Tests and proof

- The existing tool-node tests pass unedited after the move (5.1).
- With `script`, one prompt covers a script's calls, and the four exceptions in 5.5 still ask.
- One table test runs each kind of refusal directly and from code and compares verdict and reason text. Prompt counts
  differ on purpose (5.5).
- Crash tests with the real journal; escape and loop tests with the real runtime.
- **Eval before any default changes:** the coding and research sets with `off`, `mixed` and `only`, on at least three
  models. Report success, billed tokens, model turns and time. The bar for proposing a new default for an agent:
  success does not drop and billed tokens fall by at least 15%. The owner decides.

Vendor figures are encouraging (Anthropic reports about 38% fewer billed input tokens on one 75-tool set), but their
models are trained for their own format. Ours must be measured. Anthropic also names the weak case: strictly
sequential work where each call depends on the model's reading of the last.

## 8. Decisions for the owner

| # | Decision | Recommended default |
|---|---|---|
| 1 | Optional, or the only way to act? | **Decided:** optional. A user switches it on per agent, as `mixed` or `only`. It becomes the normal way later, by a separate decision, once the eval supports it |
| 2 | Default in the first release | **Decided:** `off` for everyone, one line to turn on |
| 3 | Our own tool or the providers' feature? | Our own (approach A) |
| 4 | Approve each call, or the whole script? | **Decided:** configurable (5.5). Recommended default: `call` |
| 5 | Merge F46 into this tool? | Yes (5.12). F60 goes first |
| 6 | MCP tools from code | Yes, one at a time |
| 7 | Failures as values | Yes; the final message lists every failure |

## 9. Sources (checked 2026-12-25)

- https://platform.claude.com/docs/en/agents-and-tools/tool-use/programmatic-tool-calling
- https://developers.cloudflare.com/agents/tools/codemode/ and its durable runtime page (replay with recorded results)
- https://github.com/pydantic/monty

OpenAI's version was seen only through third-party articles.
