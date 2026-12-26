# F52 Modular Install Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `pip install ziro-core` runs an agent turn in about 115 MB, while `pip install ziro` and `ziro upgrade` keep today's full feature set.

**Architecture:** Five dependency groups move from `ziro-core`'s base to extras; `ziro` depends on `ziro-core[standard]`, the sum of the five. One helper, `ziro/core/extras.py`, answers "is it installed" and words the hint. A hatchling build hook pins the two wheels to each other.

**Tech Stack:** Python 3.11+, hatchling build hooks, uv workspace, pytest, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-25-modular-install-design.md` (cited as "spec N.M"). Read it with this plan.

## Global Constraints

- The set installed by `pip install ziro` does not shrink on any platform where it installs today.
- `DATABASE_URL` set without Postgres packages raises; it never falls back to SQLite.
- A guardrail backend whose library is missing blocks; it never passes text.
- Hint text is exactly `Install it with: pip install "ziro-core[<extra>]"`. For `rag` on an Intel Mac it is exactly `Local semantic search is not available on Intel Macs.`
- Version bounds move with their dependency, unchanged.
- `langchain-text-splitters` and `pypdf` stay in the base.
- Never write stdout or stderr from the graph background thread; startup notices go through `notice_once` (Task 3). The only process-level queue today (`plugins/autoupdate.py:50`) is read by the CLI alone, and lean hosts are the ones without the CLI.
- No em-dashes in user-facing text. `uv run mypy .` clean.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean, and `uv lock` committed when a `pyproject.toml` dependency changes.
- One PR per task. Tasks 1 and 2 are independent of the rest and of each other. Task 3 comes before 4 to 8. Tasks 4 to 8 each edit both `pyproject.toml`s, so merge them one at a time.
- `keyring` has already left `ziro-core` (#292). It and `cryptography` are `ziro` dependencies.

## Review Focus

1. **An upgrade run by an older `ziro`.** It installs `ziro==X ziro-core==X` with no extras. Expected: everything still arrives. Pinned by Task 4 `test_ziro_wheel_requires_standard`.
2. **A lean host with an existing FAISS index or `DATABASE_URL`.** Expected: a clear message, no empty search tool, no new SQLite database. Tests: Task 4 `test_search_rag_unbound_with_index_but_no_extra`, Task 5 `test_database_url_without_postgres_raises`.
3. **Embeddings that fail after the store has opened** (offline first run). Expected: the memory is saved. Test: Task 3 `test_memory_saves_when_embedder_fails_late`.
4. **A half-installed extra** (one of its packages uninstalled by hand). Expected: treated as absent. Test: Task 3 `test_has_extra_needs_every_module`.
5. **A carried extra that no longer installs** on the new release. Expected: the upgrade fails and the live version stays. Test: Task 2 `test_failed_extra_leaves_live_install`.

---

### Task 1: Pin `ziro-core` in the `ziro` wheel (#136)

**Files:**
- Create: `packages/ziro-cli/hatch_build.py`
- Modify: `packages/ziro-cli/pyproject.toml` (add `[tool.hatch.build.targets.wheel.hooks.custom]`)
- Modify: `docs/RELEASING.md`, the comment above `specs` in `packages/ziro-cli/src/ziro_cli/cli/upgrade.py`
- Test: `tests/test_wheel_metadata.py`

**Interfaces:**
- Produces: `built_metadata(tmp_path_factory) -> dict[str, email.message.Message]`, a session fixture in the test file that runs `uv build --all-packages -o <tmp>` once and returns METADATA keyed by distribution name. Task 4 reuses it.

- [ ] **Step 1: Write the failing test**

```python
def test_ziro_wheel_pins_core(built_metadata):
    ziro, core = built_metadata["ziro"], built_metadata["ziro-core"]
    assert f"ziro-core=={core['Version']}" in ziro.get_all("Requires-Dist")
```

Skip when `uv` is not on PATH.

- [ ] **Step 2: Run** `uv run pytest tests/test_wheel_metadata.py -q`. Expected: FAIL, only `ziro-core` is listed.
- [ ] **Step 3: Implement** `class PinCore(BuildHookInterface)` with `initialize(self, version: str, build_data: dict[str, Any]) -> None`: unless `version == "editable"`, append `f"ziro-core=={self.metadata.version}"` to `build_data["dependencies"]`. Do not make `dependencies` dynamic (spec 5.4).
- [ ] **Step 4: Run** the test, then `uv lock --check` and `uv sync --all-packages`. Expected: PASS, no lock change, and `uv run python -c "import ziro; print(ziro.__file__)"` prints a path in the checkout.
- [ ] **Step 5:** Keep the explicit pins in `upgrade.py` and the install scripts (they also cover older wheels); change their comments and RELEASING.md from "the wheel is unversioned" to "wheels before this release are unversioned".
- [ ] **Step 6: Commit** `build: pin ziro-core to the same version in the ziro wheel (#136)`.

### Task 2: `ziro upgrade` keeps installed extras

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/cli/upgrade.py` (`_build`)
- Test: `tests/test_upgrade_layout.py`

**Interfaces:**
- Produces, in `upgrade.py`:
  - `OPT_IN_EXTRAS: dict[str, tuple[str, ...]]` = `guardrails-local`: `presidio_analyzer`, `llama_cpp`, `spacy`; `voice-local`: `faster_whisper`, `piper`. Its comment says: every opt-in extra of `ziro` needs an entry, with or without a capability, or an upgrade drops it. F60 adds `"code": ("pydantic_monty",)` and F56 adds `"harness": ("acp",)`, each in the PR that adds the extra; do not list them before then.
  - `installed_extras() -> tuple[str, ...]`: sorted keys of `OPT_IN_EXTRAS` whose modules all have a `find_spec`. It does not read `BUILTIN_CAPABILITIES`.
  - `_build(version: str, extras: tuple[str, ...] = ()) -> Path`. `_install` passes `installed_extras()`.

- [ ] **Step 1: Write the failing tests**, using the file's `home`, `make_version` and fake `subprocess.run` pattern:

```python
def test_installed_extras_needs_every_probe(monkeypatch): ...   # piper only -> (); faster_whisper + piper -> ("voice-local",)
def test_every_ziro_extra_has_a_probe(): ...        # OPT_IN_EXTRAS keys == [project.optional-dependencies] of packages/ziro-cli/pyproject.toml minus "all"
def test_extra_without_a_capability_is_carried(monkeypatch): ...  # table gains {"x": ("json",)} -> "x" in installed_extras()
def test_probes_match_the_capabilities(): ...       # for each capability with extras, OPT_IN_EXTRAS[extra] == cap.probe_imports
def test_build_carries_extras(...):
    upgrade._build("0.3.3", ("voice-local",))
    assert install[-2:] == ["ziro[voice-local]==0.3.3", "ziro-core==0.3.3"]
def test_build_without_extras_is_unchanged(...): ...            # install[-2:] == ["ziro==0.3.3", "ziro-core==0.3.3"]
def test_guardrails_extra_downloads_spacy_model(...): ...       # a call [<new python>, "-m", "spacy", "download", "en_core_web_lg"]
def test_failed_spacy_download_does_not_fail_the_upgrade(...): ...  # returns the env; output contains the command
def test_without_extras_option_skips_them(...): ...             # `ziro upgrade --without-extras`; the failure message names it
def test_finished_target_missing_an_extra_is_rebuilt(...): ... # versions/<target> exists without voice-local
def test_failed_extra_leaves_live_install(...): ...             # CalledProcessError -> exit 1, current_version() unchanged, new dir gone
```

- [ ] **Step 2: Run** `uv run pytest tests/test_upgrade_layout.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** `spacy download` shells out to pip, which a uv-made environment lacks; in the uv branch install `pip` into the new environment first, only when the model is needed. Download it only if the running environment has it (`find_spec("en_core_web_lg")`). `--without-extras` is the way out for a user whose machine can no longer build one: `llama-cpp-python` is published as source only.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit** `fix(upgrade): keep voice and guardrail extras across versions`.

### Task 3: Import-clean core, the extras helper, memory without embeddings

**Files:**
- Create: `packages/ziro-core/src/ziro/core/extras.py`
- Modify: `packages/ziro-core/src/ziro/rag/retriever.py:14` (import `VectorStore` from `langchain_core.vectorstores`)
- Modify: `packages/ziro-core/src/ziro/memory/store.py` (`_build_index`, `MemoryStore.upsert_record`)
- Test: `tests/test_lean_core.py`, `tests/test_memory_no_embeddings.py`

**Interfaces:**
- Produces, in `ziro.core.extras`:
  - `EXTRA_MODULES: dict[str, tuple[str, ...]]` = `rag`: `onnxruntime`, `faiss`, `tokenizers`, `huggingface_hub`, `langchain_community`; `postgres`: `psycopg`, `langchain_postgres`, `langgraph.checkpoint.postgres`; `websearch`: `ddgs`; `langfuse`: `langfuse`; `anthropic`: `langchain_anthropic`.
  - `has_extra(extra: str) -> bool` (a module already in `sys.modules` and not `None` is present; otherwise `find_spec`, where `ModuleNotFoundError` and `ValueError` mean absent. Tests put fake modules without a `__spec__` there, for example `tests/test_websearch.py:124`)
  - `notice_once(text: str) -> None`: kept once per process; `TurnRunner` moves waiting ones into the first turn's `turn_notices`. Test through the SDK: `test_notice_reaches_a_host_without_the_cli`
  - `extra_hint(extra: str) -> str`
  - `class MissingExtra(RuntimeError)`; `require_extra(extra: str, feature: str) -> None` raises `MissingExtra(f"{feature} needs an optional package. {extra_hint(extra)}")`.
- Produces, in `tests/test_lean_core.py`: `BLOCK`, a source string that installs a `sys.meta_path` finder raising `ModuleNotFoundError` for every module in `EXTRA_MODULES` and their subpackages; `run_blocked(code: str) -> subprocess.CompletedProcess[str]` runs it with `sys.executable`, an empty `ZIRO_HOME` and dummy API keys.

- [ ] **Step 1: Write the failing tests**

```python
def test_every_core_module_imports_without_extras(): ...   # walk ziro.*, skipping bundled skills' scripts and __main__; no failures
def test_turn_runs_without_extras(): ...                   # GenericFakeChatModel + build_graph(..., InMemoryStore(), None) + ainvoke -> reply "hi"
def test_has_extra_needs_every_module(monkeypatch): ...
def test_hint_text(): assert extra_hint("rag") == 'Install it with: pip install "ziro-core[rag]"'
def test_hint_on_intel_mac(monkeypatch): ...               # sys.platform "darwin", platform.machine() "x86_64" -> the fixed sentence
def test_memory_saves_without_rag(): ...                   # run_blocked: get_store(), upsert("likes tea"), load() == ["likes tea"]
def test_memory_saves_when_embedder_fails_late(monkeypatch): ...  # provider COLD at open, _load raises -> upsert succeeds, load returns it
def test_no_duplicate_after_the_extra_is_added(): ...      # save without an index, reopen with one, save again -> one record
def test_reflection_saves_when_embedder_fails(): ...
def test_store_opened_with_index_keeps_records_without_it(): ...  # save with a fake embedder, reopen without -> load returns both old and new
```

- [ ] **Step 2: Run** both files. Expected: import and turn tests FAIL on `langchain_community`; memory tests FAIL with `embeddings unavailable`.
- [ ] **Step 3: Implement.** `_build_index` returns `None` when `not has_extra("rag")`. For the late failure, `upsert_record` catches the embedder's `RuntimeError` from `put` and repeats it with `index=False`, the `BaseStore.put` argument that skips embedding for one item. Give the embedder failure its own exception type (`EmbeddingsUnavailable(RuntimeError)`) so nothing else is swallowed. There are three such `put` calls: two in `upsert_record` and one in `apply_reflection` (`memory/store.py:242`). Use one private `_put` helper for all. A record saved without a vector is invisible to semantic search, so when that search finds no match, `_find_near_duplicate` also tries an exact normalised match over `all_records()`; otherwise adding the extra later doubles memories.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit** `fix(memory): save without embeddings; core imports with no optional package`.

### Task 4: `rag` and `standard`

**Files:**
- Modify: both `packages/*/pyproject.toml`, `uv.lock`
- Modify: `packages/ziro-core/src/ziro/rag/retriever.py` (`rag_has_documents`), `rag/indexer.py` (`index_documents` and its CLI entry), `graph/graph.py:562`
- Modify: `.github/workflows/tests.yml` (job `lean-core`)
- Test: `tests/test_lean_core.py`, `tests/test_wheel_metadata.py`

**Interfaces:**
- Consumes: `has_extra`, `require_extra`, `run_blocked`, `built_metadata`.
- Produces: extras `rag` and `standard = ["ziro-core[rag]"]` on `ziro-core`; Tasks 5 to 8 append to `standard`. `ziro` depends on `ziro-core[standard]`. `all = ["ziro-core[standard,guardrails-local,voice-local]"]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_ziro_wheel_requires_standard(built_metadata): ...  # "ziro-core[standard]" in ziro's Requires-Dist
def test_standard_plus_base_is_the_old_set(): ...           # names from pyproject base + standard == PRE_F52 (a literal set in the test, minus keyring)
def test_guardrails_extra_carries_onnx(): ...               # onnxruntime, tokenizers, huggingface-hub in guardrails-local
def test_search_rag_unbound_with_index_but_no_extra(tmp_path): ...  # faiss_docs dir exists, blocked -> search_rag not bound and load_tools cannot find it; one notice with the hint
def test_indexer_without_rag_exits_with_hint(): ...         # returncode 1, hint in stderr, no traceback
def test_deberta_without_onnx_blocks_even_fail_open(): ...  # LocalClassifierConfig(fail_open=True) -> allowed is False
def test_skill_search_works_without_rag(): ...
def test_intel_mac_resolves(): ...                          # uv pip compile --python-platform x86_64-apple-darwin on core[standard]; marked network
```

- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.** Move the five dependencies; give `onnxruntime` and `faiss-cpu` the marker `sys_platform != 'darwin' or platform_machine == 'arm64'`. `guardrails-local` gets the same marker for `onnxruntime`. `rag_has_documents` returns `False` without the extra, and `make_rag_tools()` returns nothing: `graph.py` only leaves `search_rag` out of the core tools, so `load_tools` could still activate it. Replace the two `print` calls in `rag/retriever.py` with `logger.warning`; they run on the graph thread. Leave `_load_pipeline` alone: its `ImportError` already blocks (`_is_missing_dep`). A `MissingExtra` raised there without that cause would let text through under `fail_open: true`. Add only the test.
- [ ] **Step 4: Add the CI job** `lean-core` on `ubuntu-latest`: build wheels, create a fresh environment, install the `ziro-core` wheel alone, assert `importlib.util.find_spec("faiss") is None`, run the scripted turn and the memory save from Task 3 with that interpreter, and print the environment size to the job summary. Do not assert absence for groups that have not moved yet; Tasks 5 to 8 each add their module.
- [ ] **Step 5: Run** the tests, `uv lock`, the full suite and mypy. Expected: PASS.
- [ ] **Step 6: Commit** `build(core): FAISS and ONNX Runtime become the rag extra; ziro keeps them through standard`.

### Task 5: `postgres`

**Files:**
- Modify: `packages/ziro-core/pyproject.toml`, `uv.lock`, `memory/store.py` (`get_store`), `memory/checkpointer.py` (`_postgres_saver_class` and its callers), `subagents/records.py` (`_connect`), `rag/indexer.py:28,59`
- Test: `tests/test_lean_core.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_database_url_without_postgres_raises(tmp_path): ...  # get_store() and the checkpointer factory raise MissingExtra naming "ziro-core[postgres]"
def test_no_sqlite_file_is_created_when_postgres_is_missing(tmp_path): ...  # ZIRO_HOME holds no *.db after the failure
```

- [ ] **Step 2: Run.** Expected: FAIL with a bare `ModuleNotFoundError`.
- [ ] **Step 3: Implement** with `require_extra("postgres", "DATABASE_URL")` as the first line of each production branch, and in the indexer before `_load_sources`, or it embeds every document and then fails. The best-effort audit writers (`tools/shell_audit.py`, `capabilities/audit.py`) and `state/threads_index.py` already swallow the failure and are only reached after the store has opened; leave them. Move the three packages, append `postgres` to `standard`, extend the CI absence check.
- [ ] **Step 4: Run** tests, suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `build(core): the postgres extra`.

### Task 6: `websearch`

**Files:** Modify: `packages/ziro-core/pyproject.toml`, `uv.lock`, `tools/bootstrap.py` (the `websearch` branch of `register_optional_tool`), `websearch/tool.py:51`. Test: `tests/test_lean_core.py`.

- [ ] **Step 1: Write the failing tests**

```python
def test_duckduckgo_without_ddgs_is_not_registered(): ...  # "websearch" not in registry.namespaces(); one notice with the hint
def test_searxng_without_ddgs_is_registered(): ...
```

- [ ] **Step 2: Run.** Expected: the first FAILS (the tool is registered and errors when called).
- [ ] **Step 3: Implement**; replace the hand-written message in `_search_duckduckgo` with `require_extra("websearch", "DuckDuckGo search")`, and update `test_duckduckgo_missing_lib_is_actionable`, which looks for the word `ddgs`. A `web_search` replaced through SDK `ToolConfig(replace=...)` is registered without the extra. Move `ddgs`, append to `standard`, extend the CI check. Note in the PR that `ddgs` is also what brings `lxml` in, which the bundled `docx` and `pptx` skill scripts import; `ziro` is unaffected because it keeps `standard`.
- [ ] **Step 4: Run** tests, suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `build(core): the websearch extra`.

### Task 7: `langfuse`

**Files:** Modify: `packages/ziro-core/pyproject.toml`, `uv.lock`, `core/config.py` (`get_langfuse_handler`, `reset_langfuse_handler`). Test: `tests/test_lean_core.py`.

- [ ] **Step 1: Write the failing tests**

```python
def test_langfuse_keys_without_package_run_untraced(): ...  # keys set, blocked -> handler is None and a turn completes
def test_langfuse_notice_is_shown_once(): ...               # two handler builds -> one notice
```

- [ ] **Step 2: Run.** Expected: FAIL with `ModuleNotFoundError`.
- [ ] **Step 3: Implement**; move `langfuse`, append to `standard`, extend the CI check. `langfuse` is constructed with a `mask` (#293); the guard goes before that call.
- [ ] **Step 4: Run** tests, suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `build(core): the langfuse extra`.

### Task 8: `anthropic`

**Files:** Modify: `packages/ziro-core/pyproject.toml`, `uv.lock`, `llm/providers/anthropic/adapter.py` (`AnthropicAdapter.build`), `subagents/orchestrator.py` (the build before the attempt loop, `:349`). Test: `tests/test_lean_core.py`.

- [ ] **Step 1: Write the failing tests**

```python
def test_anthropic_without_package_names_the_extra(): ...  # build_adapter("anthropic", model=...) raises MissingExtra
def test_custom_anthropic_provider_names_the_extra(): ...
def test_spawn_without_the_package_returns_an_error_result(): ...
def test_provider_list_loads_without_anthropic(): ...      # registry and catalog import and list the provider
```

- [ ] **Step 2: Run.** Expected: the first FAILS with `ModuleNotFoundError`.
- [ ] **Step 3: Implement** with `require_extra` at the start of `AnthropicAdapter.build`, before its import: custom providers import the adapter directly (`llm/custom.py:262`) and skip `_load_adapter`. There is no failover for this: a child's candidates share one provider, and its graph is built outside the `try`. A spawn on such a provider returns one `SubagentRunResult(status="error")` with the hint. Move the package, append to `standard`, extend the CI check.
- [ ] **Step 4: Run** tests, suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `build(core): the anthropic extra`.

### Task 9: Documentation and final numbers

**Files:** Modify: `packages/ziro-core/README.md`, `apps/docs/installation.mdx`, `docs/RELEASING.md`, `AGENTS.md` (repo layout and gotchas), the stale "about 1.2 GB" comment in `upgrade.py::_find_uv`.

- [ ] **Step 1:** Document the extras table (spec 5.1), the `ziro-core[standard]` note for existing embedders, Intel Mac behaviour, and the `ziro.capabilities` entry point with a minimal example. #201 asks for a test package that registers a capability this way: add `test_entry_point_capability_is_listed` with a fake entry point.
- [ ] **Step 2:** Add one AGENTS.md gotcha: an optional package is imported inside a function and guarded with `ziro.core.extras`; `tests/test_lean_core.py` fails otherwise.
- [ ] **Step 3:** Record the before and after sizes from the CI summary in the PR and on #201.
- [ ] **Step 4: Commit** `docs: optional dependencies of ziro-core`.
