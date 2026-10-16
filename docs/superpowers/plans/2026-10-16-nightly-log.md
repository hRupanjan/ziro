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
