"""Adapters that turn a ``HookSpec`` into an invokable callable.

Two flavours: a Python dotted-path loader and a shell-command runner. Python
takes precedence over shell when both are set. A buggy hook must never crash a
turn, so the shell adapter falls back to ``on_error`` on any failure.
"""

from __future__ import annotations

import importlib
import json
import os
import shlex
from typing import Any, Callable, NamedTuple

from ziro.hooks.cc import CcHookResult, _cancelled, bash_prefix, cc_decision, cc_stdin, hook_env, run_bounded, run_cc_hook
from ziro.hooks.models import HookContext, HookDecision, HookSpec, coerce_decision


def build_callable(spec: HookSpec) -> Callable[[HookContext], HookDecision]:
    """Turn a HookSpec into an invokable. Python takes precedence over shell; a Claude Code handler over both."""
    inner = _build_inner(spec)
    return _with_plugin_options(spec, inner) if spec.plugin_id else inner


def _build_inner(spec: HookSpec) -> Callable[[HookContext], HookDecision]:
    if spec.cc is not None:
        return lambda ctx: run_cc_hook(spec, ctx)
    if spec.python:
        fn = _load_python(spec.python)
        return lambda ctx: coerce_decision(fn(ctx))
    if spec.shell:
        return lambda ctx: _run_shell(spec, ctx)
    # neither set → inert allow (config validation should have caught this)
    return lambda ctx: HookDecision.allow()


def _with_plugin_options(
    spec: HookSpec, inner: Callable[[HookContext], HookDecision],
) -> Callable[[HookContext], HookDecision]:
    """A plugin's hooks stay off until its required options have values (checked per run, so configuring
    takes effect without a graph rebuild)."""
    from ziro.plugins.user_config import hooks_blocked

    plugin_id = spec.plugin_id or ""
    return lambda ctx: HookDecision.allow() if hooks_blocked(plugin_id) else inner(ctx)


def _load_python(dotted: str) -> Callable[[HookContext], Any]:
    mod_path, _, attr = dotted.partition(":")
    if not attr:
        raise ValueError(f"hook python path must be 'module:callable', got {dotted!r}")
    # hooks.yaml written before F48 names `app.<pkg>`: engine packages now live
    # under `ziro.`, front-end ones (cli, tui, ...) under `ziro_cli.`. Imported by
    # name so the engine keeps no dependency on the CLI package.
    if mod_path.startswith("app."):
        engine = "ziro." + mod_path[len("app."):]
        try:
            mod = importlib.import_module(engine)
        except ModuleNotFoundError as e:
            # Only fall back when the module itself is missing, not one of its imports.
            if not e.name or not (engine == e.name or engine.startswith(e.name + ".")):
                raise
            mod = importlib.import_module("ziro_cli." + mod_path[len("app."):])
    else:
        mod = importlib.import_module(mod_path)
    return getattr(mod, attr)


def _shell_argv(spec: HookSpec, cmd: str) -> list[str]:
    """The argv that runs ``cmd``. ``use_bash`` runs it through bash (one argv element → bash
    tokenizes; cross-OS ``${VAR}``/pipes), ``-c`` for a plugin hook and ``-lc`` otherwise; else host
    ``shlex.split``."""
    if spec.use_bash:
        from ziro.tools.shell import _resolve_bash, bash_arg
        from ziro.tools.shell_models import ShellConfig

        return [*bash_prefix(), bash_arg(cmd)] if spec.plugin_id else [*_resolve_bash(ShellConfig()), bash_arg(cmd)]
    return shlex.split(cmd)  # POSIX quoting: native hook configs are written (and tested) that way


class _Done(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


def _run_shell(spec: HookSpec, ctx: HookContext) -> HookDecision:
    assert spec.shell is not None
    cmd = spec.shell
    if spec.interpolate:
        cmd = cmd.format(
            tool=ctx.tool_name or "",
            args_json=json.dumps(ctx.tool_args or {}),
            event=ctx.event.value,
        )
    stdin = json.dumps(cc_stdin(ctx.event, ctx), default=str) if spec.stdin == "claude_code" else ctx.model_dump_json()
    # a plugin's hook gets the allowlisted env (no provider keys); a user's own shell hook keeps the full one
    env = hook_env(spec, ctx) if spec.plugin_id else {**os.environ, **spec.env} if spec.env else None
    try:
        code, raw_out, raw_err, timed_out = run_bounded(
            _shell_argv(spec, cmd), stdin.encode("utf-8"), env=env, cwd=spec.cwd, timeout=spec.timeout_s,
            cancelled=_cancelled(ctx))
    except Exception:
        return HookDecision(verb=spec.on_error, reason="hook shell error")
    if timed_out or code is None:
        return HookDecision(verb=spec.on_error, reason="hook shell error")
    proc = _Done(code, raw_out.decode("utf-8", "replace"), raw_err.decode("utf-8", "replace"))
    if spec.stdin == "claude_code":
        return cc_decision(ctx.event, CcHookResult(proc.returncode, proc.stdout, proc.stderr, hook_name=spec.name))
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
