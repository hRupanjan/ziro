# F44 Session Fork, `/side` and Structured Subagent Results Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship F44 as three stacked PRs: (A) session fork (`/fork`, `/fork pick`, `/fork <n>`, `--resume <id> --fork-session`), (B) subagent `response_format` via a `submit_result` tool, (C) `/side`, a tool-less one-shot side question over the settled conversation.

**Architecture:** A copies one settled LangGraph checkpoint to a new thread id with `checkpointer.aput` and copies the `threads.json` entry; no reducer re-runs. B rides the schema on the child's `configurable["response_format"]`, binds a `submit_result` tool in the agent node and answers it in the dynamic tool node (jsonschema, 2 retries); the orchestrator reads the accepted submission from the child messages. C reads the latest checkpoint read-only, drops a dangling tool-call tail, renders the exact system prompt and model input the agent node would send, and makes one unbound model call.

**Tech Stack:** Python 3, LangGraph checkpointers (`MemorySaver` in tests, `AsyncSqliteSaver`/`AsyncPostgresSaver` live), langchain-core tools, `jsonschema` (Draft 2020-12), Textual (TUI), argparse, pytest + pytest-textual-snapshot, hermetic PTY e2e.

**Spec:** `docs/superpowers/specs/2026-10-28-session-fork-side-structured-results-design.md` (approved, authoritative). Prerequisites already merged before PR A starts: F43 (`docs/superpowers/specs/2026-10-28-subagent-routes-design.md`: routes, `ModelCapabilities.tools` in `ziro/llm/capabilities.py`, refuses `tools: False` routes) and F54 (`docs/superpowers/specs/2026-10-28-system-info-env-block-design.md`: frozen pin `state["context"]["env"]`, `<env>` block appended by `agent_node` in `ziro/graph/nodes.py`). This plan references their interfaces and does not re-plan them.

Path convention (from `AGENTS.md`): `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`; `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests are flat files in `tests/`.

## Global Constraints

- Read `AGENTS.md` (Gotchas section) before Task A1.
- No em-dashes in any user-facing string (refusals, notices, help text, modal text, tool descriptions).
- Never write stdout/stderr from the graph background thread. Any coroutine passed to the TUI's `self._submit(...)` runs on the graph loop and must not print or touch widgets.
- `RunnableConfig` injects only when annotated exactly `RunnableConfig` (never `RunnableConfig | None`).
- Provider and model resolve as one pair: a fork copies `provider` and `model` together from the index entry; never set one without the other.
- A subagent evaluates its own F06 policy. `submit_result` is the only tool that skips the F06 gate (it has no side effect); do not route any other tool around the gate.
- `ziro-core` never imports `ziro_cli`.
- Keep `uv run mypy .` green; no declared `Any` (use `object`, `Mapping[str, object]`, concrete types).
- UI snapshots are Linux-only: regenerate with `uv run pytest tests/test_tui_snapshots.py --snapshot-update` on Linux/WSL only.
- Fork thread ids are `uuid.uuid4().hex` (the `/thread new` format, `ziro_cli/commands/session.py::_new_thread_id`).
- Fork title: `name` or `<original title> (fork)`; index adds `forked_from: {thread, message_id}` (plus `root`, see Decisions).
- `--fork-session` without `--thread`/`--resume`: argparse error text exactly `--fork-session requires --resume <id>`.
- `response_format` limits: root `type: object`, at most 32 KB serialized (`len(json.dumps(schema).encode()) <= 32 * 1024`), no remote `$ref`. Up to 2 retries after an invalid submission. Fallback summary suffix exactly `(no valid structured result)`.
- `/side`: overlay closes on Space, Enter or Esc; shows the last 5 earlier side Q&As dimmed; REPL output prefixed `[side]`; not offered in `-p` (`interactive_only=True`).
- Test command shape: `uv run pytest tests/<file>::<name> -q`; type check `uv run mypy .`.
- Commit after every task with a conventional message; end each message with the attribution line the runbook gives.

## Review Focus

1. **Forking at an earlier reply after a later turn ran.** The next turn's first checkpoint (`metadata["source"] == "input"`) still ends on the earlier reply, with the next user message pending in `__start__`. Picking it would replay that message on the fork. Expected: the fork holds nothing from the next turn. Pinned by Task A3 `test_fork_skips_next_turn_input_checkpoint`.
2. **`/side` while a TUI turn streams.** The side worker must not cancel the exclusive turn worker, must not block it, and an overlay closed before the answer arrives must not crash. Expected: the turn finishes normally; the answer is still kept in side history. Pinned by Task C4 `test_tui_side_does_not_cancel_running_turn` and `test_side_answer_after_dismiss_is_kept`.
3. **Deleting the original after a fork of a fork whose middle fork was deleted.** The grandchild's messages still reference the original's media directory. Expected: media kept. Pinned by Task A4 `test_media_kept_for_fork_of_deleted_fork`.
4. **A child calls `submit_result` several times, or alongside other tools in one round.** Expected: failures in the same round count toward the retry cap; the last accepted submission wins. Pinned by Task B1 `test_accepted_result_last_success_wins` and Task B2 `test_failures_counted_within_one_round`.
5. **Model text containing Rich markup brackets** (`[bold]`, `[/x]`) in a side answer or a fork preview. Expected: printed literally, no markup error. Pinned by Task C3 `test_repl_side_prints_brackets_literally` and Task A6 `test_fork_picker_renders_brackets_literally`.

## Decisions made where the spec is open

1. **Running-turn refusal lives in the front-ends.** `fork_thread` cannot see a live turn. The TUI refuses `/fork` when `self._busy or self._turn_scheduled`; the REPL dispatches commands only between turns (`ziro_cli/main.py` loop), so it never sees one. `fork` and `side` join `SAFE_WHILE_BUSY_COMMANDS`, otherwise the TUI would queue them instead of refusing (`/fork`) or answering now (`/side`).
2. **Checkpoint walk uses `checkpointer.alist`**, not `aget_state_history` (a compiled-graph method; `fork_thread` only gets a checkpointer). Newest first, skip `metadata["source"] == "input"`, take the first whose `channel_values["messages"][-1].id` equals the reply id.
3. **Copied checkpoint** is a `copy.deepcopy` of the chosen checkpoint (same checkpoint `id`), written with `aput(new_cfg, cp, {**metadata, "source": "fork", "forked_from": {...}}, cp["channel_versions"])`. Passing all channel versions makes split-blob savers (Postgres) write every channel. Pending writes are not copied.
4. **`forked_from` gains `root`**: F54 already adds `threads_index.fork_root(thread_id) -> str` (walks `forked_from.thread`; see `docs/superpowers/plans/2026-10-28-wave13-f54-system-info.md` Task 9). Reuse it: `root = fork_root(source)` stored at fork time. Walking alone breaks once a middle fork is deleted, so the stored `root` is what media cleanup checks; a fork of a fork survives deletion of the middle fork. F54's cache routing key keeps using `fork_root`, unchanged.
5. **Fork index entry** sets `title_source: "fork"` so `maybe_title_thread` (which only retitles `"fallback"`) never overwrites `<title> (fork)`. A source with no index entry gets a minimal entry (`user: ""`, `flavour: None`, like `set_thread_llm`), filled by `record_turn` on the fork's first turn.
6. **Subagent transcripts**: `load_transcript` tries the current thread, then walks `forked_from` up to 8 hops (read-only). Without this the copied refs do not resolve (transcripts are keyed by the config's `thread_id`).
7. **Argument grammar**: `/fork` latest; `/fork pick`; a first token that is all digits is `n`; anything else is a name. `/fork pick` in the REPL prints the numbered list and the hint `Run /fork <n> [name] to fork at one.` (no interactive selection).
8. **Refusal and notice text** (exact; `ForkRefused` subclasses `ValueError`):
   - running: `Wait for the current turn to finish, then run /fork.`
   - no reply: `Nothing to fork yet: this thread has no agent reply.`
   - out of range: `No agent reply {n}: pick 1-{k}.`
   - not eligible: `That message is not an agent reply that ends a turn. Fork from replies 1-{k} (/fork pick lists them).`
   - no checkpoint: `No saved checkpoint ends on that reply (its history was cleared).`
   - unknown thread: `No saved conversation for thread {thread_id}.`
   - success (REPL, CLI on stderr): `Forked {source} to {new}. Return to the original with /thread {source}.`
   - success (TUI notice, `_switch_worker` appends the new id): `Forked from {source}. Return to the original with /thread {source}.`
9. **`chat_once`** (`ziro_cli/cli/chat_once.py`) gets the same `--fork-session` flag; its error text is `--fork-session requires --thread <id>` (it has no `--resume`). Both CLIs share `ziro_cli/main.py::_fork_session_or_exit`.
10. **`submit_result` is answered inside `dynamic_tool_node`** before the "not active" check, without the F06 gate, hooks or `tool_map`. The schema rides `configurable["response_format"]`, so the child-graph cache key (`orchestrator.get_child_graph`) is unchanged. It is bound after the tool-round budget block, so a budget-capped child can still deliver.
11. **One schema check in `run_subagent`** covers spawn, dispatch and skill forks. A bad schema (file or argument) returns `SubagentRunResult(status="denied", summary="response_format refused: <reason>")` before any compile. The doctor reports file schemas.
12. **JSON `ToolMessage`**: exactly `json.dumps(structured, ensure_ascii=False)`, truncated past `transcript_max_chars` with `\n…(truncated at {n} chars)` (the `load_transcript` style). The withheld-tools line is not appended (it would break the JSON).
13. **Skill forks (`subagents/fork.py`)**: no new skill frontmatter key; they get the plumbing only (`start_background_subagent(..., response_format=None)`). Plugin agent `.md` frontmatter is not read for `response_format` (native `*.agent.md` only).
14. **Validator**: `jsonschema.Draft202012Validator`; `check_schema` errors are refusals (`invalid JSON Schema: <message>`). `jsonschema` moves into `ziro-core` runtime dependencies.
15. **Side history** is in memory, keyed by thread id (`dict[str, list[tuple[str, str]]]`); all earlier pairs of that thread are sent as `prior`; the overlay shows the last 5.
16. **Side execution**: the TUI runs `runner.side_question(...)` through `self._submit` (the checkpointer is bound to the graph loop); inside, the model call is `await asyncio.to_thread(llm.invoke, request, cfg)`, so the graph loop is never blocked and nothing prints. The TUI worker uses `group="side"`, non-exclusive.
17. **Side model and tracing**: uses the live llm (`TurnRunner.spawn_ctx.llm`, `ChatSession.llm`), no hooks fire, config `run_name="ziro-side"` and `tags` include `"side"`. It is not added to the footer gauge, which shows context occupancy from the checkpoint, not cumulative spend.
18. **Side preamble** (exact): `[Side question. Answer from the conversation so far. No tools are available.]` followed by a newline and the question; prior questions use the same preamble. An empty thread raises `ValueError("Nothing to ask about yet: this thread has no messages.")`. No-argument `/side` with no history prints `No side question yet: /side <question>`.
19. **Prefix parity**: Part C extracts `render_system_prompt` and `model_input` out of `agent_node` (pure refactor, F54's `<env>` rendering moves with it), so side's system prompt and history are byte-identical to the agent node's.

## Spec/code contradictions found (resolved by the decisions above)

- `jsonschema` is a dev-group dependency only (root `pyproject.toml`), not installed for `ziro-core` users. Task B1 adds it.
- Spec 3.3 says walk `aget_state_history`, but `fork_thread` takes a checkpointer; a naive newest-first walk also picks the next turn's `input` checkpoint (Decision 2).
- Spec 3.4 says copied `subagent_runs` refs "resolve there"; `load_transcript` keys by the current thread id, so they do not without Decision 6.
- Spec 4.4 says `SubagentRunRef.structured` makes `read_subagent` return it; `read_subagent` reads the in-memory `SubagentRunResult` (`read_background_subagent`), so `_render` must emit it. Both are done.
- Spec 5.2 says `/side` "runs on the UI side, never on the graph background thread"; the `AsyncSqliteSaver` is bound to the graph loop (Decision 16).
- Spec 5.4 "counted in the session's token totals": no cumulative total exists (Decision 17).
- Spec 5.2's `side_question` signature lacks the model, profile and registry it needs, and the system prompt is built inline in `agent_node` (Decision 19).
- `--thread` and `--resume` share one argparse `dest`; the error message names `--resume` for both.
- TUI queues non-safe commands mid-turn, so "refuse while a turn runs" needs `SAFE_WHILE_BUSY_COMMANDS` (Decision 1).
- F43 spec line 316 still says "a forked child inherits the parent's route", the old subagent-fork meaning of F44; nothing in this plan changes routes.

---

## File Structure

**PR A (session fork)**

- Create `ziro/state/snapshot.py`: read-only helpers over a checkpointer (the "settled snapshot" helper shared with Part C).
- Create `ziro/state/fork.py`: `ForkPoint`, `ForkRefused`, `fork_points`, `resolve_fork_target`, `fork_thread`, `fork_session`, `fork_notice`.
- Modify `ziro/state/threads_index.py`: `fork_entry`, `forked_from`, `is_fork_source`.
- Modify `ziro/memory/checkpointer.py::delete_thread`: keep media of a fork source.
- Modify `ziro/subagents/orchestrator.py::load_transcript`: fall back along `forked_from`.
- Modify `ziro/runtime/runner.py`: `TurnRunner.fork`.
- Modify `ziro/__init__.py`: lazy export `fork_thread`.
- Modify `ziro_cli/commands/session.py`: `ChatSession.fork`.
- Modify `ziro_cli/commands/builtins.py`: `_parse_fork_arg`, `_fork`, registration, `SAFE_WHILE_BUSY_COMMANDS += fork`.
- Modify `ziro_cli/tui/screens/info_modals.py`: `ForkPickerModal`.
- Modify `ziro_cli/tui/app.py::_handle_command`: `fork` branch.
- Modify `ziro_cli/main.py`: `--fork-session`, `_fork_session_or_exit`; `ziro_cli/cli/chat_once.py`: same flag.
- Tests: `tests/test_session_fork.py` (new), `tests/test_threads_index_fork.py` (new), `tests/test_thread_delete.py`, `tests/test_fork_commands.py` (new), `tests/test_tui_snapshots.py`, `tests/test_sdk_surface.py`, `tests/e2e/hermetic/test_g6_fork_side.py` (new).

**PR B (structured results)**

- Modify `packages/ziro-core/pyproject.toml` (+ `uv.lock`): `jsonschema>=4.23,<5`.
- Create `ziro/subagents/structured.py`: schema checks, `submit_result` binding tool, submission answering, result extraction.
- Modify `ziro/graph/nodes.py`: bind in `agent_node`, answer in `dynamic_tool_node`.
- Modify `ziro/subagents/models.py`, `ziro/core/agent_profiles.py` (`response_format` field + frontmatter), `ziro/subagents/orchestrator.py`, `ziro/subagents/tool.py`.
- Modify `ziro/config_doctor/{discover,checks,effects}.py`: report bad file schemas.
- Tests: `tests/test_subagent_structured.py` (new), `tests/test_subagent_md.py`, `tests/test_config_doctor.py`.

**PR C (`/side`)**

- Modify `ziro/graph/nodes.py`: extract `render_system_prompt`, `ModelInput`, `model_input`.
- Create `ziro/runtime/side.py`: `SIDE_PREAMBLE`, `drop_dangling`, `side_request`, `side_question`.
- Modify `ziro/runtime/runner.py` (`TurnRunner.side_question`), `ziro_cli/commands/session.py` (`ChatSession.side_question`, `side_history`), `ziro_cli/commands/builtins.py` (`_side`, registration, safe-while-busy), `ziro_cli/tui/screens/info_modals.py` (`SideAnswerModal`), `ziro_cli/tui/app.py` (`side` branch, `_side_history`, `_side_worker`).
- Tests: `tests/test_side_question.py` (new), `tests/test_tui_snapshots.py`, `tests/e2e/hermetic/test_g6_fork_side.py`.

---

# PR A: session fork (branch `feat/wave13-f44-a-fork`, base `master` after F43 and F54 merged)

Test scaffolding used across PR A (put in `tests/test_session_fork.py`, reuse by import where noted): an autouse fixture that sets `ZIRO_WORKSPACE` and `ZIRO_HOME` to `tmp_path` dirs (copy `tests/test_runner_injection.py::_sandbox_state_files`), and a **tiny graph** `_tiny_graph(saver)`: `StateGraph(AgentState)` with nodes `respond` (returns `{"messages": [AIMessage(f"re:{last human text}", id=f"ai-{n}")]}` where `n` counts human messages) then `post` (returns `{"tool_permissions": [f"grant-{n}"], "running_summary": f"sum-{n}"}`), `START -> respond -> post -> END`, compiled with a `MemorySaver`. The `post` node is the "post-turn node" of spec 3.6: it writes a later checkpoint that still ends on the reply. Drive turns with `await graph.ainvoke({"messages": [HumanMessage(text, id=f"h-{n}")]}, {"configurable": {"thread_id": tid}})`.

### Task A1: Snapshot helpers and fork points

**Files:**
- Create: `packages/ziro-core/src/ziro/state/snapshot.py`
- Create: `packages/ziro-core/src/ziro/state/fork.py` (this task: `ForkPoint`, `ForkRefused`, `fork_points`, `resolve_fork_target`, `fork_notice`)
- Test: `tests/test_session_fork.py`

**Interfaces:**
- Produces (`ziro.state.snapshot`):
  - `def thread_config(thread_id: str) -> RunnableConfig` returns `{"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}`.
  - `async def latest_values(checkpointer: BaseCheckpointSaver, thread_id: str) -> dict[str, object] | None` (`None` = no checkpoint; else `tuple.checkpoint["channel_values"]`, read via `aget_tuple`).
  - `async def latest_messages(checkpointer: BaseCheckpointSaver, thread_id: str) -> list[BaseMessage] | None`.
- Produces (`ziro.state.fork`):
  - `@dataclass(frozen=True) class ForkPoint: n: int; message_id: str; preview: str` (preview = `threads_index.title_from_content(msg.content)`).
  - `class ForkRefused(ValueError)`.
  - `def fork_points(messages: Sequence[BaseMessage]) -> list[ForkPoint]` (1-based, oldest first).
  - `def resolve_fork_target(points: Sequence[ForkPoint], n: int | None) -> str` (message id; `None` = latest).
  - `def fork_notice(source: str, new: str) -> str`.

- [x] **Step 1: Write the failing tests**

```python
def test_fork_points_number_turn_closing_replies():
    h1, ai1 = HumanMessage("q1", id="h1"), AIMessage("", id="a1", tool_calls=[{"id": "c1", "name": "t", "args": {}}])
    msgs = [h1, ai1, ToolMessage("r", tool_call_id="c1", id="t1"), AIMessage("ans1", id="a2"),
            HumanMessage("q2", id="h2"), AIMessage("ans2", id="a3")]
    assert [(p.n, p.message_id, p.preview) for p in fork_points(msgs)] == [(1, "a2", "ans1"), (2, "a3", "ans2")]

def test_fork_points_skip_mid_turn_replies():
    # reply followed by a Stop-hook continuation or a reprompt nudge is mid-turn
    msgs = [HumanMessage("q", id="h"), AIMessage("x", id="a1"),
            HumanMessage("go on", id="s", additional_kwargs={STOP_CONTINUE_TAG: True}), AIMessage("y", id="a2")]
    assert [p.message_id for p in fork_points(msgs)] == ["a2"]

def test_fork_points_monitor_wake_closes_previous_turn():
    msgs = [HumanMessage("q", id="h"), AIMessage("x", id="a1"),
            HumanMessage("out", id="w", additional_kwargs={MONITOR_WAKE: True}), AIMessage("y", id="a2")]
    assert [p.message_id for p in fork_points(msgs)] == ["a1", "a2"]

def test_fork_points_empty():
    assert fork_points([]) == [] and fork_points([HumanMessage("q", id="h")]) == []

def test_resolve_fork_target():
    pts = [ForkPoint(1, "a", "x"), ForkPoint(2, "b", "y")]
    assert resolve_fork_target(pts, None) == "b" and resolve_fork_target(pts, 1) == "a"
    with pytest.raises(ForkRefused, match=r"^No agent reply 3: pick 1-2\.$"):
        resolve_fork_target(pts, 3)
    with pytest.raises(ForkRefused, match="Nothing to fork yet: this thread has no agent reply."):
        resolve_fork_target([], None)

def test_fork_notice_text():
    assert fork_notice("s1", "n1") == "Forked s1 to n1. Return to the original with /thread s1."

async def test_latest_values_none_for_unknown_thread():
    assert await latest_values(MemorySaver(), "nope") is None
```

- [x] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_session_fork.py -q`
Expected: FAIL (`ModuleNotFoundError: ziro.state.fork`).

- [x] **Step 3: Implement**

Eligibility rule for `fork_points` (the one non-obvious bit):

```python
def _closes_turn(messages, i) -> bool:
    m = messages[i]
    if not isinstance(m, AIMessage) or m.tool_calls or not m.id:
        return False
    nxt = messages[i + 1] if i + 1 < len(messages) else None
    if nxt is None:
        return True
    ak = getattr(nxt, "additional_kwargs", None) or {}
    return nxt.type == "human" and (not is_synthetic_human(nxt) or bool(ak.get(MONITOR_WAKE)))
```

Note: a `CONTEXT_TAG` message is injected after the user message of a turn, never right after a reply, so it does not affect the rule.

- [x] **Step 4: Run to verify they pass**

Run: `uv run pytest tests/test_session_fork.py -q`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/state/snapshot.py packages/ziro-core/src/ziro/state/fork.py tests/test_session_fork.py
git commit -m "feat(fork): fork points and settled snapshot helpers"
```

### Task A2: Threads index fork metadata

**Files:**
- Modify: `packages/ziro-core/src/ziro/state/threads_index.py`
- Test: `tests/test_threads_index_fork.py`

**Interfaces:**
- Produces:
  - `def fork_entry(source: str, target: str, *, title: str | None, message_id: str) -> None`: deep-copies the source entry (all keys: `user`, `agent`, `flavour`, `provider`, `model`, `mode`, `plugins`, ...), sets `title = title or f"{source_title} (fork)"` (source title falls back to the source id), `title_source = "fork"`, `created_at = last_at = monotonic_now()`, `forked_from = {"thread": source, "message_id": message_id, "root": <source's forked_from.root, else F54's fork_root(source)>}`. Missing source entry: minimal entry as in `set_thread_llm`. Atomic write.
  - `def forked_from(thread_id: str) -> str | None` (the `thread` value, or `None`).
  - `def is_fork_source(thread_id: str) -> bool` (any entry whose `forked_from.thread` or `forked_from.root` equals `thread_id`).

- [x] **Step 1: Write the failing tests** (`ws` fixture as in `tests/test_thread_delete.py`)
  - `test_fork_entry_copies_metadata_and_sets_forked_from`: seed `src` via `record_turn("src","u1","default","hello world", flavour="dev")`, `set_thread_llm("src","openai","gpt-x")`, `set_thread_mode("src","plan")`, `set_thread_plugin("src","p1",True)`; `fork_entry("src","dst",title=None,message_id="m1")`; assert `dst` entry has `user=="u1"`, `agent=="default"`, `flavour=="dev"`, `provider=="openai"`, `model=="gpt-x"`, `mode=="plan"`, `plugins=={"p1": True}`, `title=="hello world (fork)"`, `title_source=="fork"`, `forked_from=={"thread":"src","message_id":"m1","root":"src"}`; the `src` entry is unchanged (compare dict before/after).
  - `test_fork_entry_uses_name`: `title="exp"` gives `title == "exp"`.
  - `test_fork_of_fork_keeps_root`: fork `src->a`, then `a->b`; `b.forked_from == {"thread":"a","message_id":"m2","root":"src"}`.
  - `test_fork_entry_without_source_entry`: no `src` entry; `dst` has `user == ""`, `flavour is None`, `forked_from.thread == "src"`.
  - `test_is_fork_source_and_forked_from`: after `src->a->b`: `is_fork_source("src")`, `is_fork_source("a")`, `not is_fork_source("b")`, `forked_from("b") == "a"`, `forked_from("src") is None`.
  - `test_auto_title_does_not_overwrite_fork_title`: after `fork_entry("src","dst",title=None,...)`, monkeypatch the titling model call inside `ziro/core/thread_titles.py` to raise `AssertionError`; `await maybe_title_thread("dst", profile, "q", "a", provider=None, model=None)` returns without reaching it (guard at `thread_titles.py:41` skips non-`fallback` sources) and the title is still `hello world (fork)`.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_threads_index_fork.py -q`
- [x] **Step 3: Implement** the three functions next to `set_thread_llm` (same `"::"` namespaced-id early return in `fork_entry`).
- [x] **Step 4: Run, verify PASS** (same command).
- [x] **Step 5: Commit** `git commit -m "feat(fork): copy thread index entries with forked_from"`

### Task A3: `fork_thread`

**Files:**
- Modify: `packages/ziro-core/src/ziro/state/fork.py`
- Modify: `packages/ziro-core/src/ziro/__init__.py` (lazy `fork_thread` in `__all__` and `__getattr__`)
- Test: `tests/test_session_fork.py`, `tests/test_sdk_surface.py` (update `test_all_is_pinned`)

**Interfaces:**
- Consumes: `latest_values`, `thread_config` (A1), `fork_points`, `resolve_fork_target` (A1), `fork_entry` (A2).
- Produces:
  - `async def fork_thread(thread_id: str, *, at_message_id: str | None = None, name: str | None = None, checkpointer: BaseCheckpointSaver) -> str` returns the new thread id; raises `ForkRefused` with the Decision 8 texts; writes nothing on refusal.
  - `async def fork_session(thread_id: str) -> str`: opens `ziro.memory.checkpointer.get_checkpointer()` (import inside the function) and calls `fork_thread` at the latest reply.

- [x] **Step 1: Write the failing tests** (tiny graph from the PR A preamble)
  - `test_fork_at_latest_copies_messages_and_original_unchanged`: one turn; record `before = [(t.checkpoint["id"], [m.id for m in t.checkpoint["channel_values"]["messages"]]) async for t in saver.alist(thread_config("t"))]`; `new = await fork_thread("t", checkpointer=saver)`; `re.fullmatch(r"[0-9a-f]{32}", new)`; fork messages ids `== ["h-1","ai-1"]`; run a second turn on `new`; recompute `before` for `"t"` and assert equal.
  - `test_fork_at_n_drops_later_messages_and_keeps_state_at_that_point`: two turns; `fork_thread("t", at_message_id="ai-1", ...)`; fork values: message ids `["h-1","ai-1"]`, `tool_permissions == ["grant-1"]`, `running_summary == "sum-1"`.
  - `test_fork_takes_latest_checkpoint_ending_on_reply`: one turn; fork; fork values `running_summary == "sum-1"` (written by `post`, a later checkpoint than `respond`'s).
  - `test_fork_skips_next_turn_input_checkpoint`: two turns; fork at `ai-1`; copied checkpoint `channel_values` has no `"__start__"` key; then `ainvoke` turn `"q3"` on the fork; fork message texts `== ["q1","re:q1","q3","re:q3"]` (no `"q2"`).
  - `test_fork_metadata_marks_fork`: the fork's `aget_tuple` metadata `source == "fork"` and `forked_from == {"thread": "t", "message_id": "ai-1"}`.
  - `test_fork_refuses_user_message_and_mid_turn_targets`: `at_message_id="h-1"` raises `ForkRefused` matching `^That message is not an agent reply that ends a turn\. Fork from replies 1-1 \(/fork pick lists them\)\.$`; a tool-calling AI id (seed via `saver` + `graph.aupdate_state(cfg, {"messages":[AIMessage("", id="tc", tool_calls=[...])]}, as_node="respond")`) refused with the same message; assert `len([t async for t in saver.alist(...)])` across all threads did not grow (nothing written) and no index entry was added.
  - `test_fork_refuses_empty_and_unknown_threads`: unknown id: `No saved conversation for thread nope.`; a thread whose only message is a human: `Nothing to fork yet: this thread has no agent reply.`
  - `test_fork_refuses_when_no_checkpoint_ends_on_reply`: two turns; prune `saver.storage["t"][""]` to only the newest checkpoint; fork at `ai-1` raises `No saved checkpoint ends on that reply (its history was cleared).`
  - `test_fork_copies_index_entry`: after `record_turn("t", ...)`, fork with `name="exp"`: index entry for new id has `title == "exp"` and `forked_from.message_id == "ai-1"`.
  - `test_sdk_exports_fork_thread` in `tests/test_sdk_surface.py`: add `"fork_thread"` to the pinned set; `import ziro; ziro.fork_thread is ziro.state.fork.fork_thread`.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_session_fork.py tests/test_sdk_surface.py -q`
- [x] **Step 3: Implement `fork_thread`**

```python
values = await latest_values(checkpointer, thread_id)
if values is None:
    raise ForkRefused(f"No saved conversation for thread {thread_id}.")
messages = list(values.get("messages") or [])
points = fork_points(messages)
if at_message_id is None:
    target = resolve_fork_target(points, None)            # raises "Nothing to fork yet..."
elif at_message_id in {p.message_id for p in points}:
    target = at_message_id
else:
    raise ForkRefused(NOT_ELIGIBLE.format(k=len(points)))  # k>=1 here or "Nothing to fork yet"
chosen = None
async for tup in checkpointer.alist(thread_config(thread_id)):   # newest first
    if (tup.metadata or {}).get("source") == "input":            # next turn's input, pending __start__
        continue
    msgs = tup.checkpoint["channel_values"].get("messages") or []
    if msgs and msgs[-1].id == target:
        chosen = tup
        break
if chosen is None:
    raise ForkRefused(NO_CHECKPOINT)
new_id = uuid.uuid4().hex
cp = copy.deepcopy(chosen.checkpoint)
meta = {**(chosen.metadata or {}), "source": "fork", "forked_from": {"thread": thread_id, "message_id": target}}
await checkpointer.aput(thread_config(new_id), cp, meta, dict(cp["channel_versions"]))
fork_entry(thread_id, new_id, title=name, message_id=target)
return new_id
```

If `at_message_id` is given but `points` is empty, raise the "Nothing to fork yet" refusal. `ziro/__init__.py`: `if name == "fork_thread": from ziro.state.fork import fork_thread; return fork_thread` and a `TYPE_CHECKING` import.

- [x] **Step 4: Run, verify PASS** (same command).
- [x] **Step 5: Commit** `git commit -m "feat(fork): fork_thread copies a settled checkpoint to a new thread"`

### Task A4: Shared media and subagent transcripts survive

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/checkpointer.py::delete_thread` (lines 49-51)
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py::load_transcript` (lines 413-426)
- Test: `tests/test_thread_delete.py`, `tests/test_session_fork.py`

**Interfaces:**
- Consumes: `is_fork_source`, `forked_from` (A2).
- Produces: `delete_thread` unchanged signature; skips `clear_thread(thread_id)` when `is_fork_source(thread_id)` (checkpoint and index entry still deleted). `load_transcript` unchanged signature; looks up `("subagent_runs", tid)` for `tid` in `[parent_thread, forked_from(parent_thread), ...]`, at most 8 hops, first hit wins.

- [x] **Step 1: Write the failing tests**
  - `tests/test_thread_delete.py::test_delete_keeps_media_of_a_fork_source`: `key = media_store.put(b"PNG", ".png", "src")`; `fork_entry("src","f1",title=None,message_id="m")`; `await delete_thread("src", checkpointer=_StubCheckpointer())` returns per index; `media_store.get(key) == b"PNG"`; `"src" not in load_index()`; stub recorded `deleted == ["src"]`.
  - `tests/test_thread_delete.py::test_delete_unforked_thread_still_clears_media`: no fork; after delete, `media_store.get(key) is None`.
  - `tests/test_thread_delete.py::test_media_kept_for_fork_of_deleted_fork` (Review Focus 3): `src->a->b`; delete `a`, then delete `src`; `media_store.get(key_in_src) == b"PNG"`.
  - `tests/test_session_fork.py::test_copied_subagent_ref_resolves_transcript`: `store = InMemoryStore()`; `store.put(("subagent_runs","src"), "src::sub::scout::1", {"transcript": "child said hi"})`; `fork_entry("src","f1",...)`; `load_transcript(store, {"configurable": {"thread_id": "f1"}}, "src::sub::scout::1", 1000) == "child said hi"`.
  - `tests/test_session_fork.py::test_image_in_copied_message_loads_after_original_deleted`: tiny graph turn whose human content carries a media key from `media_store.put(..., "t")`; fork; `delete_thread("t", checkpointer=saver)`; the key read from the fork's messages still returns the bytes.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_thread_delete.py tests/test_session_fork.py -q`
- [x] **Step 3: Implement** the two guards (import `is_fork_source`/`forked_from` inside the functions, as the file already does for other imports).
- [x] **Step 4: Run, verify PASS**.
- [x] **Step 5: Commit** `git commit -m "feat(fork): keep shared media and transcripts reachable from forks"`

### Task A5: Runner, REPL session and the `/fork` command

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (add `fork` after `switch_thread`, ~line 1142)
- Modify: `packages/ziro-cli/src/ziro_cli/commands/session.py` (add `fork` after `switch_thread`, ~line 700)
- Modify: `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_parse_fork_arg`, `_fork`, `_fork_coro`; register after `thread` at ~line 2233; add `"fork"` to `SAFE_WHILE_BUSY_COMMANDS` at line 127)
- Test: `tests/test_fork_commands.py`

**Interfaces:**
- Consumes: `fork_thread`, `fork_points`, `resolve_fork_target`, `ForkRefused`, `fork_notice` (A1, A3).
- Produces:
  - `async def TurnRunner.fork(self, *, at_message_id: str | None = None, name: str | None = None) -> str`: `fork_thread(self.thread_id, ..., checkpointer=self._checkpointer)` then `self.switch_thread(new)`; returns `new`.
  - `async def ChatSession.fork(self, *, at_message_id: str | None = None, name: str | None = None) -> str`: same with `self.checkpointer`; `switch_thread` queues the plugin resync on `pending_coro`: take it off (`resync, self.pending_coro = self.pending_coro, None`) and await it before returning (the `_resume_thread` pattern, `builtins.py:397-402`).
  - `def _parse_fork_arg(arg: str) -> tuple[Literal["latest", "pick", "n"], int | None, str | None]`.
  - `Command("fork", "Branch this conversation into a new thread (the original is kept).", _fork, usage="/fork [pick|<n>] [name]", interactive_only=True, category="session")`.

- [x] **Step 1: Write the failing tests**
  - `test_parse_fork_arg`: `"" -> ("latest", None, None)`, `"pick" -> ("pick", None, None)`, `"3" -> ("n", 3, None)`, `"3 my exp" -> ("n", 3, "my exp")`, `"my exp" -> ("latest", None, "my exp")`.
  - `test_fork_registered_interactive_only_and_safe_while_busy`: registry `get("fork").interactive_only is True`, `category == "session"`; `is_safe_while_busy("/fork pick")`.
  - `test_runner_fork_switches_thread_and_keeps_pair`: real `TurnRunner` with injected `SpecProfile`, MagicMock llm (pattern: `tests/test_runner_injection.py`), `MemorySaver`; one turn; `set_thread_llm(src, "openai", "gpt-x")` before forking; `new = await runner.fork()`; `runner.thread_id == new != src`; `thread_llm(new) == ("openai", "gpt-x")`; `(runner.active_provider, runner.active_model) == ("openai", "gpt-x")`.
  - `test_repl_fork_prints_notice_and_switches` (fake session: dataclass with `thread_id`, `pending_coro`, async `fork` recording kwargs and `get_state_messages` returning `[HumanMessage("q", id="h"), AIMessage("a", id="a1")]`): dispatch `/fork exp`, await `pending_coro`; fork called with `at_message_id=None, name="exp"`; console text contains `Forked t1 to <new>. Return to the original with /thread t1.`
  - `test_repl_fork_pick_lists_numbered_replies`: console contains `1. a` and `Run /fork <n> [name] to fork at one.`; `fork` not called.
  - `test_repl_fork_out_of_range_is_refused`: `/fork 5` prints `No agent reply 5: pick 1-1.`; `fork` not called.
  - `test_repl_fork_refusal_from_engine_is_printed`: fake `fork` raises `ForkRefused("No saved checkpoint ends on that reply (its history was cleared).")`; console shows it; `thread_id` unchanged.
  - `test_chat_session_fork_rescues_resync`: use `tests/test_onboarding_commands.py::_session()` style session with a `MemorySaver` checkpointer seeded by the tiny graph (import `_tiny_graph` from `tests.test_session_fork`); after `await session.fork()`, `session.pending_coro is None` and `session.thread_id` is the new id.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_fork_commands.py -q`
- [x] **Step 3: Implement**. `_fork` (REPL): `pick` prints rows `  {p.n}. {p.preview}` with `markup=False`, then the hint; `n`/`latest` set `session.pending_coro = _fork_coro(session, n, name, console)`. `_fork_coro`: `points = fork_points(await session.get_state_messages())`; `mid = resolve_fork_target(points, n)`; `src = session.thread_id`; `new = await session.fork(at_message_id=mid, name=name)`; print `fork_notice(src, new)` dim, then `await _print_resume_history(session, console)`. Catch `ForkRefused` and print it yellow with `markup=False`.
- [x] **Step 4: Run, verify PASS**; also `uv run pytest tests/test_commands.py tests/test_tui.py -q` (existing safe-while-busy pins).
- [x] **Step 5: Commit** `git commit -m "feat(fork): /fork command in the REPL and fork on runner and session"`

### Task A6: TUI `/fork` and the fork picker

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/tui/screens/info_modals.py` (new `ForkPickerModal`, copy `ModelPickerModal` at line 199 minus the filter `Input`)
- Modify: `packages/ziro-cli/src/ziro_cli/tui/app.py::_handle_command` (new `fork` branch before the `thread` branch at line 2109)
- Test: `tests/test_fork_commands.py`, `tests/test_tui_snapshots.py`

**Interfaces:**
- Consumes: `ForkPoint` (import under `TYPE_CHECKING` only, keeps the TUI import path torch-free), `fork_points`, `resolve_fork_target`, `ForkRefused` (imported inside the handler), `TurnRunner.fork` (A5).
- Produces: `class ForkPickerModal(ModalScreen[str | None])`, `__init__(self, points: Sequence[ForkPoint])`; title `Fork from an agent reply`; `OptionList(markup=False)` rows `f"{p.n}. {p.preview}"` with `id=p.message_id`, latest highlighted; hint `↑↓ pick · Enter fork · Esc cancel`; Enter dismisses the message id, Esc dismisses `None`.

Handler flow (TUI): if `self._busy or self._turn_scheduled`: write `[yellow]Wait for the current turn to finish, then run /fork.[/yellow]`, return. Parse with `_parse_fork_arg`. `points = fork_points(await self._submit(self.runner.get_state_messages()))`. `pick`: if no points write the "Nothing to fork yet" text, else `push_screen(ForkPickerModal(points), callback)`; callback (not `None`) calls `_go(mid)`. `latest`/`n`: `mid = resolve_fork_target(points, n)` (on `ForkRefused` write it yellow, escaped). `_go(mid)`: `src = self.runner.thread_id`; `self._switch(self._fork_and_resync(mid, name), f"Forked from {src}. Return to the original with /thread {src}.", clear=True, replay_history=True)` where `_fork_and_resync` awaits `runner.fork(...)` then `runner._resync_plugin_mcp()` (graph-loop coroutine: no widget calls inside; `_switch_worker` refreshes the sidebar and footer). A `ForkRefused` from the engine surfaces through `_switch_worker`'s `ValueError` branch.

- [x] **Step 1: Write the failing tests**
  - `test_tui_fork_refused_while_busy`: `snap_app_factory(runner)` with a fake runner exposing `fork` (records calls); in `run_test`, set `app._busy = True`, `await app._handle_command("/fork")`; transcript contains `Wait for the current turn to finish, then run /fork.`; `fork` not called.
  - `test_tui_fork_pick_opens_picker_and_forks_selected`: fake runner messages `[H q1, AI a1(id="a1"), H q2, AI a2(id="a2")]`; `/fork pick` pushes `ForkPickerModal`; press `up`, `enter`; await workers; `fork` called with `at_message_id="a1"`; transcript contains `Forked from t1. Return to the original with /thread t1.`
  - `test_tui_fork_n_out_of_range`: `/fork 9` writes `No agent reply 9: pick 1-2.`
  - `test_fork_picker_renders_brackets_literally` (Review Focus 5): point preview `"[bold]x[/b]"`; the option prompt text equals `1. [bold]x[/b]` and mounting raises nothing.
  - `tests/test_tui_snapshots.py::test_fork_picker_modal`: `run_before` pushes `ForkPickerModal([ForkPoint(1,"a1","Paris is the capital."), ForkPoint(2,"a2","It has 2.1M people.")])`, waits for the screen, one extra pause; `snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)`.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_fork_commands.py -q -k tui` and `uv run pytest tests/test_tui_snapshots.py::test_fork_picker_modal -q`
- [x] **Step 3: Implement** the modal and the branch.
- [x] **Step 4: Generate the baseline on Linux, then verify**: `uv run pytest tests/test_tui_snapshots.py::test_fork_picker_modal --snapshot-update -q`; inspect the new SVG under `tests/__snapshots__/test_tui_snapshots/`; rerun without `--snapshot-update`; run `uv run pytest tests/test_fork_commands.py tests/test_tui_snapshots.py -q`. Expected: PASS, no other baseline changed.
- [x] **Step 5: Commit** `git commit -m "feat(fork): TUI /fork with a reply picker"`

### Task A7: `--fork-session` on `ziro` and `chat_once`

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/main.py` (`_build_parser` line 951; `main()` around line 1141)
- Modify: `packages/ziro-cli/src/ziro_cli/cli/chat_once.py::main` (line 171 onward)
- Test: `tests/test_fork_commands.py`, `tests/e2e/hermetic/test_g6_fork_side.py` (new)

**Interfaces:**
- Consumes: `fork_session`, `ForkRefused`, `fork_notice` (A1, A3).
- Produces:
  - `parser.add_argument("--fork-session", action="store_true", help="With --resume <id>: open a copy of that thread, forked at its latest reply. The original is kept.")`.
  - `def _fork_session_or_exit(thread_id: str) -> str` in `ziro_cli/main.py`: `load_env_layers()`; `new = asyncio.run(fork_session(thread_id))`; on `ForkRefused` print `error: <message>` to stderr and `sys.exit(1)`; on success print `fork_notice(thread_id, new)` to stderr; return `new`.
  - `main()`: `parser = _build_parser(); args = parser.parse_args()`; if `args.fork_session and not args.thread`: `parser.error("--fork-session requires --resume <id>")`; if `args.fork_session`: `args.thread = _fork_session_or_exit(args.thread)` right after `_apply_plugin_dirs`, before the `-p` branch, so `-p`, the TUI and the REPL all receive the fork id.
  - `chat_once.main()`: same flag; error `--fork-session requires --thread <id>`; `args.thread = _fork_session_or_exit(args.thread)` after the missing-key check, for the `run` and `submit` paths.

- [x] **Step 1: Write the failing tests**
  - `test_fork_session_without_resume_errors`: `monkeypatch.setattr(sys, "argv", ["ziro", "--fork-session"])`; `pytest.raises(SystemExit)` with code 2; `capsys` stderr contains `--fork-session requires --resume <id>`.
  - `test_resume_fork_session_opens_new_id_and_leaves_source_identical`: `ZIRO_WORKSPACE`/`ZIRO_HOME` in `tmp_path`, no `DATABASE_URL`; seed thread `src` through `get_checkpointer()` with the tiny graph; `rows = sqlite3.connect(<data dir>/checkpoints.db).execute("SELECT checkpoint_id, checkpoint, metadata FROM checkpoints WHERE thread_id='src' ORDER BY checkpoint_id").fetchall()`; `new = _fork_session_or_exit("src")`; `new != "src"`; rows for `src` re-read are equal; `SELECT COUNT(*) ... WHERE thread_id=new` is 1; stderr has `Forked src to {new}.`
  - `test_fork_session_unknown_id_exits_nonzero`: `_fork_session_or_exit("nope")` raises `SystemExit(1)`; stderr `error: No saved conversation for thread nope.`
  - `test_print_fork_session_runs_on_the_fork`: monkeypatch `ziro_cli.main._fork_session_or_exit` to return `"NEW"`, `ziro.runtime.runner.print_once` to capture `thread_id`, `missing_provider_key` to `None`, `last_user` to `"u"`; argv `["ziro","-p","hi","--thread","src","--fork-session"]`; captured `thread_id == "NEW"`.
  - `test_chat_once_fork_session_requires_thread`: argv `["chat_once","--message","hi","--fork-session"]`; exit 2, stderr `--fork-session requires --thread <id>`.
  - `tests/e2e/hermetic/test_g6_fork_side.py::test_print_fork_session_writes_only_to_the_fork` (mark like `test_flows_basic.py`): `model.add(say("ONE"))`, `run(*chat_args(thread="t1"), "-p", "first")`; `model.add(say("TWO"))`, `r = run(*chat_args(thread="t1"), "-p", "second", "--fork-session", "--json")`; `json.loads(r.stdout)["thread_id"] != "t1"`; the second request's `messages` texts contain `first` and `ONE`; `model.add(say("THREE"))`, `run(*chat_args(thread="t1"), "-p", "third")`; the third request's message texts do not contain `second` or `TWO`; `assert_consumed()`.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_fork_commands.py -q -k "fork_session or chat_once"` and `uv run pytest tests/e2e/hermetic/test_g6_fork_side.py -q`
- [x] **Step 3: Implement** as specified.
- [x] **Step 4: Run, verify PASS** (both commands).
- [x] **Step 5: Commit** `git commit -m "feat(fork): --resume <id> --fork-session for ziro and chat_once"`

### Task A8: Gates + PR A

- [x] **Step 1:** Add one line to `AGENTS.md` "Onboarding + session pickers" in-chat bullet: `/fork [pick|<n>] [name]` branches the thread via `ziro/state/fork.py::fork_thread` (settled checkpoint copy; `forked_from` in `threads.json`; media and transcripts stay with the source); `--resume <id> --fork-session` does the same at launch.
- [ ] **Step 2:** Follow `docs/superpowers/plans/2026-10-28-wave13-runbook.md` for gates (full `uv run pytest`, `uv run mypy .`, hermetic e2e, Linux snapshot check), branch `feat/wave13-f44-a-fork`, push, and the PR (title `feat: F44 session fork (/fork, --fork-session)`, body links spec Part A and issue #191).

---

# PR B: `response_format` (branch `feat/wave13-f44-b-structured`, base `feat/wave13-f44-a-fork`)

Test scaffolding: `tests/test_subagent_structured.py` imports `_FakeChildGraph`-style helpers by copying the small ones from `tests/test_subagents.py` (`_spawn_ctx`, `_policy`, `_config`, `_fake_profile`, the `_stub_subagent_profile` autouse fixture). Add a `_ScriptedChild` graph whose `ainvoke` returns a canned message list (to script `submit_result` calls and their `ToolMessage`s). Schema used throughout: `S = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}`.

### Task B1: `structured.py` and the runtime dependency

**Files:**
- Modify: `packages/ziro-core/pyproject.toml` (add `"jsonschema>=4.23,<5",  # response_format validation (subagents/structured.py)` to `dependencies`), `uv.lock` (`uv lock`)
- Create: `packages/ziro-core/src/ziro/subagents/structured.py`
- Test: `tests/test_subagent_structured.py`

**Interfaces:**
- Produces:
  - `SUBMIT_RESULT = "submit_result"`, `MAX_SUBMIT_RETRIES = 2`, `SCHEMA_MAX_BYTES = 32 * 1024`, `FALLBACK_SUFFIX = "(no valid structured result)"`, `SUBMIT_INSTRUCTION = "When you are done, call submit_result once with your final result. Its arguments must match the schema; it is how your result reaches the parent."`
  - `def schema_problem(schema: object) -> str | None`: `None` when usable; else one of `response_format must be a JSON Schema object`, `response_format root must be type: object`, `response_format is larger than 32 KB`, `response_format uses a remote $ref: {ref}` (any `$ref` string not starting with `#`, found by a recursive walk), `invalid JSON Schema: {err.message}` (from `Draft202012Validator.check_schema`).
  - `def submit_result_tool(schema: Mapping[str, object]) -> BaseTool`: `StructuredTool.from_function(func=_never_called, name=SUBMIT_RESULT, description="Deliver your final result to the parent. Call once, when done.", args_schema=dict(schema))`; used for binding only.
  - `def submission_message(call: ToolCall, schema: Mapping[str, object], prior_failures: int) -> ToolMessage`.
  - `def failed_submissions(messages: Sequence[BaseMessage]) -> int`.
  - `def accepted_result(messages: Sequence[BaseMessage]) -> dict[str, object] | None`.

`submission_message` rules (all `ToolMessage(name=SUBMIT_RESULT, tool_call_id=call["id"])`):
- `prior_failures > MAX_SUBMIT_RETRIES` (retries spent): `status="error"`, `No retries left: finish with a plain text answer.`
- valid: `status="success"`, `Result accepted. Finish now with one short line.`
- invalid, `left = MAX_SUBMIT_RETRIES - prior_failures` > 0: `status="error"`, `Result does not match the schema: {first error message at its JSON path}. Fix it and call submit_result again ({left} {"retry" if left == 1 else "retries"} left).`
- invalid, `left == 0`: `status="error"`, `Result does not match the schema: {msg}. No retries left: finish with a plain text answer.`

`failed_submissions`: count `ToolMessage`s with `name == SUBMIT_RESULT` and `status == "error"`. `accepted_result`: map `tool_call id -> args` for every `AIMessage` tool call named `submit_result`; return the args of the last `ToolMessage` with that name, `status == "success"` and a mapped id; else `None`.

- [x] **Step 1: Write the failing tests**
  - `test_schema_problem_accepts_object_schema`: `schema_problem(S) is None`; `schema_problem({"type":"object","$defs":{"a":{"type":"string"}},"properties":{"x":{"$ref":"#/$defs/a"}}}) is None`.
  - `test_schema_problem_refuses_non_object_root`: `{"type":"array"}` gives `response_format root must be type: object`; `"x"` gives `response_format must be a JSON Schema object`.
  - `test_schema_problem_refuses_oversize`: `{"type":"object","description":"x"*33000}` gives `response_format is larger than 32 KB`.
  - `test_schema_problem_refuses_remote_ref`: property `{"$ref":"https://example.com/s.json"}` gives `response_format uses a remote $ref: https://example.com/s.json`.
  - `test_schema_problem_refuses_invalid_schema`: property `{"type":"nope"}` starts with `invalid JSON Schema:`.
  - `test_submission_accepts_valid`: args `{"n":3}`, prior 0: `status == "success"`, content `Result accepted. Finish now with one short line.`
  - `test_submission_retry_countdown`: args `{"n":"x"}`: prior 0 content ends `(2 retries left).`; prior 1 ends `(1 retry left).`; prior 2 ends `No retries left: finish with a plain text answer.`
  - `test_submission_refused_after_retries_spent_even_if_valid`: args `{"n":3}`, prior 3: `status == "error"`, content `No retries left: finish with a plain text answer.`
  - `test_accepted_result_last_success_wins` (Review Focus 4): two accepted submissions `{"n":1}` then `{"n":2}` give `{"n": 2}`; an error-only history gives `None`; `failed_submissions` counts 2 for two error results.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_subagent_structured.py -q`
- [x] **Step 3: Implement**; `uv lock`; confirm `uv run python -c "import jsonschema"` in a fresh `uv sync --no-dev` is not needed (the lock shows `jsonschema` under `ziro-core`).
- [x] **Step 4: Run, verify PASS** and `uv run mypy .`.
- [x] **Step 5: Commit** `git commit -m "feat(subagents): response_format schema checks and submit_result helpers"`

### Task B2: Bind and answer `submit_result` in the graph

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (`agent_node`: after the budget block ending line 349, before `bind_tools` at 371; `dynamic_tool_node`: in the tool-call loop before `if name not in tool_map:` at line 1130)
- Test: `tests/test_subagent_structured.py`

**Interfaces:**
- Consumes: `SUBMIT_RESULT`, `submit_result_tool`, `submission_message`, `failed_submissions` (B1).
- Produces: when `config["configurable"].get("response_format")` is a mapping: `agent_node` binds `[*tools, submit_result_tool(fmt)]`; `dynamic_tool_node` answers each `submit_result` call with `submission_message(tc, fmt, failed_submissions(state["messages"]) + <error submissions already in out_messages this round>)` and `continue`s (no F06 gate, no hooks). Without a format, behaviour is byte-identical to today (a `submit_result` call gets today's "not active" message).

- [x] **Step 1: Write the failing tests** (build a real graph: `build_graph(llm, InMemoryStore(), MemorySaver(), profile=SpecProfile(AgentSpec(name="c")))` with a MagicMock llm as in `tests/test_runner_injection.py`)
  - `test_agent_node_binds_submit_result_only_with_format`: invoke once with `configurable={"thread_id":"x","response_format":S}`: the last `llm.bind_tools` call's tool names include `submit_result`; a second graph run without the key: not included.
  - `test_tool_node_answers_submit_result_without_permission_gate`: llm `side_effect=[AIMessage("", tool_calls=[{"id":"c1","name":"submit_result","args":{"n":3}}]), AIMessage("done")]`; final messages contain a `ToolMessage` `name == "submit_result"`, `status == "success"`; `accepted_result(final["messages"]) == {"n": 3}`; no `__interrupt__` in the result.
  - `test_failures_counted_within_one_round` (Review Focus 4): one AI message with three `submit_result` calls `{"n":"a"}`, `{"n":"b"}`, `{"n":"c"}`; the three answers end with `(2 retries left).`, `(1 retry left).`, `No retries left: finish with a plain text answer.`
  - `test_submit_result_without_format_is_not_active`: no `response_format`; the answer content starts with `Tool 'submit_result' is not active.`
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_subagent_structured.py -q -k "node or round or not_active"`
- [x] **Step 3: Implement** both seams (read `fmt` once per node call).
- [x] **Step 4: Run, verify PASS**; also `uv run pytest tests/test_tools.py tests/test_interrupts.py -q` (tool-node regressions).
- [x] **Step 5: Commit** `git commit -m "feat(subagents): bind and answer submit_result in the agent graph"`

### Task B3: Models, frontmatter and the orchestrator

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/models.py` (`SubagentRunRef`, `SubagentRunResult`, `to_ref`)
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` (`AgentProfile` field after `skills` at line 172; `_fm_dict` helper next to `_fm_list` line 783; `subagent_profile` line 806)
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`run_subagent` line 473, `run_subagents` line 723, `start_background_subagent` line 873)
- Test: `tests/test_subagent_structured.py`, `tests/test_subagent_md.py`

**Interfaces:**
- Consumes: B1 helpers.
- Produces:
  - `SubagentRunRef.structured: dict[str, object] | None`; `SubagentRunResult.structured: dict[str, object] | None = None`; `to_ref()` copies it.
  - `AgentProfile.response_format: dict[str, object] | None = None`; `_fm_dict(fm, key) -> dict[str, object] | None`; `subagent_profile(...)` passes `response_format=_fm_dict(frontmatter, "response_format")`.
  - `run_subagent(..., response_format: dict[str, object] | None = None)`; `start_background_subagent(..., response_format: dict[str, object] | None = None)` passes it through both `_body` branches; `run_subagents` reads `t.get("response_format")` per task.
  - In `run_subagent`, after `child_profile` (line 522): `fmt = response_format if response_format is not None else getattr(child_profile, "response_format", None)`; `if fmt is not None and (err := schema_problem(fmt))`: return `SubagentRunResult(run_id="-", agent_id=agent_id, status="denied", summary=f"response_format refused: {err}")`. With `fmt`: `first_message += "\n\n" + SUBMIT_INSTRUCTION`; `child_config["configurable"]["response_format"] = fmt`; after `_extract_handoff`: `structured = accepted_result(messages)`; if `structured is None`: `summary = f"{summary}\n{FALLBACK_SUFFIX}"`; pass `structured=structured`. Without `fmt` nothing changes.

- [x] **Step 1: Write the failing tests**
  - `test_file_schema_yields_structured`: fake profile with `response_format = S`; child returns `[H, AI(tc submit_result {"n":3}), ToolMessage(name="submit_result", status="success", tool_call_id=...), AI("done")]`; `result.structured == {"n": 3}`; `result.to_ref()["structured"] == {"n": 3}`; child config `configurable["response_format"] == S`; first message ends with `SUBMIT_INSTRUCTION`.
  - `test_spawn_argument_overrides_file`: profile has `S`, call passes `S2 = {"type":"object","properties":{"ok":{"type":"boolean"}}}`; child config carries `S2`.
  - `test_invalid_submissions_fall_back_to_summary`: three error `ToolMessage`s then `AI("plain answer")`; `structured is None`; `summary == "plain answer\n(no valid structured result)"`; `status == "completed"`.
  - `test_child_that_never_submits_falls_back`: child returns `[H, AI("just text")]`; `summary == "just text\n(no valid structured result)"`.
  - `test_bad_schemas_refused_before_compile` (parametrize over the oversize, `{"type":"array"}` and remote-`$ref` schemas, once as file default and once as argument): `status == "denied"`, summary starts `response_format refused: `; the child graph's `calls == []`.
  - `test_no_format_is_todays_behaviour`: no format anywhere: first message has no `submit_result`; `"response_format" not in child config`; `structured is None`; summary has no fallback suffix.
  - `test_run_subagents_passes_per_task_format`: headless fan-out with tasks `[{"agent_id":"a","task":"t","response_format":S}, {"agent_id":"b","task":"t"}]`; only the first child's config carries `S`.
  - `tests/test_subagent_md.py::test_agent_md_response_format_frontmatter`: write `x.agent.md` with frontmatter `response_format: {type: object, properties: {n: {type: integer}}}`; `_load_subagent_md(path).response_format == {"type":"object","properties":{"n":{"type":"integer"}}}`; a file without the key gives `None`; a non-mapping value gives `None`.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_subagent_structured.py tests/test_subagent_md.py -q`
- [x] **Step 3: Implement** as specified (keep any parameters F43 added to these functions).
- [x] **Step 4: Run, verify PASS**; also `uv run pytest tests/test_subagents.py tests/test_background_subagents.py tests/test_plugin_skill_fork.py -q`.
- [x] **Step 5: Commit** `git commit -m "feat(subagents): structured results through run_subagent"`

### Task B4: Spawn tools and the JSON `ToolMessage`

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/tool.py` (`_render` line 106, `_render_many` line 118, `spawn_subagent` line 152, `dispatch_subagents` line 276, `read_subagent` line 381)
- Modify: `packages/ziro-core/src/ziro/subagents/fork.py::render_fork_result` (line 221) only to pass the cap through to `_render`
- Test: `tests/test_subagent_structured.py`

**Interfaces:**
- Consumes: B3 (`structured`, `response_format` params).
- Produces:
  - `def _render(result: SubagentRunResult, max_chars: int = 20000) -> str`: if `result.structured is not None`: `text = json.dumps(result.structured, ensure_ascii=False)`; if longer than `max_chars`: `text[:max_chars] + f"\n…(truncated at {max_chars} chars)"`; return it. Else today's text.
  - `_render_many(results, max_chars: int = 20000)`.
  - `spawn_subagent(agent_id: str, task: str, tool_call_id, state, config, background: bool = False, route: str | None = None, effort: str | None = None, response_format: dict[str, object] | None = None)` (`route`/`effort` are F43's; the structured branch of `_render` skips F43's route suffix along with the header, since the content must stay pure JSON); passes `response_format` to `start_background_subagent`. Docstring adds: `Pass response_format (a JSON Schema object) to get the child's result back as JSON matching it.`
  - `dispatch_subagents` docstring: `tasks=[{agent_id, task, response_format?}]`; the interactive loop passes `t.get("response_format")`.
  - Every `_render` call inside `make_subagent_tools` passes `policy.transcript_max_chars`.

- [x] **Step 1: Write the failing tests**
  - `test_spawn_tool_returns_json_toolmessage`: monkeypatch `orchestrator.run_subagent` to return a completed result with `structured={"n": 3}` (pattern: `tests/test_subagents.py::test_spawn_subagent_tool_returns_toolmessage`); headless config; the `ToolMessage` content is exactly `{"n": 3}` and `subagent_runs[0]["structured"] == {"n": 3}`.
  - `test_spawn_tool_passes_response_format`: invoke with `response_format=S`; the patched `run_subagent` received `response_format == S`.
  - `test_structured_toolmessage_capped`: `_policy(transcript_max_chars=10)`, `structured={"text": "x"*50}`; content `== json.dumps(...)[:10] + "\n…(truncated at 10 chars)"`.
  - `test_background_read_subagent_returns_structured`: interactive config, `background=True`; then `read_subagent(handle, wait_s=5)` returns `{"n": 3}`.
  - `test_render_without_structured_unchanged`: `_render` of a plain completed result equals `"[subagent a → r]\nsummary"`.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_subagent_structured.py -q -k "tool or render or read"`
- [x] **Step 3: Implement**.
- [x] **Step 4: Run, verify PASS** plus `uv run pytest tests/test_subagents.py tests/test_background_subagents.py tests/test_tui_background_subagents.py -q`.
- [x] **Step 5: Commit** `git commit -m "feat(subagents): response_format on spawn and dispatch, JSON results"`

### Task B5: Doctor reports bad file schemas

**Files:**
- Modify: `packages/ziro-core/src/ziro/config_doctor/discover.py` (`Kind` gains `"subagent"`; `discover()` adds every `_subagents_root(layer)/*.agent.md` via `find_agent_mds`)
- Modify: `packages/ziro-core/src/ziro/config_doctor/checks.py` (new `check_subagent`, registered in `CHECKS`)
- Modify: `packages/ziro-core/src/ziro/config_doctor/effects.py` (`RESPONSE_FORMAT = "spawns of this subagent are refused until the schema is fixed"`)
- Test: `tests/test_config_doctor.py`

**Interfaces:**
- Consumes: `schema_problem` (B1), `parse_agent_md` (`ziro/core/agent_md.py`), `_subagents_root` (`ziro/core/agent_profiles.py:110`).
- Produces: `def check_subagent(f: ConfigFile, ctx: Context) -> list[Issue]`: when frontmatter has `response_format` and `schema_problem` returns a message, one `Issue(str(f.path), None, f.layer, "error", "response_format", <message>, E.RESPONSE_FORMAT)`; else `[]`.

- [x] **Step 1: Write the failing tests** (follow the existing layer fixtures in `tests/test_config_doctor.py`)
  - `test_doctor_reports_invalid_response_format`: project layer `.subagents/x.agent.md` with `response_format: {type: array}`; `run_doctor()` has one error issue with `path == "response_format"`, message `response_format root must be type: object`, effect `E.RESPONSE_FORMAT`.
  - `test_doctor_accepts_valid_response_format_and_counts_file`: valid schema; no issue for that file; `files_checked` grew by 1.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_config_doctor.py -q -k response_format`
- [x] **Step 3: Implement**.
- [x] **Step 4: Run, verify PASS** plus `uv run pytest tests/test_config_doctor.py tests/test_config_doctor_core.py tests/test_config_doctor_cli.py -q`.
- [x] **Step 5: Commit** `git commit -m "feat(doctor): report invalid subagent response_format schemas"`

### Task B6: Gates + PR B

- [x] **Step 1:** Add one line to the `AGENTS.md` "Subagents (F09)" bullets: `response_format` (frontmatter or spawn/dispatch arg, JSON Schema object, at most 32 KB, no remote `$ref`) adds a `submit_result` tool answered in `dynamic_tool_node` (no F06 gate), 2 retries, `ziro/subagents/structured.py`; the result rides `SubagentRunResult.structured` and the `ToolMessage` is its JSON.
- [ ] **Step 2:** Follow `docs/superpowers/plans/2026-10-28-wave13-runbook.md` for gates and the PR (branch `feat/wave13-f44-b-structured`, base `feat/wave13-f44-a-fork`; title `feat: F44 structured subagent results (response_format)`).

---

# PR C: `/side` (branch `feat/wave13-f44-c-side`, base `feat/wave13-f44-b-structured`)

### Task C1: Extract the agent node's prompt and input builders

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (`agent_node` lines 373-451 move into two module functions; F54's `<env>` block code moves with them)
- Test: `tests/test_side_question.py` (new)

**Interfaces:**
- Produces:
  - `def render_system_prompt(profile: ProfileLike, registry: ToolRegistry, configurable: Mapping[str, object], state: Mapping[str, object], *, budget_note: str = "") -> str`: everything from `namespaces = ...` through the budget note and F54's `<env>` block (rendered from `state["context"]["env"]`), in today's order.
  - `class ModelInput(NamedTuple): raw: list[BaseMessage]; messages: list[BaseMessage]; sent_kinds: set[str]; stubbed: list[tuple[int, str]]`.
  - `def model_input(messages: Sequence[BaseMessage], *, model: str | None, provider: str | None, thread_id: str | None) -> ModelInput`: the empty-AI / step-limit / hook-block filter, `_strip_malformed_thinking`, `_pair_tool_calls`, `merge_context_messages` (that list is `raw`), then `prepare_for_model`.
  - `agent_node` calls both and is otherwise unchanged.

- [x] **Step 1: Write the failing test** `test_agent_node_uses_render_system_prompt`: run one turn through `TurnRunner` with injected `SpecProfile(AgentSpec(name="echo", system_prompt="You are Echo."))`, MagicMock llm, `MemorySaver` (pattern `tests/test_runner_injection.py`); take the `SystemMessage` the llm got; recompute `render_system_prompt(runner.profile, runner._registry, runner.config["configurable"], <latest checkpoint values>)` and assert equal; recompute `model_input(<checkpoint messages before the reply>, model=runner.active_model, provider=runner.active_provider, thread_id=runner.thread_id).messages` and assert it equals the non-system part of the llm input.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_side_question.py::test_agent_node_uses_render_system_prompt -q` (ImportError).
- [x] **Step 3: Implement** the extraction (move, do not rewrite).
- [x] **Step 4: Run, verify PASS** plus the agent-node regressions: `uv run pytest tests/test_runner.py tests/test_runner_injection.py tests/test_tools.py tests/test_tui_snapshots.py -q` and F54's env-block tests.
- [x] **Step 5: Commit** `git commit -m "refactor(graph): extract render_system_prompt and model_input from agent_node"`

### Task C2: `runtime/side.py`

**Files:**
- Create: `packages/ziro-core/src/ziro/runtime/side.py`
- Test: `tests/test_side_question.py`

**Interfaces:**
- Consumes: `latest_values` (A1), `render_system_prompt`, `model_input` (C1), `extract_text` (`ziro/graph/state.py`).
- Produces:
  - `SIDE_PREAMBLE = "[Side question. Answer from the conversation so far. No tools are available.]"`; `NOTHING_YET = "Nothing to ask about yet: this thread has no messages."`
  - `def drop_dangling(messages: Sequence[BaseMessage]) -> list[BaseMessage]`.
  - `def side_request(system_prompt: str, messages: Sequence[BaseMessage], prior: Sequence[tuple[str, str]], question: str, *, model: str | None, provider: str | None, thread_id: str | None) -> list[BaseMessage]`: `[SystemMessage(system_prompt), *model_input(drop_dangling(messages), ...).messages, *(HumanMessage(f"{SIDE_PREAMBLE}\n{q}"), AIMessage(a) for each prior), HumanMessage(f"{SIDE_PREAMBLE}\n{question}")]`.
  - `async def side_question(thread_id: str, question: str, *, prior: Sequence[tuple[str, str]], checkpointer: BaseCheckpointSaver, llm: BaseChatModel, profile: ProfileLike, registry: ToolRegistry, config: RunnableConfig, model: str | None, provider: str | None) -> str`: `values = await latest_values(...)`; no values or no messages: `raise ValueError(NOTHING_YET)`; `cfg = RunnableConfig({**config, "run_name": "ziro-side", "tags": [*(config.get("tags") or []), "side"]})`; `resp = await asyncio.to_thread(llm.invoke, request, cfg)`; return `extract_text(resp.content)`. Never calls `bind_tools`, never writes.

`drop_dangling` (non-obvious):

```python
out = list(messages)
while out:
    i = len(out)
    while i > 0 and isinstance(out[i - 1], ToolMessage):
        i -= 1
    head = out[i - 1] if i > 0 else None
    calls = (head.tool_calls or []) if isinstance(head, AIMessage) else []
    if not calls:
        return out[:i]                      # orphan trailing tool results go too
    answered = {getattr(m, "tool_call_id", None) for m in out[i:]}
    if all(c.get("id") in answered for c in calls):
        return out
    out = out[: i - 1]                      # drop the dangling AI and its partial results, re-check
return out
```

- [x] **Step 1: Write the failing tests**
  - `test_drop_dangling_cases`: `[H, AI(c1), T(c1), AI(c2,c3), T(c2)] -> [H, AI(c1), T(c1)]`; `[H, AI("a")]` unchanged; `[H, AI(c1), T(c1)]` unchanged; `[T(cx)] -> []`.
  - `test_side_request_shape`: system first; prior pair rendered as `HumanMessage(SIDE_PREAMBLE + "\nq1")`, `AIMessage("a1")`; last message `SIDE_PREAMBLE + "\nwhat now?"`.
  - `test_side_answer_reflects_conversation_and_checkpoint_unchanged`: real `TurnRunner` (C1 pattern); one turn `"my cat is Miso"` -> `"noted"`; snapshot `before = [(t.checkpoint, t.metadata) async for t in saver.alist(thread_config(tid))]`; `llm.invoke` now returns `AIMessage("Miso")`; call `side_question(tid, "what is my cat?", prior=[], checkpointer=saver, llm=runner.spawn_ctx.llm, profile=runner.profile, registry=runner._registry, config=runner.config, model=runner.active_model, provider=runner.active_provider)` returns `"Miso"`; the request contains a `HumanMessage` with `my cat is Miso`; `after == before`; `load_index()` unchanged.
  - `test_side_binds_no_tools`: `llm.bind_tools.call_count` unchanged by the side call; `"tools" not in llm.invoke.call_args.kwargs`.
  - `test_side_tags_side_for_langfuse`: config passed to `invoke` has `"side" in cfg["tags"]` and `cfg["run_name"] == "ziro-side"`.
  - `test_side_system_prompt_matches_agent_node`: the side request's `SystemMessage.content` equals the turn's `SystemMessage.content`, and the turn's history messages are a prefix of the side request after the system message.
  - `test_side_drops_trailing_dangling_tool_call`: seed a checkpoint ending with `AIMessage("", tool_calls=[{"id":"d1",...}])` via `graph.aupdate_state(..., as_node="agent")`; the side request has no message with `tool_calls` id `d1`.
  - `test_second_side_question_sees_first`: `prior=[("q1","a1")]`; request includes `AIMessage("a1")` before the final question.
  - `test_side_on_empty_thread_raises`: new thread id: `ValueError` with `Nothing to ask about yet: this thread has no messages.`
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_side_question.py -q`
- [x] **Step 3: Implement**.
- [x] **Step 4: Run, verify PASS**.
- [x] **Step 5: Commit** `git commit -m "feat(side): tool-less side question over the settled checkpoint"`

### Task C3: Runner, REPL session and the `/side` command

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.side_question` next to `fork`)
- Modify: `packages/ziro-cli/src/ziro_cli/commands/session.py` (`ChatSession.side_question`; field `side_history: dict[str, list[tuple[str, str]]] = field(default_factory=dict)`)
- Modify: `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_side`, `_side_coro`; register after `fork`; add `"side"` to `SAFE_WHILE_BUSY_COMMANDS`)
- Test: `tests/test_side_question.py`

**Interfaces:**
- Consumes: `side_question` (C2).
- Produces:
  - `async def TurnRunner.side_question(self, question: str, prior: Sequence[tuple[str, str]]) -> str` (uses `self._checkpointer`, `self.spawn_ctx.llm`, `self.profile`, `self._registry`, `self._config`, `self.active_model`, `self.active_provider`).
  - `async def ChatSession.side_question(self, question: str, prior: Sequence[tuple[str, str]]) -> str` (uses `self.checkpointer`, `self.llm`, `self.profile`, `self.tool_registry`, `self.config`, `self.active_model`, `self.active_provider`).
  - `Command("side", "Ask a side question about this conversation (no tools, not saved).", _side, usage="/side [question]", interactive_only=True, category="session")`.
  - REPL `_side`: no arg: last pair of `session.side_history[thread_id]` printed as `[side] {answer}`, or `No side question yet: /side <question>`; with a question: `pending_coro = _side_coro(...)` which awaits `session.side_question(q, history)`, appends `(q, answer)`, prints `"[side] " + answer` with `markup=False`; an exception prints `[side] Side question failed: {exc}` with `markup=False`, history untouched.

- [x] **Step 1: Write the failing tests**
  - `test_side_registered_interactive_only_and_safe_while_busy`.
  - `test_chat_once_refuses_side`: `asyncio.run(chat_once.run("u", "/side hi", None))` returns `{"error": "/side is interactive-only (not supported in single-shot)", ...}`.
  - `test_repl_side_prints_prefixed_and_reshows_last` (fake session with async `side_question` returning `"A1"`, `thread_id="t1"`, `side_history={}`): `/side q1` then await `pending_coro`: console text `[side] A1`; `side_history == {"t1": [("q1","A1")]}`; `/side` prints `[side] A1` again; on a fresh session `/side` prints `No side question yet: /side <question>`.
  - `test_repl_side_prints_brackets_literally` (Review Focus 5): answer `"[bold]x[/b]"` prints literally with no `MarkupError`.
  - `test_repl_side_failure_keeps_history`: fake raises `RuntimeError("boom")`; console `[side] Side question failed: boom`; history empty.
  - `test_runner_side_question_wires_live_llm`: real runner after one turn; `await runner.side_question("q", [])` returns the mock's text and `llm.invoke` was called with a list whose last item content starts with `SIDE_PREAMBLE`.
- [x] **Step 2: Run, verify FAIL** `uv run pytest tests/test_side_question.py -q -k "registered or chat_once or repl or runner_side"`
- [x] **Step 3: Implement**.
- [x] **Step 4: Run, verify PASS** plus `uv run pytest tests/test_commands.py tests/test_tui.py -q`.
- [x] **Step 5: Commit** `git commit -m "feat(side): /side in the REPL and side_question on runner and session"`

### Task C4: TUI `/side` overlay

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/tui/screens/info_modals.py` (`SideAnswerModal`)
- Modify: `packages/ziro-cli/src/ziro_cli/tui/app.py` (`_side_history: dict[str, list[tuple[str, str]]]` in `__init__`; `side` branch in `_handle_command` right after `assert self.runner is not None` at line 2084; `_side_worker`)
- Test: `tests/test_side_question.py`, `tests/test_tui_snapshots.py`

**Interfaces:**
- Consumes: `TurnRunner.side_question` (C3).
- Produces:
  - `class SideAnswerModal(ModalScreen[None])`, `__init__(self, earlier: Sequence[tuple[str, str]], question: str, answer: str | None)`; `BINDINGS = [Binding("escape", "dismiss"), Binding("enter", "dismiss"), Binding("space", "dismiss")]`; CSS `align: center bottom`; box with title `Side question (not saved)`, each earlier pair as two dim `Static`s (`Q: ...`, `A: ...`, `markup=False`), the current `Q:` and an answer `Static` showing `Thinking...` until set; hint `Space, Enter or Esc closes`; `def set_answer(self, text: str) -> None`; `def set_error(self, text: str) -> None` (no-ops when not mounted).
  - `_handle_command` `side` branch: `tid = self.runner.thread_id`; `history = self._side_history.setdefault(tid, [])`; no arg: show `SideAnswerModal(history[:-1][-5:], *history[-1])` or write `No side question yet: /side <question>`; with a question: `modal = SideAnswerModal(history[-5:], arg, None)`, `push_screen(modal)`, `self.run_worker(self._side_worker(tid, arg, modal), group="side", exclusive=False)`. Never touches `_busy`, never queues.
  - `async def _side_worker(self, thread_id: str, question: str, modal: SideAnswerModal) -> None`: `prior = list(self._side_history[thread_id])`; `answer = await self._submit(self.runner.side_question(question, prior))`; append `(question, answer)` to `self._side_history[thread_id]` (captured id, even if the thread switched or the modal closed); `modal.set_answer(answer)`. On exception: `modal.set_error(f"Side question failed: {printable_ascii(str(exc))}")`.

- [ ] **Step 1: Write the failing tests** (fake runner on `_SnapRunner` from `tests/test_tui_snapshots.py` with async `side_question` recording `(question, prior)`)
  - `test_tui_side_opens_overlay_while_busy`: `app._busy = True`; `await app._handle_command("/side what?")`; `isinstance(app.screen, SideAnswerModal)`; after workers settle, the answer `Static` shows the fake answer and `app._side_history["t1"] == [("what?", "A")]`; `app._busy` still True.
  - `test_side_overlay_closes_on_space_enter_esc`: parametrize `space`, `enter`, `escape`: after the press, `app.screen` is no longer a `SideAnswerModal`.
  - `test_side_answer_after_dismiss_is_kept` (Review Focus 2): fake `side_question` awaits an `asyncio.Event`; dismiss the modal; set the event; no exception; history has the pair.
  - `test_tui_side_does_not_cancel_running_turn` (Review Focus 2): start a long dummy worker with `exclusive=True` (the turn worker's group) awaiting an event; run `/side q`; the dummy worker is still running (`not worker.is_cancelled`) after the side answer arrives.
  - `test_tui_side_reshow_and_empty`: `/side` with no history writes `No side question yet: /side <question>`; after one Q&A, `/side` shows a modal whose current answer is the last one.
  - `test_tui_side_error_in_overlay`: fake raises `RuntimeError("down")`; the answer `Static` reads `Side question failed: down`; history empty.
  - `tests/test_tui_snapshots.py::test_side_overlay`: `run_before` pushes `SideAnswerModal([("Which file?", "app.py")], "What did we decide?", "Use the sqlite saver.")`; `snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)`.
- [ ] **Step 2: Run, verify FAIL** `uv run pytest tests/test_side_question.py -q -k tui` and `uv run pytest tests/test_tui_snapshots.py::test_side_overlay -q`
- [ ] **Step 3: Implement**.
- [ ] **Step 4: Generate the baseline on Linux and verify**: `uv run pytest tests/test_tui_snapshots.py::test_side_overlay --snapshot-update -q`, inspect the SVG, rerun without the flag, then `uv run pytest tests/test_side_question.py tests/test_tui_snapshots.py tests/test_tui_silence.py -q`. Expected: PASS, no other baseline changed.
- [ ] **Step 5: Commit** `git commit -m "feat(side): TUI side-question overlay"`

### Task C5: Hermetic e2e for `/side`

**Files:**
- Modify: `tests/e2e/hermetic/test_g6_fork_side.py`

**Interfaces:**
- Consumes: the TUI `/side` path (C4), harness `Sandbox.tui`, `Match`, `say` (`tests/e2e/hermetic/scripted_model.py`).

- [ ] **Step 1: Write the test** `test_tui_side_question_sends_no_tools_and_saves_nothing` (`@requires_tui_test`): `model.add(say("NOTED-1", when=Match(last_user="my cat is Miso")))`; `tui.submit("my cat is Miso")`; `tui.wait_text("NOTED-1")`; `model.add(say("SIDE-MISO", when=Match(last_user="what is my cat")))`; `tui.submit("/side what is my cat?")`; `tui.wait_text("SIDE-MISO")`; `req = model.chat_requests[-1]`; `req.tool_names == []`; some message text in `req.messages` contains `my cat is Miso`; press Escape; `model.add(say("NEXT", when=Match(last_user="next")))`; `tui.submit("next")`; `tui.wait_text("NEXT")`; the last request's messages contain no `what is my cat` and no `SIDE-MISO`; `tui.quit() == 0`; `assert_consumed()`.
- [ ] **Step 2: Run, verify it passes** (C4 already implemented): `uv run pytest tests/e2e/hermetic/test_g6_fork_side.py -q`. If it fails, fix the product code, not the test.
- [ ] **Step 3: Commit** `git commit -m "test(side): hermetic e2e for /side"`

### Task C6: Gates + PR C

- [ ] **Step 1:** Add one line to `AGENTS.md` "TUI" section: `/side <q>` asks a tool-less side question (`ziro/runtime/side.py`): reads the latest checkpoint read-only, drops a dangling tool-call tail, reuses `render_system_prompt`/`model_input` from `graph/nodes.py` for prefix caching; TUI runs it via `_submit` with the model call in a worker thread; nothing is saved.
- [ ] **Step 2:** Follow `docs/superpowers/plans/2026-10-28-wave13-runbook.md` for gates and the PR (branch `feat/wave13-f44-c-side`, base `feat/wave13-f44-b-structured`; title `feat: F44 /side side questions`).
