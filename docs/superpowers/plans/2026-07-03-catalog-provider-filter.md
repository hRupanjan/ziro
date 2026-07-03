# Catalog Provider/Vendor Filtering Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the OpenRouter model catalog (`app/llm/openrouter_catalog.py`) queryable by vendor (the `vendor/slug` prefix embedded in every OpenRouter model id, e.g. `anthropic/claude-3.5-sonnet`), so a caller can list just one vendor's models without re-parsing ids itself.

**Architecture:** Add a `provider: str` field to `ModelSpec`, derived from the model id's prefix at parse time (no new network call — reuses the existing `/models` fetch). Extend `list_model_ids()` with an optional `provider` filter and add `list_providers()` for discovery. Disk-cache round-trip stays backward-compatible with pre-existing cache files that lack the new key.

**Tech Stack:** Python stdlib (`dataclasses`), pytest, `monkeypatch` (existing test conventions in `tests/test_openrouter_catalog.py`).

## Global Constraints

- Spec: `docs/superpowers/specs/2026-07-03-catalog-provider-filter-design.md`
- No new network call — `provider` is derived from data already fetched in `_fetch_catalog`.
- `list_model_ids()` called with no arguments must behave exactly as before (source-compatible with `app/tui/app.py:195`, the only existing call site).
- Disk cache (`data/model_catalog.json`) written before this change lacks the `provider` key — reading it must not crash or silently return wrong data; `_spec_from_dict` derives `provider` from `id` when the key is absent.
- **Correction from spec:** the spec said `provider` needs "no default" since `ModelSpec` is a frozen dataclass. That's wrong — `ModelSpec` already has a defaulted field (`input_modalities: frozenset[str] = frozenset()`), so a new non-default field after it is a `TypeError` at class-definition time (dataclasses forbid non-default fields after defaulted ones), and it would break the existing positional-arg test `ModelSpec("m", 128000, 4096, frozenset({"max_tokens"}))` in `tests/test_openrouter_catalog.py:60`. `provider` must be declared with a default (`provider: str = ""`), placed after `input_modalities`. `_parse_entry` still always sets it explicitly by keyword — the default only matters for existing positional-arg call sites (tests, and any future ones) that don't pass it.

---

### Task 1: `ModelSpec.provider` field + parse/serialize/deserialize

**Files:**
- Modify: `app/llm/openrouter_catalog.py:35-43` (`ModelSpec` dataclass)
- Modify: `app/llm/openrouter_catalog.py:52-93` (`_parse_entry`)
- Modify: `app/llm/openrouter_catalog.py:117-135` (`_spec_to_dict`, `_spec_from_dict`)
- Test: `tests/test_openrouter_catalog.py`

**Interfaces:**
- Produces: `ModelSpec.provider: str` (default `""`) — the vendor prefix of the model id, e.g. `"anthropic"` for `"anthropic/claude-3.5-sonnet"`, `""` if the id has no `/`.
- Consumes: nothing new from elsewhere in the codebase.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_openrouter_catalog.py`, in the `_parse_entry` section (after `test_parse_entry_ignores_nonpositive_ints`):

```python
def test_parse_entry_sets_provider_from_vendor_prefix():
    entry = {"id": "anthropic/claude-3.5-sonnet", "context_length": 200000}
    spec = ms._parse_entry(entry)
    assert spec.provider == "anthropic"


def test_parse_entry_provider_empty_when_no_slash():
    entry = {"id": "no-vendor-prefix", "context_length": 100}
    spec = ms._parse_entry(entry)
    assert spec.provider == ""
```

Add a new section at the end of the file (after `test_get_model_spec_none_input`):

```python
# --------------------------------------------------------------------------- #
# disk cache round-trip (provider back-compat)
# --------------------------------------------------------------------------- #
def test_spec_to_dict_from_dict_round_trips_provider():
    spec = ModelSpec(
        "anthropic/claude-3.5-sonnet",
        200000,
        8192,
        frozenset({"max_tokens"}),
        provider="anthropic",
    )
    d = ms._spec_to_dict(spec)
    assert d["provider"] == "anthropic"
    restored = ms._spec_from_dict(d)
    assert restored.provider == "anthropic"


def test_spec_from_dict_derives_provider_when_key_absent():
    # Simulates a disk cache file written before the `provider` field existed.
    d = {
        "id": "openai/gpt-4o",
        "context_length": 128000,
        "max_completion_tokens": 4096,
        "supported_parameters": ["max_tokens"],
        "input_modalities": ["text"],
    }
    restored = ms._spec_from_dict(d)
    assert restored.provider == "openai"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_openrouter_catalog.py -v`
Expected: the 4 new tests FAIL — `test_parse_entry_sets_provider_from_vendor_prefix` and `test_parse_entry_provider_empty_when_no_slash` with `AttributeError: 'ModelSpec' object has no attribute 'provider'`; the two round-trip tests with `TypeError: __init__() got an unexpected keyword argument 'provider'` / `KeyError: 'id'`. All other existing tests still PASS.

- [ ] **Step 3: Implement**

In `app/llm/openrouter_catalog.py`, update the `ModelSpec` dataclass (replace lines 35-43):

```python
@dataclass(frozen=True)
class ModelSpec:
    """Capabilities for a single OpenRouter model id."""

    id: str
    context_length: int | None
    max_completion_tokens: int | None
    supported_parameters: frozenset[str]
    input_modalities: frozenset[str] = frozenset()
    provider: str = ""
```

Update `_parse_entry`'s return statement (replace the `return ModelSpec(...)` block at the end of the function, currently lines 87-93):

```python
    provider = model_id.split("/", 1)[0] if "/" in model_id else ""

    return ModelSpec(
        id=model_id,
        context_length=context_length,
        max_completion_tokens=max_completion,
        supported_parameters=supported,
        input_modalities=input_modalities,
        provider=provider,
    )
```

Update `_spec_to_dict` (replace lines 117-125):

```python
def _spec_to_dict(spec: ModelSpec) -> dict:
    """JSON-serialisable form of a ModelSpec (frozensets → sorted lists)."""
    return {
        "id": spec.id,
        "context_length": spec.context_length,
        "max_completion_tokens": spec.max_completion_tokens,
        "supported_parameters": sorted(spec.supported_parameters),
        "input_modalities": sorted(spec.input_modalities),
        "provider": spec.provider,
    }
```

Update `_spec_from_dict` (replace lines 128-135):

```python
def _spec_from_dict(d: dict) -> ModelSpec:
    model_id = d["id"]
    provider = d.get("provider")
    if not provider:
        provider = model_id.split("/", 1)[0] if "/" in model_id else ""
    return ModelSpec(
        id=model_id,
        context_length=d.get("context_length"),
        max_completion_tokens=d.get("max_completion_tokens"),
        supported_parameters=frozenset(d.get("supported_parameters") or []),
        input_modalities=frozenset(d.get("input_modalities") or []),
        provider=provider,
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_openrouter_catalog.py -v`
Expected: all tests PASS (the 4 new ones plus every pre-existing test in the file, unchanged).

- [ ] **Step 5: Commit**

```bash
git add app/llm/openrouter_catalog.py tests/test_openrouter_catalog.py
git commit -m "feat: derive ModelSpec.provider from OpenRouter model id vendor prefix"
```

---

### Task 2: `list_model_ids(provider=...)` filter + `list_providers()`

**Files:**
- Modify: `app/llm/openrouter_catalog.py:177-179` (`list_model_ids`)
- Test: `tests/test_openrouter_catalog.py`

**Interfaces:**
- Consumes: `ModelSpec.provider` from Task 1.
- Produces: `list_model_ids(provider: str | None = None) -> list[str]` (optional filter, default behavior unchanged), `list_providers() -> list[str]` (sorted distinct non-empty providers currently in the catalog).

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_openrouter_catalog.py`, as a new section after the disk-cache round-trip section added in Task 1:

```python
# --------------------------------------------------------------------------- #
# list_model_ids / list_providers
# --------------------------------------------------------------------------- #
def _spec(model_id, provider):
    return ModelSpec(model_id, None, None, frozenset(), provider=provider)


def test_list_model_ids_no_filter_returns_all_sorted(monkeypatch):
    _seed(
        monkeypatch,
        {
            "openai/gpt-4o": _spec("openai/gpt-4o", "openai"),
            "anthropic/claude-3.5-sonnet": _spec("anthropic/claude-3.5-sonnet", "anthropic"),
        },
    )
    assert ms.list_model_ids() == ["anthropic/claude-3.5-sonnet", "openai/gpt-4o"]


def test_list_model_ids_filters_by_provider(monkeypatch):
    _seed(
        monkeypatch,
        {
            "openai/gpt-4o": _spec("openai/gpt-4o", "openai"),
            "anthropic/claude-3.5-sonnet": _spec("anthropic/claude-3.5-sonnet", "anthropic"),
            "anthropic/claude-3-opus": _spec("anthropic/claude-3-opus", "anthropic"),
        },
    )
    assert ms.list_model_ids(provider="anthropic") == [
        "anthropic/claude-3-opus",
        "anthropic/claude-3.5-sonnet",
    ]


def test_list_model_ids_unknown_provider_returns_empty(monkeypatch):
    _seed(monkeypatch, {"openai/gpt-4o": _spec("openai/gpt-4o", "openai")})
    assert ms.list_model_ids(provider="ghost-vendor") == []


def test_list_providers_returns_sorted_distinct(monkeypatch):
    _seed(
        monkeypatch,
        {
            "openai/gpt-4o": _spec("openai/gpt-4o", "openai"),
            "anthropic/claude-3.5-sonnet": _spec("anthropic/claude-3.5-sonnet", "anthropic"),
            "anthropic/claude-3-opus": _spec("anthropic/claude-3-opus", "anthropic"),
        },
    )
    assert ms.list_providers() == ["anthropic", "openai"]


def test_list_providers_excludes_empty_provider(monkeypatch):
    _seed(monkeypatch, {"no-vendor-prefix": _spec("no-vendor-prefix", "")})
    assert ms.list_providers() == []
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_openrouter_catalog.py -v`
Expected: `test_list_model_ids_filters_by_provider` and `test_list_model_ids_unknown_provider_returns_empty` FAIL with `TypeError: list_model_ids() got an unexpected keyword argument 'provider'`; `test_list_providers_returns_sorted_distinct` and `test_list_providers_excludes_empty_provider` FAIL with `AttributeError: module 'app.llm.openrouter_catalog' has no attribute 'list_providers'`; `test_list_model_ids_no_filter_returns_all_sorted` PASSes already (no behavior change needed for that path).

- [ ] **Step 3: Implement**

In `app/llm/openrouter_catalog.py`, replace `list_model_ids` (lines 177-179):

```python
def list_model_ids(provider: str | None = None) -> list[str]:
    """Sorted OpenRouter model ids from the cached catalog (empty if offline).

    ``provider`` optionally filters to one vendor (the ``vendor/slug`` prefix
    of the model id, e.g. ``"anthropic"``) — see ``list_providers()`` to
    discover valid values. ``None`` (default) returns every id, unchanged
    from prior behavior.
    """
    specs = _catalog().values()
    if provider is not None:
        specs = (s for s in specs if s.provider == provider)
    return sorted(s.id for s in specs)


def list_providers() -> list[str]:
    """Sorted distinct vendor prefixes currently in the cached catalog."""
    return sorted({s.provider for s in _catalog().values() if s.provider})
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_openrouter_catalog.py -v`
Expected: all tests PASS.

- [ ] **Step 5: Run the full test suite + mypy to confirm no regressions**

Run: `python -m pytest tests/ -k "catalog or openrouter or config or tui" -v`
Expected: all PASS (no other module references `list_model_ids`/`list_providers` besides `app/tui/app.py:195`, which calls with no args and stays source-compatible).

Run: `mypy app`
Expected: no new errors.

- [ ] **Step 6: Commit**

```bash
git add app/llm/openrouter_catalog.py tests/test_openrouter_catalog.py
git commit -m "feat: add provider filter to list_model_ids + list_providers"
```
