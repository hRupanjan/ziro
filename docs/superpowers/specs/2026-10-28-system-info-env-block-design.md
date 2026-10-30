# System info, `<env>` block and cache routing hints (F54): design

Status: approved in conversation 2026-10-28; pending written-spec review.
Issue: [#192](https://github.com/hRupanjan/ziro/issues/192) (F54, wave 13).
Related: [#208](https://github.com/hRupanjan/ziro/issues/208) (Claude models
are never prompt-cached: `cache_control` gap), F44
[#191](https://github.com/hRupanjan/ziro/issues/191) (forks copy the pin),
F53 [#202](https://github.com/hRupanjan/ziro/issues/202) (sandbox field),
F55 [#198](https://github.com/hRupanjan/ziro/issues/198) (scheduler reasons in
local time), F43 [#190](https://github.com/hRupanjan/ziro/issues/190)
(`models.yaml` loader).

## 1. Goal

The agent knows its host and today's date without a tool call, and can ask for
the rest (exact time, resources, shell) on demand. Do it without costing the
prompt cache: a chat that crosses midnight must not re-bill its whole history.

### Requirements

1. An `<env>` XML block in the system prompt, separate from the agent's own
   instructions (Claude Code `<env>`, Codex `<environment_context>`).
2. The system prompt stays **byte-identical for the life of a thread**.
3. A date or timezone change mid-thread reaches the model as a short note at
   the tail.
4. A read-only `system_info` tool for everything else.
5. Requests carry a stable cache-routing key per thread (OpenAI, OpenRouter).

### Non-goals

- Time of day in the prompt (changes every turn; use the tool).
- `cache_control` for Claude models (#208).
- Fixing the pre-existing tool-binding cache breakers (section 7; follow-up).

## 2. Why this placement (cache findings)

Provider caches are prefix caches: everything up to the first changed byte is
reused, everything after is re-billed. In ziro's request the system prompt is
first, so any change to it re-bills the whole conversation.

- **OpenAI** caches automatically from 1,024 tokens; a hit needs the whole
  rendered prefix identical (tools, instructions, history). Rewriting earlier
  turns breaks it. Retention is 30 minutes by default on GPT-5.6+ (refreshed by
  reads), about 30 minutes in practice on older models. Any conversation in the
  org may reuse a matching prefix if routed to the same machine; routing hashes
  the first tokens plus `prompt_cache_key`, and more than about 15 requests per
  minute on one prefix overflows to other machines.
- **OpenRouter** keeps a conversation on the same upstream provider for 10
  minutes after a cache hit. It identifies the conversation by hashing the
  **first system message plus the first non-system message**, unless
  `session_id` is sent. A changed system prompt can therefore move the next
  request to a different provider, losing the whole cache, not just the tail.
  Gemini guidance via OpenRouter: the system instruction is immutable; put
  dynamic content in a later message.
- **Claude Code** keeps `<env>` with today's date in the system prompt and, on
  rollover, appends "The date has changed. Today's date is now ...".

| Option | Cost of a date change mid-chat |
|---|---|
| Date in system prompt, re-rendered | whole prefix re-billed; OpenRouter may switch provider |
| Date only in `<ziro-context>` | tail only, but not in the system prompt |
| **`<env>` frozen per thread + tail note (chosen)** | about 20 tokens |

## 3. Part 1: the `<env>` block

### 3.1 Content

Appended at the very end of the system prompt in `graph/nodes.py` (after output
style, scoped skills and the budget note slot), so agent-specific text stays
above it:

```xml
<env>
Working directory: /home/dev/code/ziro
Platform: linux (Linux 7.0, x86_64)
Shell: bash
Today's date: 2026-10-28 (Wednesday)
Timezone: Asia/Kolkata (UTC+05:30)
</env>
```

- Timezone: offset from `datetime.now().astimezone()`; IANA name from `TZ` or
  the `/etc/localtime` link, else the abbreviation. `shortcut:` Windows shows
  offset and abbreviation only; add `tzlocal` if IANA names are needed there.
- Shell: the resolved `shell_policy` interpreter (`bash` or host shell name);
  `unavailable` if resolution fails. Never raises.
- Values pass through `escape_context` so host strings cannot forge tags.
- Subagents get the block too (no depth skip).

### 3.2 Pinning

An `EnvProvider` (`key="env"`, in `context/providers.py`) computes the live
snapshot each turn; the version hashes every line above.

- **First turn of a thread:** the context node stores the snapshot as the
  frozen pin `state["context"]["env"]`. The agent node renders `<env>` from
  this pin, never from the live clock.
- **The `env` pin is never rendered into a `<ziro-context>` message;** it
  belongs to the system prompt.
- **Later turns:** if the live version differs from the last one announced
  (`state["context"]["env@tail"]`, falling back to the frozen pin), the node
  emits a change note through the existing changes path and updates
  `env@tail` only:

  ```
  <ziro-context>
  ## Environment (changed)
  The date has changed. Today's date is now 2026-10-29 (Thursday).
  </ziro-context>
  ```

  The note names only what changed (date, timezone, working directory,
  shell). Each version is announced once.

### 3.3 When the pin is refreshed

Only when the cache is already gone:

- **Compaction** sets `context_reset`; the context node re-pins `env` from the
  live snapshot and drops `env@tail`. Compaction rewrote history, so the
  prefix was invalid anyway.
- **Session fork (F44)** copies both pins, so the fork keeps the original's
  system prompt and prefix.
- **Resume later** keeps the pin and adds a tail note; the provider cache has
  expired by then, so nothing extra is lost.

## 4. Part 2: `system_info` tool

`tools/system_info.py`, namespace `system`, read-only.

```python
system_info(sections: list[str] | None = None) -> str   # JSON
```

| Section | Fields | Source |
|---|---|---|
| `datetime` | local ISO, UTC ISO, tz name, UTC offset, epoch | stdlib |
| `os` | family, release, version | `platform` |
| `arch` | machine | `platform.machine()` |
| `python` | version, implementation | `sys` |
| `shell` | interpreter mode, resolved path | `shell_policy` + `_resolve_bash`; errors give `"unavailable"` |
| `workspace` | root, scratch dir | config, `fs/scratch.py` |
| `sandbox` | `"none"` until F53 | placeholder, documented |
| `resources` | CPU count, memory total/available | `psutil` (already a dependency) |
| `locale` | language, encoding | `locale` |
| `identity` | hostname, username | only with `include_identity: true` |

- Never includes environment variables.
- Output passes through the existing tool text cap.
- Unknown `sections` entries are reported in an `unknown_sections` list, not
  an error.
- `system` joins `_TRUSTED_LOCAL_NS`; the tool is registered unconditionally in
  `build_local_registry` and added to every bundled agent's `core_tools`; no
  permission prompt (read-only, like `fs:read_file`).
- Optional `system_info_policy.yaml`: `enabled: true`,
  `include_identity: false`, loaded like the other `*_policy.yaml` files.
  `enabled: false` unregisters the tool; the `<env>` block stays.

## 5. Part 3: cache routing hints

| Adapter | Hint | Mechanism |
|---|---|---|
| OpenAI (`llm/providers/openai/adapter.py`) | `prompt_cache_key=<key>` | per-call kwarg (supported by `ChatOpenAI`) |
| OpenRouter (`llm/providers/openrouter/adapter.py`) | `x-session-id: <key>` | port the OpenAI adapter's per-request header templates (`split_session_headers` / `session_headers` in `llm/adapter.py`); the OpenRouter adapter has none today |

- **Key:** the thread id, sent as a namespaced sha256 (ids can name the local
  user or agent); a forked thread uses the root of its `forked_from`
  chain (a fork of a fork resolves to the first thread), so it routes with the
  original; a subagent uses its own run thread, so
  concurrent children do not crowd one key past the overflow threshold.
- Calls outside a turn (titles, compaction summaries) use the adapter's
  existing stable fallback id.
- A user-configured `x-session-id` header on a custom provider wins.
- **Opt-out:** `models.yaml` `cache: {routing_hints: false}` (F43 phase 1
  loader; the `cache` key is shared with #208). Until that lands, on by
  default with no opt-out.

## 6. Error handling

| Situation | Behaviour |
|---|---|
| Timezone or shell lookup fails | field shows `unknown` / `unavailable`; turn proceeds |
| `psutil` call fails | `resources` field omitted with an `error` note |
| Pin missing on an old thread (pre-F54 checkpoint) | pinned on its next turn; one-time system prompt change |
| Provider rejects `prompt_cache_key` (OpenAI-compatible gateway) | dropped for that adapter after the first rejection, logged once |

## 7. Pre-existing cache breakers (findings, out of scope)

The per-turn tool list is `core_tools + meta_tools + active` deferred tools
(`graph/nodes.py` `agent_node`). OpenAI's guide lists any change to tool names,
descriptions, schemas or **ordering** as breaking reuse, and tool definitions
precede the instructions in the cached prefix; Anthropic's order is tools,
system, messages. So each of these re-bills the whole conversation today:

1. `load_tools` appends to `active_tools`: every load changes the tools array.
2. LRU eviction past `max_active` and `unload_tools` remove or reorder tools.
3. The soft tool-round budget appends `_SOFT_BUDGET_NUDGE` to the **system
   prompt** mid-turn; the hard budget binds `tools=[]`.
4. `turn_exclude_tools` (D87) filters tools per turn.
5. A per-spawn or per-turn `reasoning_effort` change (OpenAI lists it).

What the providers recommend instead:

- **OpenAI:** keep definitions stable and restrict what is callable with
  `allowed_tools` or `tool_choice: "none"` rather than removing tools; for
  deferral, `tool_search` with `defer_loading: true`, where "discovered tools
  are appended at the end of context, preserving earlier reusable content"; or
  a developer `additional_tools` input item. All three are **Responses API**
  features; ziro's OpenAI and OpenRouter adapters use Chat Completions
  (`ChatOpenAI` without `use_responses_api`).
- **Anthropic:** tool search with `defer_loading`, where loaded tools enter as
  references without invalidating the cached tools block.

Cheap fixes that need no new API: move the soft-budget note from the system
prompt to a tail context note; in the hard-budget case keep the tools and send
`tool_choice: "none"`. The deferral fix (provider-native tool search) is a
larger adapter change and gets its own issue.

## 8. Testing

**Part 1**
- First turn: system prompt ends with `<env>` holding today's date and tz.
- Two turns the same day: system prompt byte-identical; no env note.
- Mocked date change: system prompt unchanged; one tail note with the new
  date; a third turn emits no second note.
- Mocked tz change: one tail note naming the tz.
- Compaction: pin refreshed to the live date; `env@tail` dropped.
- Fork copies both pins.
- A subagent's system prompt has the block.
- A host string containing `</env>` or `<ziro-context` is escaped.

**Part 2**
- Every documented key on Linux, macOS and Windows CI; `sections` filters;
  unknown sections listed.
- Identity absent by default, present when opted in.
- Missing bash gives `shell: "unavailable"`, no exception.
- A sentinel env var never appears in the output.

**Part 3**
- OpenAI request carries `prompt_cache_key` equal to the hashed thread id; a fork's
  equals its origin; a subagent's equals its run thread.
- OpenRouter request carries `x-session-id`; a user-configured header wins.
- `cache.routing_hints: false` sends neither; a fork of a fork keys on the root.

Every part: `uv run pytest` and `uv run mypy .` clean.
