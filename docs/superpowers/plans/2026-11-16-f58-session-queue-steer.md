# F58 Session Queue and `/steer` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Everything typed or prepared while the agent is busy waits in one visible, editable `SessionQueue`, and `/steer <text>` reaches the running turn before its next model call as a persisted user message.

**Architecture:** A thread-safe in-memory queue in core (`ziro/queue/session.py`) replaces the TUI's three pending lists and the REPL's `InflightBuffer`. The graph reads steers only through a `SteerSource` in `configurable`, at the top of `agent_node`, and persists them as `HumanMessage`s tagged `ziro_steer` ahead of the reply. The node records the tokens it delivered in a per-turn state channel; at turn end the front-end closes that turn's steer handle, reads the channel, and settles the rest back to the front of the queue.

**Tech Stack:** Python 3.11, LangGraph, Textual, pytest (`-n 8`), mypy.

**Spec:** `docs/superpowers/specs/2026-11-15-session-queue-steer-design.md` (cited as "spec N.M"). Read it with this plan.

## Global Constraints

- Never write stdout or stderr from the graph background thread (AGENTS.md). `take`/`drop` on the steer source fire no callback.
- No em-dashes in user-facing text (notices, command output, docs).
- `uv run mypy .` stays clean; no declared `Any` where a concrete type exists.
- `RunnableConfig` parameters are annotated exactly `RunnableConfig`.
- UI snapshots regenerate on Linux only, and only if the queue panel is visible in one (it is hidden when the queue is empty).
- Today's ordering behaviour is kept (spec requirement 7). Tests that only assert behaviour pass unedited. Tests that poke fields this plan removes are ported, assertion for assertion, in the task that removes the field, and only those: `tests/test_tui.py:833,839,851,886-888,916,917,4313,4342,4411,4418`, `tests/test_instant_tui.py:153,180,190`, `tests/test_monitor_wake.py:209,415,641`, `tests/test_plugin_pr6_fb12_review.py:295,297`, `tests/test_queue.py:15`. Each ported test keeps its name and its assertion, written against `SessionQueue`.
- `STEER_NOTE` is exactly: `[The user sent this while you were working. Take it into account and continue the current task. Do not start over.]` followed by a blank line, then the text.
- REPL full-queue line is exactly: `queue full (16), line not queued` (the number is `inflight_max_depth`).
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.
- Branch `feat/f58-session-queue-steer` off master. Before any push or PR, map `git config user.email` to its gh account (hRupanjan or Nature-RupanjanHari), `gh auth switch -u <that account>` and confirm with `gh api user -q .login`.
- Timing bounds (the 5 s stop wait, the 2 s token re-read, the 1 s REPL poll) are named module or class constants that tests can shrink; no test sleeps for the production value.

## Deviations from the spec (decided here, flag in the PR)

- The seam is one `configurable` key, `steer_source`, holding an object with `take()` and `drop(id)`, instead of a bare `take_steers` callable. `drop` lets the node discard a guard-blocked steer so it is not restored and re-sent. F47's `SteerInbox` implements the same protocol.
- `take()` returns `Steer` records (`id`, `text`, `source`, spec 4.7 item 2), not `QueueItem`.
- `settle` always runs on the front-end's own thread. The runner only reports what was delivered; it never touches the queue.
- **Delivery is confirmed by a per-turn state channel, not by scanning messages for ids.** Each steer carries a uuid `token`; the node writes the tokens it delivered to `steers_delivered` in the same update as the steer messages, and that channel is reset at turn start like `turn_notices`. Scanning the whole thread for small int ids would match old steers after a resume or thread switch (losing a new one) and would miss a steer compacted mid-turn (sending it twice). The int `id` is for display and `/queue` only.
- **One steer handle per turn.** `agent_node` is a sync node on an executor thread and outlives a `/stop`. The front-end opens a `TurnSteers` handle per turn and `settle` closes it under the lock, so a late `take()` from a cancelled node returns nothing.
- **`deliver_when: all_idle` in the REPL polls.** The REPL has no subagent-done push, so its consumer waits on the queue event with a 1 s timeout and re-checks for running background subagents.
- **`all_idle` holds only lines queued mid-turn** (user decision 2026-11-17). Spec 4.5 says "typed messages wait"; a line typed while no turn runs is sent at once in both front-ends, as the TUI does today. The exception: when a held line is already waiting, an idle line queues behind it and is held with it (not exempt), so the user's lines keep the order they were typed in (spec requirement 7).
- **Two `InflightBuffer` tests are deleted, not ported** (user decision 2026-11-17): `test_inflight_backpressure_blocks_then_unblocks` and `test_inflight_per_thread_isolation`. A full queue now rejects the line, and the queue has no thread key.
- **A queued or idle steer never goes through command parsing.** A popped `steer` item and an idle `/steer` go straight to a turn, so text starting with `/` or `#` is not lost to `Unknown command` (spec requirement 4).
- **The TUI builds its queue before it has a profile** and sets `max_messages` in `attach_runner` (boot mode has no runner).
- **`/steer` and `/queue` are front-end branches**, registered only for help and suggestions, because a registry handler receives only `runner`.
- **`Agent.achat`/`chat` cannot hand back a late steer** (they return only the reply). `steer()` still returns `True` during them; a steer that arrives after the last model call is dropped with a logged warning. `aturn` and `astream` hand it back (spec 4.6 names `TurnResult.undelivered_steers`).
- **A steer passes `UserPromptSubmit` hooks at the seam** (user decision 2026-11-17; the spec names only the input guard). Guard first, then the hook; a block drops the steer with a `steer blocked by hook: <reason>` notice.

## Review Focus

1. **A steer taken by a step that never commits, or by a node that outlives `/stop`** (model error, `/stop` mid-stream, recursion limit). Expected: the steer is back at the front of the queue and runs next as a normal message, without the note. Tests: Task 3 `test_failed_step_restores_steer`, Task 5b `test_stop_mid_stream_restores_steer`, Task 1 `test_closed_handle_take_returns_nothing`.
2. **The steer makes the turn look new.** A steer must not re-run the turn-start refresh (session start, hook context, budgets), reset the tool-round budget, move `turn_from`, or cut the turn's reply. It does fire `pre_turn` (UserPromptSubmit) on its own text, marked `event_data["steer"] = True` (user decision 2026-11-17), so prompt-gating hooks see it; `test_hook_sees_the_steer_text_and_allows_it` pins the marker. Tests: Task 2 `test_steer_is_not_turn_start`, `test_turn_reply_spans_steer`, Task 3 `test_steer_keeps_tool_round_budget`.
2a. **A resumed thread or a mid-turn compaction.** An old steer in history must not confirm a new one; a steer folded into the summary mid-turn must not be sent again. Tests: Task 3 `test_resume_old_steer_does_not_confirm_new`, `test_compaction_mid_turn_does_not_resend_steer`.
3. **Steer while an approval prompt is open.** Delivered after the answer, never into the prompt. Test: Task 3 `test_steer_during_open_prompt_delivered_after_answer`.
4. **Thread or agent switch with steers waiting.** They are dropped and counted, not delivered into the new thread; turn-end settle happens before any deferred switch. Tests: Task 5b `test_settle_before_deferred_switch`, Task 7 `test_thread_switch_clears_steers`, `test_repl_agent_command_mid_turn_is_queued`.
5. **Concurrent `put` from the UI and `take` from the graph thread.** No lost or doubled item, no callback on the graph thread. Test: Task 1 `test_concurrent_put_and_take`, `test_take_fires_no_callback`.

---

### Task 1: `SessionQueue`

**Files:**
- Create: `packages/ziro-core/src/ziro/queue/session.py`
- Create: `packages/ziro-core/src/ziro/graph/steer.py` (only the `Steer` record and `SteerSource` protocol here; Task 2 adds the rest)
- Test: `tests/test_session_queue.py`

**Interfaces:**
- Produces, in `ziro.graph.steer`:
  - `@dataclass(frozen=True) class Steer: id: int; token: str; text: str; source: Literal["user", "parent", "peer"] = "user"` (`token` is a uuid4 hex set by `put`; `id` is display only)
  - `class SteerSource(Protocol): def take(self) -> list[Steer]: ...; def drop(self, steer_id: int) -> None: ...`
- Produces, in `ziro.queue.session`:
  - `Kind = Literal["steer", "message", "reinvoke", "wake"]`; `CLASS_ORDER = ("steer", "message", "reinvoke", "wake")`.
  - `@dataclass class QueueItem: id: int; kind: Kind; payload: str | HumanMessage; created_at: float; in_flight: bool = False; token: str = ""; order: int = 0` (`token` is the uuid4 hex `put` sets on a `steer`, empty for other kinds; `order` is the explicit order key `up` rewrites, initialised to `id`)
  - `class SessionQueue(max_messages: int = 16)`, one `threading.Lock`, all methods non-blocking, ids from a counter starting at 1. `max_messages` is a public attribute the front-end may set after construction (the TUI builds the queue before it has a profile, Task 5a):
    - `put(kind, payload) -> QueueItem | None` (`None` only for a `message` past `max_messages`).
    - `begin_drain() -> int`: newest id, `0` when empty.
    - `pop_next(upto: int, *, hold_messages: bool = False) -> QueueItem | None`: a waiting steer whatever its id; otherwise the first item with `id <= upto` by `CLASS_ORDER` then id. Skips in-flight items, and `message` items when `hold_messages`.
    - `begin_turn() -> TurnSteers`: a per-turn handle that satisfies `SteerSource`. `handle.take()` marks waiting steers in flight for that handle, oldest first; `handle.drop(id)` removes one of its in-flight steers. Neither fires callbacks. Once closed, `take()` returns `[]`.
    - `close_turn(handle) -> None`: closes the handle under the lock (no more takes).
    - `settle(handle, delivered: set[str]) -> None`: closes the handle if open; its in-flight steers whose `token` is in `delivered` are removed, the others go back to waiting with their original ids and order.
    - `clear(kinds: set[Kind]) -> int`: removes waiting and in-flight items of those kinds; returns the count of steers removed.
    - `items() -> list[QueueItem]` (pop order), `drop_item(id) -> bool`, `edit(id, text) -> bool`, `up(id) -> bool`. `edit`/`up` apply to waiting `steer`/`message` items only. `up` gives the item the smallest id in its class (renumber is not needed: store an explicit order key).
    - `count(kind: Kind | None = None) -> int`, `__len__`.
    - `has_ready(*, hold_messages: bool = False) -> bool`: whether `pop_next(begin_drain(), hold_messages=...)` would return an item.
    - `on_change(cb: Callable[[], None]) -> Callable[[], None]` (returns unsubscribe). Fired after the lock is released, from `put`, `pop_next` (when it returns an item), `settle`, `clear`, `drop_item`, `edit`, `up`.

- [ ] **Step 1: Port the ordering cases first.** Read the ordering assertions in `tests/test_queue.py`, `tests/test_tui.py`, `tests/test_instant_tui.py`, `tests/test_monitor_wake.py` (typed lines before re-invokes before wakes, FIFO in a class, a failed item does not lose the rest, a line typed mid-drain waits behind what the drain took). Write each as a pure `SessionQueue` test in `tests/test_session_queue.py`, plus:

```python
def test_class_order_and_fifo():
    q = SessionQueue()
    w = q.put("wake", HumanMessage("w")); r = q.put("reinvoke", HumanMessage("r"))
    m1 = q.put("message", "a"); m2 = q.put("message", "b")
    upto = q.begin_drain()
    assert [q.pop_next(upto).id for _ in range(4)] == [m1.id, m2.id, r.id, w.id]

def test_line_typed_mid_drain_waits_for_next_drain():
    q = SessionQueue(); q.put("wake", HumanMessage("w")); upto = q.begin_drain()
    late = q.put("message", "late")
    assert q.pop_next(upto).kind == "wake" and q.pop_next(upto) is None
    assert q.pop_next(q.begin_drain()).id == late.id

def test_steer_pops_first_even_past_upto():
    q = SessionQueue(); q.put("message", "a"); upto = q.begin_drain()
    s = q.put("steer", "fix"); assert q.pop_next(upto).id == s.id

def test_cap_applies_to_messages_only():
    q = SessionQueue(max_messages=1); assert q.put("message", "a")
    assert q.put("message", "b") is None and q.put("steer", "s") and q.put("wake", HumanMessage("w"))

def test_settle_restores_undelivered_at_front():
    q = SessionQueue(); a = q.put("steer", "a"); b = q.put("steer", "b"); t = q.begin_turn()
    taken = t.take(); assert [s.id for s in taken] == [a.id, b.id]
    q.settle(t, {taken[0].token}); assert [i.id for i in q.items()] == [b.id] and not q.items()[0].in_flight

def test_take_skips_in_flight_and_drop_removes():
    q = SessionQueue(); a = q.put("steer", "a"); t = q.begin_turn(); t.take(); assert t.take() == []
    t.drop(a.id); q.settle(t, set()); assert len(q) == 0

def test_closed_handle_take_returns_nothing():
    q = SessionQueue(); t = q.begin_turn(); q.settle(t, set()); q.put("steer", "late")
    assert t.take() == [] and q.items()[0].kind == "steer" and not q.items()[0].in_flight

def test_take_fires_no_callback():
    q = SessionQueue(); q.put("steer", "a"); calls = []; q.on_change(lambda: calls.append(1))
    t = q.begin_turn(); t.take(); t.drop(1); assert calls == []

def test_has_ready(): ...                         # empty -> False; only a message + hold_messages=True -> False; a wake + hold -> True; only an in-flight steer -> False
def test_clear_by_kind_counts_steers(): ...      # clear({"steer","reinvoke","wake"}) keeps messages, returns 1 for one steer
def test_edit_drop_up(): ...                      # edit a message; up moves it to the front of its class; in-flight steer refuses edit/up
def test_concurrent_put_and_take(): ...           # 4 threads put 500 steers each while one thread loops begin_turn/take/settle(all tokens): every token delivered exactly once
```

- [ ] **Step 2: Run** `uv run pytest tests/test_session_queue.py -q`. Expected: FAIL, module not found.
- [ ] **Step 3: Implement** `Steer`, `SteerSource` and `SessionQueue` with the interfaces above. Keep items in one list under the lock; sort on `(CLASS_ORDER.index(kind), order_key)` when popping.
- [ ] **Step 4: Run** the same command. Expected: PASS. Then the full suite and mypy.
- [ ] **Step 5: Commit** `feat(queue): SessionQueue, one ordered queue for steers, messages, re-invokes and wakes`.

### Task 2: Steer tag, note and the turn-boundary rule

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/state.py:98-160` (tag, `is_turn_boundary_human`, `is_turn_start`, `collect_turn_reply` at `:158`, which feeds `TurnResult.reply` at `runtime/runner.py:1613` and the REPL at `main.py:520`: a boundary scan)
- Modify: `packages/ziro-core/src/ziro/graph/steer.py`
- Modify (classify each caller): `graph/nodes.py:289,320,599,785`, `graph/graph.py:272`, `graph/refs_node.py:70`, `context/node.py:54-82`, `context/providers.py:173-225`, `subagents/orchestrator.py:485`, `state/fork.py:59`, `memory/extract.py:179,233,329`, `compaction/node.py:80`, `compaction/summarizer.py:44`, `ziro_cli/tui/app.py:1347,1373,3325,3336`, `ziro_cli/commands/builtins.py:88,484,491`
- Test: `tests/test_steer_tag.py`

**Interfaces:**
- Produces, in `ziro.graph.state`: `STEER = "ziro_steer"` (not in `_SYNTHETIC_HUMAN_TAGS`); `is_steer(m: object) -> bool`; `is_turn_boundary_human(m: object) -> bool` (a human message that is neither synthetic nor a steer).
- Produces, in `ziro.graph.steer`: `STEER_NOTES: dict[str, str]` with key `"user"` holding the exact note from Global Constraints (F47 adds `"parent"`); `steer_message(s: Steer) -> HumanMessage` (`content = STEER_NOTES[s.source] + "\n\n" + s.text`, `additional_kwargs={STEER: s.token}`); `strip_steer_note(m: BaseMessage) -> str`. (No message-scanning helper for delivery: Task 3's `steers_delivered` channel is the record, spec 4.7 item 4.) `steer.py` keeps its module level free of `ziro.graph.state` (import `STEER` inside the functions that need it): `ziro.queue.session` imports `Steer` and the TUI builds the queue at boot, before the first paint.

The rule (spec 4.3): a caller that finds where the current turn began, or resets a per-turn budget, uses `is_turn_boundary_human`. A caller that reads content (compaction, memory, export, `/save`, resume replay, titles) keeps `is_synthetic_human`. The fork-point scan (`state/fork.py`) asks whether the next message starts a new turn, so it is a boundary scan and so keeps steers. When unsure, a caller that iterates backwards to find "the latest user message" is a boundary scan.

- [ ] **Step 1: Write the failing tests**

```python
def test_steer_is_not_turn_start():
    msgs = [HumanMessage("task"), AIMessage("", tool_calls=[...]), ToolMessage("ok", tool_call_id="1"),
            steer_message(Steer(1, "t1", "use pytest"))]
    assert not is_turn_start(msgs)

def test_steer_kept_by_compaction_and_memory_inputs():
    m = steer_message(Steer(2, "t2", "keep the API"))
    assert not is_synthetic_human(m)
    assert "keep the API" in render_for_summary([HumanMessage("x"), m])     # the summarizer input builder at compaction/summarizer.py:44
    assert m in extraction_messages([HumanMessage("x"), m])                  # memory/extract.py:179 input selection

def test_steer_message_shape_and_ids():
    m = steer_message(Steer(7, "t7", "hi")); assert m.content.startswith(STEER_NOTES["user"]) and m.content.endswith("hi")
    assert m.additional_kwargs[STEER] == "t7" and strip_steer_note(m) == "hi"

def test_turn_reply_spans_steer(): ...  # [human, ai("part one"), tool, steer, ai("part two")]: collect_turn_reply returns both parts

def test_turn_from_skips_steer(): ...   # the "latest real user message" helper used at nodes.py:599 returns the original task index, not the steer's
```

Use the real function names at each cited line; where the selection is inline, extract it into a small named helper in the same module so the test can call it.

- [ ] **Step 2: Run** `uv run pytest tests/test_steer_tag.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the tag, helpers and note, then go through every caller listed under Files and switch the boundary scans to `is_turn_boundary_human`. Transcripts (TUI replay at `app.py:3325-3336`, `/save` in `builtins.py`) render a steer as a user line prefixed `steer:` with `strip_steer_note`. List each caller and its class (boundary or content) in the commit body.
- [ ] **Step 4: Run** the test file, then the full suite and mypy. Expected: PASS, no other test changed.
- [ ] **Step 5: Commit** `feat(graph): ziro_steer tag; turn-boundary scans skip a steer, content scans keep it`.

### Task 3: The `agent_node` seam

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py:458-472` (new `input_guard` param), `:586-600` (take steers, build request), all three model `invoke` sites (`:622`, `:633`, `:653`; the media-resend one rebuilds `clean_messages`, so the steers are added there too), and every return path that carries `response`
- Modify: `packages/ziro-core/src/ziro/graph/state.py` (`AgentState.steers_delivered: list[str]`, plain overwrite, next to `turn_notices` at `:220`)
- Modify: `packages/ziro-core/src/ziro/graph/graph.py:586-616` (build `evaluator` before `make_agent_node`; pass `input_guard=evaluator if policies.enable_input_guard else None`)
- Test: `tests/test_steer_graph.py`

**Interfaces:**
- Consumes: `SteerSource`, `steer_message`, `STEER` (Tasks 1-2); `GuardrailEvaluator.evaluate_input(text) -> (blocked, reason, category)`.
- Produces: `make_agent_node(..., input_guard: GuardrailEvaluator | None = None)`. Config key `"steer_source"` (`SteerSource`), read as `cfg.get("steer_source")`. State channel `steers_delivered: list[str]` (tokens), reset to `[]` wherever a turn's input resets `turn_notices`. The reset is an optimisation only: the cut-off resume (`_run_turn(None)`, `runner.py:1567`) and `Command` rounds do not reset it, which is harmless because `settle` only matches tokens of the handle's own in-flight steers.

Behaviour, in order, at the top of the node before the retry loop:
1. `source = cfg.get("steer_source")`; `steers = source.take() if source else []`.
2. For each steer, if `input_guard` blocks the text: `source.drop(s.id)` and add `f"steer blocked: {reason}"` to `turn_notices`. Otherwise `steer_message(s)`.
3. The steer messages go into the request after `clean_messages` and before `tail`, and into the update as `{"messages": [*steer_msgs, response, ...], "steers_delivered": [*state.get("steers_delivered", []), *tokens]}` on every path that returns the model's response (including the empty-reply nudge and fallback paths). A path that raises returns nothing, so the steer is not in state.

- [ ] **Step 1: Write the failing tests** with the fake chat model and graph helpers the existing graph tests use (`tests/test_graph*.py`, `tests/conftest.py`):

```python
async def test_steer_during_tool_round_in_next_request_and_state(): ...
    # turn: model calls a tool; the tool's body does q.put("steer", "use pytest")
    # assert: the second model request's messages[-1-len(tail)] is the steer HumanMessage
    # assert: final state messages = [human, ai(tool_call), tool, steer, ai(reply)] in that order

async def test_two_steers_keep_order(): ...
async def test_blocked_steer_dropped_with_notice(): ...       # guard blocks "bad": not in request, not in state, notice "steer blocked: <reason>", q has no item
async def test_failed_step_restores_steer(): ...              # model raises after take(); steers_delivered lacks its token; settle puts it back waiting
async def test_resume_old_steer_does_not_confirm_new(): ...   # thread already holds a steer from an earlier session with id 1; a new queue's id-1 steer taken by a failing step is restored
async def test_compaction_mid_turn_does_not_resend_steer(): ...  # steer delivered, then compaction folds it into the summary in the same turn; settle removes it
async def test_steer_keeps_tool_round_budget(): ...           # with hard_budget=2, a steer after round 1 does not reset the count
async def test_steer_during_open_prompt_delivered_after_answer(): ...  # tool asks; steer put while the prompt is open; it appears after the ToolMessage, never before the answer
async def test_child_config_has_no_steer_source(): ...        # spawn a child with steer_source in the parent config; the child's configurable lacks it
async def test_no_source_no_change(): ...                     # without steer_source the request is byte-identical to today's
```

- [ ] **Step 2: Run** `uv run pytest tests/test_steer_graph.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the param, the graph wiring and the seam as described.
- [ ] **Step 4: Run** the file, the full suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(graph): agent_node takes steers before each model call, guarded and persisted`.

### Task 4: Runner hooks for steers

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`__init__` near `:362`, `run_turn` `:1522-1545`, cut-off resume `:1705-1712`)
- Test: `tests/test_steer_runner.py`

**Interfaces:**
- Produces on `TurnRunner`:
  - `steer_source: SteerSource | None = None`: the front-end sets it to a fresh `queue.begin_turn()` handle before each turn (interactive front-ends only; headless, worker jobs and `/side` leave it `None`).
  - Both `configurable.update` sites add `"steer_source": self.steer_source` when it is set, and pop the key when it is `None`.
  - `async def read_delivered_tokens(self) -> set[str]`: `set((await self.graph.aget_state(self._config)).values.get("steers_delivered") or [])`, `set()` on any error (file logger only). The one public reader; the TUI's timeout path (Task 5b) calls it too, through `_submit`.
  - `last_delivered_tokens: set[str]`: `run_turn` and `resume_pending` fill it in their own `finally`, on the graph loop, after the graph task has fully unwound (including after cancellation), with `await self.read_delivered_tokens()`. Reading it there, not from the front-end, means a checkpoint committed while a stopped turn unwinds is never missed (which would restore a delivered steer and run it twice).
  - `_run_turn`'s `invoke_input` (`runner.py:1567`) adds `"steers_delivered": []` next to `"turn_notices": []`.
- Turn-end order for every front-end (Tasks 5b, 6, 9; this is front-end work on the front-end's `SessionQueue`, not on the runner, whose `runner.queue` is the `ApprovalQueue`): wait until the turn has really ended (the graph task is done, not only cancelled), `queue.close_turn(handle)` before any token read, read tokens, then `queue.settle(handle, tokens)`. Settle is unconditional: `try: tokens = ... except BaseException: tokens = set()`, with `settle` in a nested `finally`, so steers are never left in flight. If the done signal resolved, use `runner.last_delivered_tokens` even when the wait itself was interrupted.

- [ ] **Step 1: Write the failing tests:** `test_run_turn_passes_steer_source`, `test_cut_off_resume_passes_steer_source`, `test_headless_runner_has_no_steer_source`, `test_side_question_has_no_steer_source`, `test_delivered_tokens_after_failed_turn` (a turn that raises still fills `last_delivered_tokens`), `test_tokens_read_after_cancelled_turn_unwinds`, `test_tokens_reset_each_turn`.
- [ ] **Step 2: Run** `uv run pytest tests/test_steer_runner.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file, the suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(runtime): runner passes the steer source and reports delivered steer tokens`.

### Task 5a: TUI onto the queue (no behaviour change)

Land on a quiet tree: it rewrites about 30 references in `tui/app.py`.

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/tui/app.py` (fields `:252-288`; every use of `_pending_input`, `_pending_reinvokes`, `_pending_wakes`; `_drain_pending :2017`; `_drain_seq :2048`; delete `_requeue :2113`)
- Port: the test lines listed in Global Constraints that touch these fields
- Test: `tests/test_tui_session_queue.py`

**Interfaces:**
- Consumes: `SessionQueue`.
- Produces: `self._queue = SessionQueue()` built in `__init__` with the default cap (boot mode has no runner or profile, and the existing `ZiroTUI(_FakeRunner(...))` tests must pass unedited). `attach_runner` then sets `self._queue.max_messages = job_setting(qcfg, "inflight_max_depth")` (the same read as `main.py:355`) inside a tolerant read that keeps 16 on any failure. `_drain_pending` checks `self._queue.has_ready(hold_messages=hold)` (Task 8; `hold=False` until then), as does the `_drive` re-drain condition (`:3507`). `_drain_pending` takes the snapshot synchronously, `upto = self._queue.begin_drain()`, exactly where today's code snapshots the lists (`:2031-2036`), and passes it: `_drain_seq(upto)` loops `pop_next(upto)` and dispatches by kind (`message` to `_dispatch_line(..., await_turn=True)`, `reinvoke` to `_run_reinvoke_turn`, `wake` to `_run_wake_turn`, `steer` straight to the turn as a normal message: `make_human` then the same turn path `_dispatch_line` uses for plain text, never through `_handle_command`, so a steer whose text starts with `/` or `#` is not parsed as a command and lost). Taking `upto` in the worker instead would let a line typed in between jump the re-invokes and wakes, against spec requirement 7. **On a failed item: `_report_drain_failure`, then return**; the rest are still queued and the existing `finally` reschedules the drain (spec 4.2; today's `test_tui.py:886-888`).
- The TUI gains a cap it did not have: when `put("message", ...)` returns `None`, write `queue full (<n>), line not queued` and leave the text in the input box.

- [ ] **Step 1: Port** the listed test lines to the queue (same names, same assertions), and write `test_failed_item_leaves_rest_queued`, `test_tui_full_queue_keeps_text_in_input`, `test_boot_mode_queue_without_runner` (lines typed before `attach_runner` queue under the default cap) and `test_popped_steer_with_slash_reaches_turn` (a queued steer `/etc/hosts is wrong` runs as a turn, not `Unknown command`).
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** the swap. "queued (after current turn)" stays.
- [ ] **Step 4: Run** `uv run pytest tests/test_tui.py tests/test_instant_tui.py tests/test_monitor_wake.py tests/test_plugin_pr6_fb12_review.py tests/test_tui_session_queue.py -q`, then the suite and mypy. Expected: PASS.
- [ ] **Step 5: Commit** `refactor(tui): one SessionQueue replaces the pending lists`.

### Task 5b: TUI steer wiring and turn-end settle

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/tui/app.py`: the two places a turn ends, `_drive` (`:3459-3512`, settle first in its `finally`, before `_drain_deferred_actions` at `:3496`) and `_resume_pending` (`:1186-1198`); the turn-start paths (`_run_reinvoke_turn`, `_run_wake_turn`); the stop paths (`:1158-1167`, `:1429-1431`) are covered by the closed handle
- Test: `tests/test_tui_session_queue.py`

**Interfaces:**
- Consumes: `SessionQueue.begin_turn/close_turn/settle`, `TurnRunner.steer_source`, `TurnRunner.last_delivered_tokens` (Task 4).
- Produces: before each turn, on the UI thread, `handle = self._queue.begin_turn()`; `self.runner.steer_source = handle`. `_run_stoppable` (`:1158-1167`) gains a done signal, built across the two loops this way. On the UI loop, per turn: a `done: asyncio.Event`, a `result: asyncio.Future` and a holder `{"task": None}`. `_start` runs on the graph loop via `graph_loop.call_soon_threadsafe(_start)`: it creates the task, stores it in the holder, and adds one done callback that calls `ui_loop.call_soon_threadsafe(_finish, task)` inside `try/except RuntimeError` (the UI loop may be closed at exit). `_finish` (UI loop) copies the task's result, exception or cancellation onto `result` (if `result` is not already done) and sets `done`. `_run_stoppable` awaits `result`, so `_drive` gets the `TurnResult` or the exception as today. `/stop` cancels `result` (which releases `_drive` at once, so `■ stopped` shows without waiting for the graph to unwind) and schedules `graph_loop.call_soon_threadsafe(lambda: holder["task"] and holder["task"].cancel())`; callbacks are FIFO on the graph loop, so that lambda always runs after `_start`, and a `/stop` before `_start` ran still cancels the task (which fires its done callback). `result` replaces `_turn_future` as what `action_stop_turn` reads. If `call_soon_threadsafe(_start)` raises (graph loop closed), close the coroutine, resolve `done`, and re-raise. With no graph loop (`self._graph_loop is None`, `:1150`) the turn runs on the UI loop and the signal is pre-resolved when it returns. Never resolve it from a wrapper coroutine's `finally`, which does not run when `/stop` lands before the task's first step. `fut.cancel()` returns at once while the graph task is still unwinding (`:1161-1167`), so the signal is what marks the real end. In one `finally` that every turn path shares (normal, failed, stopped): await that signal with a 5 s bound (a tool that swallows cancellation must not stall the drain or a deferred switch; on timeout, `close_turn(handle)` first, then read the tokens through `_submit(self.runner.read_delivered_tokens())` with a 2 s bound and settle with what it returns, using `set()` only if that read fails; a step that commits after this read can still duplicate one steer, which is accepted and logged to the file logger). A per-turn `_stopping` flag is set when `/stop` is requested for a turn that has a done signal, and is cleared in the shared `finally` next to `_end_turn()` however the wait ended (resolved, timed out, cancelled), never by a done callback (a stale callback from an old turn must not clear a newer turn's flag). While it is set, `action_stop_turn` writes `■ stopping` and does nothing else (today a second `/stop` with no future calls `cancel_group("default")`, `:1431-1437`, which would cancel `_drive` mid-`finally`). A macro run (`_run_macro`, `:2765-2781`) has no done signal: it never sets `_stopping`, and its `/stop` keeps today's `cancel_group` branch. The wait and the settle sit in `try/finally: self._end_turn()`, so the deferred switch and the re-drain always run. `self._queue.close_turn(handle)`, read `runner.last_delivered_tokens`, `self._queue.settle(handle, tokens)`, with the unconditional-settle rule of Task 4. This runs before any deferred `/thread` or `/agent` switch is applied.

- [ ] **Step 1: Write the failing tests:** `test_stop_mid_stream_restores_steer`, `test_late_steer_runs_next_as_message` (put after the last model call started: after the turn it runs first, ahead of a queued line, without the note), `test_settle_before_deferred_switch`, `test_node_after_stop_takes_nothing` (a sync node calling `handle.take()` after `/stop` returned gets `[]`; the steer stays waiting), `test_stop_after_step_commits_does_not_resend` (the step's checkpoint commits while the stopped turn unwinds: the steer is settled as delivered), `test_stop_before_task_starts_settles`, `test_stop_wait_bounded_when_tool_ignores_cancel` (a steer committed before the stuck step is settled as delivered, not re-sent), `test_second_stop_during_wait_does_not_wedge`, `test_stop_works_on_next_turn_after_timeout` (after a timed-out stop the next turn's `/stop` cancels it), `test_macro_stop_unchanged`, `test_turn_without_graph_loop_settles`, `test_settle_runs_when_token_read_fails`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file, the suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(tui): steers reach the running turn; undelivered ones are restored at turn end`.

### Task 6: REPL onto the queue

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/main.py:192,350-480,593` (producer, consumer, `configurable.update`, turn end)
- Delete: `packages/ziro-core/src/ziro/queue/inflight.py`; port `tests/test_queue.py:15` and `test_inflight_fifo_and_depth` to `tests/test_session_queue.py`. Delete `test_inflight_backpressure_blocks_then_unblocks` and `test_inflight_per_thread_isolation` (user decision 2026-11-17: `put` never blocks and the queue has no thread key; a full queue is covered by `test_cap_applies_to_messages_only` and `test_repl_full_queue_rejects_line`)
- Test: `tests/test_repl_session_queue.py`

**Interfaces:**
- Consumes: `SessionQueue`, `TurnSteers`.
- Produces: the producer calls `queue.put("message", line)`; on `None` it prints `queue full (16), line not queued`. The consumer awaits an `asyncio.Event` set by `queue.on_change` (always on the REPL loop, since handle `take`/`drop` never fire it), then `pop_next(queue.begin_drain())`. A `turn_running` flag wraps the `ainvoke` loop. Before the turn `handle = queue.begin_turn()`; the `configurable.update` at `main.py:464` adds `"steer_source": handle` and the turn input adds `"steers_delivered": []`. In the consumer, after `await turn` (`main.py:595-609`; not inside `_process`). No time bound: the REPL runs the turn on its own loop, so `await turn` is already the real end: `queue.close_turn(handle)`, read `steers_delivered` from `await session.graph.aget_state(session.config)`, `queue.settle(handle, tokens)`, with the unconditional-settle rule of Task 4.

- [ ] **Step 1: Write the failing tests:** `test_repl_full_queue_rejects_line`, `test_repl_takes_and_settles_steers_without_stream`, `test_repl_failed_turn_restores_steer`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement**; delete `InflightBuffer`, and fix the text that still names it: `AGENTS.md` (queue entry), `queue/__init__.py`, `queue/models.py` docstrings, `core/config.py`. A popped `steer` item in the REPL goes straight to the turn, skipping `commands.dispatch` (same reason as Task 5a).
- [ ] **Step 4: Run** the file, `tests/test_queue.py`, the suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `refactor(repl): SessionQueue replaces InflightBuffer; a full queue rejects the line`.

### Task 7: `/steer`, `/queue`, the panel, switches

**Files:**
- Create: `packages/ziro-cli/src/ziro_cli/commands/queue_cmds.py` (`/steer`, `/queue`)
- Modify: `packages/ziro-cli/src/ziro_cli/commands/builtins.py:126` (add `"steer"`, `"queue"` to `SAFE_WHILE_BUSY_COMMANDS`; register the commands)
- Modify: `packages/ziro-cli/src/ziro_cli/main.py` producer (run `/stop`, `/steer`, `/queue` at once; every other command typed mid-turn is a `message` item)
- Modify: `packages/ziro-cli/src/ziro_cli/tui/app.py` (panel widget above the input; `clear` on `/thread`, `/new`, `/user`, `/agent`, `/fork`)
- Create: `packages/ziro-cli/src/ziro_cli/tui/queue_panel.py`
- Test: `tests/test_queue_commands.py`

**Interfaces:**
- Consumes: `SessionQueue` methods, `strip_steer_note`.
- Produces:
  - `parse_steer(arg: str) -> tuple[str | None, str]`: a leading `@handle` is returned as the address. With an address the command answers `steering a subagent is not supported yet` and queues nothing (F47 replaces this branch).
  - `/steer <text>`: turn running, `put("steer", text)` and transcript line `steer queued: <text>`; no turn, send the text straight to a turn as a normal message (never through command parsing, so text starting with `/` is not lost). Empty text answers `usage: /steer <message>`.
  - `/queue` lists `id  kind  first 60 chars` in pop order, `queue empty` when empty; `/queue drop <id|all>`, `/queue edit <id> <text>`, `/queue up <id>`; an unknown id answers `no queued item <id>`. `drop all` removes every waiting item of every kind; in-flight steers belong to the running turn and stay.
  - Both commands are front-end branches (TUI and REPL each hold their own queue and turn-running flag; a registry handler gets only `runner`, which has neither) that call pure helpers in `queue_cmds.py`. They are registered in the command registry only for help and suggestions.
  - `QueuePanel(Static)`: up to 3 items and `+N more`; `display = False` when empty. Every `on_change` caller is on the UI thread (handle `take`/`drop` fire none), so the panel refreshes directly.
  - One `clear({"steer", "reinvoke", "wake"})` in `_switch_worker` when the thread id or `runner.profile.agent_id` changes (capture `agent_before` next to `thread_before` at `:3176` and compare the resolved id after, since the flavour guard can redirect the requested one, `runner.py:1002-1004`) (`tui/app.py:3179`; `switch_agent` keeps the thread, `runner.py:986-988`), which covers `/thread`, `/new`, `/user`, `/agent`, `/fork`; the REPL calls it at its equivalent switch point. When the count is non-zero, write `dropped <n> queued steer(s)`.

- [ ] **Step 1: Write the failing tests:** `test_steer_mid_turn_queues_tui`, `test_steer_mid_turn_queues_repl`, `test_steer_idle_sends_message`, `test_steer_idle_slash_text_reaches_turn`, `test_steer_at_handle_not_supported`, `test_queue_list_drop_edit_up`, `test_queue_runs_mid_turn_both_frontends`, `test_repl_agent_command_mid_turn_is_queued` (it is a `message` item, `session.graph` unchanged), `test_thread_switch_clears_steers`, `test_agent_switch_clears_steers`, `test_panel_hidden_when_empty` (existing snapshot unchanged).
- [ ] **Step 2: Run** `uv run pytest tests/test_queue_commands.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file, the snapshot tests, the suite, mypy. Expected: PASS, no snapshot diff.
- [ ] **Step 5: Commit** `feat(cli): /steer and /queue, the queue panel, switches drop old steers`.

### Task 8: `deliver_when`

**Files:**
- Modify: `packages/ziro-core/src/ziro/queue/models.py:68-82` (`deliver_when: Literal["turn_end", "all_idle"] = "turn_end"` on `QueueConfig`), the schema entry for `queue_policy.yaml` (regenerate with `ziro schema --write`), the config doctor effect table (AGENTS.md: `effects.py` must track loaders), `core/resources.py` job defaults if it lists keys
- Modify: TUI `_drain_seq` and REPL consumer: `hold = cfg.deliver_when == "all_idle" and running > 0`, recomputed before each `pop_next` and in the `finally` (a child can finish during a re-invoke turn inside the same drain), where `running` counts only entries of `list_background_subagents(thread_id)` with status `running` or `queued` (the list also holds finished runs until they are read, `orchestrator.py:1854-1860`). `pop_next(upto, hold_messages=hold)`. The `_drain_seq` `finally` (`tui/app.py:2090-2094`) reschedules only when `has_ready(hold_messages=hold)`, not on `len()`, so held messages cannot spin the drain. Status line `queued: <n>, waiting for <k> subagent(s)`.
- **The hold applies only to lines queued while a turn was running** (user decision 2026-11-17). A line typed while no turn runs is sent at once in both front-ends, held messages or not. The TUI already does this (an idle line never enters the queue). The REPL, whose producer queues every line, marks a line typed while `turn_running` is false: this task adds `put(kind, payload, *, hold_exempt: bool = False)` and `QueueItem.hold_exempt: bool = False`; `pop_next(..., hold_messages=True)` and `has_ready(hold_messages=True)` skip only `message` items that are not `hold_exempt`. An idle `/steer` is a normal message sent at once (Task 7), so it is never held either.
- Modify: `_handle_subagent_done` (`tui/app.py:783-794`): call `_drain_pending` at its top, before the `notify_on_completion` early return, so held messages are released even with notifications off. The REPL has no push (poll-only): its consumer waits on the queue event with `timeout=1.0` and re-checks.
- Test: `tests/test_queue_deliver_when.py`

- [ ] **Step 1: Write the failing tests:** `test_all_idle_holds_messages_runs_reinvokes`, `test_subagent_finish_drains_held_messages_tui` (with `notify_on_completion` off too), `test_finished_unread_child_does_not_hold`, `test_repl_idle_line_not_held` (child running, no turn: the line runs at once), `test_hold_exempt_skips_hold` (queue unit), `test_held_messages_do_not_spin_drain`, `test_subagent_finish_drains_held_messages_repl` (no push; delivered within 2 s of the child finishing), `test_turn_end_default_unchanged`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file, the suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(queue): deliver_when all_idle holds typed lines until background subagents finish`.

### Task 9: SDK, docs, real-model check

**Files:**
- Modify: `packages/ziro-core/src/ziro/agent.py` (`Agent.steer`; `aturn`, `achat` and `astream` all open and settle a handle), `packages/ziro-core/src/ziro/runtime/runner.py:200` (`TurnResult.undelivered_steers: list[str] = field(default_factory=list)`)
- Modify: `AGENTS.md` (map entry for `ziro/queue/session.py` and `ziro/graph/steer.py`), `README.md` commands list, `docs/` page that lists slash commands
- Test: `tests/test_agent_steer.py`

**Interfaces:**
- Produces: `Agent.steer(text: str) -> bool` (`True` only while `aturn`, `achat` or `astream` is running; puts a steer on the agent's own steers-only `SessionQueue`, whose per-turn handle is `runner.steer_source`). At turn end, after `close_turn` and `settle`, every steer still waiting is removed and its text is returned in `TurnResult.undelivered_steers`; `astream` yields one last event `{"type": "undelivered_steers", "steers": [...]}` before its end sentinel, only when the list is non-empty.

- [ ] **Step 1: Write the failing tests:** `test_steer_while_running_is_delivered`, `test_steer_during_astream_is_delivered`, `test_steer_when_idle_returns_false`, `test_late_steer_in_undelivered_steers`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement**; write the docs.
- [ ] **Step 4: Run** the file, the suite, mypy. Expected: PASS.
- [ ] **Step 5: Real-model check (spec 7).** One eval scenario on a real model: a task with a long tool loop, steered once mid-loop ("also add a docstring"). Pass: the final answer does both the task and the steer, and the transcript shows no restart (no repeated early tool calls). Record the result in the PR body.
- [ ] **Step 6: Commit** `feat(sdk): Agent.steer; docs and AGENTS.md map`.
