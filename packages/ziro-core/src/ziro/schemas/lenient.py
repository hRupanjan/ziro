"""Lenient validation for config loaders.

A config that loads today must keep loading after its loader switches to a
model. ``validate_lenient`` keeps every valid value and drops only what fails:
one key per pass, the deepest one the error points at, so a bad
``meta.retry.max_attempts`` loses that value and keeps the rest of ``retry``.
It never raises.

Design: docs/superpowers/specs/2026-10-01-config-json-schemas-design.md (section 3)
"""
from __future__ import annotations

import copy
import logging
from collections.abc import Mapping
from typing import TypeVar

from pydantic import BaseModel, TypeAdapter, ValidationError

M = TypeVar("M", bound=BaseModel)

logger = logging.getLogger("ziro.config")
# A library logger with no handler falls back to Python's last-resort handler,
# which prints to stderr. Loaders run on the graph thread, where stderr writes
# froze the TUI once; the TUI and headless runs attach real handlers to the root.
logger.addHandler(logging.NullHandler())

# Bound on validate/drop rounds, so a pathological input cannot loop for long.
MAX_PASSES = 50

_Path = list[str | int]


def _format(path: _Path) -> str:
    out = ""
    for seg in path:
        if isinstance(seg, int):
            out += f"[{seg}]"
        else:
            out += f".{seg}" if out else seg
    return out


def _drop(data: dict, loc: tuple[str | int, ...]) -> _Path | None:
    """Delete the deepest key or list item on ``loc`` that exists in ``data`` and
    return its path. Segments that are not in the data (pydantic's union tags,
    a missing required field) are skipped. ``None`` when nothing on ``loc``
    exists, e.g. a model-level validator error with an empty ``loc``."""
    node: object = data
    walked: _Path = []
    target: tuple[dict | list, str | int] | None = None
    for seg in loc:
        if isinstance(node, dict) and seg in node:
            target = (node, seg)
            node = node[seg]
            walked.append(seg)
        elif isinstance(node, list) and isinstance(seg, int) and 0 <= seg < len(node):
            target = (node, seg)
            node = node[seg]
            walked.append(seg)
    if target is None:
        return None
    parent, key = target
    if isinstance(parent, list) and isinstance(key, int):
        del parent[key]
    elif isinstance(parent, dict):
        del parent[key]
    return walked


def validate_lenient(model: type[M], data: object, *, source: str) -> M:
    """Validate ``data`` into ``model``, dropping invalid values instead of
    raising. ``source`` names the file or section in warnings, e.g.
    ``settings.yaml[meta]``. ``None`` gives the defaults quietly; a non-mapping
    or an input that stays invalid gives the defaults with a warning.

    Precondition: ``model()`` with no arguments is valid, as for every config
    model (all fields have defaults). That is what makes "never raises" hold."""
    if data is None:
        return model()
    if not isinstance(data, Mapping):
        logger.warning("ignoring %s: expected a mapping, got %s", source, type(data).__name__)
        return model()
    work = copy.deepcopy(dict(data))
    for _ in range(MAX_PASSES):
        try:
            return model.model_validate(work)
        except ValidationError as exc:
            error = exc.errors()[0]
            dropped = _drop(work, tuple(error["loc"]))
            if dropped is None:
                break
            logger.warning("ignoring invalid %s.%s: %s", source, _format(dropped), error["msg"])
        except Exception as exc:  # noqa: BLE001 - a validator raising e.g. TypeError escapes pydantic
            logger.warning("ignoring %s: %s; using defaults", source, exc)
            return model()
    logger.warning("ignoring %s: still invalid after dropping fields, using defaults", source)
    return model()


def prune_invalid(model: type, data: Mapping, *, source: str) -> dict:
    """A copy of ``data`` with each value ``model`` rejects removed, for a partial
    overlay that must stay partial (no defaults filled in). One warning per
    removed value. An error that names no key in the data (a model-level check,
    which judged the overlay against defaults it will never be merged with) ends
    pruning and keeps the rest: the merged config is validated by its own loader."""
    # A TypeAdapter, because some section models are pydantic dataclasses.
    adapter: TypeAdapter[object] = TypeAdapter(model)
    work = copy.deepcopy(dict(data))
    for _ in range(MAX_PASSES):
        try:
            adapter.validate_python(work)
            return work
        except ValidationError as exc:
            error = exc.errors()[0]
            dropped = _drop(work, tuple(error["loc"]))
            if dropped is None:
                return work
            logger.warning("ignoring invalid %s.%s: %s", source, _format(dropped), error["msg"])
        except Exception as exc:  # noqa: BLE001 - same as validate_lenient: never raise
            logger.warning("%s: could not check (%s); kept as written", source, exc)
            return work
    logger.warning("%s: still invalid after dropping fields; kept as written", source)
    return work
