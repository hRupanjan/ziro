"""Consent manifest for a plugin (Track J F34).

A pure *read* of a canonical :class:`~ziro.plugins.models.Plugin`: what would
installing/trusting this plugin actually authorize? Counts components by kind and
groups the trust-relevant grants so a human (or the headless fail-closed policy)
can make an informed decision. No filesystem, no network, no graph.

The DANGEROUS grant kinds (``shell_exec`` (hooks / ``!bash`` commands run shell),
``process_spawn`` (stdio MCP launches a subprocess), ``permission_widen``
(``permissions.yaml`` grants more authority), ``network`` (an http hook sends hook data, possibly env
secrets, to a URL)) are what the F34 trust gate (``ziro.core.trust.plugin_dangerous_allowed``) governs.
A plugin's ``bin/`` (D53) and its output styles (D54) ask for a grant of their
own: the first puts code on the shell PATH, the second puts text into the
system prompt of every model call, so both need the user's consent.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from ziro.plugins.models import Plugin
from ziro.plugins.text import printable_ascii

# Grant kinds that require trust before their components may activate.
DANGEROUS_GRANT_KINDS: frozenset[str] = frozenset(
    {"shell_exec", "process_spawn", "permission_widen", "network"}
)

# The grant a plugin shipping a bin/ directory asks for (D53).
BIN_GRANT_DETAIL = "bin/ appended to PATH for shell commands"

# The grant a plugin shipping an OUTPUT STYLE asks for (D54). The style body is
# prompt text: it is injected into the system prompt of every model call of every
# turn, so the user has to consent to it like any other trust-gated grant (the
# style is bound to the plugin's content hash, so an edit re-revokes it).
STYLE_GRANT_KIND = "prompt_grant"
STYLE_GRANT_DETAIL = "output style text added to the system prompt"

# The grant of a REMOTE MCP server of an inline plugin (--plugin-dir): no install consent exists for it,
# so discovery keeps it out until the plugin is trusted (the same gate as a stdio server).
REMOTE_MCP_GRANT_KIND = "remote_mcp"

# Human-readable one-liners for the manifest (kept ASCII for cp1252 consoles).
_GRANT_BLURB: dict[str, str] = {
    "shell_exec": "runs shell commands",
    "process_spawn": "spawns a subprocess",
    "permission_widen": "widens tool permissions",
    "network": "sends hook data to a URL",
    STYLE_GRANT_KIND: "adds text to the system prompt",
    REMOTE_MCP_GRANT_KIND: "connects to a remote MCP server (inline plugins have no install consent)",
}


def _inline_remote_servers(plugin: Plugin) -> list[str]:
    """The remote MCP servers of an inline plugin: discovery holds them back until the plugin is trusted."""
    if plugin.origin != "inline":
        return []
    return [comp.name for comp in plugin.components
            if comp.kind == "mcp_server" and not any(g.kind == "process_spawn" for g in comp.grants)]

# Component-kind → plural label for the counts line.
_KIND_LABEL: dict[str, str] = {
    "skill": "Skills",
    "agent": "Agents",
    "command": "Commands",
    "hook": "Hooks",
    "mcp_server": "MCP",
    "lsp_server": "LSP",
    "output_style": "Output styles",
    "monitor": "Monitors",
    "theme": "Themes",
    "workflow": "Workflows",
}
_KIND_ORDER = tuple(_KIND_LABEL)

# An option title is plugin-controlled: printable_ascii can expand it about 6x,
# so the consent line is capped (the model allows a 200-char title).
MAX_OPTION_TITLE = 80


@dataclass(frozen=True)
class GrantSummary:
    kind: str
    count: int
    detail: str  # a representative detail (first seen) for the manifest line
    details: tuple[str, ...] = ()  # every distinct detail, in first-seen order


@dataclass(frozen=True)
class ConsentManifest:
    plugin_id: str
    name: str
    version: str
    ref: str | None
    locator: str | None
    component_counts: dict[str, int]
    dangerous_grants: list[GrantSummary] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    config_summary: str = ""
    config_options: tuple[str, ...] = ()  # "KEY (type, required, sensitive): title", never a value
    dependencies: tuple[str, ...] = ()
    # the agent whose persona the plugin takes over while it is on (settings.agent);
    # the consent that records it is given at install time, so the manifest must say it
    persona_agent: str = ""

    @property
    def has_dangerous(self) -> bool:
        return bool(self.dangerous_grants)


def plugin_has_dangerous_grants(plugin: Plugin) -> bool:
    """True if any component carries a trust-gated grant.

    The runtime decision is :attr:`ConsentManifest.has_dangerous` (the
    manifest the installer and the auto-update read); this helper answers the
    same question for a plugin alone and stays in step with it.
    """
    if plugin.has_bin:
        # D53: the plugin's bin/ goes on the shell PATH, so it is a shell grant.
        return True
    if any(comp.kind == "output_style" for comp in plugin.components):
        # D54: the style body is prompt text, injected into the system prompt of
        # every model call: it needs the user's consent like any other grant.
        return True
    if _inline_remote_servers(plugin):
        return True
    return any(
        g.kind in DANGEROUS_GRANT_KINDS
        for comp in plugin.components
        for g in comp.grants
    )


def build_consent_manifest(plugin: Plugin) -> ConsentManifest:
    """Summarize what installing/trusting ``plugin`` authorizes."""
    counts: "Counter[str]" = Counter(comp.kind for comp in plugin.components)
    grouped: "Counter[str]" = Counter()
    distinct: dict[str, list[str]] = {}
    for comp in plugin.components:
        for g in comp.grants:
            if g.kind not in DANGEROUS_GRANT_KINDS:
                continue
            grouped[g.kind] += 1
            seen = distinct.setdefault(g.kind, [])
            if g.detail and g.detail not in seen:
                seen.append(g.detail)
    if plugin.has_bin:
        # D53: a plugin that ships bin/ puts it on the shell PATH, so it asks for
        # the same shell_exec grant a hook would.
        grouped["shell_exec"] += 1
        seen = distinct.setdefault("shell_exec", [])
        if BIN_GRANT_DETAIL not in seen:
            seen.append(BIN_GRANT_DETAIL)
    if any(comp.kind == "output_style" for comp in plugin.components):
        # D54: the style body is prompt text, so it asks for a consent of its own.
        grouped[STYLE_GRANT_KIND] += 1
        seen = distinct.setdefault(STYLE_GRANT_KIND, [])
        if STYLE_GRANT_DETAIL not in seen:
            seen.append(STYLE_GRANT_DETAIL)
    remote = _inline_remote_servers(plugin)
    if remote:
        grouped[REMOTE_MCP_GRANT_KIND] += len(remote)
        distinct.setdefault(REMOTE_MCP_GRANT_KIND, []).extend(r for r in remote if r)
    dangerous = [
        GrantSummary(kind=k, count=grouped[k], detail=distinct[k][0] if distinct[k] else "", details=tuple(distinct[k]))
        # stable order: by kind name so the manifest is deterministic
        for k in sorted(grouped)
    ]
    schema = getattr(plugin, "user_config_schema", None) or {}
    deps = getattr(plugin, "dependencies", None) or []
    required = sum(1 for o in schema.values() if o.required)
    sensitive = sum(1 for o in schema.values() if o.sensitive)
    options = tuple(
        f"{k} ({o.type}{''.join(f', {n}' for n in ('required', 'sensitive', 'multiple') if getattr(o, n))}): "
        f"{o.title[:MAX_OPTION_TITLE]}"
        for k, o in schema.items()
    )
    ref = plugin.source.ref if plugin.source else None
    locator = plugin.source.locator if plugin.source else None
    settings = getattr(plugin, "settings", None)
    persona_agent = ""
    if isinstance(settings, dict):
        agent = settings.get("agent")
        if isinstance(agent, str) and agent.strip():
            persona_agent = agent
    return ConsentManifest(
        plugin_id=plugin.id,
        name=plugin.name,
        version=plugin.version,
        ref=ref,
        locator=locator,
        component_counts=dict(counts),
        dangerous_grants=dangerous,
        notes=list(plugin.import_errors),
        config_summary=f"{len(schema)} options ({required} required, {sensitive} sensitive)" if schema else "",
        config_options=options,
        dependencies=tuple(d.label() for d in deps),
        persona_agent=persona_agent,
    )


def render_consent_manifest(manifest: ConsentManifest) -> str:
    """Render the manifest as an ASCII block (matches the F34 design spec)."""
    # plugin-controlled text: printable ASCII only, so it cannot forge lines or repaint
    head = printable_ascii(manifest.plugin_id)
    if manifest.ref:
        head += f" @ {printable_ascii(manifest.ref)}"
    if manifest.locator:
        head += f"  ({printable_ascii(manifest.locator)})"
    lines = [f"Plugin: {head}"]

    parts = [
        f"{_KIND_LABEL.get(kind, kind)} {manifest.component_counts[kind]}"
        for kind in _KIND_ORDER
        if manifest.component_counts.get(kind)
    ]
    if parts:
        lines.append("  " + " . ".join(parts))
    if manifest.config_summary:
        lines.append(f"  Needs config: {printable_ascii(manifest.config_summary)}")
        lines.extend(f"     - {printable_ascii(o)}" for o in manifest.config_options)
    if manifest.dependencies:
        lines.append("  Depends on: " + ", ".join(printable_ascii(d) for d in manifest.dependencies))
    if manifest.persona_agent:
        # the persona takes over the agent's own voice while the plugin is on: the
        # consent that records it is given at install time, so it has to be said
        lines.append(
            f"  Sets the agent persona: {printable_ascii(manifest.persona_agent)} "
            "(replaces the agent's own persona while the plugin is on)"
        )
    if manifest.notes:
        lines.append("  Notes:")
        lines.extend(f"     - {printable_ascii(n)}" for n in manifest.notes)

    if manifest.dangerous_grants:
        lines.append("  ! Grants needing trust:")
        for g in manifest.dangerous_grants:
            blurb = _GRANT_BLURB.get(g.kind, g.kind)
            lines.append(f"     {g.kind:<16} x{g.count}  {blurb}")
            lines.extend(f"       - {printable_ascii(d)}" for d in g.details)  # every distinct one, never just the first
    else:
        lines.append("  (no trust-gated grants; safe to load)")
    return "\n".join(lines)
