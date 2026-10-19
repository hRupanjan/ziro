"""F33.3: plugin ``commands/*.md`` → prompt-macro slash-commands.

A prompt-macro is NOT a control action: ``/plugin:name args`` expands the plugin's
command template into a user message and runs a normal turn. This bridges the
canonical plugin model (``ziro.plugins.discovery.enabled_plugin_command_specs``)
into the shared ``CommandRegistry`` so the REPL and TUI both surface enabled
plugins' commands.

Interpolation v1 (``expand_template``):
- ``$ARGUMENTS`` → the whole argument string.
- ``$1`` .. ``$9`` → positional args (shell-split, missing → empty).
- ``@path`` → inlined file contents, confined to the project root (missing or
  out-of-tree → the token is left verbatim, never raises).

``!bash`` inline execution is deliberately unsupported by ziro. Rather than hide such
commands, ``enabled_plugin_command_specs`` now SURFACES them with their ``!bash`` forms
(``!`cmd``` and ```` ```! … ``` ````) stripped from the template (see
``discovery._strip_shell_blocks``), so a plugin stays coherent and the model gets clean
prose instead of hollow shell text. The ``shell_exec`` grant is retained as honest
metadata (consent / ``/plugins info``), no longer a surfacing gate.

Pure stdlib + the canonical model; no graph/torch import at module load.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from ziro_cli.commands.registry import Command, CommandResult

if TYPE_CHECKING:
    from rich.console import Console

    from ziro_cli.commands.registry import CommandRegistry
    from ziro_cli.commands.session import ChatSession
    from ziro.spec import PluginConfig

# A conservative cap so a stray ``@big.log`` can't balloon the prompt.
_MAX_FILE_BYTES = 64 * 1024
_FILE_TOKEN = re.compile(r"@([^\s]+)")


def _session_gate(session) -> "PluginConfig | None":
    """This session's plugin policy gate. A slash-command dispatch has no
    ``RunnableConfig``, so read it off the session (TUI shim) or its runner
    (``TurnRunner.plugin_gate``). None ⇒ no gating."""
    gate = getattr(session, "plugin_gate", None)
    if gate is not None:
        return gate
    return getattr(getattr(session, "runner", None), "plugin_gate", None)


def plugin_gate_denies(plugin_id: str, gate: "PluginConfig | None") -> bool:
    """Whether ``gate`` forbids ``plugin_id`` outright (policy, not the per-thread
    toggle). Shared by the macro seam and the ``/plugins enable|disable`` handlers."""
    from ziro.plugins.discovery import apply_plugin_gate

    return not apply_plugin_gate({plugin_id}, gate)


def plugin_command_label(name: str, args: str = "") -> str:
    """The compact transcript chip for a plugin-command turn — the single source used
    by the live path and both resume-replay paths so they can never drift."""
    return f"▶ plugin · {name}" + (f": {args}" if args else "")


def _split_args(arg: str) -> list[str]:
    """Shell-split the argument string for ``$1``..``$9`` (whitespace fallback)."""
    try:
        return shlex.split(arg)
    except ValueError:
        return arg.split()


def _inline_files(text: str) -> str:
    """Replace each ``@path`` token with the file's contents, confined to the project
    root. A missing / out-of-tree / unreadable path leaves the token verbatim."""
    from ziro.core.paths import PROJECT_ROOT

    root = Path(PROJECT_ROOT).resolve()

    def _sub(m: "re.Match[str]") -> str:
        raw = m.group(1)
        try:
            target = (root / raw).resolve()
            target.relative_to(root)  # reject traversal outside the project
            data = target.read_bytes()[:_MAX_FILE_BYTES]
            return data.decode("utf-8", errors="replace")
        except (OSError, ValueError):
            return m.group(0)  # keep the literal @token

    return _FILE_TOKEN.sub(_sub, text)


def expand_template(template: str, arg: str) -> str:
    """Expand ``$ARGUMENTS``/``$1``..``$9``/``@path`` in a prompt-macro template."""
    parts = _split_args(arg)
    out = template.replace("$ARGUMENTS", arg)
    # Replace $9..$1 (high-to-low so $1 never eats the '1' of $10-style tokens; only
    # single digits are supported in v1, but the ordering keeps it unambiguous).
    for i in range(9, 0, -1):
        out = out.replace(f"${i}", parts[i - 1] if i <= len(parts) else "")
    return _inline_files(out)


def make_prompt_command(name: str, template: str, description: str,
                        plugin_id: str) -> Command:
    """Build a ``Command`` that expands ``template`` and queues the turn on
    ``session.pending_human``. Thread-scoped plugins: the macro is DECLINED (no turn
    queued) when its owning plugin is inactive for the session's current thread."""
    help_text = (description or "plugin prompt macro").strip().splitlines()[0][:80]

    def _handler(session: "ChatSession", arg: str, console: "Console") -> CommandResult:
        from langchain_core.messages import HumanMessage

        from rich.markup import escape

        from ziro.plugins.discovery import effective_active_ids
        from ziro.plugins.text import printable_ascii

        safe_id = escape(printable_ascii(plugin_id))
        if plugin_id not in effective_active_ids(
            getattr(session, "thread_id", None), gate=_session_gate(session)
        ):
            console.print(
                f"[yellow]Plugin '{safe_id}' is not active in this thread. "
                f"Enable it with /plugins enable {safe_id}[/yellow]"
            )
            return CommandResult()
        expanded = expand_template(template, arg)
        # The expanded template IS the prompt (like Claude Code) — no injected
        # environment note: it made the model write long "this is a no-op / I won't
        # fabricate" essays. The tag drives the compact chip on display/replay.
        session.pending_human = HumanMessage(
            content=expanded,
            additional_kwargs={"ziro_plugin_command": name, "ziro_plugin_args": arg},
        )
        return CommandResult()

    return Command(
        name=name,
        help=help_text,
        handler=_handler,
        usage=f"/{name} [args]",
        category="tools",
        source="plugin",
    )


def register_plugin_prompt_commands(registry: "CommandRegistry") -> int:
    """Register every installed plugin's prompt-macro command into ``registry``.

    Activation (enabled/disabled) is gated at dispatch time, not here. Forces the
    plugin registry to build (so a fresh process surfaces macros), then
    registers each ``<plugin>:<name>`` command — but a name already taken by a
    native/control command WINS the clash and is left untouched. Plugin ids are
    namespaced with a colon, so in practice a clash only happens between two
    identically-named plugins; first-registered wins. Returns the count added.

    Surfacing must never break startup, so any failure is swallowed."""
    try:
        from ziro.plugins import discovery

        discovery.get_registry()  # ensure _REGISTRY is built (like combined_skill_roots)
        specs = discovery.enabled_plugin_command_specs()
    except Exception:  # noqa: BLE001 — plugin surfacing is best-effort
        return 0
    added = 0
    for name, template, description, plugin_id in specs:
        if registry.get(name) is not None:
            continue  # control/native/earlier plugin wins the exact-name clash
        registry.register(make_prompt_command(name, template, description, plugin_id))
        added += 1
    return added
