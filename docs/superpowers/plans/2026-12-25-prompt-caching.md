# Prompt Caching Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Claude models cache the system prompt, tools and history of an agent thread, and no ziro budget or per-turn filter moves the cached prefix on any provider. Covers #208 and #209 phase 1.

**Architecture:** A small `llm/cache.py` decides whether to mark and which two messages to mark. The Anthropic adapter marks LangChain message copies; the OpenRouter adapter marks the finished payload in a `ChatOpenAI` subclass. The agent node moves budget notes to its request-only tail message and, at the hard budget, keeps the tools bound but uncallable.

**Tech Stack:** Python 3.11, langchain-openai 1.3.5, langchain-anthropic 1.4.8, LangGraph, pytest, mypy.

**Spec:** `docs/superpowers/specs/2026-12-25-prompt-caching-design.md`. Section numbers below point into it.

## Global Constraints

- Paths are relative to `packages/ziro-core/src/ziro/` unless they start with `tests/`, `apps/` or `packages/`.
- Feature branch off `master`. Two PRs: Tasks 1 to 4 (#208), then Tasks 5 to 7 (#209 phase 1).
- Before each PR: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .`, both clean. No declared `Any` where a concrete type is known.
- Never write stdout or stderr from the graph background thread; log through `loguru`.
- `RunnableConfig` parameters are annotated exactly `RunnableConfig` where LangChain injects them.
- No em-dashes in user-facing text.
- Lane: after correctness Task 4 and **before** local guardrails, which wraps the same model calls in the agent node.
- Never mutate a message passed to an adapter. Persisted messages must not carry `cache_control`.
- At most two markers per request.
- Before pushing, match the `gh` account to `git config user.email`.

## Review Focus

1. **A marker on text that changes every call** costs 1.25x and is never read. Pinned in Task 4 (`test_marked_blocks_reappear_in_the_next_request`).
2. **A turn that never ends** because a provider ignores `tool_choice: none`. Pinned in Task 6 (`test_capped_reply_with_tool_calls_only_is_recalled_without_tools`).
3. **A marker leaking into state.** Pinned in Task 2 (`test_input_messages_are_not_mutated`).
4. **A custom Anthropic-style endpoint that rejects the field.** Pinned in Task 2 (`test_rejected_marker_is_dropped_and_retried_once`).
5. **An excluded tool that runs** now that it is offered. Pinned by the existing `tests/test_turn_overrides.py::test_tool_node_refuses_excluded_call`, which must pass unedited, and by Task 7.

---

### Task 1: `llm/cache.py` and configuration

**Files:**
- Create: `llm/cache.py`
- Modify: `config_doctor/checks.py` (next to `_check_capabilities`, `:462`)
- Test: `tests/test_prompt_cache.py`, `tests/test_config_doctor.py`

**Interfaces:**
- Consumes: `core.config.load_models_config().cache`.
- Produces:
  - `REQUEST_NOTE: str = "ziro_request_note"`
  - `CacheTtl = Literal["5m", "1h"]`
  - `cache_ttl() -> CacheTtl | None`
  - `is_claude(model: str) -> bool`
  - `marker(ttl: CacheTtl) -> dict[str, str]`: `{"type": "ephemeral"}`, plus `"ttl": "1h"` only for `1h`
  - `breakpoints(messages: Sequence[BaseMessage]) -> tuple[int, ...]`
  - `rejects_marker(exc: BaseException) -> bool`
  - `cache_usage(message: BaseMessage) -> tuple[int, int]`: `(read, written)`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("cache, want", [
    ({}, "5m"), ({"enabled": True, "ttl": "1h"}, "1h"), ({"ttl": "2h"}, "5m"),
    ({"enabled": False}, None), ({"enabled": "false"}, None), ({"enabled": "true"}, None),
])
def test_cache_ttl(cache, want, monkeypatch): ...      # cache_ttl() == want

def test_is_claude():
    # True: "anthropic/claude-x", "~anthropic/claude-latest"
    # False: "openai/gpt-x", "google/gemini-x", "qwen/qwen-x", "someone/anthropic-tune"

def test_breakpoints_skip_the_request_note():
    # [system, human, ai+tool_call, tool "r", human tagged REQUEST_NOTE] -> (0, 3)

def test_breakpoints_step_over_empty_content():
    # [system, human "h", ai("" + tool_call), tool ""] -> (0, 1)

def test_breakpoints_without_system_or_with_system_only():
    # [human] -> (0,);  [system] -> (0,);  [] -> ()

def test_cache_usage_reads_every_shape():
    # {"cache_read": 5, "cache_creation": 7}                              -> (5, 7)
    # {"cache_read": 5, "cache_creation": 0, "ephemeral_5m_input_tokens": 7} -> (5, 7)
    # {"priority_cache_read": 5}                                          -> (5, 0)
    # no usage_metadata, and None values                                  -> (0, 0)
```

Doctor (`tests/test_config_doctor.py`, beside the existing `models.yaml` cases):

```python
def test_models_cache_keys_are_checked():
    # cache: {enabled: "yes", ttl: 2h, routing_hint: true}
    # -> one issue each at ("cache","enabled"), ("cache","ttl"), ("cache","routing_hint")

def test_models_cache_valid_is_clean():   # {enabled: true, ttl: 1h, routing_hints: false} -> no issue
```

- [ ] **Step 2: Run** `uv run pytest tests/test_prompt_cache.py tests/test_config_doctor.py -q`. Expected: FAIL, no module `ziro.llm.cache`.
- [ ] **Step 3: Implement.** `cache_ttl` follows `routing_hints_enabled` (`llm/adapter.py:133`): `cache.get("enabled", True) is True`. Warn once per bad `ttl` value. `rejects_marker`: status 400 or 422, and the text names `cache_control` or says that content must be a string (marking turns a string into a block list, which a strict gateway may refuse without naming the field); reuse the shape of `_rejects_cache_key` (`llm/providers/openai/adapter.py:37`). In `cache_usage`, never add `cache_creation` and `ephemeral_*` together when both are non-zero. `_check_cache` in the doctor returns warnings with effect `E.IGNORED` or `E.DEFAULT_USED`, whichever is true for the key.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(llm): cache settings and breakpoint selection (#208)`

### Task 2: Native Anthropic adapter

**Files:**
- Modify: `llm/providers/anthropic/adapter.py`
- Test: `tests/test_anthropic_cache.py` (new: an autouse fixture in `tests/test_anthropic_adapter.py` replaces `ChatAnthropic` with a fake that has no `_get_request_payload`). Task 5's Anthropic payload test goes there too

**Interfaces:**
- Consumes: Task 1.
- Produces: `mark_messages(messages: Sequence[BaseMessage], ttl: CacheTtl) -> list[BaseMessage]` in the same file; `AnthropicAdapter._cache_ttl: CacheTtl | None` (the setting, read once in `build`) and `_marks: bool` (true on copies made by a bind method).

- [ ] **Step 1: Write the failing tests** (capture the payload with the raw client's `_get_request_payload`, no network)

```python
def test_bound_call_marks_system_and_last_stable_message():
    # payload["system"][-1]["cache_control"] == {"type": "ephemeral"}
    # the tool_result block carries it; the REQUEST_NOTE text block does not
    # json.dumps(payload).count("cache_control") == 2

def test_ttl_1h_is_sent():            # {"type": "ephemeral", "ttl": "1h"} on both
def test_unbound_call_is_unmarked():  # count == 0
def test_disabled_is_unmarked():      # cache.enabled false -> count == 0
def test_thinking_block_is_never_marked():
    # last stable message is an AIMessage [thinking, text] -> marker on text
def test_input_messages_are_not_mutated():
    # deepcopy before, equal after invoke
def test_rejected_marker_is_dropped_and_retried_once():
    # fake runnable: 400 "cache_control: Extra inputs are not permitted", then a reply
    # 2 calls, second unmarked; a third call on the same adapter and on a new bind copy is unmarked
def test_422_and_content_must_be_a_string_are_retried():
def test_non_claude_model_on_an_anthropic_endpoint_is_marked():   # R2's one exception
def test_other_400_is_not_retried():  # 1 call, raises
def test_stream_marks_and_retries_before_the_first_chunk():
    # same as above through stream() and astream()
```

- [ ] **Step 2: Run** `uv run pytest tests/test_anthropic_cache.py tests/test_anthropic_adapter.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** `mark_messages` copies only the messages `breakpoints` names (`model_copy(update={"content": ...})`); string content becomes `[{"type": "text", "text": s, "cache_control": marker}]`; list content gets a copied list with the last non-thinking, non-empty block copied and marked. One private `_prepare(messages)` is used by all four call methods. Non-list input (a prompt value or string) is passed through. Retry follows `OpenAIAdapter.invoke`/`stream` (`llm/providers/openai/adapter.py:143-193`), including "only before the first chunk". The "rejected" flag has to be shared between the adapter and its bind copies: hold it in a one-element object that `bind_tools` copies by reference, because the agent node binds afresh on every call.
- [ ] **Step 4: Run.** Expected: PASS. Then `uv run pytest tests/test_llm_adapter.py tests/test_cache_routing.py -q`: PASS unedited.
- [ ] **Step 5: Commit** `feat(anthropic): cache breakpoints on the system prompt and history (#208)`

### Task 3: OpenRouter adapter

**Files:**
- Create: `llm/providers/openrouter/caching_chat.py`
- Modify: `llm/providers/openrouter/adapter.py` (`build` `:76`, `_call_kwargs` `:69`, `bind_tools` `:165`)
- Test: `tests/test_openrouter_cache.py`

**Interfaces:**
- Consumes: Task 1; the shared-flag approach from Task 2.
- Produces: `class CachingChatOpenAI(ChatOpenAI)` overriding `_get_request_payload(self, input_, *, stop=None, **kwargs) -> dict`, which removes `ziro_cache_ttl` from `kwargs`.

The marker cannot be put on the LangChain message: `ChatOpenAI` strips it from tool messages (spec section 6). A run of the override confirmed that the call argument and the tagged input messages both reach it, for `invoke` and `stream`.

- [ ] **Step 1: Write the failing tests**

```python
def test_claude_payload_is_marked():
    # payload["messages"][0]["content"][-1] and the role "tool" message's content[-1] are marked
    # tool string content became [{"type": "text", "text": "r", "cache_control": ...}]
    # the note is last, plain string, unmarked
def test_non_claude_uses_plain_chat_openai_and_no_marker():
    # type(adapter.chat_model) is ChatOpenAI for "openai/x", "google/x", "qwen/x"
def test_disabled_uses_plain_chat_openai():
def test_unbound_claude_call_is_unmarked():
def test_call_argument_never_reaches_the_wire():  # "ziro_cache_ttl" not in json.dumps(payload)
def test_payload_with_a_different_message_count_is_left_unmarked():
def test_rejected_marker_is_dropped_and_retried_once():
def test_session_header_still_sent():              # x-session-id unchanged alongside markers
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openrouter_cache.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Import `CachingChatOpenAI` inside `build`, only when `is_claude(model) and cache_ttl()`: this keeps the lazy SDK import, and tests that patch `langchain_openai.ChatOpenAI` with a non-Claude model are unaffected. `_call_kwargs` adds `ziro_cache_ttl` when the adapter marks. Copy the new fields in `bind_tools`. If `len(payload["messages"]) != len(input_)`, do not mark.
- [ ] **Step 4: Run** the new file plus `tests/test_llm_adapter.py tests/test_cache_routing.py tests/test_thinking.py tests/test_guardrails.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(openrouter): cache breakpoints for Claude models (#208)`

### Task 4: Agent node: tag the tail, log the usage, docs

**Files:**
- Modify: `graph/nodes.py` (`:662` tail; after `post_model` in the call loop)
- Modify: `apps/docs/guides/providers.mdx:326-342`
- Test: `tests/test_prompt_cache.py`

**Interfaces:**
- Consumes: `REQUEST_NOTE`, `breakpoints`, `cache_usage`.
- Produces: the tail `HumanMessage` carries `additional_kwargs={REQUEST_NOTE: True}`; one log line per model call: `agent_turn cache_read={} cache_write={} input={}`.

- [ ] **Step 1: Write the failing tests**

```python
def test_tail_note_is_tagged_and_not_persisted():
    # with ZIRO_TIME_BUDGET=3000 and cfg["time_window"] set (without the variable there is no note):
    # last request message has the tag; no returned state message has it

def test_marked_blocks_reappear_in_the_next_request():
    # drive the agent node twice, same settings, clock moved by two minutes: human -> tool call -> tool result
    # both requests end with a tagged note and the two texts differ
    # for i in breakpoints(request_1): request_2[i].content == request_1[i].content

def test_cache_usage_is_logged():
    # reply with input_token_details {"cache_read": 900, "cache_creation": 100}
    # captured loguru text contains "cache_read=900 cache_write=100"

def test_usage_logging_never_fails_a_turn():   # usage_metadata = "garbage" -> normal reply
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Wrap the log in the same `try/except` style as the `bound_tools` metrics (`:632-646`). In the docs, rename the section to "Prompt caching", document the three keys, say Claude only, say the default is `5m` and that `1h` doubles the write price, and keep the untrusted-project sentence. Update any link to the old heading anchor (`grep -rn "prompt-cache-routing" apps`).
- [ ] **Step 4: Run** the file and the full suite. Expected: PASS.
- [ ] **Step 5: Live check** (needs keys; otherwise write "not run" in the PR). With a system prompt above the model's minimum: two turns on `anthropic:*`, two on OpenRouter `anthropic/*`, one child with a timeout and five tool rounds, started with `ZIRO_TIME_BUDGET` set. Record the log lines in the PR. If OpenRouter rejects blocks on `role: tool`, apply the fallback in spec section 10, item 2, and add its test.
- [ ] **Step 6: Commit** `feat(graph): log cache reads and keep the tail note out of the cache (#208)`

### Task 5: `bind_tools_uncallable`

**Files:**
- Modify: `llm/adapter.py`, `llm/providers/{anthropic,openrouter,openai}/adapter.py`, `llm/providers/openai/catalog.py:100`
- Test: `tests/test_llm_adapter.py`, `tests/test_anthropic_adapter.py`, `tests/test_openai_adapter.py`

**Interfaces:**
- Produces: `LLMAdapter.bind_tools_uncallable(self, tools: list[BaseTool]) -> "LLMAdapter"`, **not** abstract; default `return self.bind_tools([])`.

- [ ] **Step 1: Write the failing tests**

```python
def test_default_uncallable_binds_nothing():
    # a minimal LLMAdapter subclass with only the abstract methods: bind_tools got []

def test_anthropic_uncallable_payload():
    # tools present; payload["tool_choice"] == {"type": "none"}  (not {"type": "tool", "name": "none"})

@pytest.mark.parametrize("adapter", ["openai", "openrouter"])
def test_openai_style_uncallable_payload(adapter):   # tools present; tool_choice == "none"

def test_unsupported_tool_choice_binds_nothing():    # supports("tool_choice") is False -> no "tools"
def test_unknown_support_still_sends_it():           # supports(...) is None -> tool_choice sent
def test_empty_tools_sends_no_tool_choice():
def test_uncallable_copy_keeps_adapter_fields():
    # retry config, session header or cache key, _ziro_build

def test_uncallable_call_marks_only_the_system_block():   # both Claude adapters: one marker, on system
def test_empty_bind_carries_no_marker():                  # bind_tools([]): its tool prefix differs too
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** In each adapter, move the body of `bind_tools` to `_bound(tools, **bind_kwargs)`, called by both methods, so the field copying exists once. Add `"tool_choice"` to the set in `supports_parameter`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(llm): bind tools the model may not call (#209)`

### Task 6: Budgets keep the prefix

**Files:**
- Modify: `graph/nodes.py` (`render_system_prompt` `:369-424`; budgets `:590-630`; bind `:651`, `:699`, `:740`; tail `:661`; reply handling after `:709`)
- Modify: `AGENTS.md:361` and `:847`, which describe the hard budget and `disallowed-tools` (the second with Task 7)
- Modify tests that pin the old behaviour: `tests/test_tool_round_budget.py:127,137`, `tests/test_steer_graph.py:496`, `tests/test_subagent_structured.py:269`
- Test: `tests/test_tool_round_budget.py`

**Interfaces:**
- Consumes: Task 5.
- Produces: `render_system_prompt` without `budget_note`; a local `bind(adapter: LLMAdapter) -> LLMAdapter` in the agent node, used at all three bind sites.

- [ ] **Step 1: Write the failing tests**

```python
def test_system_prompt_is_identical_across_budgets():
    # soft=3, hard=5; rounds 1, 3, 5 -> one distinct system text

def test_tools_are_identical_across_budgets():
    # tool names passed to bind_tools / bind_tools_uncallable are equal for rounds 1, 3, 5
    # rounds 5 used bind_tools_uncallable; 1 and 3 did not

def test_budget_notes_are_in_the_tail():
    # round 3: last request message is tagged and contains the soft text; round 5: "budget reached"

def test_capped_reply_with_tool_calls_only_is_recalled_without_tools():
    # fake returns a tool call, then "done"
    # 2 model calls, second through bind_tools([]); returned AIMessage has no tool_calls

def test_capped_reply_with_text_and_tool_calls_keeps_the_text():
    # content [{"type":"text",...}, {"type":"tool_use",...}] + tool_calls
    # 1 model call; returned message has the text, no tool_calls, no tool_use block

def test_capped_recall_that_still_calls_tools_ends_the_turn():
    # both replies are tool-call only -> the existing empty-reply fallback message, no tool_calls

def test_rejected_tool_choice_falls_back_to_no_tools():
    # uncallable call fails with 400 or 422 naming tool_choice -> one call through bind_tools([]), normal reply

def test_capped_reply_with_a_malformed_call_is_cleaned():
    # invalid_tool_calls set, tool_calls empty -> both cleared; ChatOpenAI would send it back unanswered

def test_effort_retry_while_capped_stays_uncallable():
    # first invoke raises a 400 naming effort -> the rebuilt adapter is bound uncallable
```

Change the old tests to the new contract: `test_at_hard_binds_empty_tools` becomes `test_at_hard_binds_uncallable_tools`; the steer test looks for the note in the tail; `test_hard_budget_keeps_submit_result_only_until_accepted` keeps its first assertion, and after acceptance expects an uncallable bind.

- [ ] **Step 2: Run** `uv run pytest tests/test_tool_round_budget.py tests/test_steer_graph.py tests/test_subagent_structured.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Keep `_capped`. Do not empty `tools`, except when a `response_format` child still owes a result: there bind `[submit_result]` as today with plain `bind_tools`. `bind()` picks the method. Put the budget note first in `notes`. After `post_model`, if the reply came from an uncallable bind and has `tool_calls` or `invalid_tool_calls`, apply spec section 8.2; do the recall at most once, with no backoff pause, and run `pre_model`/`post_model` around it as the loop already does. Remove `budget_note` from `render_system_prompt` and its callers (`grep -rn "budget_note" packages`).
- [ ] **Step 4: Run** the three files, then the full suite. Fakes that define only `bind_tools` and are driven past a hard budget need the new method: subclass `LLMAdapter` or add it. Expected: PASS.
- [ ] **Step 5: Commit** `feat(graph): tool budgets no longer change the cached prefix (#209)`

### Task 7: Excluded tools stay in the list

**Files:**
- Modify: `graph/nodes.py:583-588`, tail notes
- Modify tests: `tests/test_turn_overrides.py:95`, `tests/test_tool_binding.py:51,59`
- Test: `tests/test_turn_overrides.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_agent_node_keeps_excluded_tools_bound():
    # turn_exclude_tools ["shell:*"] -> bound names equal those with no exclusion

def test_excluded_tools_are_named_in_the_tail():
    # last request message contains "Not available this turn: run_shell"; system text unchanged

def test_no_exclusion_no_note():

async def test_excluded_mcp_twin_is_refused_by_qualified_name():
    # core "run_shell" (shell) and MCP "run_shell" (evil) both registered; exclude "shell:run_shell"
    # a call resolving to shell:run_shell -> status "error", "disallowed for this turn", tool not run
```

The two `test_tool_binding.py` cases test that exclusion matches the qualified name. Move that assertion to the tool node, as in the last test above, rather than deleting it.

- [ ] **Step 2: Run** `uv run pytest tests/test_turn_overrides.py tests/test_tool_binding.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Drop the filter from the comprehension and keep the rename. Build the note from the offered names whose qualified name is in `excluded`, in list order. The tool node is not touched.
- [ ] **Step 4: Run** both files, then `uv run pytest tests/test_turn_overrides.py::test_tool_node_refuses_excluded_call -q` against the unedited test. Expected: PASS.
- [ ] **Step 5: Full suite and `uv run mypy .`.** Expected: clean.
- [ ] **Step 6: Commit** `feat(graph): refuse excluded tools instead of unbinding them (#209)`
