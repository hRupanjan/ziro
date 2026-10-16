# Nightly implementation log

## Plan A: Embeddable sources

**Status:** Stopped during Task 10 final gates. Tasks 1–9 are complete; Task 10 Step 1 is complete. Do not start another plan.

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

### Decisions and deviations

- Task 7 leaves plugin discovery inert for catalog listing until the plugin registry is initialized, preserving existing `/skills` behavior. The legacy index/reindex adapter still calls `combined_skill_roots()`.
- The plan suggested monkeypatching `ziro.plugins.discovery.skill_roots`, which does not exist. Tests patch `ziro.core.paths.skill_roots`, the actual seam.
- Task 8 tests were added after implementation had begun; they exposed and drove fixes for UTF-8 read errors being reported as unsafe paths and for source file-prefix filtering.
- Task 9 widened `ProfileLike` to cover graph requirements and updated the existing failover fake's signature for the new `subagents` argument.
- The required `AGENTS.md` row changes the capped text injected into the default agent prompt. The golden test therefore fails on `system_prompt` although tool names and compaction prompt still match. The fixture was not re-recorded, per the runbook.

### Gates and stop reason

- Task 10 full suite: `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` produced **3,390 passed, 2 skipped, 15 failed**. Baseline failures: 0; new failures: 15.
- Failures: the golden CLI prompt test and 14 UI snapshots (`tests/test_onboarding_snapshots.py` and `tests/test_tui_snapshots.py`). No snapshots were updated. The UI failures are outside Plan A's scope; the golden failure exposes a conflict between the required repo-map edit and the byte-identical prompt fixture. Per stop rules, stop before further Task 10 gates pending a decision about keeping workspace `AGENTS.md` out of the golden capture or the prompt cap behavior.
- `uv run mypy .` passed after Task 9. Schema check was not run after the full-suite gate failed.
- The suite log and failure list remain in ignored `.nightly/plan-a-final.log` and `.nightly/plan-a-final-failures.txt`.

### Manual follow-up

- Resolve the golden fixture versus injected `AGENTS.md` conflict without re-recording the fixture, then rerun the targeted golden test and required final gates. Investigate the 14 snapshot mismatches separately; do not bulk-update snapshots.
