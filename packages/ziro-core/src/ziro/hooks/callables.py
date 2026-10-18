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
import subprocess
from typing import Any, Callable

from ziro.hooks.models import HookContext, HookDecision, HookEvent, HookSpec

# Reverse of the CC→ziro event map (discovery.enabled_plugin_hook_specs) — the
# `hook_event_name` a Claude-Code hook expects on its stdin JSON.
_ZIRO_TO_CC_EVENT: dict[HookEvent, str] = {
    HookEvent.pre_tool: "PreToolUse",
    HookEvent.post_tool: "PostToolUse",
    HookEvent.pre_turn: "UserPromptSubmit",
    HookEvent.post_turn: "Stop",
    HookEvent.subagent_stop: "SubagentStop",
    HookEvent.session_start: "SessionStart",
    HookEvent.session_end: "SessionEnd",
    HookEvent.pre_compact: "PreCompact",
    HookEvent.notification: "Notification",
}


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


def _coerce(ret: Any, spec: HookSpec) -> HookDecision:
    if isinstance(ret, HookDecision):
        return ret
    if ret is None:  # convention: None == allow
        return HookDecision.allow()
    if isinstance(ret, dict):
        return HookDecision(**ret)
    # any other return → allow; keeps trivial side-effect-only python hooks ergonomic
    return HookDecision.allow()


def _cc_stdin(ctx: HookContext) -> str:
    """A Claude-Code-shaped stdin payload for a surfaced plugin hook (best-effort
    parity — the fields a CC hook commonly reads)."""
    payload: dict[str, Any] = {
        "hook_event_name": _ZIRO_TO_CC_EVENT.get(ctx.event, ctx.event.value),
        "cwd": os.getcwd(),
    }
    if ctx.tool_name is not None:
        payload["tool_name"] = ctx.tool_name
    if ctx.tool_args is not None:
        payload["tool_input"] = ctx.tool_args
    if ctx.tool_result is not None:
        payload["tool_response"] = ctx.tool_result
    return json.dumps(payload)


def _shell_argv(spec: HookSpec, cmd: str) -> list[str]:
    """The argv that runs ``cmd``. ``use_bash`` runs it through ``bash -lc`` (one argv
    element → bash tokenizes; cross-OS ``${VAR}``/pipes); else host ``shlex.split``."""
    if spec.use_bash:
        from ziro.tools.shell import _resolve_bash
        from ziro.tools.shell_models import ShellConfig

        return [*_resolve_bash(ShellConfig()), cmd]
    return shlex.split(cmd)


def _run_shell(spec: HookSpec, ctx: HookContext) -> HookDecision:
    assert spec.shell is not None
    cmd = spec.shell
    if spec.interpolate:
        cmd = cmd.format(
            tool=ctx.tool_name or "",
            args_json=json.dumps(ctx.tool_args or {}),
            event=ctx.event.value,
        )
    stdin = _cc_stdin(ctx) if spec.stdin == "claude_code" else ctx.model_dump_json()
    env = {**os.environ, **spec.env} if spec.env else None
    try:
        proc = subprocess.run(
            _shell_argv(spec, cmd),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=spec.timeout_s,
            env=env,
            cwd=spec.cwd,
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
