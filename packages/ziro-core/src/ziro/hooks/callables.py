"""Adapters that turn a ``HookSpec`` into an invokable callable.

Two flavours: a Python dotted-path loader and a shell-command runner. Python
takes precedence over shell when both are set. A buggy hook must never crash a
turn, so the shell adapter falls back to ``on_error`` on any failure.
"""

from __future__ import annotations

import importlib
import json
import shlex
import subprocess
from typing import Any, Callable

from ziro.hooks.models import HookContext, HookDecision, HookSpec


def build_callable(spec: HookSpec) -> Callable[[HookContext], HookDecision]:
    """Turn a HookSpec into an invokable. Python takes precedence over shell."""
    if spec.python:
        fn = _load_python(spec.python)
        return lambda ctx: _coerce(fn(ctx), spec)
    if spec.shell:
        return lambda ctx: _run_shell(spec, ctx)
    # neither set → inert allow (config validation should have caught this)
    return lambda ctx: HookDecision.allow()


def _load_python(dotted: str) -> Callable[[HookContext], Any]:
    mod_path, _, attr = dotted.partition(":")
    if not attr:
        raise ValueError(f"hook python path must be 'module:callable', got {dotted!r}")
    mod = importlib.import_module(mod_path)
    return getattr(mod, attr)


def _coerce(ret: Any, spec: HookSpec) -> HookDecision:
    if isinstance(ret, HookDecision):
        return ret
    if ret is None:  # convention: None == allow
        return HookDecision.allow()
    if isinstance(ret, dict):
        return HookDecision(**ret)
    # any other return → allow; keeps trivial side-effect-only python hooks ergonomic
    return HookDecision.allow()


def _run_shell(spec: HookSpec, ctx: HookContext) -> HookDecision:
    assert spec.shell is not None
    cmd = spec.shell.format(
        tool=ctx.tool_name or "",
        args_json=json.dumps(ctx.tool_args or {}),
        event=ctx.event.value,
    )
    try:
        proc = subprocess.run(
            shlex.split(cmd),
            input=ctx.model_dump_json(),
            capture_output=True,
            text=True,
            timeout=spec.timeout_s,
        )
    except Exception:
        return HookDecision(verb=spec.on_error, reason="hook shell error")
    # Convention: exit 0 → allow; exit 2 → deny (stderr is the reason);
    # stdout JSON → full decision.
    if proc.returncode == 0:
        out = proc.stdout.strip()
        if out:
            try:
                return HookDecision(**json.loads(out))
            except Exception:
                pass
        return HookDecision.allow()
    if proc.returncode == 2:
        return HookDecision(verb="deny", reason=proc.stderr.strip() or "denied by shell hook")
    return HookDecision(verb=spec.on_error, reason=proc.stderr.strip())
