# OpenRouter Catalog — Vendor/Provider Filtering

**Date:** 2026-07-03
**Status:** Approved design — ready for implementation plan

## Goal

`app/llm/openrouter_catalog.py` (relocated from `app/core/model_specs.py` in
the [LLM adapter work](2026-07-02-llm-adapter-design.md)) exposes the full
OpenRouter model catalog as a flat `dict[str, ModelSpec]`, with no notion of
which underlying vendor a model belongs to. OpenRouter model ids are always
`vendor/slug` (e.g. `anthropic/claude-3.5-sonnet`, `openai/gpt-4o`,
`google/gemini-2.5-pro`), but that prefix is opaque today — there's no way to
ask "give me just the Anthropic models" without every caller re-parsing ids
itself.

This is **not** the transport-provider concept from the LLM adapter design
(`AgentProfile.provider`, `openrouter` vs a future direct-Anthropic
`LLMAdapter`). This is catalog-level: OpenRouter remains the only transport;
we're making the vendor embedded in each model id a first-class, queryable
field.

## Decisions (locked)

| Decision | Choice |
|---|---|
| Naming | New field is `ModelSpec.provider` (vendor prefix). Chose `provider` over `vendor` to match the existing `id`/model-id vocabulary already in the module and avoid introducing a second term for the same idea. |
| Derivation | Parsed from `entry["id"].split("/", 1)[0]` at catalog-fetch time (`_parse_entry`). No new network call — same `/models` response already fetched. |
| Missing prefix | If an id has no `/` (defensive — not observed in practice), `provider` is `""`. Filtering by a real provider name simply excludes it; it still appears in unfiltered `list_model_ids()`. |
| Disk cache | `_spec_to_dict`/`_spec_from_dict` round-trip `provider`. Old cache files written before this change lack the key — `_spec_from_dict` derives it from `id` when absent, so no cache version bump or migration is needed. |
| Filtering API | `list_model_ids(provider: str | None = None)` — optional keyword, default `None` preserves today's behavior (all ids) so the one existing call site (`app/tui/app.py`) needs no change. |
| Discovery | New `list_providers() -> list[str]` — sorted distinct providers currently in the catalog, so a caller can enumerate valid filter values instead of guessing. |
| Case sensitivity | Provider match is exact string equality against the parsed prefix (OpenRouter prefixes are lowercase-consistent in practice) — no case-folding added. |

## Architecture

All changes confined to `app/llm/openrouter_catalog.py`:

- **`ModelSpec`** gains `provider: str` (frozen dataclass, so a plain new
  field — no default needed, `_parse_entry` always sets it).
- **`_parse_entry`** sets `provider=model_id.split("/", 1)[0] if "/" in model_id else ""`.
- **`_spec_to_dict`** adds `"provider": spec.provider`.
- **`_spec_from_dict`** reads `d.get("provider") or d["id"].split("/", 1)[0] if "/" in d["id"] else ""` — back-compat for pre-existing disk cache entries.
- **`list_model_ids(provider: str | None = None) -> list[str]`** — filters
  `_catalog()` items by `spec.provider == provider` before sorting, when
  `provider` is given.
- **`list_providers() -> list[str]`** — `sorted({s.provider for s in _catalog().values() if s.provider})`.

No changes to `get_model_spec`, `get_context_length`,
`get_max_completion_tokens`, `supports_parameter`, `supports_multimodal`,
`reset_cache`, or any adapter/factory code. `app/tui/app.py`'s
`list_model_ids()` call is source-compatible (new param is optional).

## Testing

`tests/test_openrouter_catalog.py`:
- `_parse_entry` sets `provider` correctly for a normal `vendor/slug` id.
- `_parse_entry` sets `provider=""` for an id with no `/`.
- `_spec_to_dict`/`_spec_from_dict` round-trip `provider`.
- `_spec_from_dict` derives `provider` from `id` when the dict key is absent
  (back-compat with pre-change disk cache).
- `list_model_ids(provider="anthropic")` returns only that vendor's ids,
  sorted.
- `list_model_ids()` (no arg) is unchanged — full sorted list.
- `list_providers()` returns the correct distinct, sorted set.

## Non-goals

- No new `LLMAdapter` implementation or transport (direct Anthropic API,
  etc.) — that remains tracked separately per the LLM adapter design's
  non-goals.
- No change to `AgentProfile.provider`, `factory.build_adapter`, or any
  per-agent config file.
- No UI/command surface added to actually filter by provider anywhere (e.g.
  no `/model` picker change) — this spec only makes the catalog queryable;
  wiring a consumer is future work if/when needed.
