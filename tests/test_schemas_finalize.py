"""finalize_schema / accept_missing_discriminator / render_schema (config JSON Schemas)."""
from __future__ import annotations

import json
from typing import Annotated, Literal

import jsonschema
from pydantic import BaseModel, Field

from ziro.schemas.finalize import (
    DRAFT,
    SCHEMA_BASE_URL,
    SCHEMA_VERSION,
    accept_missing_discriminator,
    finalize_schema,
    render_schema,
    schema_url,
)


class _Inner(BaseModel):
    x: int = 1


class _Outer(BaseModel):
    """Outer doc."""

    inner: _Inner = _Inner()
    named: dict[str, _Inner] = {}
    free: dict[str, str] = {}


def _validator(schema: dict) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(schema)


def test_constants_and_url() -> None:
    assert SCHEMA_VERSION == "v1"
    assert SCHEMA_BASE_URL == "https://ziro-agent.com/schemas/v1"
    assert schema_url("sections/shell") == "https://ziro-agent.com/schemas/v1/sections/shell.schema.json"


def test_header_fields() -> None:
    s = finalize_schema(_Outer.model_json_schema(), name="outer", title="Outer", description="Doc")
    assert s["$schema"] == DRAFT
    assert s["$id"] == schema_url("outer")
    assert s["title"] == "Outer"
    assert s["description"] == "Doc"


def test_unknown_key_rejected_at_every_model_level() -> None:
    s = finalize_schema(_Outer.model_json_schema(), name="outer", title="Outer")
    v = _validator(s)
    assert v.is_valid({"inner": {"x": 2}})
    assert not v.is_valid({"innr": {}})
    assert not v.is_valid({"inner": {"y": 2}})


def test_named_map_keeps_typed_values() -> None:
    s = finalize_schema(_Outer.model_json_schema(), name="outer", title="Outer")
    v = _validator(s)
    assert v.is_valid({"named": {"anything": {"x": 3}}})
    assert not v.is_valid({"named": {"anything": {"typo": 3}}})
    assert v.is_valid({"free": {"ANY_KEY": "v"}})
    assert not v.is_valid({"free": {"ANY_KEY": 3}})


def test_input_not_mutated() -> None:
    raw = _Outer.model_json_schema()
    before = json.dumps(raw, sort_keys=True)
    finalize_schema(raw, name="outer", title="Outer")
    assert json.dumps(raw, sort_keys=True) == before


def test_open_marker_skips_closing() -> None:
    raw = {"type": "object", "properties": {"a": {"type": "string"}}, "x-ziro-open": True}
    s = finalize_schema(raw, name="o", title="O")
    assert "additionalProperties" not in s
    assert _validator(s).is_valid({"a": "x", "b": 1})


class _OpenAI(BaseModel):
    type: Literal["openai"] = "openai"
    model: str = "m"


class _Presidio(BaseModel):
    type: Literal["presidio"] = "presidio"
    language: str = "en"


class _Backends(BaseModel):
    # Same shape as guardrails PolicyConfig.backends: a discriminated union whose
    # loader fills in type=openai when it is omitted.
    backends: dict[str, Annotated[_OpenAI | _Presidio, Field(discriminator="type")]] = {}


def test_backend_without_type_validates() -> None:
    s = finalize_schema(
        accept_missing_discriminator(_Backends.model_json_schema(mode="validation"), prop="type"),
        name="h",
        title="H",
    )
    v = _validator(s)
    assert v.is_valid({"backends": {"x": {"model": "m"}}})
    assert v.is_valid({"backends": {"x": {"language": "de"}}})
    assert v.is_valid({"backends": {"x": {"type": "presidio", "language": "de"}}})
    assert not v.is_valid({"backends": {"x": {"type": "presidio", "model": "m"}}})
    assert not v.is_valid({"backends": {"x": {"modle": "m"}}})


def test_render_is_deterministic_lf() -> None:
    out = render_schema({"b": 1, "a": "é"})
    assert out == '{\n  "a": "é",\n  "b": 1\n}\n'


class _DocInner(BaseModel):
    """Internal developer notes — with ``rst`` markup."""

    a: int = Field(default=1, description="Shown to users.")


class _Documented(BaseModel):
    """Root developer notes."""

    inner: _DocInner = _DocInner()


def test_model_docstrings_not_published() -> None:
    # Model docstrings are written for contributors (RST, em-dashes); only
    # Field(description=...) text is user-facing hover text.
    s = finalize_schema(_Documented.model_json_schema(), name="d", title="D")
    text = render_schema(s)
    assert "developer notes" not in text
    assert s["$defs"]["_DocInner"]["properties"]["a"]["description"] == "Shown to users."
    assert "description" not in s


def test_explicit_root_description_kept() -> None:
    s = finalize_schema(_Documented.model_json_schema(), name="d", title="D", description="Root doc")
    assert s["description"] == "Root doc"
