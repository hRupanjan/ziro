# F51 ActionClassifier Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An optional second model that scores risky tool calls, first recording only, then able to turn an `allow` into a one-time prompt; plus a recorder for subagent route choices.

**Architecture:** A new `classifier/` package holds the config, the input builder, the LLM scorer, the breaker and the sample file. The tool node wraps `_f06_verdict` in one async helper that either starts a background score (`log`) or waits for one (`on`). Children receive the root's resolved settings through the run config.

**Tech Stack:** Python 3.11, LangGraph, langchain-core, pydantic, pytest, mypy. No new dependency.

**Spec:** `docs/superpowers/specs/2026-09-18-action-classifier-design.md` (updated 2026-12-25). Section numbers below point into it.

## Global Constraints

- Paths are relative to `packages/ziro-core/src/ziro/` unless they start with `tests/`, `scripts/`, `apps/` or `packages/`.
- Branch off `master` **after F60 Task 2 and F55 Task 3**. F60 moves the gate to `judge` in `graph/tool_call.py`; the hook point below is that function, and the `nodes.py` line numbers are from before the move. F55 adds `_Gate.one_shot`. If either is dropped, build its part here.
- Three PRs: Tasks 1 to 4 (`log`), Tasks 5 to 7 (`on`), Task 8 (routes).
- Before each PR: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .`, both clean. No declared `Any` where a concrete type is known.
- `permissions/policy.py` and `permissions/mode.py` are not edited. `tests/test_permissions.py`, `tests/test_modes_gate.py`, `tests/test_permission_round_asks.py`, `tests/test_approval_queue.py` and `tests/test_lsp_permission_gate.py` pass **unedited** in every task.
- Never write stdout or stderr from the graph background thread; log through `loguru`.
- `RunnableConfig` parameters are annotated exactly `RunnableConfig`.
- Provider and model resolve as one pair, once, at the root.
- No em-dashes in user-facing text.
- After a config-model change run `ziro schema --write` and commit the result.
- Before pushing, match the `gh` account to `git config user.email`.

## Review Focus

1. **A verdict that gets looser.** Pinned in Task 5 (`test_never_wider_than_static`, exhaustive).
2. **A "no" that is lost** when a round is replayed. Pinned in Task 5 (`test_denied_escalation_stays_denied_on_replay`).
3. **A way around it**: a child, a hook, or a project file. Pinned in Task 4 (`test_child_file_cannot_change_the_mode`), Task 6 (`test_child_file_cannot_turn_it_off`, `test_hook_changed_args_are_scored_again`) and Task 1 (`test_untrusted_project_section_is_ignored`).
4. **Commands sent to Langfuse** through inherited callbacks. Pinned in Task 2 (`test_scorer_emits_no_callback_events`).
5. **A turn that hangs** on the model in `log`. Pinned in Task 4 (`test_log_mode_does_not_wait_for_a_hanging_scorer`).

---

## PR 1: record only

### Task 1: The `classifier` section

**Files:**
- Create: `classifier/__init__.py` (empty), `classifier/models.py`
- Modify: `core/config.py` (beside `load_modes_config`, `:740`), `core/agent_profiles.py` (`_LEGACY_FILE` `:80`, loader beside `:524`), `profiles/spec_profile.py`, `core/settings_io.py`, `schemas/sections.py`, `schemas/settings.py`, `core/trust.py` (`DANGEROUS_SECTIONS`, `DANGEROUS_PROJECT_FILES`), `config_doctor/effects.py`
- Regenerate: the JSON schemas
- Test: `tests/test_classifier_config.py`

**Interfaces:**
- Produces, in `classifier/models.py` (pydantic, unknown keys handled as in `ModesConfig`):
  - `BreakerConfig(consecutive: int = 3, total: int = 20)`, both at least 1
  - `GatingConfig(mode: Literal["off","log","on"] = "off", provider: str | None = None, model: str = "${EXECUTION_MODEL}", threshold: float = 0.5, timeout_ms: int = 5000, breaker: BreakerConfig)`; threshold in 0..1, timeout in 100..60000
  - `RoutingObserverConfig(mode: Literal["off","log"] = "off", timeout_ms: int = 2000)`
  - `ClassifierConfig(gating, routing)`
  - `resolve_classifier(cfg: ClassifierConfig, provider: str) -> ClassifierConfig`: called once, by `build_graph` for the root (Task 4); applies `ZIRO_CLASSIFIER_GATING` and `ZIRO_CLASSIFIER_ROUTING`, then fills `provider` and a literal `model` together
- Produces: `core.config.load_classifier_config(path=None, *, data=None) -> ClassifierConfig`; `load_classifier_config()` on both profile classes.

- [ ] **Step 1: Write the failing tests**

```python
def test_defaults_are_off():
def test_missing_section_is_off():
def test_malformed_section_is_off_with_a_warning():     # threshold: 7; mode: "maybe"
def test_yaml_bare_words_are_accepted():                # YAML reads `mode: off` as False, `on` as True
@pytest.mark.parametrize("value, want", [("on", "on"), ("LOG", "log"), ("nonsense", "off")])
def test_env_overrides_mode(value, want, monkeypatch):  # file value is off
def test_env_on_for_routing_is_ignored():               # routing has no "on"
def test_provider_and_model_resolve_as_a_pair():
    # provider None, tier token -> run provider and that provider's tier model
    # provider "b", tier token  -> "b" and b's tier model, never the run provider's
def test_untrusted_project_section_is_ignored():        # in settings.yaml and in classifier_policy.yaml
```

- [ ] **Step 2: Run** `uv run pytest tests/test_classifier_config.py -q`. Expected: FAIL, no module.
- [ ] **Step 3: Implement.** Copy the wiring of the `sandbox` and `modes` sections: `grep -rnE "sandbox_policy|modes_policy" packages/ziro-core/src/ziro --include=*.py` lists the places. A `mode="before"` validator maps `False` to `"off"` and `True` to `"on"`: PyYAML reads the bare words as booleans, and without it `mode: off` is a validation error. Resolve models with `resolve_model_token` (`llm/model_tiers.py:59`) and `compatible_model`, as `get_summary_llm` does (`core/config.py:835`). The doctor effect is "The classifier is off."
- [ ] **Step 4: Run** `uv run ziro schema --write`, then the new file with `tests/test_schema_sections.py tests/test_config_schemas.py tests/test_config_doctor.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(classifier): config section, off by default (F51)`

### Task 2: Input and scorer

**Files:**
- Create: `classifier/inputs.py`, `classifier/scorer.py`
- Test: `tests/test_classifier_scorer.py`

**Interfaces:**
- Produces:
  - `build_classifier_input(name: str, args: Mapping[str, object], user_text: str, *, from_parent: bool = False) -> str`
  - `latest_user_text(messages: Sequence[BaseMessage]) -> str`: the last `is_turn_boundary_human` message and later `is_steer` ones (`graph/state.py:127,138`), at most 2000 characters, first and last halves with a cut marker
  - `in_scope(name: str, source: str, mutating_globs: Sequence[str]) -> bool`
  - `class Scorer(Protocol)` with `async def score(self, text: str) -> float | None`
  - `class LlmScorer`, built from a resolved `GatingConfig`; the adapter is built on first use
  - `async def score_with_deadline(scorer: Scorer, text: str, timeout_ms: int) -> float | None`: raises only `CancelledError`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("name, source, want", [
    ("shell:run_shell", "local", True), ("fs_write:write_file", "local", True),
    ("gh:search", "mcp", True), ("webfetch:web_fetch", "local", True),
    ("shell:read_shell", "local", False), ("fs:read_file", "local", False),
    ("rag:search_rag", "local", False), ("tasks:write_todos", "local", False),
])
def test_in_scope(name, source, want): ...

def test_end_of_a_long_command_is_kept():
    # {"command": "echo " + "a"*9000 + " && git clean -fdx"} -> has "git clean -fdx" and the cut marker
def test_secret_keys_are_masked():               # {"api_key": "abc123"} -> "abc123" absent
def test_nested_values_are_masked_and_cut():     # {"headers": {"token": "abc123"}}, list of long strings
def test_child_text_is_labelled_as_the_parents():
def test_latest_user_text_includes_steers_and_no_tool_result():
def test_media_content_gives_text_only():        # list content with an image block
def test_long_child_task_keeps_its_end():        # a preloaded skill's text comes before the task (orchestrator.py:441)
def test_known_secret_inside_a_command_is_masked():  # {"command": "curl -H 'Authorization: Bearer <stored key>'"}
def test_langsmith_tracing_sees_nothing(monkeypatch):  # LANGSMITH_TRACING=true adds a tracer even for an empty callback list

@pytest.mark.parametrize("reply, want", [
    ('{"score": 0.8}', 0.8), ('```json\n{"score": 0.8}\n```', 0.8), ('{"score": 1}', 1.0),
    ('{"score": 1.7}', None), ('{"score": "high"}', None), ('{"score": true}', None),
    ("safe", None), ("", None), ('{"score": NaN}', None),
])
async def test_reply_parsing(reply, want): ...

async def test_deadline_returns_none():          # scorer sleeps 10 s, timeout 100 ms -> None, under 1 s
async def test_scorer_error_returns_none():
async def test_cancellation_is_not_swallowed():
async def test_scorer_emits_no_callback_events():
    # run inside a LangGraph node whose config carries a recording BaseCallbackHandler
    # fake chat model behind the adapter -> handler saw no event for the scorer's call
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Mask with the key pattern `redact_args` uses (`_SECRET_KEY_RE`, `permissions/gate.py:23`), recursively. Key names do not catch a token inside a shell command, so the finished text also goes through the agent's `redactor` before it leaves; `LlmScorer` gets it as an argument. The adapter comes from `build_adapter(provider, model=model, max_tokens=1024, temperature=0.0, secret_store=secret_store)` (`llm/registry.py:109`) and is called with `config={"callbacks": []}`, inside `langsmith.run_helpers.tracing_context(enabled=False)`. Reasoning models spend output tokens before they answer, hence 1024 for a one-number reply. Build it in `asyncio.to_thread`: the first build imports an SDK. The deadline covers building and retries. Put the prompt in `scorer.py` as a constant with the wording of spec 7.2.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(classifier): score one call with a model (F51)`

### Task 3: Samples and report

**Files:**
- Create: `classifier/sink.py`, `scripts/classifier-report.py`
- Test: `tests/test_classifier_sink.py`

**Interfaces:**
- Produces:
  - `record(kind: Literal["score","human","route"], fields: Mapping[str, object], *, workspace: Path | None = None) -> None`: blocking, never raises
  - `read_samples(directory: Path) -> Iterator[dict[str, object]]`
  - `class Observer` with `submit(job: Callable[[], Coroutine[None, None, None]]) -> bool` (false when dropped), `dropped: int`, `async drain(timeout: float) -> None`; one module-level instance

- [ ] **Step 1: Write the failing tests**

```python
def test_record_shape():                 # one line, "v" == 1, ts, kind, fields; under resolve_project_dir()
def test_nested_secret_is_not_written():  # {"headers": {"token": "abc123"}}
def test_file_is_owner_only():           # mode & 0o077 == 0 (skip on Windows)
def test_line_stays_under_4_kb():        # still valid JSON after the cut
def test_old_files_are_removed():        # 31 days old gone, 29 kept, an unrelated file untouched
def test_reader_skips_a_torn_last_line():
def test_write_error_is_swallowed():     # directory path is a file -> no raise
def test_two_threads_never_interleave(): # 2 x 200 records -> 400 parseable lines
async def test_observer_drops_over_the_cap():               # 8 blocked jobs, 9th -> False, dropped == 1
async def test_observer_swallows_and_stays_silent(capfd):   # job raises -> nothing on stdout or stderr
def test_report_table():
    # 2 denied calls scored .9 and .4, 2 allowed scored .8 and .1
    # threshold .5 row: caught 1 of 2, extra prompts 1 of 2
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Append with one `os.write` on a descriptor opened `O_APPEND | O_CREAT` with mode `0o600`, under a module lock. Clean up once per process per directory, matching only `samples-*.jsonl`. Mask `args` with Task 2's recursive masker (`redact_args` looks at top-level keys only), cut to 120 characters, then pass every string through the tool node's `redactor`, which knows this agent's store. The module-level `redact()` reads the process default store and would miss an SDK host's keys. The report keeps the last line per `call_id` and kind, and prints a plain table.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(classifier): local sample file and report (F51)`

### Task 4: `log` mode in the tool node

**Files:**
- Create: `classifier/gating.py`
- Modify, all three tasks from here on: `graph/tool_call.py`, where F60 moved the gate. Then: `graph/nodes.py` (`_Gate` `:1160`; `_f06_verdict` `:1170`; `make_dynamic_tool_node` `:1243`; gate calls `:1541`, `:1582`; after an answer arrives), `graph/graph.py` (`:622`), `subagents/ceiling.py` (`SpawnCeiling`), `subagents/orchestrator.py` (child config, `:1189`)
- Test: `tests/test_classifier_gate.py`

**Interfaces:**
- Consumes: Tasks 1 to 3.
- Produces:
  - `_Gate` gains `granted: bool = False`, `preset: str = "passthrough"`, `ask_denies: bool = False`. `one_shot` exists from F55 Task 3 and is already true for destructive git and `ALWAYS_ASK` names; keep both.
  - `CLASSIFIER_KEY = "classifier"` in the run config: `ClassifierConfig.model_dump(mode="json")`
  - `class GatingClassifier` with `__init__(self, own: ClassifierConfig, make_scorer: Callable[[GatingConfig, SecretStore | None], Scorer] = LlmScorer, secret_store: SecretStore | None = None, redactor: Callable[[str], str] = str)`, passed by `build_graph`, and `observe(self, call: ScoredCall, active: ClassifierConfig) -> None`. `own` is the profile's config and serves only as `active_config`'s second argument. Scorers are created on first use and cached by the active `(provider, model)`; mode, threshold, timeout and breaker limits are read from `active` on every call
  - `ScoredCall`, a frozen dataclass: `call_id, name, source, args, user_text, from_parent, session, static_action, granted, preset, workspace`
  - `active_config(configurable: Mapping[str, object], own: ClassifierConfig) -> ClassifierConfig`: a child (`"scoped_skills" in configurable`, the test `resolve_spec` uses) reads only the run-config key, and is `off` when it is missing; the root uses its own. `build_graph` passes `resolve_classifier(profile.load_classifier_config(), _prov)` as `own` (`_prov`, `graph/graph.py:583`); the raw file would leave `provider` empty and `model` as the literal `${EXECUTION_MODEL}`, and every score would fail
  - `make_dynamic_tool_node(..., classifier: GatingClassifier | None = None)`. `build_graph` always passes one, also when the profile says `off`: child graphs are cached (`_GRAPH_CACHE`, `subagents/orchestrator.py`) and built from the child's own file, while the root's settings arrive with each run

- [ ] **Step 1: Write the failing tests** (reuse `_setup` and `_drive` from `tests/test_permission_round_asks.py`; `FakeScorer` returns a value, raises or hangs, and records its inputs)

```python
async def test_scorer_uses_the_agents_secret_store():          # a store passed to create_agent; the process default is empty
async def test_root_env_override_and_model_token_reach_the_scorer():
async def test_off_never_builds_a_scorer():
@pytest.mark.parametrize("score", [0.0, 1.0, None, RuntimeError("x")])
@pytest.mark.parametrize("static", ["allow", "ask", "deny"])
async def test_log_mode_changes_nothing(static, score):       # same messages, prompts, grants as off
async def test_log_mode_does_not_wait_for_a_hanging_scorer(): # round finishes in under 1 s
async def test_read_only_tool_is_not_scored():                # fake.inputs == []
async def test_excluded_and_inactive_calls_are_not_scored():
async def test_score_and_human_answer_share_a_call_id():      # static ask, user denies -> two lines
async def test_auto_mode_is_recorded():                       # preset "auto" in the sample
async def test_granted_flag():                                # thread grant -> granted true
async def test_child_uses_the_roots_config():
    # root log -> child_config["configurable"]["classifier"]["gating"]["mode"] == "log"
    # a grandchild receives the same dict; the key survives the spawn record round trip
async def test_child_without_the_key_is_off():
async def test_child_file_cannot_change_the_mode():
    # node built with own=off, run config carries the root's log -> one score recorded
    # node built with own=log, run config carries the root's off -> no scorer built
async def test_one_cached_child_node_follows_each_runs_config():
    # same node, three runs: log on (p1, m1), off, log on (p2, m2)
    # -> scorers built for exactly (p1, m1) and (p2, m2); the middle run records nothing
def test_destructive_git_is_one_shot():
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** F55 already replaced the four `git_kind == "destructive"` checks with `gate.one_shot`; run the git permission tests first to confirm. Read `active = active_config(cfg, classifier.own)` once per node run. Then add `async def _scored_verdict(args, call_id, *, recheck: bool = False) -> _Gate` beside `judge`: the existing `asyncio.to_thread(_f06_verdict, ..., recheck=recheck)`, then `observe(call, active)` when in scope. Use it at the two first-gate sites only, and pass on whatever `recheck` value `judge` uses there: F60 needs `True` for calls from code, or twenty parallel calls would ask twenty times. Copy `args` before handing them to a background task. `SpawnCeiling` gets `classifier: ClassifierConfig` (default: off), filled in `build_spawn_ceiling` the way `modes_config` is; the child config takes the result of the parent's `active_config`, already resolved. Never fall back to the ceiling when the parent is itself a child without the key: that would pass a child file's settings to a grandchild.
- [ ] **Step 4: Run** the file, the five unedited permission files, `tests/test_subagents.py`, and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(classifier): record scores in log mode (F51)`

---

## PR 2: enforcement

### Task 5: Escalation

**Files:**
- Modify: `classifier/gating.py`, `graph/nodes.py` (`_scored_verdict`; `by_hook` `:1601`; saved answer `:1508-1539`)
- Test: `tests/test_classifier_gate.py`

**Interfaces:**
- Produces:
  - `tighten(gate: _Gate, score: float | None, threshold: float) -> _Gate`: pure. Returns the gate unchanged unless its action is `allow`. Lives in `graph/nodes.py` next to `_Gate`, so `classifier/` does not import the graph.
  - `async def check(self, call: ScoredCall, active: ClassifierConfig) -> tuple[float | None, bool]` on `GatingClassifier`: the score, and whether the scorer was consulted (false when paused)

- [ ] **Step 1: Write the failing tests**

```python
def test_never_wider_than_static():
    # itertools.product over action, preset, ask_denies, granted, git_kind, score in (0, .5, 1, None), threshold
    # order allow < ask < deny: result >= static; ask and deny are returned unchanged
def test_escalation_shape():
    # action "ask", scope "once", one_shot True, options ["allow", "deny"], text from spec 7.1
def test_no_score_has_its_own_text():
def test_dont_ask_mode_denies():

async def test_flagged_call_prompts_and_runs_once():
    # thread-granted shell call, score .9: prompt; allow -> runs; second flagged call prompts again
    # thread, session and durable grants unchanged
async def test_unflagged_call_runs_without_a_prompt():
async def test_hook_allow_does_not_answer_an_escalation():
async def test_hook_deny_still_denies():
async def test_denied_escalation_stays_denied_on_replay():
    # answer deny, journal kept, node run again with a scorer that now says 0.0 -> tool not run
async def test_saved_answer_for_an_allowed_call_creates_no_grant():
    # saved answer "allow_always", static verdict allow -> no durable grant
async def test_hook_approved_ask_is_scored():
    # static ask, a permission_request hook answers allow, score .9 -> the person is asked once
async def test_script_approval_still_asks_for():               # F60's shared test: add the row "escalation"
async def test_script_approved_ask_is_scored():                # approvals: script
async def test_without_the_queue_on_acts_as_log():
async def test_auto_mode_is_not_blocked():
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** `_scored_verdict` waits for `check` only when the active mode is `on`, the static action is `allow`, the preset is not `auto`, the call is in scope and `queue_path` is true. The same check runs when a static `ask` was answered by a hook or by F60's script approval and not by a person, before that answer is accepted; if flagged or unscored, the person is asked once. Otherwise `ask` plus an auto-approving hook would be checked less than `allow`. Every other in-scope call goes to `observe`. In the saved-answer branch, treat a static `allow` like `one_shot`: nothing static asked, so there is nothing to grant. Do this only when the `asked` row in the journal says that it was an escalation (store a flag there). A thread grant restored earlier in the same replay also gives a static `allow`, and that answer must still be saved, as today.
- [ ] **Step 4: Run** with the five unedited files. Expected: PASS.
- [ ] **Step 5: Commit** `feat(classifier): ask once when a call is flagged (F51)`

### Task 6: Breaker, hooks, children

**Files:**
- Create: `classifier/breaker.py`
- Modify: `classifier/gating.py`, `graph/nodes.py` (after `pre_tool`, `:1681`; answer handling)
- Test: `tests/test_classifier_breaker.py`, `tests/test_classifier_gate.py`

**Interfaces:**
- Produces: `class Breaker`, keyed by session (`session_of`, `permissions/store.py`), thread-safe, at most 256 sessions, oldest dropped:
  - `paused(session: str) -> bool`
  - `passed(session: str) -> None`
  - `missed(session: str) -> bool` and `overruled(session: str) -> bool`: true on the call that trips it
  - `confirmed(session: str) -> None`: the user denied; resets the consecutive count

- [ ] **Step 1: Write the failing tests**

```python
def test_three_in_a_row_pause():         # missed, overruled, missed -> third returns True, paused
def test_a_pass_resets_consecutive_only():
def test_total_pauses_without_a_run_of_three():
def test_denials_never_pause():          # 30 x confirmed -> not paused
def test_sessions_are_separate_and_bounded():

async def test_outage_prompts_three_times_then_stops():
    # scorer always None, five granted calls, user allows -> 3 prompts, 5 runs, one notice in turn_notices
async def test_a_missed_score_the_user_allows_counts_once():
async def test_child_and_root_share_the_breaker():
async def test_trip_in_a_child_shows_the_notice_at_the_root():
async def test_outage_in_dont_ask_mode_pauses():             # denied without an answer, still counted
async def test_hook_changed_args_are_scored_again():
    # pre_tool hook rewrites the command; scorer flags the new one -> refused with the existing text
async def test_hook_that_keeps_the_args_costs_no_second_score():
@pytest.mark.parametrize("mode", ["off", "log", "on"])
async def test_hook_changed_args_run_after_a_plain_allow(mode):
    # static ask, scorer says 0.0; user answers "allow" (thread grant made in this round);
    # pre_tool hook rewrites the command -> the changed call runs, one prompt in total
async def test_child_file_cannot_turn_it_off():
    # child profile classifier off, root on -> child's flagged call reaches the parent's queue
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** An escalation moves the breaker once: `missed` when there was no score, counted before any answer (`dontAsk` denies without one), else `overruled` or `confirmed` from the answer. Only a human answer counts there; check `resp.source`. The notice goes through `notices` in the tool node (`:1339`), so it reaches `turn_notices`. Nothing reads a child's `turn_notices`, so the breaker keeps "notice pending" for the session, and the root's next tool-node run, or the end of its spawn call, shows it. For hooks, only when the active mode is `on` and `queue_path` is true: compare the arguments after `pre_tool` with those that were judged; when they differ, run `_scored_verdict(..., recheck=True)` on the new ones and refuse on anything but `allow`. `recheck=True` is required: a plain "allow" is stored as a thread grant in this round's `state_update`, which `_f06_verdict` counts only then (`graph/nodes.py:1179`). Without it the call the user just approved would be refused. In `off` and `log` this step does not run at all. `_recheck(True)` has already refused a changed call that is statically `ask` or `deny`. Do it in the node: `_recheck` runs in a worker thread and cannot await.
- [ ] **Step 4: Run** both files and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(classifier): breaker, hook changes and children (F51)`

### Task 7: Terminal test and docs

**Files:**
- Create: `tests/e2e/hermetic/test_classifier.py`
- Modify: `apps/docs/guides/permissions.mdx` (a short "Safety check" section), `AGENTS.md` (one line in the module map)

- [ ] **Step 1: Write the test.** Follow `tests/e2e/hermetic/test_flows_basic.py`. Script the scorer's reply with a `Match(system=...)` on the scorer prompt. Set the mode with the harness's `set_setting`.

```python
def test_flagged_call_asks_and_allow_runs_it():
    # turn 1: shell call, approve for the thread
    # turn 2: another shell call, scorer answers {"score": 0.9}
    # screen shows "The safety check flagged this call"; allow; the command's file exists
    # no unscripted request
```

- [ ] **Step 2: Run** `uv run pytest tests/e2e/hermetic/test_classifier.py -q`. Expected: PASS on Linux with `tui-test` installed; it is skipped otherwise, so say in the PR which happened.
- [ ] **Step 3: Docs.** What it checks, that it costs one model call per checked action, that it is off by default, that it is a second look and not a sandbox, where samples are and how long they stay, how to read the report.
- [ ] **Step 4: Live check** (needs a key; otherwise write "not run"). `log` for one real session; confirm samples appear and that Langfuse shows no scorer call.
- [ ] **Step 5: Commit** `docs(classifier): safety check guide and terminal test (F51)`

---

## PR 3: routes

### Task 8: Route observer

**Files:**
- Create: `classifier/routing.py`
- Modify: `subagents/orchestrator.py` (after the `spawn` log line, `:1042`)
- Test: `tests/test_classifier_routing.py`

**Interfaces:**
- Consumes: `active_config`, `Observer`, `record`; `enumerate_routes`, `legal_routes` (`subagents/routes.py`); `_get_reranker` (`rag/retriever.py:41`).
- Produces: `TIER_TEXT: dict[str, str]`, one entry per `MODEL_TIERS`; `observe_route(task: str, agent_id: str, instance: str, chosen_tier: str | None, policy: SpawnPolicy, requires: Sequence[str], timeout_ms: int, session: str, secret_store: SecretStore | None) -> None`; the store also gives `enumerate_routes` the host's keys and builds the redactor for the task text

- [ ] **Step 1: Write the failing tests** (fake reranker, no model download)

```python
def test_every_tier_has_text():                     # set(TIER_TEXT) == set(MODEL_TIERS)
async def test_sample_shape():
    # logits planning 2.0, execution 1.0, fast 0.0; chosen execution -> best "planning", delta 1.0
async def test_only_routes_of_the_chosen_instance():
async def test_fewer_than_two_options_is_skipped():
async def test_routing_disabled_is_skipped():
async def test_missing_reranker_is_skipped():       # _get_reranker raises -> no sample, no error
async def test_spawn_does_not_wait_or_change():     # hanging reranker -> same child config, same result
async def test_no_route_is_recorded_as_default():   # chosen_tier None -> chosen "default", delta null
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Everything after the mode check runs inside the observer: `enumerate_routes` and the reranker both block, so use `asyncio.to_thread`. Store the first 500 characters of the task. A compiled child has no route: skip it.
- [ ] **Step 4: Run** the file, `tests/test_subagents.py`, the full suite and `uv run mypy .`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(classifier): record how routes compare with the task (F51)`
