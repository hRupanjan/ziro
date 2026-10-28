# F43 Subagent routes, tier config and model capabilities Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A parent agent picks where a subagent runs with one value `instance:tier` (plus an optional `effort`), validated against a menu built from one per-model capability record and tier pins read from a layered `models.yaml`.

**Architecture:** Three stacked PRs. PR 1 adds `ModelCapabilities` / `model_capabilities()` in `ziro/llm/capabilities.py` on top of the existing per-provider `CapabilitySource`s, and a tolerant `models.yaml` loader `load_models_config()` in `ziro/core/config.py` walking `resolve_config_layers()`. PR 2 adds `tiers:` to that loader, makes `resolve_tier_model` read env > `models.yaml` > default, fixes `tier_env_var` for custom labels, and teaches the config doctor a `models` kind. PR 3 adds `ziro/subagents/routes.py` (enumerate, validate, render), threads `route`/`effort` through `spawn_subagent`/`dispatch_subagents` -> `start_background_subagent` -> `run_subagent` -> `resolve_subagent_run_config`, adds `SpawnPolicy.routing` and `requires:` frontmatter.

**Tech Stack:** Python 3.12, pydantic v2, LangGraph/LangChain tools, PyYAML, loguru, pytest (plain `async def test_*` via `tests/conftest.py`), mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-28-subagent-routes-design.md` (approved, authoritative). Issue #190.

**Preconditions:**
- Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests live flat in repo-root `tests/`. Line numbers drift; locate code by the named symbol.
- Runbook: `docs/superpowers/plans/2026-10-28-wave13-runbook.md` (setup, baseline failures, gates, PR mechanics). Branches, stacked in order: `feat/wave13-f43-1-capabilities` (from `master`), `feat/wave13-f43-2-tiers` (from PR 1's branch), `feat/wave13-f43-3-routes` (from PR 2's branch).
- Single test: `uv run pytest tests/<file>::<name> -q -p no:cacheprovider`. Types: `uv run mypy .`. Schemas: `uv run ziro schema --write` / `--check` (exists: `ziro_cli/cli/schema.py`, dispatched from `ziro_cli/main.py`).

## Global Constraints

- No em-dashes in user-facing text (tool descriptions, ToolMessages, `/model info` lines, doctor messages, log lines, docs, PR bodies).
- Never write stdout/stderr from the graph background thread. Engine code logs with `from loguru import logger`; only `ziro_cli` command handlers print.
- `RunnableConfig` injects only when annotated exactly `RunnableConfig` (the spawn tools already do; keep it). Tests pass config as the 2nd `invoke`/`ainvoke` arg or inside the tool-call `args`.
- Provider and model resolve as one pair: a route's `instance` is the provider and its model comes from `resolve_tier_model(tier, instance)`; never set one without the other.
- A subagent evaluates its own permission policy. Routing changes the model only, never tools or permissions; nothing here touches `resolve_child_allowed`, `ceiling_withheld` or `registry.view`.
- Keep `uv run mypy .` green; no declared `Any` (use `object`, `Mapping[str, object]`, concrete types).
- Requirement 7: no `route` and no `effort` means today's behaviour. Existing tests pass unmodified. Concretely: tests monkeypatch `orchestrator.resolve_subagent_run_config` with `lambda *a, **k: ([...], effort)` (2-tuple), `orchestrator.run_subagent` with `fake(agent_id, task, *, state, config, spawn_ctx, policy)` (no extra kwargs), `get_child_graph` with a signature that has no `trusted` kw, and child profiles with fakes `type("P", (), {"skills": [], "model": None, "reasoning_effort": None})()`. So: keep the 2-tuple, pass `route=`/`effort=` to `run_subagent` only when not `None`, and read every new profile attribute with `getattr(profile, "requires", ())`.
- `models.yaml` is never shipped: no bundled file (in a dev checkout `PACKAGE_ROOT` is the repo root, so do not create `models.yaml` or `.ziro/models.yaml` in the repo). Defaults live in code.
- Route and effort values come from the parent LLM: validate against `MODEL_TIERS` and the enumerated instance list before they reach `tier_env_var` or any path.
- Tests are hermetic: conftest points `ZIRO_HOME` at a tmp dir and sets placeholder `OPENROUTER_API_KEY`/`ANTHROPIC_API_KEY`. Seed the OpenRouter catalog with `monkeypatch.setattr(ziro.llm.providers.openrouter.catalog, "_CATALOG", {...})` (never the network). Project layer in tests: `monkeypatch.setenv("ZIRO_PROJECT", str(root))` with `root/.ziro/` created; it is untrusted unless the test calls `ziro.core.trust.record_trust(root)` after writing the files. Reset rejections with `monkeypatch.setattr(capabilities, "_REJECTED", set())`.
- Commits: one per task, conventional message, last line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tick the task's checkboxes in this file in the same commit.

## Review Focus

- **Offline or slow catalog at graph build** (PR 3 menu calls `model_capabilities` for every route when `make_subagent_tools` runs): with `openrouter.catalog._CATALOG = {}` the menu still renders, OpenRouter routes show `?`, nothing raises. Test: Task 13 `test_menu_renders_unknown_when_catalog_empty`.
- **Malformed or wrongly typed `models.yaml`** (`tiers: [x`, `tiers: {openrouter: {planning: 42}}`, `capabilities: {openrouter: [1]}`, `long_context_tokens: "big"`): the loader skips the bad layer or entry, never raises, and the rest of the layers still apply. Tests: Task 2 `test_loader_skips_bad_entries_keeps_good`, Task 7 `test_malformed_user_file_falls_back`.
- **Untrusted project widening through `long_context_tokens`**: a lower threshold would flip `long_context` to `True` and widen `requires: [long_context]`. An untrusted layer's value is honoured only when it is larger than the value below it. Test: Task 2 `test_untrusted_long_context_tokens_can_only_narrow`.
- **A batch with one bad route** in `dispatch_subagents`: the whole batch is refused before any child starts (no partial spawn). Test: Task 15 `test_dispatch_refuses_whole_batch_on_one_bad_route`.
- **Sloppy route strings from the model** (`" anthropic:Planning "`, `"anthropic:planning:x"`, `"anthropic/claude-opus"`, `""`): whitespace stripped, tier lowercased, instance exact; three segments, a model id, or an empty string are a `parse` refusal. Test: Task 13 `test_parse_normalises_and_refuses`.

---

## Decisions made where the spec is open

1. **`resolve_subagent_run_config` keeps its 2-tuple return** `(candidates, effort)`. Spec 5.5 says it returns `(provider, candidates, effort)`, but eight existing tests monkeypatch it with 2-tuple lambdas and requirement 7 says they pass unmodified. The provider is chosen in `run_subagent` (`route.instance if route else active_provider`); the function gains keyword-only `tier: str | None = None, effort: str | None = None`.
2. **`answers_from` is a class attribute on each concrete source, not a Protocol member.** Adding a data member to the `runtime_checkable` `CapabilitySource` makes `isinstance(_Caps(), CapabilitySource)` in `tests/test_llm_models.py::test_provider_spec_fields_and_structural_protocols` fail. Consumers read `getattr(src, "answers_from", "fallback")`; the Protocol docstring documents it. Values: `OpenRouterCapabilities` `"catalog"`; `AnthropicCapabilities`, `OpenAICapabilities`, `CustomCapabilities` `"fallback"`.
3. **`tools` support on native sources.** `openai.catalog.supports_parameter` returns `False` for `"tools"` today (it only lists `max_completion_tokens`, `temperature`, `reasoning`), which would drop every OpenAI route. Add `"tools"` to that set; `AnthropicCapabilities.supports_parameter` returns `True` for `"tools"` too. No adapter reads `"tools"`, so no runtime change.
4. **Custom providers report all-unknown.** `CustomCapabilities` answers `128_000` / `8_192` / `True` as permissive send defaults, not knowledge. `model_capabilities` therefore builds a custom source's record from nothing but its declared `input_modalities` (new `CustomCapabilities.declared_modalities() -> frozenset[str] | None`, `None` when the file entry had none): `vision` from that, every other field `None`, all sources `"fallback"`. The existing methods stay unchanged for their current consumers.
5. **Override fields.** `capabilities.<provider>.<model>` accepts `vision`, `reasoning`, `tools`, `long_context` (bool) and `context_length`, `max_output` (positive int, `bool` excluded). Anything else is ignored. An untrusted project layer may set only the four bool fields and only to `false`. `long_context` is recomputed from the final `context_length` and takes its source label unless `long_context` itself is overridden. Provider key is `capabilities.provider_name(provider)`.
6. **Runtime beats override.** Spec says the override "wins over everything", but a recorded media rejection on this thread can only narrow: `vision` becomes `False`, label `"runtime"`, even when an override says `true`. Runtime is read from `_REJECTED` entries `(thread, provider_name(provider), model, "image")` with `thread` not `None`.
7. **`long_context_tokens`** is the most specific valid positive int; an untrusted project value applies only when larger than the value from the layers below (narrowing only). Default `200_000`.
8. **Layer names** for `config:<layer>`: `"bundled"` when `layer == PACKAGE_ROOT`, `"project"` when it equals `project_config_dir()`, else `"user"` (same rule as `config_doctor/discover.py`). Untrusted = `_is_within(layer, _untrusted_project_ziro())` (both in `ziro/core/agent_profiles.py`, imported inside the function, as `tools/mcp_catalog.py` does).
9. **Loader is uncached** and reads `<layer>/models.yaml` on every call (three small files). The record is computed on demand (spec 3.6). Known top-level keys: `long_context_tokens`, `capabilities`, `tiers`, `cache`; others are ignored by the loader (doctor warns). A file that fails to parse or is not a mapping skips that layer only, with `logger.warning`.
10. **Tier entries** (PR 2) are kept only when the provider label is in `ziro.llm.registry.available_providers()`, the tier is in `MODEL_TIERS` and the value is a non-empty `str`. Untrusted project tier pins are kept only when the value is in `capabilities.list_models(provider)`; an empty list (cannot list) drops them.
11. **Doctor work lands in PR 2** (spec 4.6 puts the `models` kind in phase 2). PR 1 has no doctor change. PR 3 adds a `subagent` kind for `*.agent.md` (unknown `requires:` error, literal `model:` warning) and a literal-id warning for `model_defaults`. Literal model id = a `str` not in `TIER_TOKENS`.
12. **`/model info`** does not exist today (`/model info` would switch to a model named `info`). PR 1 adds the subcommand to the REPL handler `ziro_cli/commands/builtins.py::_model` and to the TUI branch `if name == "model":` in `ziro_cli/tui/app.py`, both rendering `ziro_cli/commands/model_info.py::model_info_lines`. Values render `yes` / `no` / `?`; ints as digits.
13. **Instances** = `available_providers()` filtered to built-ins (`p in PROVIDER_ENV`) whose key `ziro.core.config.provider_api_key(p)` is non-empty, plus every custom label (any other name, per spec 5.1: "or a custom provider"). Order: built-ins in `PROVIDER_ENV` order, then custom labels sorted. A label containing `:` cannot be routed (parse refusal).
14. **Route parsing**: `raw.strip()`; split on `:`; one segment = bare tier on `parent_provider`; two = `instance:tier`; more, or empty parts, = `parse`. Tier is lowercased and must be in `MODEL_TIERS`. Instance compared exactly.
15. **Refusal checks and order**: `parse`, `credential` (instance not in `credentialed_instances()`), `policy` (`routing.enabled` false, or `allowed_providers`/`allowed_tiers` non-empty and not containing it), then resolve the model, then `requires` (any required field not `True`), `tools` (`caps.tools is False`), `effort` (value not in `VALID_REASONING_EFFORTS` or empty; or `caps.reasoning is False` and effort is not `"off"`). `"off"` never needs reasoning. With `routing.enabled: false` an `effort` alone is still validated and accepted.
16. **No-route validation**: when `route` is `None` the tool validates only if `effort` or the child's `requires` is set, by calling `validate_route(None, effort, ..., default_model=<first candidate of resolve_subagent_run_config on the parent provider>)`; this skips `parse`/`credential`/`policy`. The child then runs with `route=None` (today's candidate list and failover), so a no-route spawn of a child with no `requires` never validates anything.
17. **Validation happens in `ziro/subagents/tool.py`**, before `start_background_subagent`, so a refusal is an immediate `ToolMessage` (also for background spawns). `run_subagent` receives an already validated `Route`.
18. **Refusal text**: `f"[route refused: {check}] {detail}. Legal routes for {agent_id}: {names or 'none'}."` where `names` is `", ".join(r.name for r in legal)` and `legal = legal_routes(enumerate_routes(policy), requires)`.
19. **Menu**: appended to the `spawn_subagent` description after `Children available: ...` as `"\n" + render_route_menu(routes)` only when `policy.routing.enabled` and routes exist. Line: `  {instance}:{tier} -> {model} · {ctx} · reasoning {r} vision {v}`, `ctx` = `f"{n // 1000}k"` or `?`, marks `✓` / `✗` / `?`. Header `Routes (route="instance:tier"):`. Grouped by instance (instance order of decision 13, tiers in `MODEL_TIERS` order). Cap 24: the first 24 routes in that order are shown; each instance with hidden routes gets one line `  {instance}: +{n} more` after its shown routes. A child with `requires` gets ` [requires: vision, reasoning]` on its `Children available` entry.
20. **`requires:`** constant and parser live in `ziro/core/agent_md.py` (import-light, shared by profile building and the doctor). Only built-in `.agent.md` subagents (`subagent_profile`) read it; plugin agents keep `requires=()`.
21. **Literal-id deprecation**: `resolve_subagent_run_config` logs `logger.warning` once per `(agent_id, model)` per process (module set `_LITERAL_WARNED`) with text `subagent {agent_id}: literal model id {model!r} is deprecated; map a tier in models.yaml instead`.
22. **Visibility (5.9)**: `SubagentRunResult` gains `route: str | None`, `effort: str | None`, `model: str | None`, `chosen_by: Literal["parent", "default"] = "default"`. `_render` appends ` (route {route}, model {model}[, effort {effort}])` to the header only when `chosen_by == "parent"` (route or effort passed), so no-route ToolMessages are unchanged. Child `metadata` always gains `subagent_route`, `subagent_model`, `subagent_effort`, `subagent_chosen_by` (Langfuse only). `run_subagent` logs one `logger.info("spawn {}: route={} model={} effort={} chosen_by={}", ...)`.
23. **Menu change is accepted under requirement 7**: the tool description and schema gain the menu and two optional args; behaviour (model, provider, tools, ToolMessages) for no-route spawns is unchanged.

---

## File Structure

| File | PR | Responsibility |
|---|---|---|
| `ziro/llm/capabilities.py` | 1 | `ModelCapabilities`, `model_capabilities()` (derivation, overrides, runtime) |
| `ziro/llm/models.py` | 1 | Protocol docstring documents `answers_from` |
| `ziro/llm/providers/{openrouter,anthropic,openai}/catalog.py` | 1 | `answers_from` class attr; `tools` support (anthropic, openai) |
| `ziro/llm/custom.py` | 1 | `answers_from`, `declared_modalities()` |
| `ziro/core/config.py` | 1, 2 | `ModelsConfig`, `load_models_config()` (PR 2 adds `tiers`) |
| `ziro_cli/commands/model_info.py` (new) | 1, 2 | `model_info_lines()` |
| `ziro_cli/commands/builtins.py`, `ziro_cli/tui/app.py` | 1 | `/model info` wiring |
| `ziro/state/env_store.py` | 2 | `tier_env_var` through `_env_stem` |
| `ziro/llm/model_tiers.py` | 2 | `resolve_tier_model_source()`; `resolve_tier_model` env > file > default |
| `ziro/config_doctor/{discover,checks,effects}.py` | 2, 3 | `models` kind (PR 2); `subagent` kind + `model_defaults` literal ids (PR 3) |
| `ziro/subagents/models.py` | 3 | `RoutingPolicy`, `SpawnPolicy.routing`, `SubagentRunResult` route fields |
| `ziro/core/agent_md.py`, `ziro/core/agent_profiles.py` | 3 | `REQUIREMENTS`, `parse_requires`; `AgentProfile.requires` |
| `ziro/subagents/routes.py` (new) | 3 | `Route`, `Refusal`, instances, enumerate, validate, render |
| `ziro/subagents/orchestrator.py` | 3 | tier/effort in resolution; route through `run_subagent`, `run_subagents`, `start_background_subagent` |
| `ziro/subagents/tool.py` | 3 | `route`/`effort` args, validation, menu, `requires` on child line, render suffix |
| `apps/docs/guides/providers.mdx`, `AGENTS.md` | 2, 3 | Model tiers + subagent routes docs |

---

## PR 1: capability record + `models.yaml` loader

### Task 1: `answers_from` and `tools` on the capability sources

**Files:**
- Modify: `ziro/llm/models.py` (`CapabilitySource` docstring only)
- Modify: `ziro/llm/providers/openrouter/catalog.py` (`OpenRouterCapabilities`), `ziro/llm/providers/anthropic/catalog.py` (`AnthropicCapabilities.supports_parameter`), `ziro/llm/providers/openai/catalog.py` (module `supports_parameter`, `OpenAICapabilities`), `ziro/llm/custom.py` (`CustomCapabilities`)
- Test: `tests/test_llm_capabilities.py`

**Interfaces:**
- Produces: class attribute `answers_from: Literal["catalog", "fallback"]` on the four sources (decision 2); `CustomCapabilities.declared_modalities(self) -> frozenset[str] | None`.

- [x] **Step 1: Write the failing tests** in `tests/test_llm_capabilities.py`:
  - `test_answers_from_per_source`: `OpenRouterCapabilities.answers_from == "catalog"`; `AnthropicCapabilities.answers_from == OpenAICapabilities.answers_from == CustomCapabilities.answers_from == "fallback"`.
  - `test_native_sources_support_tools`: `AnthropicCapabilities().supports_parameter("claude-sonnet-5", "tools") is True`; `OpenAICapabilities().supports_parameter("gpt-4o", "tools") is True`.
  - `test_custom_declared_modalities`: `CustomCapabilities(label="acme", style="openai", base_url="", headers={}, models=["x"]).declared_modalities() is None`; with `input_modalities=["text", "image"]` it is `frozenset({"text", "image"})`.
- [x] **Step 2: Run** `uv run pytest tests/test_llm_capabilities.py -q -p no:cacheprovider`. Expected: the three new tests FAIL (AttributeError / `False`).
- [x] **Step 3: Implement.** Class attrs per decision 2; add `"tools"` to OpenAI's set; Anthropic returns `True` for `("max_tokens", "reasoning", "tools")`; `CustomCapabilities.__init__` stores `self._declared = frozenset(input_modalities) if input_modalities else None`. Add one sentence to the `CapabilitySource` docstring: sources may set `answers_from` (default `"fallback"`), read with `getattr`.
- [x] **Step 4: Run** the same command plus `tests/test_llm_models.py tests/test_openai_catalog.py tests/test_custom_providers.py`. Expected: PASS.
- [x] **Step 5: Commit** `feat(llm): label capability sources and report tools support`.

### Task 2: `models.yaml` loader (phase 1 keys)

**Files:**
- Modify: `ziro/core/config.py` (new code next to the other loaders)
- Test: `tests/test_models_config.py` (new)

**Interfaces:**
- Produces:
  - `DEFAULT_LONG_CONTEXT_TOKENS = 200_000`
  - `BOOL_CAP_FIELDS: tuple[str, ...] = ("vision", "reasoning", "tools", "long_context")`, `INT_CAP_FIELDS: tuple[str, ...] = ("context_length", "max_output")`
  - `@dataclass(frozen=True) class ModelsConfig: long_context_tokens: int = DEFAULT_LONG_CONTEXT_TOKENS; capabilities: Mapping[str, Mapping[str, Mapping[str, bool | int]]] = field(default_factory=dict); cache: Mapping[str, object] = field(default_factory=dict)` (`cache` is passed through raw, merged per key across layers, untrusted layers ignored; owned by F54/#208, which read it with `.get(key, default)`)
  - `def models_yaml_layers() -> list[tuple[Path, str, bool]]`: `(path, layer_name, untrusted)` for each `<layer>/models.yaml` that exists, most specific first (decision 8).
  - `def load_models_config() -> ModelsConfig`

- [x] **Step 1: Write the failing tests** (helper `_user(text)` writes `Path(os.environ["ZIRO_HOME"]) / "models.yaml"`; helper `_project(tmp_path, monkeypatch, text, trusted)` writes `root/.ziro/models.yaml`, sets `ZIRO_PROJECT`, and calls `trust.record_trust(root)` when `trusted`):
  - `test_no_files_gives_defaults`: `load_models_config() == ModelsConfig()` and `.long_context_tokens == 200000`.
  - `test_capabilities_merge_most_specific_wins`: user `capabilities: {openrouter: {a/m: {vision: true, tools: false}}}`, trusted project `capabilities: {openrouter: {a/m: {vision: false}}}` -> `capabilities["openrouter"]["a/m"] == {"vision": False, "tools": False}`.
  - `test_untrusted_project_may_only_set_false`: untrusted project `capabilities: {openrouter: {a/m: {vision: true, reasoning: false, context_length: 999}}}` -> `{"reasoning": False}`.
  - `test_untrusted_long_context_tokens_can_only_narrow`: user `long_context_tokens: 300000`; untrusted project `100000` -> `300000`; untrusted project `400000` -> `400000`; trusted project `100000` -> `100000`.
  - `test_loader_skips_bad_entries_keeps_good`: user `long_context_tokens: big` and `capabilities: {openrouter: [1], anthropic: {c: {vision: maybe, tools: true, colour: red}}}` -> `long_context_tokens == 200000`, `capabilities == {"anthropic": {"c": {"tools": True}}}`; a second case with user file text `tiers: [x` (YAML error) plus trusted project `long_context_tokens: 250000` -> `250000`, no exception.
- [x] **Step 2: Run** `uv run pytest tests/test_models_config.py -q -p no:cacheprovider`. Expected: FAIL (ImportError).
- [x] **Step 3: Implement** per decisions 5, 7, 8, 9. Walk `models_yaml_layers()` from least to most specific so later writes win per `(provider, model, field)`. `yaml.safe_load`; on `(OSError, ValueError, yaml.YAMLError)` or non-dict, `logger.warning` and skip the layer. Import `_untrusted_project_ziro`, `_is_within` from `ziro.core.agent_profiles` inside the function.
- [x] **Step 4: Run** the test file. Expected: PASS.
- [x] **Step 5: Commit** `feat(config): load capability overrides from layered models.yaml`.

### Task 3: `ModelCapabilities` and `model_capabilities()`

**Files:**
- Modify: `ziro/llm/capabilities.py`
- Test: `tests/test_llm_capabilities.py`

**Interfaces:**
- Consumes: Task 1 attrs, Task 2 `load_models_config()`, existing `_caps`, `provider_name`, `_REJECTED`.
- Produces (spec 3.2 verbatim):
  - `Cap = bool | None`; `Source = Literal["catalog", "fallback", "override", "runtime"]`
  - `@dataclass(frozen=True) class ModelCapabilities: vision: Cap; reasoning: Cap; tools: Cap; long_context: Cap; context_length: int | None; max_output: int | None; sources: Mapping[str, Source]` (keys: the six field names).
  - `def model_capabilities(model: str, provider: str | None = None, thread: str | None = None) -> ModelCapabilities`

- [x] **Step 1: Write the failing tests** (the module's autouse `_seed` gives `"m"`: ctx `200000`, max `8192`, params `{"max_tokens", "image_url"}`; add a second seeded `"r"` with params `{"max_tokens", "tools", "reasoning"}` and ctx `None` in the tests that need it):
  - `test_record_shape_per_builtin_provider`: for `("m", "openrouter")`, `("claude-sonnet-5", "anthropic")`, `("gpt-4o", "openai")`: `set(rec.sources) == {"vision", "reasoning", "tools", "long_context", "context_length", "max_output"}`; openrouter sources all `"catalog"`, the other two all `"fallback"`. Openrouter `"m"`: `vision is True`, `tools is False`, `reasoning is False`, `context_length == 200000`, `max_output == 8192`, `long_context is True`. Anthropic `claude-sonnet-5`: `vision is reasoning is tools is True`, `context_length == 200000`, `max_output == 64000`.
  - `test_long_context_threshold_and_unknown`: user `models.yaml` `long_context_tokens: 300000` -> `"m"` `long_context is False`; `"r"` (ctx `None`) -> `long_context is None`.
  - `test_override_flips_and_labels`: user `capabilities: {openrouter: {m: {vision: false, context_length: 500000}}}` -> `vision is False`, `sources["vision"] == "override"`, `context_length == 500000`, `sources["context_length"] == "override"`, `long_context is True`, `sources["long_context"] == "override"`.
  - `test_untrusted_override_only_narrows`: untrusted project `capabilities: {openrouter: {m: {tools: true}}}` -> `tools is False`, `sources["tools"] == "catalog"`.
  - `test_media_rejection_is_per_thread`: `capabilities.mark_rejected("m", "openrouter", {"image"}, thread="t1")`; `model_capabilities("m", "openrouter", "t1")` -> `vision is False`, `sources["vision"] == "runtime"`; `thread="t2"` and `thread=None` -> `vision is True`, `"catalog"`.
  - `test_custom_provider_without_data_is_unknown`: `monkeypatch.setitem(registry._PROVIDERS, "acme", ProviderSpec(name="acme", adapter_loader=lambda: object, capabilities=CustomCapabilities(label="acme", style="openai", base_url="", headers={}, models=["x"]), connection=CustomConnection("acme", "", {})))` -> all six values `None`, all sources `"fallback"`.
- [x] **Step 2: Run** `uv run pytest tests/test_llm_capabilities.py -q -p no:cacheprovider`. Expected: new tests FAIL (ImportError).
- [x] **Step 3: Implement** spec 3.3 derivation (`vision` = `"image" in mods` or `None` when `mods is None`, read from the raw source, not the thread-filtered `input_modalities`), then decisions 4, 5, 6 in the order base -> override -> runtime. Import `load_models_config` inside the function (`ziro.core.config` freezes env at import). No cache.
- [x] **Step 4: Run** the test file plus `tests/test_media_filter.py`. Expected: PASS.
- [x] **Step 5: Commit** `feat(llm): one capability record per model with per-field sources`.

### Task 4: `/model info` shows the record

**Files:**
- Create: `ziro_cli/commands/model_info.py`
- Modify: `ziro_cli/commands/builtins.py` (`_model`), `ziro_cli/tui/app.py` (the `if name == "model":` branch), `usage="/model [id]"` -> `"/model [id|info]"` in the `Command("model", ...)` registration
- Test: `tests/test_commands.py`

**Interfaces:**
- Consumes: `model_capabilities`.
- Produces: `def model_info_lines(model: str, provider: str | None, thread: str | None = None) -> list[str]`: first line `Model: {model} ({provider_name(provider)})`, then one line per field `  {field}: {value} ({source})` in the order of `ModelCapabilities` fields. Model and values pass through `rich.markup.escape`.

- [x] **Step 1: Write the failing tests** in `tests/test_commands.py`:
  - `test_model_info_prints_record_with_sources`: seed openrouter `_CATALOG` with `"m"` as Task 3; `s = make_session()`; `s.active_model, s.active_provider = "m", "openrouter"`; `s.commands.get("model").handler(s, "info", con)` -> `s.pending_coro is None`, `"vision: yes (catalog)" in con.text`, `"context_length: 200000 (catalog)" in con.text`, `"tools: no (catalog)" in con.text`.
  - `test_model_info_lines_unknown_renders_question_mark`: with `_CATALOG = {}`, `model_info_lines("z/z", "openrouter")` contains `"  vision: ? (catalog)"`.
- [x] **Step 2: Run** `uv run pytest tests/test_commands.py -q -p no:cacheprovider -k model_info`. Expected: FAIL.
- [x] **Step 3: Implement** `model_info_lines`; in `_model`, `if arg.strip() == "info":` print each line with `session.active_model, session.active_provider, session.thread_id` and return `CommandResult()` before the switch path. In the TUI branch, before `if not arg:`, the same check writes each line with `log.write(...)` (the same `log` the `/think` branch uses) using `self.runner.active_model, self.runner.active_provider, self.runner.thread_id`, then `return True`.
- [x] **Step 4: Run** `uv run pytest tests/test_commands.py -q -p no:cacheprovider`. Expected: PASS (including `test_model_queues_pending_coro`).
- [x] **Step 5: Commit** `feat(cli): /model info shows the capability record`.

### Task 5: PR 1 gates + PR

- [ ] Follow the runbook `docs/superpowers/plans/2026-10-28-wave13-runbook.md` (gates, PR body, push) on branch `feat/wave13-f43-1-capabilities`, base `master`. PR title: `feat(llm): model capability record and models.yaml loader (F43 phase 1)`.

---

## PR 2: tiers in `models.yaml`

### Task 6: `tier_env_var` through `_env_stem`

**Files:**
- Modify: `ziro/state/env_store.py` (`tier_env_var`; `_env_stem` lives here, not in `llm/custom.py`)
- Test: `tests/test_env_store_providers.py`

**Interfaces:**
- Produces: `tier_env_var(provider: str, tier: str) -> str` returns `f"{_env_stem(provider)}_{tier.upper()}_MODEL"`.

- [x] **Step 1: Write the failing test** `test_tier_env_var_sanitizes_custom_label`: `tier_env_var("openrouter-team", "planning") == "OPENROUTER_TEAM_PLANNING_MODEL"`; `tier_env_var("openrouter", "fast_execution") == "OPENROUTER_FAST_EXECUTION_MODEL"`; `tier_env_var("anthropic", "planning") == "ANTHROPIC_PLANNING_MODEL"`.
- [x] **Step 2: Run** `uv run pytest tests/test_env_store_providers.py::test_tier_env_var_sanitizes_custom_label -q -p no:cacheprovider`. Expected: FAIL (`OPENROUTER-TEAM_PLANNING_MODEL`).
- [x] **Step 3: Implement** the one-line change; update the docstring.
- [x] **Step 4: Run** `uv run pytest tests/test_env_store_providers.py tests/test_model_tiers.py tests/test_onboarding_env_store.py -q -p no:cacheprovider`. Expected: PASS (built-in names and `USER_ENV_KEYS` unchanged).
- [x] **Step 5: Commit** `fix(env): tier env var names for custom provider labels`.

### Task 7: `tiers:` in the loader and `resolve_tier_model` precedence

**Files:**
- Modify: `ziro/core/config.py` (`ModelsConfig`, `load_models_config`), `ziro/llm/model_tiers.py`
- Modify: `apps/docs/guides/providers.mdx` (`## Model tiers`: `models.yaml` `tiers:` example from spec 4.2, precedence env > file > default, custom-label env names, untrusted rule), `AGENTS.md` (Subagents "Model/provider" bullet: tiers also from `models.yaml`)
- Test: `tests/test_models_config.py`, `tests/test_model_tiers.py`

**Interfaces:**
- Consumes: Task 2 loader, Task 6 `tier_env_var`.
- Produces:
  - `ModelsConfig.tiers: Mapping[str, Mapping[str, str]] = field(default_factory=dict)` and `ModelsConfig.tier_layers: Mapping[tuple[str, str], str] = field(default_factory=dict)` (`(provider, tier) -> layer name`).
  - `def resolve_tier_model_source(tier: str, provider: str) -> tuple[str, str]`: `(model, source)`, source `"env"`, `f"config:{layer}"` or `"default"`.
  - `resolve_tier_model(tier, provider)` returns `resolve_tier_model_source(tier, provider)[0]` (signature unchanged).

- [x] **Step 1: Write the failing tests:**
  - `tests/test_model_tiers.py::test_env_beats_config_beats_default`: user `models.yaml` `tiers: {openrouter: {planning: cfg/plan}}`; with `OPENROUTER_PLANNING_MODEL=env/plan` -> `("env/plan", "env")`; delenv -> `("cfg/plan", "config:user")`; `resolve_tier_model_source("execution", "openrouter")` with `OPENROUTER_MODEL=std/model` -> `("std/model", "default")`.
  - `test_project_overrides_one_tier_inherits_rest`: user `tiers: {openrouter: {planning: u/plan, execution: u/exec}}`, trusted project `tiers: {openrouter: {planning: p/plan}}` -> planning `("p/plan", "config:project")`, execution `("u/exec", "config:user")`.
  - `test_custom_label_env_resolves`: register a custom label `openrouter-team` as in Task 3; `OPENROUTER_TEAM_PLANNING_MODEL=x/y` -> `resolve_tier_model("planning", "openrouter-team") == "x/y"`.
  - `test_untrusted_tier_pin_must_be_listed`: seed openrouter `_CATALOG` with `"m"` only; untrusted project `tiers: {openrouter: {planning: evil/model, execution: m}}` -> planning source `"default"`, execution `("m", "config:project")`.
  - `tests/test_models_config.py::test_tiers_drop_unknown_tier_and_provider`: user `tiers: {openrouter: {planning: a/b, thinking: c/d, execution: 42}, nosuch: {planning: e/f}}` -> `tiers == {"openrouter": {"planning": "a/b"}}`.
  - `tests/test_models_config.py::test_malformed_user_file_falls_back`: user file `tiers: [x` -> `resolve_tier_model_source("planning", "openrouter")[1] == "default"`, no exception.
- [x] **Step 2: Run** `uv run pytest tests/test_model_tiers.py tests/test_models_config.py -q -p no:cacheprovider`. Expected: new tests FAIL.
- [x] **Step 3: Implement** decision 10 in the loader (merge per `(provider, tier)`, record the winning layer); `resolve_tier_model_source` = env (`os.getenv(tier_env_var(...))`, empty = unset) -> `load_models_config().tiers` -> `get_default_model(provider)`. Write the docs edits.
- [x] **Step 4: Run** the two files plus `tests/test_subagent_model_policy.py tests/test_provider_model_coupling.py`. Expected: PASS.
- [x] **Step 5: Commit** `feat(llm): model tiers from layered models.yaml, env still wins`.

### Task 8: doctor `models` kind

**Files:**
- Modify: `ziro/config_doctor/discover.py` (`Kind` gains `"models"`; one `add("models", layer / "models.yaml")` per layer), `ziro/config_doctor/checks.py` (`check_models`, `CHECKS["models"]`), `ziro/config_doctor/effects.py`
- Test: `tests/test_config_doctor.py`

**Interfaces:**
- Consumes: `BOOL_CAP_FIELDS`, `INT_CAP_FIELDS` (Task 2), `model_capabilities` (Task 3), `available_providers`, `MODEL_TIERS`, `list_models`.
- Produces: `def check_models(f: ConfigFile, ctx: Context) -> list[Issue]`; effects `MODELS_YAML = "File ignored; tiers and capability overrides come from env and defaults."`, `TOOLS_OFF_TIER = "Routes to this tier are refused."`.

- [x] **Step 1: Write the failing tests** (use the file's `_project`/`_mine`/`_by_path` helpers; the tmp project is untrusted):
  - `test_models_yaml_malformed_is_error`: `models.yaml` = `tiers: [x` -> one issue, `severity == "error"`, `effect == E.MODELS_YAML`.
  - `test_models_yaml_entries`: project file `long_context_tokens: big\nwat: 1\ncache: {enabled: true}\ntiers:\n  openrouter: {thinking: a/b}\n  nosuch: {planning: c/d}\ncapabilities:\n  openrouter: {m: {vision: true, colour: red}}\n` -> by path: `long_context_tokens` error `E.IGNORED`; `wat` warning `"unknown key"`; no issue for `cache`; `tiers.openrouter.thinking` warning containing `"unknown tier"`; `tiers.nosuch` warning containing `"unconfigured provider"`; `capabilities.openrouter.m.colour` error `E.IGNORED`; `capabilities.openrouter.m.vision` warning `E.UNTRUSTED` (untrusted may only set false).
  - `test_models_yaml_tier_without_tools_warns`: seed `_CATALOG` with `"m"` (no `tools`); trusted project `tiers: {openrouter: {execution: m}}` -> warning at `tiers.openrouter.execution`, `effect == E.TOOLS_OFF_TIER`.
  - `test_models_yaml_untrusted_unlisted_tier_warns`: seed `_CATALOG` empty; untrusted `tiers: {openrouter: {planning: evil/x}}` -> warning at `tiers.openrouter.planning`, `effect == E.UNTRUSTED`.
  - Existing `test_bundled_and_repo_config_clean` must stay green (no `models.yaml` anywhere bundled).
- [x] **Step 2: Run** `uv run pytest tests/test_config_doctor.py -q -p no:cacheprovider -k models_yaml`. Expected: FAIL.
- [x] **Step 3: Implement** `check_models` with `load_file(f, E.MODELS_YAML, E.MODELS_YAML)` and `_issue(f, parsed, loc, ...)` for line numbers; rules mirror the loader (decisions 5, 7, 9, 10) so the doctor reports exactly what the loader drops.
- [x] **Step 4: Run** `uv run pytest tests/test_config_doctor.py tests/test_config_doctor_cli.py tests/test_config_doctor_core.py -q -p no:cacheprovider`. Expected: PASS.
- [x] **Step 5: Commit** `feat(doctor): check models.yaml`.

### Task 9: `/model info` lists tiers

**Files:**
- Modify: `ziro_cli/commands/model_info.py`
- Test: `tests/test_commands.py`

**Interfaces:**
- Consumes: `resolve_tier_model_source`, `MODEL_TIERS`.
- Produces: `model_info_lines` appends `Tiers ({provider}):` then `  {tier}: {model} ({source})` per tier in `MODEL_TIERS` order.

- [x] **Step 1: Write the failing test** `test_model_info_lists_tier_sources`: `OPENROUTER_PLANNING_MODEL=env/plan`, user `models.yaml` `tiers: {openrouter: {execution: cfg/exec}}`, `OPENROUTER_MODEL=std/model`, delenv the other tier vars -> `model_info_lines("m", "openrouter")` contains `"  planning: env/plan (env)"`, `"  execution: cfg/exec (config:user)"`, `"  fast_execution: std/model (default)"`.
- [x] **Step 2: Run** it. Expected: FAIL.
- [x] **Step 3: Implement** the appended lines.
- [x] **Step 4: Run** `uv run pytest tests/test_commands.py -q -p no:cacheprovider`. Expected: PASS.
- [x] **Step 5: Commit** `feat(cli): /model info lists tier models and sources`.

### Task 10: PR 2 gates + PR

- [ ] Follow the runbook on branch `feat/wave13-f43-2-tiers`, based on `feat/wave13-f43-1-capabilities`. PR title: `feat(llm): model tiers in models.yaml with env override (F43 phase 2)`.

---

## PR 3: routes, effort, menu, policy, `requires:`

### Task 11: `SpawnPolicy.routing`

**Files:**
- Modify: `ziro/subagents/models.py`
- Regenerate: `apps/web/public/schemas/v1/**` via `uv run ziro schema --write` (at least `sections/subagents.schema.json`)
- Test: `tests/test_subagent_model_policy.py`

**Interfaces:**
- Produces: `class RoutingPolicy(BaseModel): enabled: bool = True; allowed_providers: list[str] = []; allowed_tiers: list[str] = []`; `SpawnPolicy.routing: RoutingPolicy = RoutingPolicy()`.

- [x] **Step 1: Write the failing test** `test_spawn_policy_routing_defaults_and_parse`: `SpawnPolicy().routing == RoutingPolicy(enabled=True, allowed_providers=[], allowed_tiers=[])`; `SpawnPolicy.model_validate({"routing": {"enabled": False, "allowed_tiers": ["fast_execution"]}}).routing.allowed_tiers == ["fast_execution"]`.
- [x] **Step 2: Run** it. Expected: FAIL.
- [x] **Step 3: Implement**; field comment documents spec 5.4 semantics. Run `uv run ziro schema --write`.
- [x] **Step 4: Run** the test file, `uv run ziro schema --check`, `uv run pytest tests/test_config_doctor.py::test_bundled_and_repo_config_clean -q -p no:cacheprovider`. Expected: PASS.
- [x] **Step 5: Commit** (include regenerated schemas) `feat(subagents): routing block in subagent policy`.

### Task 12: `requires:` frontmatter

**Files:**
- Modify: `ziro/core/agent_md.py`, `ziro/core/agent_profiles.py` (`AgentProfile`, `subagent_profile`)
- Test: `tests/test_subagent_md.py`

**Interfaces:**
- Produces: `REQUIREMENTS: tuple[str, ...] = ("vision", "reasoning", "long_context")`; `def parse_requires(frontmatter: Mapping[str, object]) -> tuple[tuple[str, ...], list[str]]` (`(known in file order deduped, unknown)`; a non-list value gives `((), [repr(value)])`); `AgentProfile.requires: tuple[str, ...] = ()`.

- [x] **Step 1: Write the failing tests:**
  - `test_parse_requires`: `parse_requires({"requires": ["vision", "telepathy", "vision", "reasoning"]}) == (("vision", "reasoning"), ["telepathy"])`; `parse_requires({}) == ((), [])`.
  - `test_subagent_profile_reads_requires`: a tmp `x.agent.md` with `requires: [long_context, nope]` loaded via `_load_subagent_md` -> `profile.requires == ("long_context",)`.
- [x] **Step 2: Run** `uv run pytest tests/test_subagent_md.py -q -p no:cacheprovider`. Expected: FAIL.
- [x] **Step 3: Implement**; `subagent_profile` sets `requires=parse_requires(frontmatter)[0]` and logs `logger.warning` naming unknown values.
- [x] **Step 4: Run** the file. Expected: PASS.
- [x] **Step 5: Commit** `feat(subagents): requires frontmatter on agent.md`.

### Task 13: `subagents/routes.py`

**Files:**
- Create: `ziro/subagents/routes.py`
- Test: `tests/test_subagent_routes.py` (new)

**Interfaces:**
- Consumes: `model_capabilities`, `ModelCapabilities`, `resolve_tier_model`, `MODEL_TIERS`, `PROVIDER_ENV`, `available_providers`, `provider_api_key`, `VALID_REASONING_EFFORTS`, `SpawnPolicy`.
- Produces:
  - `@dataclass(frozen=True) class Route: instance: str; tier: str; model: str; caps: ModelCapabilities` with `@property name -> str` = `f"{instance}:{tier}"`.
  - `@dataclass(frozen=True) class Refusal: check: Literal["parse", "credential", "policy", "requires", "tools", "effort"]; detail: str`
  - `MENU_CAP = 24`
  - `def credentialed_instances() -> list[str]` (decision 13)
  - `def enumerate_routes(policy: SpawnPolicy) -> list[Route]`: `[]` when `not policy.routing.enabled`; instances x `MODEL_TIERS` filtered by `allowed_providers`/`allowed_tiers`, dropping `caps.tools is False`.
  - `def legal_routes(routes: Sequence[Route], requires: Sequence[str]) -> list[Route]`
  - `def validate_route(raw: str | None, effort: str | None, *, requires: Sequence[str], policy: SpawnPolicy, parent_provider: str, default_model: str | None = None) -> Route | Refusal` (decisions 14 to 16; for `raw=None` returns `Route(parent_provider, "default", default_model, caps)`).
  - `def render_route_menu(routes: Sequence[Route], cap: int = MENU_CAP) -> str` (decision 19).
  - `def refusal_text(agent_id: str, refusal: Refusal, legal: Sequence[Route]) -> str` (decision 18).

- [ ] **Step 1: Write the failing tests** (autouse fixture: seed openrouter `_CATALOG` with `"o/plan"`, `"o/exec"`, `"o/fast"` all params `{"tools", "reasoning", "image_url"}` ctx `200000`, plus `"o/blind"` params `{"tools"}` ctx `None`, plus `"o/notools"` params `{"reasoning"}`; env `OPENROUTER_{PLANNING,EXECUTION,FAST_EXECUTION}_MODEL` = `o/plan`, `o/exec`, `o/fast`; `ANTHROPIC_PLANNING_MODEL=claude-opus-4-8`; `monkeypatch.delenv("OPENAI_API_KEY", raising=False)`):
  - `test_enumerate_routes_credentialed_times_tiers`: names are `["openrouter:planning", "openrouter:execution", "openrouter:fast_execution", "anthropic:planning", "anthropic:execution", "anthropic:fast_execution"]`; after `OPENROUTER_EXECUTION_MODEL=o/notools` `openrouter:execution` is gone; with `routing.enabled=False` it is `[]`; with `allowed_providers=["anthropic"], allowed_tiers=["planning"]` it is `["anthropic:planning"]`.
  - `test_parse_normalises_and_refuses`: `validate_route(" anthropic:Planning ", None, requires=(), policy=SpawnPolicy(), parent_provider="openrouter")` is a `Route` with `name == "anthropic:planning"` and `model == "claude-opus-4-8"`; bare `"planning"` -> `name == "openrouter:planning"`; `"anthropic:planning:x"`, `"anthropic/claude-opus"`, `"openrouter:o/plan"`, `""` -> `Refusal.check == "parse"`.
  - `test_each_check_refuses` (one assertion per check): `"openai:planning"` -> `"credential"`; `routing.enabled=False` -> `"policy"`; `allowed_tiers=["fast_execution"]` with `"openrouter:planning"` -> `"policy"`; `OPENROUTER_PLANNING_MODEL=o/blind`, `requires=("vision",)` -> `"requires"`; `OPENROUTER_PLANNING_MODEL=o/notools` -> `"tools"`; effort `"extreme"` -> `"effort"`; `OPENROUTER_PLANNING_MODEL=o/blind` with effort `"high"` -> `"effort"` but effort `"off"` -> `Route`.
  - `test_unknown_tools_passes_unknown_requires_fails`: custom label `acme` registered as in Task 3 -> `"acme:planning"` validates (tools `None`) with `requires=()`, and refuses `"requires"` with `requires=("reasoning",)`.
  - `test_routing_disabled_still_accepts_effort`: `validate_route(None, "low", requires=(), policy=SpawnPolicy(routing={"enabled": False}), parent_provider="openrouter", default_model="o/exec")` is a `Route` with `tier == "default"`.
  - `test_requires_vision_hides_routes`: `legal_routes(routes, ("vision",))` excludes any route whose model is `o/blind`; `refusal_text("scout", Refusal("requires", "x"), legal)` starts with `"[route refused: requires] x. Legal routes for scout: "` and contains `"anthropic:planning"`.
  - `test_credential_removed_mid_session_fails_closed`: `anthropic:planning` validates; then `monkeypatch.delenv("ANTHROPIC_API_KEY")` -> `"credential"`.
  - `test_menu_cap_and_grouping`: build 27 `Route`s by hand (instances `i1`..`i9`, 3 tiers each, caps with ctx `200000`, reasoning `True`, vision `None`) -> `render_route_menu(...)` first line `Routes (route="instance:tier"):`, contains `"  i1:planning -> m · 200k · reasoning ✓ vision ?"`, exactly 24 lines matching ` -> `, last line `"  i9: +3 more"`.
  - `test_menu_renders_unknown_when_catalog_empty`: `_CATALOG = {}` -> `render_route_menu(enumerate_routes(SpawnPolicy()))` contains `"openrouter:planning -> o/plan · ? · reasoning ? vision ?"`.
- [ ] **Step 2: Run** `uv run pytest tests/test_subagent_routes.py -q -p no:cacheprovider`. Expected: FAIL (ImportError).
- [ ] **Step 3: Implement** the module (imports of config/registry inside functions). Check order per decision 15; the instance is checked against `credentialed_instances()` before `resolve_tier_model` builds an env name.
- [ ] **Step 4: Run** the file. Expected: PASS.
- [ ] **Step 5: Commit** `feat(subagents): route enumeration, validation and menu`.

### Task 14: route and effort through the orchestrator

**Files:**
- Modify: `ziro/subagents/orchestrator.py` (`resolve_subagent_run_config`, `run_subagent`, `run_subagents`, `start_background_subagent`), `ziro/subagents/models.py` (`SubagentRunResult`)
- Test: `tests/test_subagent_model_policy.py`, `tests/test_subagent_failover.py`

**Interfaces:**
- Consumes: `Route` (Task 13).
- Produces:
  - `resolve_subagent_run_config(agent_id: str, provider: str, profile, policy: SpawnPolicy, *, tier: str | None = None, effort: str | None = None) -> tuple[list[str], str | None]`: tier given -> `[resolve_tier_model(tier, provider)]`, else today's chain; effort given -> it, else today's chain. Decision 21 warning on literal ids.
  - `run_subagent(..., route: "Route | None" = None, effort: str | None = None)`: provider = `route.instance if route else active_provider`; passes `tier=route.tier if route else None, effort=effort`; result carries decision 22 fields; metadata keys per decision 22.
  - `run_subagents(tasks, ...)`: reads optional `t.get("route")` / `t.get("effort")` and forwards them only when not `None`.
  - `start_background_subagent(..., route: "Route | None" = None, effort: str | None = None)`: forwards to `run_subagent` only the non-`None` ones (decision: test fakes have no such kwargs).
  - `SubagentRunResult.route: str | None = None`, `.effort: str | None = None`, `.model: str | None = None`, `.chosen_by: Literal["parent", "default"] = "default"`.

- [ ] **Step 1: Write the failing tests:**
  - `tests/test_subagent_model_policy.py::test_resolve_route_tier_and_effort_win`: profile with `model="${EXECUTION_MODEL}"`, `reasoning_effort="low"`; `OPENROUTER_PLANNING_MODEL=big/plan` -> `resolve_subagent_run_config("scout", "openrouter", profile, SpawnPolicy(), tier="planning", effort="high") == (["big/plan"], "high")`; without kwargs the result equals today's.
  - `test_literal_model_id_warns_once`: capture loguru (`logger.add(lambda m: seen.append(str(m)), level="WARNING")`); profile `model="openai/gpt-6"`; call twice -> returns `(["openai/gpt-6"], None)` both times and exactly one captured line contains `"models.yaml"`.
  - `tests/test_subagent_failover.py::test_route_runs_on_route_provider` (reuse `_wire`, do not patch `resolve_subagent_run_config`; `ANTHROPIC_PLANNING_MODEL=claude-opus-4-8`): parent cfg `provider="openrouter"`, `route=Route("anthropic", "planning", "claude-opus-4-8", <any caps>)` -> `_wire == [("anthropic", "claude-opus-4-8")]`, `res.chosen_by == "parent"`, `res.route == "anthropic:planning"`, `res.model == "claude-opus-4-8"`.
  - `test_two_routes_run_concurrently_on_two_providers`: `run_subagents([{"agent_id": "scout", "task": "a", "route": r_anthropic}, {"agent_id": "scout", "task": "b", "route": r_team}], ...)` with `r_team = Route("openrouter-team", "execution", "openai/gpt-6", caps)` (set `OPENROUTER_TEAM_EXECUTION_MODEL=openai/gpt-6`, since the tier re-resolves through `resolve_tier_model`) and a `_Graph` that records an `asyncio.Event` handshake (each waits for the other's start, 1 s timeout) -> both complete, `set(_wire) == {("anthropic", "claude-opus-4-8"), ("openrouter-team", "openai/gpt-6")}`. A third case with `openrouter` and `openrouter-team` routes asserts both provider labels reach `get_child_graph` distinctly.
  - `test_no_route_result_unchanged`: today's `test_failover_to_second_model` setup -> `res.chosen_by == "default"` and `res.route is None`.
- [ ] **Step 2: Run** `uv run pytest tests/test_subagent_model_policy.py tests/test_subagent_failover.py -q -p no:cacheprovider`. Expected: new tests FAIL.
- [ ] **Step 3: Implement** per the Interfaces block and decisions 1, 21, 22. `get_child_graph` is unchanged (its cache key already holds provider, model, effort).
- [ ] **Step 4: Run** `uv run pytest tests/test_subagent*.py tests/test_background_subagents.py tests/test_hooks_subagent_stop.py tests/test_hooks_lifecycle_sites.py tests/test_plugin_agent_spawn.py tests/test_spawn_ceiling.py -q -p no:cacheprovider`. Expected: PASS with no edits to existing tests.
- [ ] **Step 5: Commit** `feat(subagents): run a child on its route's provider and tier`.

### Task 15: spawn tools take `route` and `effort`

**Files:**
- Modify: `ziro/subagents/tool.py` (`_enumerate_children`, `_render`, `make_subagent_tools`, `spawn_subagent`, `dispatch_subagents`)
- Modify: `apps/docs/guides/providers.mdx` (new `## Subagent routes` after `## Subagent model resolution`: route syntax, effort, menu, `routing:` block, `requires:`, deprecation of literal ids and per-provider `model_defaults`), `AGENTS.md` (Subagents "Model/provider" bullet: one line on routes and `requires:`)
- Test: `tests/test_subagent_routes.py`

**Interfaces:**
- Consumes: Task 13 functions, Task 14 kwargs, `resolve_subagent_run_config`, `_child_profile`, `get_default_provider`.
- Produces:
  - `spawn_subagent(agent_id: str, task: str, tool_call_id, state, config: Annotated[RunnableConfig, InjectedToolArg], background: bool = False, route: str | None = None, effort: str | None = None)`; docstring gains two sentences: `route` is `instance:tier` from the Routes list (bare tier = your provider), `effort` is one of `high, medium, low, off, xhigh, max`.
  - `dispatch_subagents` docstring: `tasks=[{agent_id, task, route?, effort?}]`.
  - Private helper `_check_route(agent_id: str, raw: str | None, effort: str | None, config: RunnableConfig, spawn_ctx: SpawnContext | None, policy: SpawnPolicy) -> Route | str | None`: `None` = nothing to validate (decision 16), `str` = refusal text, `Route` = validated (only when `raw` is set is it passed on as `route=`).

- [ ] **Step 1: Write the failing tests** (reuse Task 13's seeding fixture; build tools as `tests/test_subagents.py::test_spawn_subagent_tool_returns_toolmessage` does, with `orchestrator.run_subagent` patched to a fake that records its kwargs):
  - `test_spawn_with_route_passes_validated_route`: `args={"agent_id": "scout", "task": "t", "route": "anthropic:planning", "effort": "high", ...}` -> fake received `route.name == "anthropic:planning"` and `effort == "high"`.
  - `test_spawn_bad_route_refuses_without_running`: `route="anthropic:planning:x"` -> fake never called; the ToolMessage starts with `"[route refused: parse]"` and contains `"Legal routes for scout:"`.
  - `test_spawn_without_route_unchanged`: no `route`/`effort` -> fake called with no `route`/`effort` kwargs.
  - `test_spawn_requires_checks_default_route`: patch `orchestrator._child_profile` to `lambda aid, subs: SimpleNamespace(requires=("vision",), model=None, reasoning_effort=None, force_background=False)` and `orchestrator.resolve_subagent_run_config` to `lambda *a, **k: (["o/blind"], None)`; no route -> refused `"[route refused: requires]"`.
  - `test_dispatch_refuses_whole_batch_on_one_bad_route`: `enable_parallel=True`; tasks `[{"agent_id": "scout", "task": "a", "route": "anthropic:planning"}, {"agent_id": "scout", "task": "b", "route": "nope:planning"}]` -> fake never called; message contains `"[route refused: credential]"`.
  - `test_menu_and_requires_in_description`: `spawn.description` contains `'Routes (route="instance:tier"):'` and `"anthropic:planning -> claude-opus-4-8"`; with `orchestrator._spawnable_profiles` patched to `lambda subs: [AgentProfile(agent_id="seer", name="Seer", description="sees", config_dir=None, requires=("vision",))]` the description contains `"seer: sees"` and `"[requires: vision]"`; with `SpawnPolicy(routing={"enabled": False})` the description has no `"Routes ("`.
  - `test_render_suffix_only_when_chosen_by_parent`: `_render(SubagentRunResult(run_id="r", agent_id="a", status="completed", summary="s"))` is `"[subagent a → r]\ns"`; with `route="anthropic:planning", model="claude-opus-4-8", effort="high", chosen_by="parent"` the first line is `"[subagent a → r] (route anthropic:planning, model claude-opus-4-8, effort high)"`.
- [ ] **Step 2: Run** `uv run pytest tests/test_subagent_routes.py -q -p no:cacheprovider`. Expected: new tests FAIL.
- [ ] **Step 3: Implement.** Parent provider = `configurable.get("provider") or get_default_provider()`. Requires come from `getattr(_child_profile(agent_id, getattr(spawn_ctx, "subagents", None)), "requires", ())` inside `try/except Exception` (falls back to `()`, as the `forced` lookup does). `dispatch_subagents` validates every task first, after the plugin gate and before both the headless and interactive paths, and replaces `t["route"]` with the `Route` object in a copied task list. Menu per decision 19. Write the docs edits.
- [ ] **Step 4: Run** `uv run pytest tests/test_subagent_routes.py tests/test_subagents.py tests/test_subagent_sources.py tests/test_background_subagents.py tests/test_tui_background_subagents.py -q -p no:cacheprovider`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(subagents): route and effort on spawn tools`.

### Task 16: doctor checks for `requires:` and literal model ids

**Files:**
- Modify: `ziro/config_doctor/discover.py` (`Kind` gains `"subagent"`; per layer `add("subagent", p)` for each `find_agent_mds(_subagents_root(layer))`), `ziro/config_doctor/checks.py` (`check_subagent`, `CHECKS["subagent"]`, a `_literal_model_issues(f, parsed, section, prefix)` helper called from `check_split` when `f.section == "subagents"` and from `check_agent` for `doc["subagents"]`), `ziro/config_doctor/effects.py`
- Test: `tests/test_config_doctor.py`

**Interfaces:**
- Consumes: `parse_requires`, `REQUIREMENTS` (Task 12), `parse_agent_md`, `TIER_TOKENS`.
- Produces: `def check_subagent(f: ConfigFile, ctx: Context) -> list[Issue]`; effect `LITERAL_MODEL = "Runs on this model; literal ids are deprecated, map a tier in models.yaml."`.

- [ ] **Step 1: Write the failing tests:**
  - `test_subagent_md_unknown_requires_is_error`: project `.subagents/x.agent.md` with `requires: [vision, telepathy]` -> one issue at path `requires`, `severity == "error"`, message contains `"telepathy"`, `effect == E.IGNORED`.
  - `test_literal_model_id_warns`: project `.subagents/x.agent.md` with `model: openai/gpt-6` -> warning at `model`, `effect == E.LITERAL_MODEL`; project `agents/a/subagent_policy.yaml` with `model_defaults: {default: {openrouter: {model: [openai/gpt-6, "${EXECUTION_MODEL}"]}}}` -> exactly one warning at `model_defaults.default.openrouter.model.0`.
  - `test_bundled_and_repo_config_clean` stays green (bundled subagents use tier tokens, bundled `model_defaults` too).
- [ ] **Step 2: Run** `uv run pytest tests/test_config_doctor.py -q -p no:cacheprovider`. Expected: new tests FAIL.
- [ ] **Step 3: Implement**; `check_subagent` reads the file with `parse_agent_md` and reports with `parsed=None` (no line), `layer=f.layer`.
- [ ] **Step 4: Run** `uv run pytest tests/test_config_doctor*.py -q -p no:cacheprovider`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(doctor): requires values and literal subagent model ids`.

### Task 17: PR 3 gates + PR

- [ ] Follow the runbook on branch `feat/wave13-f43-3-routes`, based on `feat/wave13-f43-2-tiers`. The gate includes `uv run ziro schema --check`. PR title: `feat(subagents): instance:tier routes, effort and requires (F43 phase 3)`.

---

## Spec coverage map

| Spec | Task |
|---|---|
| 3.1 to 3.3 record, derivation, `answers_from` | 1, 3 |
| 3.4 overrides, loader, untrusted false-only | 2, 3 |
| 3.5 runtime learning | 3 |
| 3.6 unknown never satisfies, no own cache, tools False disqualifies | 3, 13 |
| 3.7 `/model` info record | 4 |
| 4.1, 4.4 `tier_env_var` fix | 6 |
| 4.2, 4.3, 4.5 tiers, precedence, untrusted | 7 |
| 4.6 doctor + `/model` info tiers | 8, 9 |
| 5.1 spawn args | 15 |
| 5.2 menu | 13, 15 |
| 5.3 validation | 13, 15 |
| 5.4 policy | 11, 13 |
| 5.5 resolution | 14 |
| 5.6 `requires:` | 12, 13, 15, 16 |
| 5.7 back-compat + deprecation | 14, 16 |
| 5.8 security | 13 (validate before env name), Global Constraints |
| 5.9 visibility | 14, 15 |
| 7 testing, per phase | each task's tests; gates in 5, 10, 17 |
