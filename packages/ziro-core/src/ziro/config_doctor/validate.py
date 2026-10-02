"""Strict validation of one config document: every problem, unknown keys included,
with the loaders' own coercions still applied."""
from __future__ import annotations

import typing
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
            if err["type"] == "extra_forbidden":
                out.append(Problem(loc, True, "unknown key"))
                continue
            inp = err.get("input")
            got = "" if isinstance(inp, (dict, list)) else f", got {_short(inp)}"
            out.append(Problem(loc, False, f"{err['msg']}{got}"))
        return out
    except Exception as exc:  # noqa: BLE001 - a validator raising e.g. TypeError
        return [Problem((), False, str(exc))]
    return []


def _backend_tags() -> list[str]:
    from ziro.guardrails.models import AnyBackendConfig

    union = typing.get_args(AnyBackendConfig)[0]
    return [str(cls.model_fields["type"].default) for cls in typing.get_args(union)]


def with_backend_types(guardrails: object) -> object:
    """A copy of a guardrails section where a backend without ``type`` gets the
    first variant it fits (a layer overlay may leave ``type`` to a lower layer,
    as the published schema allows), else ``openai``, the loader's default, so
    its errors are reported against what the loader would use."""
    if not isinstance(guardrails, Mapping) or not isinstance(guardrails.get("backends"), Mapping):
        return guardrails
    from ziro.guardrails.models import AnyBackendConfig

    adapter: TypeAdapter[object] = TypeAdapter(AnyBackendConfig)

    def fits(cfg: dict) -> bool:
        try:
            adapter.validate_python(cfg, extra="forbid")
        except Exception:  # noqa: BLE001
            return False
        return True

    backends: dict = {}
    for name, cfg in guardrails["backends"].items():
        if isinstance(cfg, Mapping) and "type" not in cfg:
            tag = next((t for t in _backend_tags() if fits({**cfg, "type": t})), "openai")
            cfg = {**cfg, "type": tag}
        backends[name] = cfg
    return {**guardrails, "backends": backends}
