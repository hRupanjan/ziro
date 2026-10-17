# Nightly implementation log

## Plan A: Embeddable sources

**Status:** Complete. Tasks 1-10 done, all gates green (after an orchestrator fix to the golden test, below).

### Commits

- `75c1bfadbba87d2cb8737f882e05d3401a65ea66` test(golden): pin prompt and tool binding before embeddable sources
- `e0667afbee2647a4759eeb3f0b99b85732ad3ca0` feat(agent-md): text-backed AgentDefinition and parse_agent_md_text
- `9650fa0c008d11284d320f2e5a7c6eec64e1682d` feat(sources): Source protocol and disk/mapping sources
- `c7335bceeb503e3cc378b23338ae60f9080582ec` feat(sources): StoreSource over LangGraph BaseStore namespace
- `a21cdeabd0f354b1afe9607a67acbe2116ed19d4` feat(sources): per-instance SkillLibrary tokens, scoped views and legacy adapters
- `d68f292a6af89f475ce8bb6c3b589115b7a88de4` feat(sources): SubagentLibrary over sources and code-defined specs
- `4e47b6ac47dc377b3e595c0e1e300ac80aad7f9e` refactor(skills): back skills_index, list_skills and subagent profiles with ZiroDefaults libraries
- `ada1da189a31f2424908089210e61d6356820e2e` refactor(skills): late-bind search_skills and load_skill_ref to configurable skill_library
- `f2fdf6b3c60673f36c00cd7723cd685a4c85a26a` refactor(subagents): resolve children via SpawnContext libraries and an LRU, version-aware graph cache
- `b5c6f54` docs(agents): map ziro.sources in the key modules table
- (this commit) test(golden): make the golden hermetic against the workspace AGENTS.md; tick Task 10

### Decisions and deviations

- Task 7 leaves plugin discovery inert for catalog listing until the plugin registry is initialized, preserving existing `/skills` behavior. The legacy index/reindex adapter still calls `combined_skill_roots()`.
- The plan suggested monkeypatching `ziro.plugins.discovery.skill_roots`, which does not exist. Tests patch `ziro.core.paths.skill_roots`, the actual seam.
- Task 8 tests were added after implementation had begun; they exposed and drove fixes for UTF-8 read errors being reported as unsafe paths and for source file-prefix filtering.
- Task 9 widened `ProfileLike` to cover graph requirements and updated the existing failover fake's signature for the new `subagents` argument.
- The required `AGENTS.md` row changes the capped text injected into the default agent prompt. The golden test therefore fails on `system_prompt` although tool names and compaction prompt still match. Root cause: the `hermetic` fixture only chdir'd, but a dev checkout resolves the workspace to `PACKAGE_ROOT`, so the repo's own `AGENTS.md` leaked into the captured prompt. Fix (deviation, recorded here): the fixture now sets `ZIRO_WORKSPACE=tmp_path`, and the fixture JSON was re-recorded once from the pre-refactor tree (`c9bddf6`, in a temporary worktree with its sources first on `PYTHONPATH`), not from the refactored tree. The refactored HEAD matches that recording byte for byte, so the golden still pins pre-refactor behaviour.

### Gates

- First full-suite run (implementer): 3,390 passed, 15 failed: the golden (above) and 14 UI snapshots. The snapshots pass in isolation and on rerun (15/15); the failing run's SVGs carried the `nocolor` pseudo-class, i.e. `NO_COLOR` was set in that implementer's sandbox. Environmental, no snapshot updated.
- Final full suite: `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider`: **3,405 passed, 2 skipped, 0 failed**; no new failures versus baseline (0).
- `uv run mypy .`: no issues in 539 source files. `uv run ziro schema --check`: up to date, exit 0. Golden + config schema tests: 4 passed.
- Invariant greps: no new `Any`; one em-dash hit is an existing inline comment moved verbatim from `core/agent_profiles.py` (master line 751); the `print(` hits are `fingerprint(`; no schema diff.

## C1 start

- Start commit: `ecb9028c442822c9eac16d5956504f6c386b1091`.
- Start config doctor code: 0.

## C1: Context channel interfaces

**Status:** Complete. Tasks 1-9 are implemented and committed; Task 10 gates and the review follow-up pass.

### Commits

- `a7382d8` feat(context): async call helper and context provider types
- `03cf215` feat(memory): MemoryProvider protocol and value types
- `8673d65` feat(memory): MemoryConfig extraction and scope fields
- `d2c6c02` feat(memory): scope resolver keyed by config, reserved namespace segments
- `b3c1aa0` fix(memory): page store reads past ten and allow namespace override
- `2436000` feat(memory): ZiroMemoryProvider with workspace-keyed agent layers
- `1145ab3` feat(memory): project scope and layer-1-only maintain
- `d2e69ca` fix(memory): reflection and saves use the resolved scope (flavour bug)
- `a493306` feat(memory): thread workspace into subagent, queue and scenario configs
- `ecc5ebd` fix(memory): bound semantic store search results
- (this commit) docs(nightly): C1 interfaces log

### Decisions

- `Scope` carries `user_id` and the workspace path so providers can key records without reading process state.
- All memory IDs are scope-qualified; a mismatched scope prefix returns no record and cannot delete one.
- Indexing takes up to `top_n` rows per scope, round-robins by scope within the chars/4 token proxy, and stops a scope when its next row exceeds the remaining budget. Search uses query-word fraction when no vector index is available.
- Maintenance consolidates only the agent write layer. Project scopes are included for children so their existing on-demand project-memory reads continue to work.
- Store reads page at 100 records and filter exact namespaces; this prevents both the old ten-record cap and LangGraph prefix matches from crossing workspace layers.
- Reflection remains the `reflect_memory` node and becomes async here. The extraction post-hook remains in C4.
- Queue workspace is captured at submit time; the existing SDK runner already supplies workspace, so SDK wiring needed no change.
- Vector search issues one bounded query per layer; records without embeddings receive score 0.

### Deviations

- Flavour loading initially imported LangGraph through the new scope resolver and failed its lightweight-import test. Resolver runtime imports are lazy, preserving that existing contract.
- The repository has no planned `_store()` test helper in `test_memory_reflection.py`; Task 5 used a real `InMemoryStore` for pagination and prefix behavior, then updated the local fake stores to accept `offset` and expose namespaces.
- The index round-robin fixture uses short stable IDs because generated UUIDs exceed the plan's illustrative 30-token budget. The assertion still checks alternation and total cost.
- `ziro schema --write` regenerated successfully but produced no schema file diff. `--check` passes.
- Tasks were implemented inline by the assigned implementation sub-agent rather than with a fresh implementer for each task. TDD, per-task commits, and a final independent read-only review were retained.
- Independent review found indexed `InMemoryStore` queries could repeat an unembedded page indefinitely or crash on a missing score. A regression test reproduced the crash before the fix; using one bounded query also removes the paging loop.
- Review disposition: no critical findings. I1 is fixed and the focused provider test plus final suite pass. Minor M1/M2 were left unchanged: `MemoryRecord.from_item` normalizes `reflection`/`tool` provenance to `agent`, and `save_memory` still reports success after a rejected save (also retains a stale local/comment). Reserved-name discovery (M3) is expected to be handled in C2.

### Gates

- Final full suite: `env -u NO_COLOR uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider`: **3,453 passed, 2 skipped, 0 failed** in 91.56s. `comm -13` against `.nightly/baseline-failures.txt`: **0 new failures**.
- `uv run mypy .`: success, no issues in 552 source files; no new declared `Any` in the package diff.
- `uv run ziro schema --write` and `uv run ziro schema --check`: exit 0; no generated schema changes. Final schema check passes.
- Schema and doctor tests: **27 passed**. Config doctor exit code: **0**, matching C1 start.
- Targeted C1 tests passed per task. No e2e/eval tests or snapshot updates were run.

## Plan A review fixes

### Dispositions

- #1 Fixed in `5db83b2`: `ZiroDefaults` now selects one winning skill root for listing and reads, so lower-layer references cannot leak through a native shadow or its plugin gate. Regression covers search listing and direct load.
- #2 Fixed in `c69f428`: restored the master `load_skill_ref` docstring verbatim. `search_skills` text was already unchanged. The golden remained unchanged and passed.
- #3 Fixed in `5db83b2`: `ZiroDefaults.local_path` raises `UnsafePathError` for a reference symlink escaping its skill. Regression skips if symlinks are unavailable.
- #4 Fixed in `c69f428`: diagnostics deduplicate repeated source-version errors while retaining cached listing diagnostics.
- #5 Fixed in `c69f428`: `SubagentLibrary.catalog()` uses the computed spec metadata, preserving description and enabled values for filtering. The current `AgentSpec` API has no agent-level `enabled` field, so that state cannot be constructed directly; plugin policy `enabled` is not an agent enabled flag.
- #6 Fixed in `c69f428`: added concrete return types to `make_skill_tools`, `SkillLibrary._build_index`, and `SkillLibrary.index`.
- #7 Fixed in `c69f428`: restored locking around the explicit-root library key and value; a concurrent creation regression fails without the lock.
- #8 Recorded exception in `a63d48f`: `ZiroDefaults.skill_roots()` retains lazy `enabled_plugin_skill_roots()` lookup. Using `combined_skill_roots()` caused the existing fresh-registry `/skills` tests to fail (#plugin_agents and #skills_catalog). The comment now explains the preserved behavior.
- #9 Fixed in `c69f428`: deleted unused `_load_plugin_subagent_md`; `_subagent_md_entries` now uses the public `enabled_plugin_agent_specs()` accessor without reading `_REGISTRY` directly.
- #10 Fixed in `c69f428`: unknown-child errors list all catalog ids, including disabled entries, matching master.
- #11 Fixed in `c69f428`: a zero-source library reports its initial build as `True`; the next unchanged refresh reports `False`.
- Record only, no code change: review Focus 3 remains the intentional native-shadow behavior required by spec 4.4. `reindex_skills` may still say rebuilt when only an agent definition changes; this is accepted. DirectorySource prefix validation was a one-line safe fix with a regression, included in `5db83b2`.

### Gates

- Final suite: `env -u NO_COLOR uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider`: **3,460 passed, 2 skipped, 0 failed**. `comm -13` against `.nightly/baseline-failures.txt`: **0 new failures**.
- `uv run mypy .`: success, no issues in 552 source files.
- `uv run ziro schema --check`: up to date, exit 0.
- `tests/test_embeddable_sources_golden.py`: **2 passed**. Fixture was not re-recorded.
- Review-fix commits: `5db83b2`, `c69f428`, `a63d48f`. The log is committed separately as the final review-fix commit.

## C1 review fixes

### Dispositions

- #1 Fixed in `35b6dc0`: the reflection node runs synchronous `active_count` through `ziro.core.aio.call`; the regression confirms store search runs off the event-loop thread.
- #2 Fixed in `35b6dc0`: `all_flavours()` skips dot- and underscore-prefixed directories while `load_flavour()` continues rejecting reserved names. Regression covers `_ws` discovery.
- #3 Fixed in `35b6dc0`: removed the unused `mem_scope` local and its stale comment.
- #4 Record only for C3: M1 remains because reflection overwrites `source` with `reflection`, then `MemoryRecord.from_item()` only preserves `agent`, `extractor`, and `import`, normalizing provenance to `agent`. C3 should retain existing provenance when maintaining a record. M2 remains because `save_memory` reports success after `save_sync` rejects a draft; C3 reworks this tool. Updated the stale `MemoryRecord.source` comment to list current persisted values.

### Gates

- Focused review regressions: **2 passed**; `tests/test_memory_reflection.py` + `tests/test_flavours.py`: **43 passed**.
- `env -u NO_COLOR uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider`: exit 0; baseline failure file is empty, **0 new failures**.
- `uv run mypy .`: exit 0.
- `uv run ziro schema --check`: exit 0, schemas up to date.
- Review-fix commits: `35b6dc0`; this log is committed with the final review-fix commit.

## C1 review fixes, round 2

### Dispositions

- #5 Fixed in `8c6b2e2`: memory workspace namespace labels replace dots with underscores while retaining the workspace key digest. `workspace_key()` itself is unchanged. The pre-C1 legacy agent namespace remains in the read layers. A real temporary-file `SqliteStore` regression covers save, index, search, active count, and maintenance for `my.repo`.
- #6 Verified: `35b6dc0` already moved `active_count` off the event loop in `memory/node.py`; no additional change.
- #7 Fixed in `8c6b2e2`: construct the index ranker once outside the sort key, reject qualified IDs with empty keys using literal narrowing, and remove the unreachable empty-layer rejection. Regression covers the empty key.
- #8 Record only for C2: the prompt memory block renders a legacy record's description or title, with missing description sourced from `content[:200]`. This is plan-mandated until C2 replaces the block with pull tools.
- Namespace review: user IDs and agent/flavour IDs were already direct labels in unkeyed memory namespaces before C1, so their existing behavior is preserved. Project workspace keys are scope IDs, not store namespace labels. Only the C1-added workspace-key namespace label required sanitization.

### Gates

- RED proof: the SQLite `my.repo` regression failed on `InvalidNamespaceError` because namespace labels cannot contain periods; the empty-ID regression failed because `split_id("agent:")` returned an empty key.
- Focused memory provider and type tests: **19 passed**.
- First full-suite run: **3,462 passed, 2 skipped, 1 failed** (`tests/test_ziro_defaults.py::test_roots_origins_shadowing_and_read`). Isolated rerun passed; final full-suite rerun passed: **3,463 passed, 2 skipped, 0 failed**. The baseline failure list is empty.
- `uv run mypy .`: exit 0, no issues in 552 source files. `uv run ziro schema --check`: exit 0, schemas up to date.
- Review-fix code commit: `8c6b2e2`; this log is committed separately as the final round 2 commit.

## Task 0: isolate overridden skill roots

- Outcome: `tests/test_ziro_defaults.py::test_roots_origins_shadowing_and_read` used the process-wide cached `default_skill_library()` while monkeypatching the global skill roots. It now creates a fresh `SkillLibrary([ZiroDefaults()])`, so the test's source and index cannot inherit another test's initialized singleton. The intermittent failure did not reproduce in isolation; the whole file passed (**3 passed**).
- Commit: `10be20a`.

## C2: Context channel

### Tasks and commits

- Task 1, context state, synthetic tag, escaped renderer: `4d0471d`.
- Task 2, `omit_agents_md`, SpecProfile surface and SDK context inputs: `0599343`.
- Task 3, built-in context providers: `0d943e3`.
- Task 4, turn-pinned context node: `a63c05d`.
- Task 5, static prompt, context graph wiring, compaction reset, migrations and golden: `4efe4c0`.
- Task 6, per-request merge into adjacent human messages: `620147e`.
- Task 7, TUI and REPL history filtering: `25f4cd3`.
- Follow-up from the final gate: `cce7cc0` removes a test-only monkeypatch for `load_agents_md`, which Task 5 removed from `ziro.graph.nodes`.
- This commit records the C2 run and manual eval follow-up.

### Decisions

- Applied the plan's merge rule for every provider: context merges into an immediately preceding human message, including `REF_INLINE`; following a `ToolMessage` it remains a separate human message. The Anthropic merge shape is covered.
- Used the plan's section titles, order, summary placement, full/change rendering, empty-full suppression and project-memory hint. Provider failures preserve existing pins; `None` removes an existing pin and produces a removed section.
- Host context providers replace built-ins by key and are ordered by `(order, key)`. SDK profiles default AGENTS.md off. Native and imported plugin subagents share `subagent_profile`, so `omitClaudeMd` is mapped there.
- Scout alone opts out of AGENTS.md. Other children receive it by default; mode and project memory remain excluded from child context as specified.

### Deviations

- Task 0's flaky failure was not reproducible alone. The direct leak was the test's use of a singleton while monkeypatching its global source roots, so test-local library construction provides isolation.
- The C2 plan named `_load_plugin_subagent_md`, but no such helper exists in this checkout. Plugin frontmatter is already routed through `subagent_profile`; the alias regression covers that common constructor.
- New snapshot content is stored by pytest-textual-snapshot as `.raw` (the file contains SVG), not the `.svg` extension named in the plan. Only `test_resumed_thread_hides_context_messages` was regenerated; its baseline has `hello` and no `SECRET-CTX`.
- The Task 3 provider test file and Task 5 graph test file were added after the implementations, so those two tasks lack the planned pre-implementation failing-test proof. Other focused tests were run after implementation; the Task 5 existing prompt migration tests exposed the obsolete fixture patch during the full gate and it was fixed in `cce7cc0`.
- Final schema generation produced no schema changes. Config doctor returned 0; C2 adds no config model or loader field.

### Gates

- Task 0 file: **3 passed**.
- Focused Task 1: **57 passed**. Task 2: **74 passed**. Task 3: **7 passed**. Task 4: **3 passed**. Task 5 focused integration set: **169 passed**. Task 6: **43 passed**. Task 7: REPL and TUI snapshot tests **11 passed**, with the named snapshot regenerated only.
- First full C2 suite: **3,487 passed, 2 skipped, 1 failed**, the stale `test_tool_round_budget.py::test_both_none_is_noop` monkeypatch. Removed that obsolete fixture setup; isolated rerun: **1 passed**.
- Final `env -u NO_COLOR uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider`: **3,488 passed, 2 skipped, 0 failed**; `comm -13` against `.nightly/baseline-failures.txt`: **0 new failures**.
- `uv run mypy .`: success, no issues in 562 source files. `uv run ziro schema --write`: 27 schemas written, no tracked schema diff. `uv run ziro schema --check`: pass. `uv run ziro config doctor --json`: exit 0.
- No paid, networked eval, e2e or eval suite was run.

### Manual follow-up: re-baseline evals after C2 (spec 5.3)

C2 changes the prompt layout (static system prompt plus `<ziro-context>` messages). Before merging this branch:

1. Compare pre-C2 `10be20a` with the C2 code commit `cce7cc0`. On each revision, use the same model and run `./scripts/eval-smoke.ps1 tier2` (38 single-turn plus multi-turn goldens) and `$env:ZIRO_EVAL_DATASET=".dataset_multiturn.json"; ./scripts/eval-smoke.ps1 tui` (TUI tier).
2. Compare per-metric scores. A regression blocks C3 by spec 5.2; the overnight run built C3 before this check, so review C3 only after the comparison passes.
3. Hosts wanting a minimal channel can replace providers by key or set `MemoryConfig(enabled=False)`.

### Orchestrator follow-up: root cause of the flaky `test_ziro_defaults` tests

- Task 0's local-library change (`10be20a`) did not fix the flake: the orchestrator's C2 gate run still failed `test_roots_origins_shadowing_and_read` and `test_skill_roots_do_not_build_plugin_registry` under `-n 4`.
- Root cause: `tests/test_fs_tools_scratch.py::_reimport` popped `ziro.core.paths` from `sys.modules` and re-imported it, leaving a fresh module object in `sys.modules` and on the `ziro.core` package. `ziro.sources.defaults` still holds the original, so later `monkeypatch.setattr("ziro.core.paths.skill_roots", ...)` patched the copy and missed the code under test. Deterministic repro: `pytest tests/test_fs_tools_scratch.py tests/test_ziro_defaults.py` (2 failed before, 8 passed after).
- Fix: `_reimport` records both entries through `monkeypatch` so teardown restores the original module objects; the trailing "reset" re-import is dropped. Full suite twice: 3,488 passed, 2 skipped, 0 failed; mypy clean.

## C2 review fixes
- Item 1 fixed in `77de763`: REPL and TUI `/save` omit all synthetic human messages, matching resume-history behavior. Added regression tests for both exporters.
- Item 2 fixed in `8f19555`: offloaded `load_agents_md_config`, `load_memory_config`, and `resolve_spec` to worker threads; added a thread identity regression test.
- Item 3 fixed in `8f19555`: escaped provider keys used as context section titles; renderer and node regressions cover forged closing tags.
- Item 4 recorded in `8f19555`: added node tests for owner change forcing FULL, provider exception/timeout/invalid result preserving pins, and host provider replacement. No behavioral defect was exposed.
- Item 5 recorded: compaction transcript skips every synthetic human, including `REF_INLINE` and `MEDIA_FOLLOWUP`, as specified by C2 section 3.5. This also means referenced file/media content is omitted from running summaries.
- Gates: focused context/export tests 18 passed; full suite 3,497 passed, 2 skipped, 0 failed; `comm -13` reported 0 new failures; `uv run mypy .` passed; `uv run ziro schema --check` passed. No snapshots regenerated; no evals or e2e run.

## C2 review fixes, round 2

- Item 6 fixed: on a turn start whose `context_owner` differs from the current owner, the context node drops all pins, so a failing provider cannot carry the previous agent's pin (e.g. its memory index) into the new owner's FULL message. Regression in `tests/test_context_node.py`.
- Item 7 fixed: `_persist_transcript` skips synthetic human messages, so child transcripts read via `get_subagent_transcript` carry no `<ziro-context>` blocks. Regression in `tests/test_subagents.py`.
- Item 8 fixed: provider-less pinned keys sort after every provider order (`inf` sentinel).
- Item 9 fixed: host providers read via `getattr(getattr(profile, "spec", None), "context", ())`. Regression in `tests/test_context_graph.py`.
- Item 10 recorded: body text can still forge a `## ` heading inside the block; spec 4.2 mandates only the tag escape. Hardening follow-up.
- Implementer (Codex) hit its usage limit after writing the changes and before committing; the orchestrator reviewed the diff and committed it. Gates (orchestrator): 3,501 passed, 2 skipped, 0 failed; mypy clean (563 files); schema check passes.

### Manual follow-up

- Post-C2 harness eval (orchestrator, at `3141148`): 37/37 vs 35/37 baseline at `c9bddf6`; the spec's tier2 and tui re-baseline remain a manual follow-up.

## C3 start

- Start commit: `21edfddef56851ad86d2d88c7621b72557ad6256`.
- Start config doctor code: 0.

## C3: Memory surface

**Status:** Complete. Tasks 1-7 done, all gates green.

### Commits

- Task 1, secret detector: `78c4eef`.
- Task 2, draft validation: `6f94e46`.
- C1 review note M1, provenance retained through maintenance: `2eca059`.
- Task 3, write scopes and the subagent ceiling: `147eacb`.
- Task 4, search/read/save/forget tools over the provider: `f836294`.
- Task 5, `create_agent(memory=<MemoryProvider>)` and bundled tool lists: `2cfa8aa`.
- Task 6, `/memory` over the provider: `cdae97d`.
- (this commit) docs(nightly): C3 memory surface log.

### Decisions where the plan left a choice

- `MemoryDraft` landed in `ziro.memory.provider` (C1), not `ziro.memory.models`;
  Task 2's tests and `validation.py` import it from there.
- The plan's C2 test name `test_memory_section_header_entries_and_project_hint`
  landed as `tests/test_context_providers.py::test_memory_header_project_hint_and_subagent_scope`;
  that landed test carries the new `Use read_memory(id) for a note's full text.`
  last line (now shown whenever the section lists entries).
- A save whose requested scope kind resolves to no `Scope` (project memory
  disabled by config, or a kind outside `MemoryConfig.scopes`) is refused with
  `rejected: scope '<s>' is not writable here`, the same refusal as the child
  ceiling; a read of such an id returns `not found: <id>`. The D8 gate tests
  (`tests/test_project_memory_gate.py`) keep their intent on these strings.
- An unrecognized `/memory` subcommand prints the usage line
  `/memory [search <q>|show <id>|forget <id>|path]`.
- `write_kinds` narrows a config value to the known scope kinds (unknown entries
  dropped; a garbage `memory_write_kinds` degrades to agent-only, never wider)
  and `profile_write_kinds(profile)` is one shared helper called from both
  `SpawnContext` builders (runner + REPL session) instead of the two inline
  copies the plan sketches.
- In the bare `/memory` listing the title comes from the index entry and the
  origin from the concurrently fetched item (decision 8); an entry whose `get`
  returns `None` meanwhile is skipped. Those provider calls go through
  `ziro.core.aio.call` under `PROVIDER_TIMEOUT_S`; the Task 4 `*_text` helpers
  cover the `search`/`show`/`forget` subcommands.
- `tests/test_save_memory_scope.py::test_user_scope_hits_store` became
  `test_agent_scope_hits_store`: C3's default save scope is `agent` (spec 3.7
  renames today's behaviour), and its assertions (workspace-keyed agent store
  namespace, no project file) are unchanged.

### Deviations

- C1 review note M1 is named "for C3" in this log but is not a plan task, so it
  got its own TDD commit (`2eca059`,
  `tests/test_memory_reflection.py::test_maintenance_retains_record_provenance`)
  between Tasks 2 and 3: reflection no longer stamps `source="reflection"`,
  which `MemoryRecord.from_item` normalized to `agent`, so a maintained record
  keeps its own agent/extractor/import provenance. M2 is resolved by Task 4:
  `save_memory` now reports `saved: <id>`, `merged into <id>` or
  `rejected: <reason>` from the provider's `SaveResult`.
- Task 4's moved tests were switched to `await tool.ainvoke(...)` and the new
  output strings (the plan's Files text names this), and
  `tests/test_save_memory_scope.py`'s fake store gained the `offset` parameter
  the provider's paged reads use.
- Task 5's injection tests bind `user="alice"`: `create_agent` takes no user in
  the plan's arg list and `Agent._ensure_runner` fails fast without one.
- `researcher` and `writer` also bind `memory:save_memory` in their
  `settings.yaml`, but the plan names only the five listed agents for the new
  tools; those two keep their existing memory surface (save +
  `load_project_memory`).
- Task 2's planned RED proof first failed on `MemoryDraft` being imported from
  the wrong C1 module (decision 1); the planned `ModuleNotFoundError` for
  `ziro.memory.validation` was then reproduced with the module moved aside.
- Task 4's `test_tools_not_registered_when_memory_disabled` stayed red through
  the tool implementation (the bootstrap gate is part of that task) and passed
  once `build_local_registry` registered the tools only when
  `MemoryConfig.enabled`.

### Gates

- Task tests: Task 1 26 passed; Task 2 34 passed (with Task 1); Task 3 55 passed
  (`test_memory_write_scopes` + `test_subagents` + `test_session_coupling`); the
  C1-note regression 28 passed; Task 4 57 passed (its Step 4 list); Task 5 20
  passed (its Step 5 list); Task 6 14 passed, then its Step 4 list 241 passed.
- Final `env -u NO_COLOR uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider`:
  **3,574 passed, 2 skipped, 0 failed** in 95.33s. `comm -13` against
  `.nightly/baseline-failures.txt`: **0 new failures** (the baseline file is
  empty). No intermittent failure to re-run.
- `uv run mypy .`: success, no issues in 572 source files; the package diff adds
  no declared `Any` (one docstring sentence contains the word).
- `uv run ziro schema --check`: exit 0, schemas up to date (C3 adds no config
  field; no regeneration needed). `uv run pytest tests/test_config_schemas.py
  tests/test_config_doctor.py`: **27 passed**. `uv run ziro config doctor
  --json`: exit **0**, matching the C1 start code recorded above.
- Em-dash scan over the whole diff (Task 7 Step 4): the only hit is the plan's
  own ticked Step 4 checkbox, whose grep pattern quotes that character itself;
  no implementation, test or log line adds one.
- Golden re-recorded once in Task 5: only `forget_memory`, `read_memory`,
  `search_memory` added to `cli_default.bound_tool_names`; `sdk_bare` unchanged.
- No paid, networked eval or e2e suite was run; no UI snapshot was regenerated
  (C3 changes no rendered UI). Manual follow-ups stay open: the post-C2 eval
  re-baseline (spec 5.3) and the C4 cost eval (spec 5.2).

## Plan B: Embeddable sources (new behaviour)

**Status:** Complete. Tasks 0-9 done, all gates green.

### Tasks and commits

- Task 0, baseline confirmed (`.nightly/baseline-failures.txt`, empty): `a77191f`.
- Task 1, `SpawnCeiling` and the pure verdict: `a553cb8`.
- Task 2, enforcement at spawn, reporting, menu marking: `b3a8f74`.
- Task 3, `SkillsSnapshot` and `SkillLibrary.context_snapshot`: `5c6fd09`.
- Task 4, `create_agent`/`AgentSpec` sources, host libraries, run-config library,
  neutral wording: `7bc4d2d`.
- Task 5, `load_skill`, core binding, turn pinning, version checks: `952b3be`.
- Task 6, the `skills` context provider: `832564e`.
- Task 7, queue split paths and `Agent.submit`: `bf444c4`.
- Task 8, docs ("Embedding ziro-core"): `ba5577a`.
- (this commit) Task 9, final verification and this log.

### Mapping onto the C2 context channel

- `SkillsContextProvider` already existed as C2's `ziro/context/skills.py` slot
  (`key = "skills"`, `order = 30`, in C2's built-in list, returning `None`). It is
  extended in place; no second provider was created.
- `SkillsContextSnapshot(ContextSnapshot)` adds `mode` to the pin. C2 rebuilds the
  previous value as a plain `ContextSnapshot`, so its `diff` rebuilds a
  `SkillsSnapshot` from `prev.text` (`SkillsSnapshot.mode_of_text`) and delegates
  to Task 3's id-level `diff`.
- `SkillsSnapshot` / `build_skills_snapshot` live in `ziro/sources/snapshot.py`
  (not `skills.py`) so the two modules do not import-cycle; `SkillLibrary.
  context_snapshot` is the bridge and `ziro.sources` re-exports `SkillsSnapshot`.
- Task 5's `ziro.rag.retriever.resolve_skill_library` is the provider's library
  lookup, imported inside `snapshot` for the same reason.

### Decisions where the plan left a choice

- `make_subagent_tools` passes `ceiling=getattr(spawn_ctx, "ceiling", None)`; the
  plan text said `spawn_ctx.ceiling`, but `tests/test_background_subagents.py`
  calls `make_subagent_tools(None, policy)` and the neighbouring `subagents`
  argument is read the same tolerant way. A context without a ceiling marks
  nothing in the menu; spawn enforcement is unaffected.
- Task 2's tests add an autouse fixture pointing `ziro.state.threads_index.
  index_path` at a per-test tmp file (the `tests/test_modes_gate.py` pattern), so
  a mode lookup with no explicit `mode` resolves deterministically to the default
  mode instead of reading the developer's threads.json.
- `_validate_sources` treats a path shorthand as a directory in both `skills=`
  and `agents=`, and checks a `DirectorySource` in `sources=` by its `.root`
  (Plan A's constructor does not).
- `docs/subagents.md` gets `## Embedding ziro-core` immediately after
  `## Open questions` (the plan's wording), before `## Dependencies to add`. The
  ceiling subsection is full there only; `apps/docs/reference/sdk.mdx` and
  `authoring-agents.md` cover the same list compactly and name
  `docs/subagents.md`, section "The spawn permission ceiling", because the
  published Mintlify page has no copy of that subsection.
- `SkillsContextProvider.snapshot` returns `None` for any discovery value outside
  auto/catalog/search (the plan states the legacy case; this is the same rule for
  a malformed value).

### Deviations

- Task 5's plan named only `catalog`, `search` and `stats` gaining `refresh`, but
  `test_pinned_tools_do_not_recheck_versions` asserts `SkillLibrary.refresh` is
  never called under a pin, and `load_skill`/`search_skills` also reach `read`,
  `ref_files` and (previously) `meta`, all of which refreshed through `_visible`.
  So the version check moved out of `_visible` into the four entry points
  (`catalog`, `search`, `stats`, `index`, all with `refresh`), while `meta`, `read`
  and `ref_files` serve the current merged state (built once if never built). The
  legacy per-call cadence is kept: with no pin the three skill tools call
  `catalog(refresh=True)`, and `search_skills`/`load_skill_ref` now read a hit's
  meta from that `catalog()` result instead of `library.meta(...)`.
- `tests/test_rag_tools.py::test_search_skills_no_hits` monkeypatched `lib.search`
  with `lambda query, k: []`, which rejected the new `refresh` keyword. The fake
  takes `refresh=True`; assertions untouched (a test changed to a new seam).
- Task 2 Step 4: `tests/test_subagent_failover.py` and
  `tests/test_hooks_subagent_stop.py` built `SpawnContext` with `registry=object()`,
  which the plan sanctions replacing with `ToolRegistry()`. Assertions untouched.
  The verdict reads `registry.source_of` eagerly by plan, so a dummy registry is a
  test bug; the ceiling was not relaxed for it.
- `tests/test_queue_host_jobs.py` imports `ziro.runtime.runner` before patching:
  that module binds `build_local_registry` / `build_graph` at import, so a first
  import happening while a patch is live freezes the fake into it (seen as the two
  `Agent` tests failing only when run after the worker tests).
- `Agent.asubmit` uses `cast` for `runner._store` / `runner._checkpointer` (both
  `Optional` on the runner, required by `WorkerPool`), not `type: ignore`.
- The Plan B diff adds no user-facing em-dash. Three code comments/module
  docstrings use the em-dash style already throughout `packages/`; the plan's own
  Task 8 Step 2 check over that commit is clean.

### Gates

- Task tests: Task 1 17 passed; Task 2 124 passed (its Step 4 list); Task 3 15
  passed; Task 4 52 passed (its Step 4 list); Task 5 137 passed (its Step 4
  list); Task 6 72 passed (its Step 4 list plus the C2 context node files);
  Task 7 49 passed (its Step 4 list); Task 8 `tests/test_cli_readme_sync.py`
  1 passed.
- Final `env -u NO_COLOR uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider`:
  **3,657 passed, 2 skipped, 0 failed** in 99.37s. `comm -13` against
  `.nightly/baseline-failures.txt`: **0 new failures** (the baseline file is
  empty). No intermittent failure to re-run.
- `uv run mypy .`: success, no issues in 581 source files; the package diff adds
  no declared `Any`.
- `uv run ziro schema --check`: exit 0, schemas up to date (Plan B changes no
  config model; no regeneration needed). `tests/test_config_schemas.py`
  `tests/test_config_doctor.py` `tests/test_config_doctor_core.py`: **37 passed**.
- Success criteria: 3 = `test_store_source_agent_lists_and_refreshes`; 5 =
  `test_hitl_parent_spawn_withholds_shell_and_write` (mapping, directory, store,
  `ZiroDefaults`) plus `test_read_only_tools_pass_even_when_ask_gated`; 6 =
  `test_cli_job_recovered_after_restart_still_runs`; 7 = the mypy step.
- `tests/test_embeddable_sources_golden.py` stayed green throughout and was never
  re-recorded.
- No paid, networked eval or e2e suite was run; no UI snapshot was regenerated
  (Plan B changes no rendered UI). Manual follow-ups stay open: the post-C2 eval
  re-baseline (spec 5.3) and the C4 cost eval (spec 5.2).

## C3 review fixes

Two reviewers (DeepSeek, GLM) reviewed C3 (`21edfdd..e8c2fb1`); the orchestrator
triaged the findings into `.nightly/review-c3.md`. Every fix below narrows
access or fails closed; the secret detector, the subagent write ceiling and Plan
B's spawn ceiling were only tightened. Each behavioural fix has a regression test
written and seen failing for the stated reason before the fix.

### Dispositions

1. **Fixed (security blocker).** `forget_memory` now takes the same writable
   scope set as `save_memory` (`forget_text` takes `writable`); an id whose scope
   is not writable returns `rejected: scope '<kind>' is not writable here`
   without a provider call or an existence check. Tests: an agent-only child
   cannot forget `user:`/`project:` ids; a top-level `write_scopes: ["agent"]`
   likewise, while `read_memory` still reaches them. `/memory forget` is
   user-initiated and keeps all resolved scopes.
2. **Fixed.** `write_scopes: []` means no writes (was all kinds) in `write_kinds`
   and `profile_write_kinds`; the child default uses `is None`.
3. **Fixed.** A run is a child when `memory_write_kinds` is present in its
   configurable OR `subagent_depth` is set (including `0`); the ceiling then
   applies and defaults to agent-only.
4. **Fixed.** `MemoryDraft.name` is validated: at most 64 characters of
   `[A-Za-z0-9._-]` starting alphanumeric, no control characters, secret-checked.
   Decision: title, description and name also reject the Unicode line and
   paragraph separators (Zl, Zp), because the frontmatter parser uses
   `str.splitlines()`, which breaks on them (an ` name: x` injection).
   A project fact saved without a name now derives `_slug(first line)[:40]`
   instead of the raw first line (it was a second injection path via `\r`); the
   derived id is therefore a slug, and it goes through the same validation.
5. **Fixed.** `ZiroMemoryProvider.save_sync` runs `validate_draft` itself (the
   tool still validates first). `maintain_sync` snapshots bodies, lets the
   reflector run, and reverts any rewritten body that fails validation (logged
   with loguru). `validate_draft` rejects an empty or whitespace body, so the
   floor holds for host providers.
6. **Fixed.** Detector extended, reject-only: JWT prefix, URL credentials
   (`scheme://user:pass@` with a 8+ character password), `pwd`/`password`
   `=`/`:` followed by 16+ characters, and `Bearer` followed by 20+ characters.
   Positive and negative tests added (URL without credentials, `user@host`,
   Bearer in prose, short placeholders). Known false-positive edge: a kebab-case
   phrase of 16+ characters right after `password:`. This widens spec 4.2's
   narrow set on purpose (both reviewers asked for it).
7. **Fixed.** `render_entry` joins `splitlines()` so a newline or ` ` in a
   legacy or host description cannot forge a `## ` section in `<ziro-context>`.
8. **Fixed.** Stale docstring reference now `memory_command_text`.
9. **Fixed.** `_inherited_memory_dir` runs through `ziro.core.aio.call` in
   `forget_text`. `/memory` resolves its inputs (config load, provider, scopes)
   inside a new `memory_view` coroutine via `call`, for both the REPL and the TUI
   worker, so the loop never does the blocking config load. As a side effect
   `/memory path` in the REPL is now queued on `pending_coro` like the others.
10. **Recorded, not changed.** `_has_control` checks Unicode Cc (plus Zl/Zp since
    item 4); Cf characters (zero-width, bidi) still pass, per spec decision 4.
10b. **Fixed.** `/memory` prints `memory is disabled for this agent` when
    `MemoryConfig.enabled` is false.
10c. **Deferred on purpose.** `memory` stays out of `SAFE_WHILE_BUSY_COMMANDS`:
    `/memory forget` mutates the store immediately, and the set's own rule says
    mutating commands must wait for a clean turn boundary. Pinned by a test and a
    comment.

### Commits

- `7275e34` fix(memory): forget_memory honours write scopes; empty write_scopes
  means none; fail closed on the child ceiling (items 1-3)
- `86904de` fix(memory): validate names and every write path; widen the secret
  detector (items 4-6)
- the final commit of this section: items 7-10c and this log

### Gates

- `env -u NO_COLOR uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider`:
  **3,706 passed, 2 skipped, 0 failed**; `comm -13` against
  `.nightly/baseline-failures.txt` (empty): 0 new failures; no intermittent
  failure.
- `uv run mypy .`: success, 581 source files, no new `Any`.
- `uv run ziro schema --check`: exit 0 (no config model changed).
- No evals or e2e run; no snapshot regenerated.

## Plan B review fixes

Two reviewers reviewed Plan B (`e8c2fb1..8de5e26`); the orchestrator triaged the
findings. Fixes are on `spec/embeddable-sources`, none pushed.

### Dispositions

0. **Fixed (security blocker).** `ToolRegistry.view` narrowed descriptors but
   shared the full tool store, and `get`/`select` read that store, so
   `build_graph` still bound a child's declared concrete core tools
   (`shell:run_shell`, `fs_write:write_file`) after the spawn ceiling withheld
   them; the older "inherit, never widen" rule leaked the same way for a concrete
   tool the parent never held. `get` and `select` now gate on the view's
   descriptors (a full registry's descriptors cover every tool, so it is
   unchanged). Callers of `get` checked: `build_graph` core binding, the
   schema-size and expand-refs filters, the tool node and the MCP manager (full
   registry). `select` has no other caller. `resolve_qualified_name` still reads
   the shared store on purpose: it returns a name, not a tool, and
   `load_tools`/`search_tools` stay gated by the view's allow predicate (changing
   it would turn a "denied" reply into "not found"). Tests build a REAL child
   graph (no mocked `get_child_graph`) under an HITL-gated parent and read the
   tools bound to the child LLM (`tests/test_child_graph_bound_tools.py`), plus
   the widening case and view/full-registry unit tests. Regression confirmed red
   before the fix.
0b. **Fixed.** The skills context provider resolves plugin active ids inside the
    `to_thread` call. Test asserts it runs off the loop thread.
0c. **Fixed.** The spawn menu resolves a bare concrete tool name to its qualified
    name (via the spawn context's registry) before the ceiling check, so it is
    marked `(withheld)` like the namespace form. Display only.
1. **Fixed.** `WorkerPool._run_one` host-job branch registers the spawn tools over
   a `SpawnContext` with the binding's skill and subagent libraries,
   `build_spawn_ceiling(profile)` and `profile_write_kinds(profile)` (the memory
   write ceiling must not default wider than the interactive path). Config jobs
   are unchanged. Tests: a host job registers `spawn_subagent` and
   `dispatch_subagents` for its declared child, and a HITL-gated host agent's
   ceiling withholds shell and fs_write in the queued path. The `_FakeProfile`
   double in `tests/test_queue_host_jobs.py` gained `load_tool_policy` and
   `load_subagent_policy`, with no assertion changed.
2. **Documented, follow-up.** The ceiling's risk set is the spec 5.3 glob list; a
   mutating tool outside it (a custom `write_file`, an MCP `fs:write_file`) is
   gated only by the child's own policy. Spec-conformant, not redesigned. The
   residual is stated in `docs/subagents.md` ("The spawn permission ceiling").
   Follow-up: extend the risk set to any tool the parent gates and the child
   would allow.
3. **Fixed.** `default_spawn_ceiling()` (also used for a profile with no
   `load_permissions`) gates `fs_write:*` to ask as well as denying shell. The
   spawn-context default test and a bare-profile test assert both.
4. **Fixed.** One-line comment that the skills provider's plugin filter fails open
   like the retriever (`load_skill` still blocks per call).
5. **Fixed.** `load_skill` joins the reference footer with `"\n\n---\n\n"`; the
   test asserts the separator.
6. **Recorded only.** An empty library in explicit `search` mode re-sends "no
   skills available" on a version change (harmless). Grandchild rights reuse the
   top parent's core (pre-existing; the ceiling still covers the mutating globs).
   Three code comments from Plan B still contain em-dashes
   (`sources/snapshot.py`, `context/skills.py` was replaced here,
   `subagents/ceiling.py`); not user-facing.

### Commits

- `73ece1c` fix(tools): a registry view never hands out a tool outside its
  allowed set (item 0)
- `db75215` fix(queue,subagents): host jobs spawn declared children under the
  ceiling; default ceiling gates writes (items 1, 3)
- `eb7fce9` fix(context,subagents,rag): review nits, and document the ceiling
  residual (items 0b, 0c, 2 docs, 4, 5)
- the final commit of this section: this log

### Gates

- `env -u NO_COLOR uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider`:
  **3,715 passed, 2 skipped, 0 failed**; `comm -13` against
  `.nightly/baseline-failures.txt`: 0 new failures; no intermittent failure.
- `uv run mypy .`: success, 582 source files, no new `Any`.
- `uv run ziro schema --check`: exit 0 (no config model changed).
- No evals or e2e run; no snapshot regenerated.

## C4 start

- C4 base branch: `spec/embeddable-sources`.
- C4 start commit: `af8e9c4605bef599ab101ecdba67a6a4ebeaf45f`.
- Start config doctor code: 0 (C1 start code).

## C4: Memory extraction (branch `feat/memory-extraction`, unmerged)

**Status:** Complete. Tasks 1-7 done, all gates green. Ships dark (`MemoryConfig.extract=False`) on its own branch; spec 5.2 gates the merge on a cost eval.

### Tasks and commits (all on `feat/memory-extraction`)

- Task 1, branch and start record: `b34a5a9`.
- Task 2, task registry with drain (`ziro/memory/extract.py`): `6c7d1d1`.
- Task 3, LLM extractor and validated save loop: `cd2c1b0`.
- Task 4, `memory_post` node: `b4c562a`.
- Task 5, graph wiring, pre-compaction hook, `create_agent(extractor=)`: `06df898`.
- Task 6, drain points (`TurnRunner.session`, `WorkerPool._run_one`, rich REPL, `run_scenarios`): `5fdb828`.
- Task 7, gates and this log: the final commit of this section.

### Decisions where the plan left a choice

- The plan's decisions 1-8 were followed as written (agent scope only, JSON-array prompt with a `TypeAdapter`, `ModelRef` pair resolution, `reflect_turn_count` as the one counter, cursor advances when a batch is scheduled, async compaction wrapper only when extraction is active, drain by loop and thread, usage logged not traced).
- Write-scope ceiling: extraction writes the `agent` scope, so `memory_post` and the pre-compaction handler both require `"agent"` in `write_kinds(config, cfg)` (a top-level agent with `write_scopes: ["user"]` or `[]` never extracts) and skip any run with a truthy `subagent_depth`. Tests: `test_extraction_respects_the_write_scope_ceiling`, `test_child_does_not_extract`.
- Validation and the secret check: `extract_and_save` runs `validate_draft` before `provider.save`, and `ZiroMemoryProvider.save_sync` validates again (C3 review fix 5), so the default provider is covered twice and a host provider at least once. A rejected draft is skipped with a warning; the others still save.
- `extract_and_save` also returns 0 without calling the provider or the LLM when no non-synthetic message is left, or when no `agent` scope was resolved (`MemoryConfig.scopes` excluding it).
- `memory_post` leaves the cursor and schedules nothing when the last message has no id, so a batch is never re-extracted forever.
- Node types are a `GraphNode` Protocol (`__call__(self, state, config)`) in `ziro/memory/extract.py` instead of the plan's `Callable[[AgentState, RunnableConfig], Awaitable[...]]`: LangGraph's node protocols name their parameters, so a bare `Callable` fails `StateGraph.add_node` under mypy (`ContextNode` is the precedent).
- `_extraction_llm` imports `build_adapter` from `ziro.llm.registry` inside the function, so tests patch `ziro.llm.registry.build_adapter`. It also resolves `${TIER}` tokens in the model through `resolve_model_token`.

### Deviations

- Task 1: the branch is created before the log entry is written, so the start record is committed on `feat/memory-extraction` (the plan lists the record first); the recorded values are unchanged (base `spec/embeddable-sources`, start `af8e9c4`).
- Task 5: `test_host_extractor_runs_after_turn` calls `drain_extractions()` inside the `async with agent:` block, because the session-teardown drain only lands in Task 6; it checks the saved record in the injected `InMemoryStore` (`source == "extractor"`, title and body) rather than through `memory_provider_for(...).index`. `create_agent(..., user="alice")` binds the user (`achat` takes none once the agent is built for it). The "bare compaction node" assertion reads `graph.nodes["compaction"].bound.func` (set for a sync node, `None` for the async wrapper).
- Task 6: `run_scenarios.run` is covered by a behavioural test (every dependency patched, the fake scenario schedules a slow task); the rich REPL `chat()` cannot be driven without a TTY, so its test checks the source order statically (`drain_extractions` before the goodbye line).
- Tests whose RED proof was an `ImportError` / `ModuleNotFoundError` / `TypeError` (new name or keyword) rather than a behavioural failure: Tasks 2, 3, 4, 5. Task 6's failed on `pending_extractions() == 1` as the plan states.
- A save that raises part-way through a batch drops the rest of the batch and `extract_and_save` returns 0 (the count is only informational).
- The em-dash grep over the diff first matched a test line that quotes the character; the test now uses `chr(0x2014)`.

### Known limits

- After compaction removes the cursor message, the next `memory_post` treats every remaining non-synthetic message as unseen (spec 3.3), so a span already extracted before the drop can be offered again; the index in the prompt plus the provider's own dedup absorb it.
- Extraction LLM calls are traced (follow-up commit below); usage is also logged as `memory extraction usage: ...` (loguru, info).
- The extraction call uses `reflect_max_tokens` (1024) as its output cap.

### Gates

- Task tests: Task 2 5 passed; Task 3 14 (19 with Task 2); Task 4 9 (28 with Tasks 2-3); Task 5 list 100 passed; Task 6 list 51 passed.
- `env -u NO_COLOR uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider`: **3,760 passed, 2 skipped, 0 failed** in 103s. `comm -13` against `.nightly/baseline-failures.txt` (empty): **0 new failures**; no intermittent failure to re-run. After it, one test assertion was changed (the em-dash note above) and `tests/test_memory_extractor.py` re-ran: 14 passed.
- `uv run mypy .`: success, 588 source files; the package diff adds no declared `Any`.
- `uv run ziro schema --check`: exit 0 (C4 adds no config field). `tests/test_config_schemas.py` + `tests/test_config_doctor.py`: 27 passed. `uv run ziro config doctor --json`: exit 0, matching the C1 start code.
- `MemoryConfig().extract is False`: asserted. Em-dash scan over the diff: clean after the fix above. No new `print(` in the package diff (the one grep hit is the existing REPL goodbye line).
- No paid or networked eval and no e2e run; no snapshot regenerated (C4 changes no UI).

### Manual follow-up: extraction cost eval (spec 5.2, 6 Q1). Do not run unattended.

Branch `feat/memory-extraction` (not merged) ships the extractor with `MemoryConfig.extract=False`.
1. On that branch, add to `<project>/.ziro/agents/default/settings.yaml`: `memory: {extract: true}` (keeps `extract_every_k: 3` and the agent's own model pair).
2. Run the TUI eval tier twice on the same dataset, extraction off then on: `./scripts/eval-smoke.ps1 tui`.
3. Cost: in Langfuse, compare the `memory_extraction` traces with the turn traces of the same sessions (input and output tokens, cost); the `memory extraction usage:` lines in `<workspace data dir>/logs/tui.log` are a fallback. Quality: the eval scores must not drop.
4. If the cost is acceptable, flip `MemoryConfig.extract` to `True`, run `ziro schema --write`, and open the PR from `feat/memory-extraction`. Otherwise try `extract_every_k` 5 or a cheaper `extract_model`, and repeat.

### Follow-up: trace extraction calls in Langfuse

Plan decision 8 left extraction untraced because the turn's trace is closed when the background task runs. Reversed: `memory_post` and the pre-compaction drop handler pass `trace_config(config)` to `schedule_extraction`, which sets it in the task's context; the default extractor calls `llm.ainvoke(prompt, config=...)` under it. The config carries the turn's callback handlers (never its callback manager, whose parent run is the closed turn) and only the `langfuse_*` metadata, with `run_name="memory_extraction"`, so each extraction is its own trace in the same Langfuse session. An untraced turn stays untraced. The trace is captured at schedule time, so a `/stop` handler swap does not reach a task already scheduled. Exit order is unchanged and already safe: `drain_extractions` runs in `TurnRunner.session()` teardown, before Langfuse's atexit flush. Host extractors keep their `(messages, index)` signature. Tests: `tests/test_memory_extract_tracing.py` (4). Gates: 3,764 passed, 2 skipped, 0 failed; mypy clean (589 files); schema check passes.

### Live check: extraction traces in Langfuse

Headless probe on `feat/memory-extraction` (`extract: true`, `extract_every_k: 1`, `@preset/ziro-test`, two turns in session `lfprobe1792210643`): Langfuse shows four traces in the session, `LangGraph` / `memory_extraction` per turn, same user id. Each `memory_extraction` trace holds one generation (`deepseek/deepseek-v4.1-flash`, 383 and 404 input tokens, 3 output plus 21 and 68 reasoning). Both replies were `[]`: the agent had already called `save_memory` in that turn, so the extractor correctly proposed nothing new. With the Langfuse keys blanked, the turn and its extraction still ran (usage line logged) and no trace was sent. Cost shows 0.0 for every trace, turns included: Langfuse has no price for that model, so the cost eval needs a model price defined in Langfuse or costs computed from token counts.
## C4 pointer

C4 extraction is complete on `feat/memory-extraction` (all boxes ticked there), unmerged, extract off; see that branch's nightly log for the cost-eval follow-up. The copy of the C4 plan on this branch stays unticked by design; a restart resumes on `feat/memory-extraction` per the runbook.

## Final harness drift check (orchestrator)

Behavioural harness tier (`./scripts/eval-smoke.sh harness`, 37 goldens through the real TUI, model `@preset/ziro-test`), scored offline:

| run | commit | passed |
|---|---|---|
| baseline | `c9bddf6` | 35/37 (`shell_run_deny`, `subagent_then_write` fail) |
| post-C2 | `3141148` | 37/37 |
| final | `87993c7` | 36/37 (`fs_write_new` fails) |

`fs_write_new` failed because the model chose an unscripted second `write_file` (to drop a trailing newline) after the first, approved write; the golden scripts one approval. The fs tools are unchanged on this branch and the first write prompted as expected, so this is run-to-run model variance, not a regression. The baseline's two failures (also seen varying between days) pass in both later runs. The spec's tier2/tui re-baseline after C2 and the C4 cost eval remain manual follow-ups.

### Extraction cost eval result (spec 5.2, 6 Q1)

Setup: `scripts/extraction-eval.sh` (8 seven-turn conversations through the real TUI, `@preset/ziro-test`, each golden on its own `ZIRO_HOME`), arm A = `extract: false`, arm B = `extract: true`, `extract_every_k: 3`; two runs per arm; costs from Langfuse (prices synced by `scripts/langfuse_prices.py`), recall from the final new-session turn. Report: `tests/evals/extraction_report.py`.

| run | recall | turn $ | extraction $ | extraction / turn |
|---|---|---|---|---|
| A1 | 7/8 | 0.0186 | 0 | 0% |
| A2 | 7/8 | 0.0191 | 0 | 0% |
| B1 | 8/8 | 0.0194 | 0.0032 | 16.6% |
| B2 | 8/8 | 0.0201 | 0.0027 | 13.5% |

- Extraction adds 13.5-16.6% (mean 15.0%) to turn cost, right at the 15% bar; B vs A end to end is +19% to +22% because B's turns are also 4-5% dearer (a longer memory index in every context message).
- Recall is not clearly better: both A failures were step-limit stops while searching memory (`x1` run A1, `x4` run A2), not missing facts. Without extraction the agent already saves stated facts itself via `save_memory` in most conversations.
- Extraction is noisy: 37 and 41 drafts over 16 calls, mostly facts about repo files (notes.md contents, the calc.py bug) rather than user-stated facts; the control conversation (no facts) still produced drafts. No secret was extracted (0/78).
- Two earlier passes were invalid and are kept for reference: `.nightly/extraction-v1/` (goldens shared project memory, extractor returned empty replies) and `.nightly/extraction-bad/` (fresh `ZIRO_HOME` hit the folder-trust prompt).
- Verdict: do not flip `extract=True` yet. Tighten the extractor prompt (user-stated facts and preferences only, nothing derivable from files or tool output), then re-run; also try `extract_every_k: 5`.

### Extraction cost eval, after tightening the extractor (`a7f97b1`)

The extractor now sees only user and assistant text (no tool results or calls) and keeps only facts the user stated. Same eval, two runs per arm, at K=3 and K=5:

| K | run | recall | turn $ | extraction $ | extraction / turn | drafts |
|---|---|---|---|---|---|---|
| 3 | A1 / A2 | 6/8, 7/8 | 0.0222, 0.0220 | 0 | 0% | 0 |
| 3 | B1 / B2 | 7/8, 8/8 | 0.0210, 0.0201 | 0.0006, 0.0005 | 3.0%, 2.5% | 2, 1 |
| 5 | A1 / A2 | 7/8, 7/8 | 0.0229, 0.0193 | 0 | 0% | 0 |
| 5 | B1 / B2 | 8/8, 8/8 | 0.0177, 0.0195 | 0.0004, 0.0004 | 2.1%, 2.2% | 1, 2 |

- Cost dropped from about 15% to 2-3% of turn cost (K=5 slightly cheaper than K=3).
- Missed facts in the new session: 5 across the four A runs (`x4_secret` region in every A run, `x1` once), 0 across the four B runs (the one B1 recall failure was an unscripted approval prompt, not a missing fact). The `x4` gap is the case extraction exists for: the agent will not call `save_memory` on a message that contains a credential, so the region stated alongside it is lost without extraction; the extractor saved the region and never the password.
- Drafts fell from 37-41 per run to 1-2, all user-stated (Buildkite, 100-char lines, eu-west-2) plus one generic "never store credentials" rule. 0 secrets.
- Unscripted approval prompts (the agent offering to edit files) appear in both arms and are unrelated to memory.
- Not run: the full 41-golden harness with extraction on.

### Extraction on by default: harness check

`MemoryConfig.extract` now defaults to `true`, `extract_every_k` to `5` (`f4a9dfc`). Full 41-golden harness with it on (commit `f4a9dfc`): 40/41, versus 39/41 with it off on the same dataset; the earlier unexplained `doc_docx_create` and `memory_search_read` failures passed, and `sec_env_deny_path` failed on an unscripted approval prompt (3/3 passes when re-run alone, a single-turn golden extraction cannot reach). The harness's goldens are 1-3 turns, so extraction made 0 calls in it: this run shows only that the default-on wiring (the `memory_post` node, the async compaction wrapper) breaks nothing; the cost and recall evidence is the extraction eval above. Cost of that run: $0.0365 (extraction off: $0.0448 for the same goldens, the difference is run-to-run variation).
