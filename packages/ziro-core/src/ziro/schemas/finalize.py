"""Post-processing shared by every published config schema.

``finalize_schema`` adds the header fields and closes every model object
(``additionalProperties: false``) so a misspelled key is flagged in the editor.
Runtime models keep pydantic's ``extra="ignore"``; only the published schema is
strict.
"""
from __future__ import annotations

import copy
import json
from typing import Any

SCHEMA_VERSION = "v1"
SCHEMA_BASE_URL = f"https://ziro-agent.com/schemas/{SCHEMA_VERSION}"
DRAFT = "https://json-schema.org/draft/2020-12/schema"

# Raw JSON Schema documents are untyped JSON by nature.
JsonSchema = dict[str, Any]

# A model can opt out of closing with json_schema_extra={"x-ziro-open": True}.
OPEN_MARKER = "x-ziro-open"


def schema_url(name: str) -> str:
    """Public URL of a published schema, e.g. ``sections/shell``."""
    return f"{SCHEMA_BASE_URL}/{name}.schema.json"


def _close_objects(node: object) -> None:
    # Close an object only when it came from a model (it has ``properties``) and
    # says nothing about extra keys yet. ``dict[str, X]`` fields already carry an
    # ``additionalProperties`` schema for their values, which must be kept.
    if isinstance(node, dict):
        if (
            node.get("type") == "object"
            and "properties" in node
            and "additionalProperties" not in node
            and not node.get(OPEN_MARKER)
        ):
            node["additionalProperties"] = False
        for value in node.values():
            _close_objects(value)
    elif isinstance(node, list):
        for item in node:
            _close_objects(item)


def _drop_model_docs(node: object) -> None:
    # Pydantic publishes each model's docstring as its description. Those are
    # contributor notes (RST markup, internal paths), not editor hover text; the
    # user-facing text is Field(description=...), which sits on the property.
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            node.pop("description", None)
        for value in node.values():
            _drop_model_docs(value)
    elif isinstance(node, list):
        for item in node:
            _drop_model_docs(item)


def finalize_schema(
    schema: JsonSchema, *, name: str, title: str, description: str | None = None
) -> JsonSchema:
    """A closed copy of ``schema`` with ``$schema``, ``$id``, ``title`` and
    (optionally) ``description`` set. Model docstrings are not published."""
    out = copy.deepcopy(schema)
    _close_objects(out)
    _drop_model_docs(out)
    out["$schema"] = DRAFT
    out["$id"] = schema_url(name)
    out["title"] = title
    if description:
        out["description"] = description
    return out


_OVERLAY = "Overlay"


def _missing_discriminator(node: object, prop: str, used: set[str]) -> object:
    if isinstance(node, list):
        return [_missing_discriminator(item, prop, used) for item in node]
    if not isinstance(node, dict):
        return node
    rebuilt = {k: _missing_discriminator(v, prop, used) for k, v in node.items()}
    disc = rebuilt.get("discriminator")
    mapping = disc.get("mapping") if isinstance(disc, dict) else None
    if isinstance(disc, dict) and disc.get("propertyName") == prop and isinstance(mapping, dict) and mapping:
        refs = [ref for _, ref in sorted(mapping.items())]
        used.update(refs)
        return {
            "if": {"not": {"required": [prop]}},
            "then": {"anyOf": [{"$ref": ref + _OVERLAY} for ref in refs]},
            "else": rebuilt,
        }
    return rebuilt


def accept_missing_discriminator(schema: JsonSchema, *, prop: str) -> JsonSchema:
    """Make every union discriminated on ``prop`` accept entries that omit it,
    as long as they fit some variant. A layer's partial overlay may leave the
    discriminator to a lower layer (layers deep-merge before validation), and
    some loaders fill in a default; either way the file alone has no ``prop``.
    A key that no variant has is still rejected."""
    used: set[str] = set()
    out = _missing_discriminator(copy.deepcopy(schema), prop, used)
    assert isinstance(out, dict)
    # A variant that requires ``prop`` could never match an entry without it, so
    # the entry is checked against copies with ``prop`` optional.
    defs = out.setdefault("$defs", {})
    for ref in sorted(used):
        name = ref.rsplit("/", 1)[-1]
        variant = copy.deepcopy(defs[name])
        required = [r for r in variant.get("required", []) if r != prop]
        if required:
            variant["required"] = required
        else:
            variant.pop("required", None)
        defs[name + _OVERLAY] = variant
    return out


def render_schema(schema: JsonSchema) -> str:
    """Deterministic text for a committed schema file (LF, trailing newline)."""
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
