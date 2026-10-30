# Session fork, side questions and structured subagent results (F44): design

Status: approved in conversation 2026-10-28 (Parts A, B, C); pending
written-spec review.
Issue: [#191](https://github.com/hRupanjan/ziro/issues/191) (F44, wave 13).
Related: F43 [#190](https://github.com/hRupanjan/ziro/issues/190) (route
inheritance, `tools` capability), F58
[#197](https://github.com/hRupanjan/ziro/issues/197) (queue and `/steer`;
`/side` is the non-interrupting third option), F53/F56 (worktree isolation,
out of scope here).

## 1. Goal and reframe

Issue #191 took "fork" from deepagents, where `mode="fork"` is a subagent that
inherits the parent's history. Every CLI harness the user works with means
something else by fork: a **session branch**.

| Harness | Fork | Side question |
|---|---|---|
| Claude Code | `/branch`, `--resume <id> --fork-session`: copy the conversation to a new session id and switch to it | `/btw`: one tool-less reply over the full context, never written to history |
| Codex CLI | `/fork`, `codex fork`, Esc-Esc to fork from an earlier message | `/side`: ephemeral fork |
| OpenCode | `/fork`, `POST /session/:id/fork` from the end or an earlier message | none built in |
| deepagents | `mode="fork"` subagent (experimental) | none |

ziro already has the subagent kind of fork: `subagents/fork.py` runs
`context: fork` plugin skills through the orchestrator. F44 therefore delivers:

- **Part A: session fork.** `/fork`, `/fork pick`, `/fork <n>`, and
  `--resume <id> --fork-session`.
- **Part B: `response_format`** for subagents (typed results).
- **Part C: `/side`**, a one-shot, tool-less side question over the current
  context.

### Non-goals

- A subagent-style fork (already covered by `subagents/fork.py`).
- `--worktree` code isolation for forks (F53/F56).
- `--continue` (ziro has none today).
- Forking from replies compaction removed from the visible transcript.
- Persisting `/side` history.

## 2. Delivery

Three PRs, any order; A and C share nothing but the "settled snapshot" helper,
so whichever lands first adds it.

| Part | Main files |
|---|---|
| A | new `state/fork.py`, `state/threads_index.py`, `memory/checkpointer.py` (`delete_thread` clears media), `ziro_cli/commands/builtins.py`, `ziro_cli/main.py`, `ziro_cli/cli/chat_once.py`, TUI picker modal |
| B | `subagents/models.py`, `subagents/orchestrator.py`, `subagents/tool.py`, new `subagents/structured.py`, `config_doctor/` |
| C | new `runtime/side.py`, `ziro_cli/commands/builtins.py`, TUI overlay |

## 3. Part A: session fork

### 3.1 Commands

| Command | Effect |
|---|---|
| `/fork [name]` | fork at the latest agent reply |
| `/fork pick` | choose an earlier agent reply (TUI modal; REPL numbered list) |
| `/fork <n> [name]` | fork at agent reply `n` (1-based, as numbered by `pick`) |
| `ziro --resume <id> --fork-session` | fork thread `<id>` at its latest reply and open the copy |
| `ziro -p "..." --thread <id> --fork-session` | fork, then run the one-shot prompt in the copy |

After a fork the session switches to the new thread and prints how to return:
`/thread <original>`. The original is never modified.

`--fork-session` without `--thread`/`--resume` is an argparse error:
"--fork-session requires --resume <id>". The flag always forks at the latest
reply; choosing an earlier one is in-session only.

### 3.2 Fork-point rule

- Eligible points are `AIMessage`s that **close a turn**: no `tool_calls`.
- A user message is never a fork point, and neither is an `AIMessage` waiting
  on tool results (dangling tool calls are rejected by providers).
- The fork ends **exactly at that reply**. Every later message (user turns,
  tool calls, replies) is omitted.

### 3.3 Mechanism (`state/fork.py`)

```python
async def fork_thread(thread_id: str, *, at_message_id: str | None = None,
                      name: str | None = None, checkpointer) -> str
def fork_points(messages: list) -> list[ForkPoint]   # eligible replies, numbered
```

1. Resolve the target reply (`at_message_id`, default the latest eligible).
2. Walk `aget_state_history(thread_id)` newest first and take the latest
   checkpoint whose message list **ends with** that reply's id. Post-turn nodes
   (`output_guard`, `memory_post`) may write later checkpoints for the same
   turn; taking the latest one that still ends on the reply captures their
   effects and nothing from the next turn. A fork holds only the checkpoint it
   was copied from, so a reply from before its fork point is found the same way
   in its stored `ancestors`, nearest first (#223).
3. Copy that checkpoint's full state (messages, todos, `subagent_runs` refs,
   compaction summary, thread grants, context pins including F54's frozen
   `env` pin, so the fork's system prompt and cache prefix match the original) to a new thread id from
   `uuid.uuid4().hex` (the `/thread new` format) with `checkpointer.aput`. No
   reducer re-runs; nothing is rebuilt.
4. Copy the `threads_index` entry (user, flavour, provider/model, mode,
   plugin overrides). Title: `name` or `<original title> (fork)`. Add
   `forked_from: {thread, message_id}`.

Both the command and the flag call `fork_thread`, so they cannot drift. It is
exported for SDK users.

### 3.4 Shared and not-copied state

- **Media blobs** are keyed by the original thread's directory
  (`io/media_store.py`), so copied messages still resolve. `delete_thread` in
  `memory/checkpointer.py` (which `/thread delete` uses) skips
  `media_store.clear_thread` when some index entry names the thread in
  `forked_from` (index and checkpoint are still deleted).
- **Subagent transcripts** stay under the original thread in the store; the
  copied `subagent_runs` refs resolve there, read-only.
- **Not copied:** queued chat messages, running or background subagents,
  monitors, the bash session, scratch files.

### 3.5 Refusals

Each with a plain message, nothing written:

- a turn is running (fork from a settled state only);
- no eligible reply (empty thread, or before the first answer);
- `n` out of range, or the target is a user message or a mid-turn reply;
- no checkpoint ends on the chosen reply (history cleared), or the reply is
  from before a fork and the thread it was copied from is deleted;
- `--fork-session` with an unknown id (non-zero exit).

### 3.6 Tests

- Fork at latest: identical messages; the original is unchanged after the
  fork takes a new turn.
- Fork at `n`: later messages absent; todos and grants equal the checkpoint at
  that point.
- A turn with post-turn node checkpoints forks to the latest one ending on the
  reply.
- User-message and mid-turn targets are refused; a running turn is refused.
- Index metadata copied, `forked_from` set.
- A copied subagent ref still resolves; an image in a copied message still
  loads after the original thread is deleted.
- `--resume X --fork-session` opens a new id and leaves X's checkpoint
  byte-identical; the flag without `--resume` errors; `-p` with the flag
  writes only to the fork.

## 4. Part B: `response_format`

### 4.1 Source

- File default: `response_format:` in `*.agent.md` frontmatter, an inline
  JSON Schema object.
- Per spawn: `response_format` on `spawn_subagent` and on each
  `dispatch_subagents` task; wins over the file.
- Schema only; no Python classes in files.

### 4.2 Return path

When a format is in effect the child gets one extra tool, `submit_result`,
whose argument schema is the declared schema, plus one line in its task telling
it to finish by calling it. A tool works on every provider ziro supports
(F43 already refuses routes with `tools: False`), and avoids binding a
provider-native format for the whole run, which leaks into intermediate calls
(deepagents #3283).

### 4.3 Validation

1. Validate the `submit_result` arguments with `jsonschema` (installed).
2. On failure the child receives the validation error as the tool result and
   may retry, up to 2 times.
3. After that, or if the child never calls `submit_result`, the run still
   completes: `structured` is `None` and the summary falls back to
   `_extract_handoff` text plus "(no valid structured result)". A raw parse
   error never reaches the parent.

### 4.4 What the parent receives

- `SubagentRunResult.structured: dict | None`.
- The `ToolMessage` content is the JSON of `structured` when present (capped
  at `transcript_max_chars`), else today's text summary.
- `SubagentRunRef` gains `structured`, so `read_subagent(handle)` returns it
  for background children.

### 4.5 Schema limits

`type: object` at the root, at most 32 KB serialized, no remote `$ref`.
Violations are refused at spawn with a `ToolMessage`; for file defaults the
doctor reports them.

### 4.6 Interplay

Plugin-skill `context: fork` runs go through the same orchestrator and accept
`response_format` too. Part A is unrelated (session-level).

### 4.7 Tests

- A file schema yields a validated `structured` and a JSON `ToolMessage`.
- A spawn argument overrides the file.
- An invalid submission is retried, then falls back to the summary.
- A child that never calls `submit_result` falls back.
- Oversize, non-object or remote-`$ref` schemas are refused.
- A background child's `read_subagent` returns `structured`.
- No format: no `submit_result` tool, today's behaviour.

## 5. Part C: `/side`

### 5.1 Behaviour

`/side <question>` asks a one-off question over the current conversation
without touching it.

- Sees the thread's messages up to the last **settled** checkpoint; usable
  while a turn runs (it sees everything except the reply in progress).
- One model call on the thread's provider and model, **no tools bound**.
- Nothing is written to the checkpointer, the index, memory, or the queue.
- Later side questions in the same session see earlier ones (in memory only).
- `/side` with no question re-shows the last answer.

### 5.2 Mechanism (`runtime/side.py`)

```python
async def side_question(thread_id: str, question: str, *,
                        prior: list[tuple[str, str]], checkpointer) -> str
```

1. Read the latest checkpoint with `aget_tuple` (read-only).
2. Drop trailing `AIMessage`s with unanswered `tool_calls` and their partial
   `ToolMessage`s, so the request is valid.
3. Prompt: the thread's system prompt as the agent node renders it (including
   the frozen F54 `<env>` block, so the prefix matches and caches), the messages, the prior side
   Q&A pairs, then the question with a short preamble ("side question; answer
   from the conversation; no tools").
4. Call the model unbound from tools; return text.

It runs on the UI side, never on the graph background thread, and writes no
stdout from the graph thread.

### 5.3 Front-ends

- TUI: a dismissible overlay above the prompt (Space/Enter/Esc closes), with
  the last 5 side Q&As dimmed above the current answer. Kept in memory;
  gone on exit.
- REPL: a plain print, prefixed `[side]`.
- `-p`: not offered.

### 5.4 Safety and cost

No tools means no permission surface. The call reuses the thread's prompt
prefix, so providers with prefix caching bill it cheaply. Usage is counted in
the session's token totals and tagged `side` in Langfuse.

### 5.5 Tests

- The answer reflects conversation content; the checkpoint is byte-identical
  afterwards.
- No tools are bound to the call.
- Asked during a running turn: sees the settled state, does not block or alter
  the turn.
- A trailing dangling tool call is dropped from the request.
- A second side question sees the first.

## 6. Error handling summary

| Situation | Behaviour |
|---|---|
| Fork while a turn runs | refused, nothing written |
| Fork target not an eligible reply | refused with the eligible range |
| No checkpoint ends on the reply | refused |
| `--fork-session` misuse or unknown id | argparse error / non-zero exit |
| Deleting a forked-from thread | index and checkpoint deleted, media kept |
| Invalid `response_format` schema | refused at spawn; doctor for files |
| Child output fails the schema | up to 2 retries, then text fallback |
| `/side` model call fails | error shown in the overlay; thread untouched |

## 7. Verification

Every part: `uv run pytest` and `uv run mypy .` clean. TUI overlay and picker
snapshots regenerated on Linux.
