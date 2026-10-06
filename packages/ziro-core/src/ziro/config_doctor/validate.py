"""Strict validation of one config document: every problem, unknown keys included,
with the loaders' own coercions still applied."""
from __future__ import annotations

from collections.abc import Mapping
from typing import NamedTuple

from pydantic import TypeAdapter, ValidationError


class Problem(NamedTuple):
    loc: tuple[str | int, ...]
    unknown_key: bool
    message: str


def _short(value: object) -> str:
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


def strict_problems(model: type, data: object) -> list[Problem]:
    """Every validation problem of ``data`` against ``model``, with unknown keys
    forbidden at every depth (runtime models ignore them; that is what the
    doctor reports)."""
    try:
        TypeAdapter(model).validate_python(data, extra="forbid")
    except ValidationError as exc:
        out: list[Problem] = []
        for err in exc.errors():
            loc = tuple(err["loc"])
            # A dataclass (AttachmentConfig) reports an unknown key this way.
            if err["type"] in ("extra_forbidden", "unexpected_keyword_argument"):
                out.append(Problem(loc, True, "unknown key"))
                continue
            inp = err.get("input")
            got = "" if isinstance(inp, (dict, list)) else f", got {_short(inp)}"
            out.append(Problem(loc, False, f"{err['msg']}{got}"))
        return out
    except Exception as exc:  # noqa: BLE001 - a validator raising e.g. TypeError
        return [Problem((), False, str(exc))]
    return []


def with_backend_types(guardrails: object, inherited: Mapping[str, str] | None = None) -> object:
    """A copy of a guardrails section where a backend without ``type`` gets the
    type the runtime gives it: the same backend's type in a lower layer (layers
    deep-merge before the loader fills a default), else ``openai``, the
    loader's default. Its fields are then checked against that type."""
    if not isinstance(guardrails, Mapping) or not isinstance(guardrails.get("backends"), Mapping):
        return guardrails
    inherited = inherited or {}
    backends: dict = {}
    for name, cfg in guardrails["backends"].items():
        if isinstance(cfg, Mapping) and "type" not in cfg:
            cfg = {**cfg, "type": inherited.get(str(name), "openai")}
        backends[name] = cfg
    return {**guardrails, "backends": backends}
