"""Discover installed plugins from disk into a cached ``PluginRegistry`` (F41).

The read-only precursor to the F34 installer: it scans the native ziro plugin
dirs (``<proj>/.ziro/plugins`` → ``~/.ziro/plugins``, most-specific first) and
imports Claude-Code plugins the user already has, reading CC's authoritative
``~/.claude/plugins/installed_plugins.json`` rather than globbing marketplace
source trees. A per-user ``~/.ziro/plugins_state.json`` holds the enabled flag
(default on) that the F42 ``/plugins`` command toggles — inert until F33 surfaces
components into the running agent.

Import-light (stdlib + json + the F32 pydantic model + pure CC adapter); every
parse failure is non-fatal. No torch, no graph.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ziro.plugins.adapters.import_claude_code import import_claude_code
from ziro.plugins.models import Plugin, PluginSource
from ziro.plugins.registry import PluginRegistry
from ziro.state.threads_index import thread_plugin_overrides

_STATE_FILE = "plugins_state.json"
_COMPONENT_MARKERS = ("skills", "agents", "commands", "hooks", ".mcp.json")


# --- enabled-state ledger ---------------------------------------------------

def _state_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / _STATE_FILE


def load_enabled_state() -> dict[str, bool]:
    """The persisted ``{plugin_id: enabled}`` map, or ``{}`` when absent/malformed
    (never raises)."""
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): bool(v) for k, v in data.items()}


def set_enabled(plugin_id: str, enabled: bool) -> None:
    """Persist the enabled flag for one plugin to ``~/.ziro/plugins_state.json``."""
    state = load_enabled_state()
    state[plugin_id] = enabled
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


# --- discovery --------------------------------------------------------------

def _native_plugin_roots() -> list[Path]:
    """``plugins/`` dirs across the config layers, most-specific first."""
    from ziro.core.paths import resolve_config_layers

    return [layer / "plugins" for layer in resolve_config_layers()
            if (layer / "plugins").is_dir()]


def _looks_like_plugin(d: Path) -> bool:
    if (d / ".claude-plugin" / "plugin.json").is_file():
        return True
    return any((d / marker).exists() for marker in _COMPONENT_MARKERS)


def _discover_native(root: Path) -> list[Plugin]:
    """Every plugin dir directly under a native ``plugins/`` root."""
    out: list[Plugin] = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        if not _looks_like_plugin(d):
            continue
        try:
            out.append(import_claude_code(
                d, source=PluginSource(kind="local", locator=str(d)), scope="user"))
        except Exception:  # noqa: BLE001 — one bad plugin never sinks discovery
            continue
    return out


def _discover_claude_code(cc_dir: Path) -> list[Plugin]:
    """Import the plugins CC lists in ``installed_plugins.json`` (authoritative
    installed set), each keyed ``<plugin>@<marketplace>``."""
    manifest = cc_dir / "installed_plugins.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    plugins_map = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins_map, dict):
        return []
    out: list[Plugin] = []
    for key, records in plugins_map.items():
        if not isinstance(records, list) or not records:
            continue
        rec = records[0]  # first/newest install record
        if not isinstance(rec, dict):
            continue
        install_path = rec.get("installPath")
        if not isinstance(install_path, str):
            continue
        pdir = Path(install_path)
        if not pdir.is_dir():
            continue
        pname, _, market = str(key).partition("@")
        scope: str = str(rec["scope"]) if rec.get("scope") in ("user", "project") else "user"
        try:
            # locator is the on-disk install path (so F33 can find the plugin's
            # skills/agents dirs); the marketplace key survives in the id below.
            plugin = import_claude_code(
                pdir, source=PluginSource(kind="marketplace", locator=str(pdir)), scope=scope)
        except Exception:  # noqa: BLE001 — skip a plugin that fails to parse
            continue
        plugin.id = f"{market or 'cc'}/{pname or plugin.name}"
        out.append(plugin)
    return out


def discover_plugins(
    *,
    native_roots: list[Path] | None = None,
    claude_code_dir: Path | None = None,
    enabled_state: dict[str, bool] | None = None,
) -> list[Plugin]:
    """All plugins found on disk, deduped by id (native shadows CC, most-specific
    native root wins), enabled flag applied, sorted by id. Args are injectable so
    the defaults (config layers + ``~/.claude/plugins`` + the state ledger) can be
    overridden in tests."""
    if native_roots is None:
        native_roots = _native_plugin_roots()
    if claude_code_dir is None:
        claude_code_dir = Path.home() / ".claude" / "plugins"
    if enabled_state is None:
        enabled_state = load_enabled_state()

    seen: dict[str, Plugin] = {}
    for root in native_roots:
        for p in _discover_native(Path(root)):
            seen.setdefault(p.id, p)
    for p in _discover_claude_code(Path(claude_code_dir)):
        seen.setdefault(p.id, p)

    plugins = list(seen.values())
    for p in plugins:
        p.enabled = enabled_state.get(p.id, True)
    return sorted(plugins, key=lambda p: p.id)


# --- cached registry --------------------------------------------------------

_REGISTRY: PluginRegistry | None = None


def get_registry() -> PluginRegistry:
    """The process-cached plugin registry, built on first use."""
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = reload_registry()
    return _REGISTRY


def reload_registry(**kw) -> PluginRegistry:
    """Re-scan disk into a fresh registry and cache it (F42 ``/reload-plugins``)."""
    global _REGISTRY
    reg = PluginRegistry()
    for p in discover_plugins(**kw):
        reg.add(p)
    _REGISTRY = reg
    return reg


def _plugin_dir(plugin: Plugin) -> Path | None:
    """The plugin's on-disk directory (from its source locator), or None."""
    if plugin.source is None:
        return None
    d = Path(plugin.source.locator)
    return d if d.is_dir() else None


def enabled_plugin_skill_roots() -> list[Path]:
    """The ``skills/`` dirs of every INSTALLED plugin (the union — activation is
    gated per-thread at search time, F-thread-plugins). Registry order; ``_REGISTRY``
    None → []."""
    out: list[Path] = []
    for p in _surface_plugins():
        base = _plugin_dir(p)
        if base is not None and (base / "skills").is_dir():
            out.append(base / "skills")
    return out


def plugin_skill_owners() -> dict[str, str]:
    """``{skill_name: plugin_id}`` for every installed plugin's ``skills/<name>/``
    dir — used to gate skill search by the thread's active set. Native skills are
    absent from this map (always allowed). Registry order; later wins a name clash."""
    out: dict[str, str] = {}
    for p in _surface_plugins():
        base = _plugin_dir(p)
        skills_dir = base / "skills" if base is not None else None
        if skills_dir is None or not skills_dir.is_dir():
            continue
        for child in skills_dir.iterdir():
            if child.is_dir() and not child.name.startswith("."):
                out[child.name] = p.id
    return out


def enabled_plugin_agent_specs() -> list[tuple[str, Path]]:
    """``(namespaced_id, agent-md path)`` for every ENABLED plugin's ``agents/*.md``
    (F33.2), so they surface as spawn-only subagents. Id is ``<plugin>:<agent>`` to
    avoid clashing with native subagents or across plugins; a disabled plugin drops
    out. Reads the built ``_REGISTRY`` only (None → [])."""
    reg = _REGISTRY
    if reg is None:
        return []
    out: list[tuple[str, Path]] = []
    for p in reg.enabled():
        base = _plugin_dir(p)
        if base is None:
            continue
        # Namespace by the plugin's stable id (last segment) — the manifest `name`
        # field is unreliable (some CC plugins put a version there); the id derives
        # from the authoritative install key.
        ns = p.id.rsplit("/", 1)[-1]
        for comp in p.components:
            if comp.kind != "agent":
                continue
            md = base / comp.path
            if md.is_file():
                out.append((f"{ns}:{comp.name}", md))
    return out


_FENCED_BANG = re.compile(r"```!.*?```", re.DOTALL)   # a ```! … ``` execution block
_INLINE_BANG = re.compile(r"!`[^`]*`")                # inline !`command`


def _strip_shell_blocks(text: str) -> str:
    """Drop the two Claude-Code shell-execution forms — ziro never runs them, so
    leaving them in would send hollow shell text to the model. A removed block that
    carried ``$ARGUMENTS`` is replaced by ``$ARGUMENTS`` so the user's args still
    interpolate where the shell step was (e.g. ralph-loop's task); others are removed."""
    def _repl(m: "re.Match[str]") -> str:
        return "$ARGUMENTS" if "$ARGUMENTS" in m.group(0) else ""
    return _INLINE_BANG.sub(_repl, _FENCED_BANG.sub(_repl, text))


def enabled_plugin_command_specs() -> list[tuple[str, str, str]]:
    """``(namespaced_id, template, description)`` for every ENABLED plugin's
    ``commands/*.md`` (F33.3), so they surface as prompt-macro slash-commands. Id is
    ``<plugin>:<name>`` (lower-cased) so it never collides with a native/control
    command (which carry no colon) or across plugins; a disabled plugin drops out.
    Reads the built ``_REGISTRY`` only (None → []). A command carrying a
    ``shell_exec`` grant (``!bash`` in the template) now SURFACES too — skipping it
    left a plugin like ralph-loop incoherent (start visible, cancel/help gone) — but
    its un-runnable ``!bash`` forms are stripped from the template (see
    ``_strip_shell_blocks``) so the model gets clean prose, not hollow shell text."""
    reg = _REGISTRY
    if reg is None:
        return []
    out: list[tuple[str, str, str]] = []
    for p in reg.enabled():
        ns = p.id.rsplit("/", 1)[-1].lower()
        for comp in p.components:
            if comp.kind != "command":
                continue
            # Surface every command (coherent plugins), but strip the un-runnable
            # !bash forms so the model gets clean prose, not hollow shell text. The
            # shell_exec grant stays as honest metadata for consent / `/plugins info`.
            template = _strip_shell_blocks(str(comp.payload.get("template", "")))
            description = str(comp.payload.get("description", ""))
            out.append((f"{ns}:{comp.name.lower()}", template, description))
    return out


def _cc_mcp_to_server(cfg: dict) -> dict | None:
    """Translate a Claude-Code ``.mcp.json`` server entry into a ziro
    ``mcp_servers.yaml`` server config (the shape ``McpManager`` consumes). Returns
    None for an entry that names neither a command (stdio) nor a url (http/sse)."""
    if not isinstance(cfg, dict):
        return None
    if cfg.get("command"):
        server: dict = {"transport": "stdio", "command": cfg["command"],
                        "args": cfg.get("args", []) if isinstance(cfg.get("args"), list) else []}
        if isinstance(cfg.get("env"), dict):
            server["env"] = cfg["env"]
        return server
    url = cfg.get("url")
    if url:
        # CC marks streamable-http as type "http"; anything else with a url we treat
        # as sse only when explicitly typed, else default to streamable_http.
        transport = "sse" if str(cfg.get("type", "")).lower() == "sse" else "streamable_http"
        return {"transport": transport, "url": url}
    return None


def enabled_plugin_mcp_servers(*, headless: bool = False) -> dict[str, dict]:
    """``{<plugin>:<server>: server_config}`` for every ENABLED plugin's
    ``.mcp.json`` (F33.4). **http/sse servers are safe and always surface; a stdio
    server spawns a subprocess (``process_spawn`` grant) and stays inert unless the
    plugin is trusted** (``trust.plugin_dangerous_allowed`` — also force-inert under
    ``ZIRO_STRICT_SECURITY`` / headless). Reads the built ``_REGISTRY`` only (None →
    {})."""
    reg = _REGISTRY
    if reg is None:
        return {}
    from ziro.core import trust

    out: dict[str, dict] = {}
    for p in reg.enabled():
        base = _plugin_dir(p)
        if base is None:
            continue
        ns = p.id.rsplit("/", 1)[-1]
        for comp in p.components:
            if comp.kind != "mcp_server":
                continue
            server = _cc_mcp_to_server(comp.payload.get("config", {}))
            if server is None:
                continue
            dangerous = any(g.kind == "process_spawn" for g in comp.grants)
            if dangerous and not trust.plugin_dangerous_allowed(p.id, base, headless=headless):
                continue  # untrusted subprocess launch → inert
            out[f"{ns}:{comp.name}"] = server
    return out


def merge_plugin_mcp_servers(mcp_config: dict, *, headless: bool = False) -> dict:
    """Return ``mcp_config`` with every enabled plugin's surfaced MCP servers folded
    into its ``servers`` map (native wins a name clash). Ensures the registry is
    built (unlike the low-level ``enabled_plugin_mcp_servers``). Never mutates the
    input."""
    get_registry()  # populate _REGISTRY so plugin servers contribute
    plugin_servers = enabled_plugin_mcp_servers(headless=headless)
    if not plugin_servers:
        return mcp_config
    merged = dict(mcp_config or {})
    servers = dict(merged.get("servers", {}))
    for name, cfg in plugin_servers.items():
        servers.setdefault(name, cfg)  # native/earlier wins the clash
    merged["servers"] = servers
    return merged


# Claude-Code hook event names → ziro HookEvent values (F33.5). Unmapped CC events
# (e.g. "Setup") are skipped — no silent misfire.
_CC_TO_ZIRO_EVENT: dict[str, str] = {
    "PreToolUse": "pre_tool",
    "PostToolUse": "post_tool",
    "UserPromptSubmit": "pre_turn",
    "Stop": "post_turn",
    "SubagentStop": "subagent_stop",
    "SessionStart": "session_start",
    "SessionEnd": "session_end",
    "PreCompact": "pre_compact",
    "Notification": "notification",
}


def enabled_plugin_hook_specs(*, headless: bool = False) -> list:
    """``HookSpec`` objects for every INSTALLED **and TRUSTED** plugin's
    ``hooks.json`` (F33.5). Plugin hooks run shell (``shell_exec`` grant) → they
    surface ONLY when ``trust.plugin_dangerous_allowed(id, dir, headless)``
    (force-inert under ``ZIRO_STRICT_SECURITY`` / headless). Each becomes a
    CC-compat shell hook: verbatim command (no interpolation), run through bash,
    fed a Claude-Code-shaped stdin, with ``CLAUDE_PLUGIN_ROOT`` exported. Every
    spec carries ``plugin_id`` so ``Hook.invoke`` (thread-scoped plugins) can
    no-op it at run time when its owning plugin is inactive for the current
    thread — this is the UNION of installed plugins (not just globally-enabled
    ones), same as ``enabled_plugin_skill_roots``/``combined_skill_roots``; global
    on/off is no longer the gate, per-thread activation is. Trust remains
    required regardless of activation."""
    from ziro.core import trust
    from ziro.hooks.models import HookEvent, HookSpec

    out: list = []
    for p in _surface_plugins():
        base = _plugin_dir(p)
        if base is None:
            continue
        if not trust.plugin_dangerous_allowed(p.id, base, headless=headless):
            continue  # untrusted third-party shell → inert
        ns = p.id.rsplit("/", 1)[-1]
        i = 0
        for comp in p.components:
            if comp.kind != "hook":
                continue
            cc_event = str(comp.payload.get("cc_event", ""))
            ziro_event = _CC_TO_ZIRO_EVENT.get(cc_event)
            command = str(comp.payload.get("command", ""))
            if ziro_event is None or not command:
                continue  # unmapped event / empty command → skip
            out.append(HookSpec(
                name=f"{ns}:{cc_event}:{i}",
                event=HookEvent(ziro_event),
                matcher=str(comp.payload.get("matcher", "*")) or "*",
                shell=command,
                interpolate=False,
                use_bash=True,
                stdin="claude_code",
                env={"CLAUDE_PLUGIN_ROOT": str(base)},
                on_error="allow",  # a third-party hook must never hard-block a turn
                plugin_id=p.id,
            ))
            i += 1
    return out


def combined_skill_roots() -> list[Path]:
    """Native skill roots (``paths.skill_roots()``) followed by the UNION of every
    installed plugin's skill dirs (``enabled_plugin_skill_roots``, F33.1) — native
    first, so a native/bundled skill shadows a plugin one of the same id. The roots
    are the union of ALL installed plugins (not just globally-enabled ones);
    activation is gated per-thread at search time (F-thread-plugins,
    ``retriever._filter_plugin_skills`` / ``_skill_plugin_blocked``), not by which
    dirs get indexed. Ensures the registry is built (unlike the low-level
    ``enabled_plugin_skill_roots``), so the indexer / ``/reload-skills`` surface
    plugin skills even on a fresh process."""
    from ziro.core.paths import skill_roots

    get_registry()  # populate _REGISTRY so plugin skills contribute
    return list(skill_roots()) + enabled_plugin_skill_roots()


def set_plugin_enabled(plugin_id: str, enabled: bool) -> bool:
    """Persist the enabled flag and update the cached registry in place. Returns
    False when no discovered plugin has that id (nothing changed)."""
    reg = get_registry()
    match = next((p for p in reg.plugins() if p.id == plugin_id), None)
    if match is None:
        return False
    set_enabled(plugin_id, enabled)
    match.enabled = enabled
    return True


# --- thread-scoped activation (per-thread plugins) --------------------------

def _surface_plugins() -> list["Plugin"]:
    """Plugins whose components are ELIGIBLE to surface = every installed plugin.
    Activation is decided per-thread at the point of use (``effective_active_ids``),
    not here — so a plugin that is globally-off but turned ON in one thread is still
    surfaced (and gated live). Was ``reg.enabled()``. ``_REGISTRY is None`` → []."""
    reg = _REGISTRY
    return reg.plugins() if reg is not None else []


def effective_active_ids(thread_id: str | None) -> set[str]:
    """The set of plugin ids ACTIVE for ``thread_id``. Precedence per installed
    plugin: thread override → global default (``plugins_state.json``) → installed-on
    (True). ``thread_id`` None/legacy ⇒ pure global default. Builds the registry if
    needed so a fresh process resolves correctly."""
    get_registry()
    overrides = thread_plugin_overrides(thread_id) if thread_id else {}
    global_state = load_enabled_state()
    out: set[str] = set()
    for p in _surface_plugins():
        if p.id in overrides:
            active = overrides[p.id]
        else:
            active = global_state.get(p.id, True)
        if active:
            out.add(p.id)
    return out


def active_ids_from_configurable(configurable: dict | None) -> set[str]:
    """The active set for a run, from its ``RunnableConfig`` configurable subset.
    An explicit ``plugin_active_ids`` (set by the subagent orchestrator so a child
    inherits its parent thread's set) wins; otherwise resolve from ``thread_id``."""
    cfg = configurable or {}
    explicit = cfg.get("plugin_active_ids")
    if explicit is not None:
        return {str(x) for x in explicit}
    return effective_active_ids(cfg.get("thread_id"))


def active_plugin_labels(thread_id: str | None) -> list[str]:
    """Short labels (``p.id`` last segment) of the plugins active for ``thread_id``,
    sorted — what the TUI side pane lists."""
    active = effective_active_ids(thread_id)
    return sorted(p.id.rsplit("/", 1)[-1] for p in _surface_plugins() if p.id in active)
