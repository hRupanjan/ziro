# Prompt caching: Claude breakpoints, and a prefix that stays still

Status: draft for approval (2026-12-25).
Issues: #208 (send `cache_control` for Claude), #209 (tool-list and budget changes
invalidate the prefix; phase 1 here, phase 2 is a later stage, section 9).
Follows: F43 (`models.yaml`), F54 (frozen `<env>`, routing hints).
Code paths are relative to `packages/ziro-core/src/ziro/` unless they start with
`tests/`, `apps/` or `packages/`.

## 1. Goal

A long agent thread pays the full input price for its system prompt, tool schemas
and history once, not on every model call. Two changes are needed:

1. Claude caches nothing unless the request marks breakpoints. ziro marks none.
2. ziro changes the front of its own request mid-turn (budgets, per-turn tool
   filters), which throws away the cache on every provider.

## 2. Requirements

- R1. An agent call to a Claude model, native or through OpenRouter, marks at most
  two breakpoints: the last system block and the last message that will still be
  there, unchanged, on the next call. A call at the hard budget marks only the
  system block (8.2).
- R2. A request to any other model carries no `cache_control`. The one exception is
  a custom endpoint with `style: anthropic`: its model names say nothing reliable,
  so the marker is sent, and dropped if it is refused.
- R3. `cache.enabled: false` in `models.yaml` sends none. `cache.ttl` is `5m`
  (default) or `1h`.
- R4. Reaching the soft or hard tool-round budget leaves the system prompt
  byte-identical and the tool list unchanged. The hard budget still ends the turn.
- R5. `turn_exclude_tools` no longer changes the tool list. An excluded call is
  still refused.
- R6. Cache reads and writes are visible per model call in the log.
- R7. Third-party `LLMAdapter` subclasses keep working with no change.
- R8. A provider that rejects the marker costs one extra request, not the turn.

## 3. Non-goals

- Provider-native tool search (section 9).
- Caching the auxiliary one-shot calls (summary, reflection, titles). They never
  repeat a prefix, so a marker only adds the write premium.
- Keeping history cached across `load_tools`. Impossible without section 9.
- Changing `max_active` or the eviction order. Measure first (R6).
- Fixing `/side`. See section 8.
- A cost figure in the UI.

## 4. What would make this a failure

- Paying more than today: writes at 1.25x that nothing reads. The likely cause is a
  breakpoint on text that differs on every call.
- A turn that does not terminate because the hard budget now offers tools.
- A marker written into a persisted message, so checkpoints change shape and a
  later switch to another provider sends it there.
- An excluded tool that runs.
- A working custom Anthropic-style endpoint that starts returning 400s.

## 5. What exists today

| Fact | Where |
|---|---|
| No `cache_control` anywhere in `packages/` | grep, 2026-12-25 |
| `models.yaml` `cache:` is merged per key and passed through raw; an untrusted project's is ignored | `core/config.py:182-194` |
| Only `routing_hints` is read; anything but a real `true` is off | `llm/adapter.py:133` |
| OpenRouter sends `x-session-id`, OpenAI `prompt_cache_key` with drop-on-rejection | `llm/providers/openrouter/adapter.py:69`, `llm/providers/openai/adapter.py:71-90` |
| The doctor accepts the `cache` key but checks nothing inside it | `config_doctor/checks.py:459` |
| The tool list is core, then meta, then active tools in load order: stable | `graph/nodes.py:77` |
| Budget notes go into the system prompt; hard budget sets `tools = []` | `graph/nodes.py:595-609`, `:423` |
| Excluded tools are filtered from the bound list | `graph/nodes.py:585-588` |
| The tool node refuses an excluded call before the permission gate | `graph/nodes.py:1347`, `:1498` |
| Repeat and time notes already ride in a request-only tail message | `graph/nodes.py:661-662` |
| Nothing sends `tool_choice` | grep, 2026-12-25 |

The last-but-one row decides the design. `time_left_note`
(`graph/time_budget.py:54`) is present on **every** call of a run with a time
budget, children included (it needs `ZIRO_TIME_BUDGET`). Its text differs each time. An
"automatic" breakpoint sits on the last block of the request, which is that note.
The next request does not contain it, so its cache entry can never be read.

### Corrections to the issues

- #208 proposes top-level `cache_control` on OpenRouter. That is the automatic
  mode, so for children and time-budgeted runs it caches the system prompt at best.
- #208 proposes "or the catalog shows a cache-read price" as a gate. In the public
  catalog 356 of 489 models have one, including models that cache on their own. The
  gate has to be the vendor prefix.
- #208 puts the marker on "the last message". It must be the last message before
  the tail note.
- #209 phase 1 says a thread that loads a tool mid-turn "still reports cache-read
  tokens". Only the part before the new tool can hit, which is other tool schemas.
  System and history are billed again. This spec does not claim otherwise.
- #209 asks for a stable load order. It is stable already. Eviction drops the
  oldest tool, which is at the front of the deferred part, and so moves the rest.
  That is inherent in LRU, and is left until measured.
- #209 item 5: an effort change on Claude invalidates the messages part, and on
  some models more. It is a user action and rare, so nothing is done.

## 6. Provider facts used

Read on 2026-12-25; sources at the end.

- **Anthropic.** Order is tools, system, messages. A cache entry is written only at
  a breakpoint, at most four. A read looks back up to 20 positions from a
  breakpoint, where a run of tool calls or results counts once. Changing a tool
  definition invalidates everything. Changing `tool_choice` invalidates messages
  only. A write costs 1.25x (5m) or 2x (1h); a read costs 0.1x or less. A read
  refreshes the entry. Prompts below a per-model minimum (512 to 4096 tokens) are
  silently not cached. The top-level form returns 400 on the older Bedrock
  endpoint; the block form works everywhere.
- **OpenRouter.** Accepts `cache_control` on content blocks for every
  Anthropic-compatible upstream. `ttl: 1h` is documented for Anthropic, Bedrock and
  Vertex, not Azure. Reports
  `prompt_tokens_details.cached_tokens` and `cache_write_tokens`. Its schema allows
  content blocks on `role: tool`; an older overview page shows a string only.
- **OpenAI, DeepSeek, Grok, Gemini 2.5+.** Automatic. OpenAI advises stable tools
  plus `tool_choice: "none"` over removing tools.
- **LangChain, checked locally** (langchain-openai 1.3.5, langchain-anthropic
  1.4.8). `ChatAnthropic` keeps a marker on a system block and moves one from a
  `ToolMessage` text block onto the `tool_result`. `ChatOpenAI` keeps it on the
  system block but **strips it from tool messages**, and in an agent loop the last
  stable message is nearly always one. `ChatAnthropic.bind_tools(tool_choice="none")`
  turns into "call the tool named none"; it needs `{"type": "none"}`.
- **Usage.** Both classes report `usage_metadata["input_token_details"]` with
  `cache_read` and `cache_creation`. Service tiers prefix the keys (`priority_`,
  `flex_`). `ChatAnthropic` reports `ephemeral_5m_input_tokens` and
  `ephemeral_1h_input_tokens` and zeroes `cache_creation` when those are present.

## 7. Approaches

| | Approach | For | Against |
|---|---|---|---|
| A | Top-level `cache_control` everywhere | One field per adapter | Lands on the tail note; 400 on older Bedrock |
| B | **Explicit breakpoints on the last system block and the last stable message (picked)** | Works with the tail note; the system entry survives compaction of history | OpenRouter needs a small `ChatOpenAI` subclass |
| C | LangChain's `AnthropicPromptCachingMiddleware` | Maintained upstream | Needs `create_agent`; ziro has its own graph. Does not cover OpenRouter or know the tail note |
| D | Drop the tail note, then use A | Simple | Removes the time budget feature |

## 8. Design

### 8.1 Marking

New module `llm/cache.py`:

- `cache_ttl() -> Literal["5m", "1h"] | None`: reads `cache.enabled` and
  `cache.ttl`. `None` means off. Anything but a real `true` is off, as for
  `routing_hints`. An unknown `ttl` logs one warning and reads as `5m`.
- `is_claude(model) -> bool`: OpenRouter ids starting `anthropic/` or
  `~anthropic/`.
- `REQUEST_NOTE = "ziro_request_note"`: an `additional_kwargs` tag on the tail
  message. Neither LangChain class sends it (checked for `ChatOpenAI`).
- `breakpoints(messages) -> tuple[int, ...]`: the last leading system message, and
  the last message without the tag that has non-empty content. An empty text block
  cannot carry a marker, so an empty tool result is stepped over.

Marking happens in the adapter, on copies, at request time. It applies only to an
adapter returned by a bind method: the agent node is the only caller that binds
tools and the only one that repeats a prefix.

- **Anthropic adapter:** copies the two messages and marks the last eligible
  content block. String content becomes one text block. Thinking blocks are
  skipped, because they cannot carry a marker.
- **OpenRouter adapter:** for Claude models with caching on, `build` constructs
  `CachingChatOpenAI`, a subclass that overrides `_get_request_payload` and marks
  the finished payload by index. Payload messages map one to one to input messages
  (checked). The adapter passes the TTL as a call argument, which the override
  removes before calling the parent. This was run locally for `invoke` and `stream`.

**Rejection.** If a marked request fails with a 400 or 422 whose text names
`cache_control`, or says that content must be a string, the
adapter drops the marker, retries once, and stays unmarked for its lifetime and for
copies made from it. This is the pattern `OpenAIAdapter._drop_cache_key` uses. It
covers custom `style: anthropic` endpoints.

**Tools have no breakpoint of their own.** The system breakpoint covers them. A
third marker would help only when the system prompt changes and the tools do not.
`<env>` is frozen per thread (F54), so that is rare.

### 8.2 Budgets

- `render_system_prompt` loses `budget_note`. Both nudges join the tail notes.
- The hard budget calls `bind_tools_uncallable(tools)`, a new non-abstract method on
  `LLMAdapter`: "the same tools, but the model may not call one". The default
  returns `self.bind_tools([])`, which is today's behaviour, so third-party
  adapters are unaffected. Built-in adapters bind the tools with `tool_choice`
  none, unless `supports("tool_choice")` is `False`, and then use the default.
- `OpenAI` native: its catalog says `False` for every parameter it does not list, so
  `tool_choice` is added there (`llm/providers/openai/catalog.py`). That set also
  covers every custom OpenAI-style gateway, and some refuse the field. So if an
  uncallable call fails with a 400 or 422 naming `tool_choice`, the agent node calls
  once with `bind_tools([])`, and the turn ends normally as it does today.
- An uncallable call marks only the system block. The changed `tool_choice` misses
  the cached history, and the next turn goes back to the old value, so a marker on
  the last message would pay for a write that nobody reads.

**Termination.** `tool_choice: none` is a request, and a provider behind a gateway
may ignore it. If a capped reply contains tool calls, malformed ones
(`invalid_tool_calls`) included:

- with visible text: keep the text and remove the tool calls, including `tool_use`
  content blocks;
- without: call again once with `bind_tools([])`.

So the guarantee never rests on the provider.

**A capped child that still owes `submit_result`** keeps today's binding of that one
tool (`graph/nodes.py:611-630`). It happens at most once per child, at its end.

On Claude, changing `tool_choice` still invalidates the messages part. The system
and tool schemas survive, which today they do not.

### 8.3 Excluded tools

The filter at `graph/nodes.py:585-588` is removed. The tool node's refusal stays the
one enforcement point. The model now sees tools it may not use this turn, and can
waste a round on one, so a tail note names them: "Not available this turn: ...".

This changes no permission. The refusal runs before the permission gate and is
matched on the qualified name, as now.

### 8.4 Visibility

`llm/cache.py: cache_usage(message) -> tuple[int, int]` returns read and written
tokens, including the prefixed and `ephemeral_*` keys. The agent node logs, after
each reply: `agent_turn cache_read={} cache_write={} input={}`. The Langfuse handler
already receives `usage_metadata`; whether its UI prices the cache keys was not
verified.

The turn usage line is unchanged (owner decision 5).

### 8.5 Configuration

```yaml
# models.yaml
cache:
  enabled: true        # Claude cache breakpoints
  ttl: 5m              # 5m | 1h
  routing_hints: true  # F54
```

The doctor reports an unknown key under `cache`, a non-boolean `enabled` or
`routing_hints`, and a bad `ttl`. The docs section "Prompt cache routing" in
`apps/docs/guides/providers.mdx` becomes "Prompt caching".

### 8.6 Findings left alone

- `/side` (`runtime/side.py:50-76`) sends the same system prompt and history with
  **no tools**. Tools come first in the prefix, so it cannot hit the turn's cache
  when the turn has tools, contrary to the docstring at `graph/nodes.py:377`.
  `bind_tools_uncallable` would make the fix short, but it needs the turn's tool list.
- The system prompt lists tool namespaces, so an MCP server connecting mid-thread
  changes it.

## 9. Later stage: provider-native tool search (#209 phase 2)

Not in the plan. It is the only way to load a tool and keep history cached.

- OpenAI: Responses API path with `tool_search` and `defer_loading`.
- Anthropic: tool search with `defer_loading`; loaded tools arrive as references.
- OpenRouter: pass through where the upstream supports it.
- Gate: a `native_tool_search` field on `ModelCapabilities` (F43).
  `load_tools`/`search_tools` stay as the fallback.

Start it when the 8.4 log shows that `load_tools` is a real share of uncached input.
It needs its own spec: it changes the OpenAI adapter's API, and the tool node's
"is this tool active" check.

## 10. Testing

Offline, on built payloads and fakes:

- Claude on both adapters: exactly two markers, on the right blocks, with a tail
  note, without one, with an empty tool result, with a thinking block.
- Other models, auxiliary calls, `enabled: false`, `enabled: "false"`: none.
- Input messages are unchanged after a call.
- Two consecutive agent calls with a time budget: every marked block of the first
  request appears, at the same index, in the second.
- Budgets: system text and tool names identical below, at and above each budget.
- A provider that ignores `tool_choice: none` still ends the turn.
- A 400 naming `cache_control` retries once unmarked. Another 400 does not.

Live acceptance needs keys and is run by hand:

1. Two turns on `anthropic:*` and on OpenRouter `anthropic/*`: cache read above
   zero on turn 2.
2. OpenRouter accepts a marker on `role: tool` content. **This is the one open
   technical question.** If it does not, the subclass sends the top-level field when
   the request has no tail note, and otherwise marks the last stable user or
   assistant message that has text. History then caches less well in long child runs.
3. With `ZIRO_TIME_BUDGET` set, a child with a timeout and at least five tool rounds: cache reads grow per call.

## 11. Decisions for the owner

| # | Decision | Recommended default |
|---|---|---|
| 1 | On by default? | Yes, `5m`. A second call within five minutes pays back the write; every agent turn with a tool call makes one |
| 2 | Explicit breakpoints rather than the issue's top-level field on OpenRouter? | Yes (section 5) |
| 3 | Which models get markers? | Claude, and whatever a `style: anthropic` endpoint serves (R2). Qwen needs them too, but only some of its endpoints do; add on request |
| 4 | Let the model see tools excluded for the turn? | Yes, with the tail note. The alternative rebills the thread twice per `#` run |
| 5 | Show cache reads in the turn usage line? | Not yet. Log first; the line is covered by Linux-only snapshots |
| 6 | Fix `/side`'s prefix here? | No, separate issue |
| 7 | Start native tool search now? | No, after measurement |

## Sources

- https://platform.claude.com/docs/en/build-with-claude/prompt-caching (the end of
  the page was not read)
- https://openrouter.ai/docs/features/prompt-caching and
  https://openrouter.ai/openapi.json
- https://openrouter.ai/api/v1/models
- https://developers.openai.com/api/docs/guides/prompt-caching (as cited by #209)
