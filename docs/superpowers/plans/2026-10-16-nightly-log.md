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
