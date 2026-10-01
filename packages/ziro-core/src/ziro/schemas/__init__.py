"""JSON Schemas for Ziro's user-facing YAML config, generated from the models.

The published files live in ``apps/web/public/schemas/<version>/`` and are served
at ``https://ziro-agent.com/schemas/<version>/``. They are generated, never
hand-edited: run ``ziro schema --write`` after changing a config model, and the
drift test (``tests/test_config_schemas.py``) fails until you do.

Versioning rule. Within ``v1`` only additive changes are allowed: new optional
fields, new sections, widened enums, description changes. Removing or renaming
a key, narrowing a type or enum, or making a field required means a new ``v2/``
directory, and ``v1/`` stays published unchanged.

This package is import-light on purpose (constants and ``validate_lenient``,
which needs only pydantic); the builder that imports every section model is
``ziro.schemas.build``.

Design: docs/superpowers/specs/2026-10-01-config-json-schemas-design.md
"""
from __future__ import annotations

from ziro.schemas.finalize import SCHEMA_BASE_URL, SCHEMA_VERSION, schema_url
from ziro.schemas.lenient import validate_lenient

__all__ = ["SCHEMA_BASE_URL", "SCHEMA_VERSION", "schema_url", "validate_lenient"]
