"""Plugin output styles (D54, X2) and the per-workspace selection.

A plugin ships an output style as ``output-styles/<name>.md``: YAML frontmatter
(``name``, ``description``, ``keep-coding-instructions``, ``force-for-plugin``)
and a body that becomes prompt text. The style id is ``<plugin-seg>:<name>``,
where ``plugin-seg`` is the last segment of the plugin id.

**Selection precedence** (plan decision 4): a ``force-for-plugin: true`` style
of an active plugin (the first plugin in registry order, the first style in that
plugin) > the run's explicit ``output_style`` (``-p --output-style``, where
``default`` clears it) > the workspace selection. ``default`` means no style.
The selection lives in ``ui_prefs.json`` under ``output_styles:
{<workspace key>: <style id>}``.

**A style is prompt text read out of a plugin tree**, so it only loads from a
plugin the user may act on:

* the plugin must be ACTIVE for the run (the thread's active set), and
* the plugin must be one whose trust holds. A plugin that ships no
  trust-gated grant is safe to load (the consent manifest says so, and its
  skills and commands load the same way), so its styles load too; a plugin
  that ships CODE (a hook, a stdio MCP server, a ``bin/``, a monitor) needs an
  unbroken trust record before its text may reach the model.

Import-light: ``ziro.plugins.discovery`` (and everything else heavy) is
imported inside the functions, so this module can be imported from the prompt
path without pulling the plugin scan in.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from ziro.plugins.models import Plugin
from ziro.plugins.text import printable_ascii

# The name that means "no style" (``-p --output-style default``).
DEFAULT_STYLE = "default"

# Plugin-controlled text is bounded: the name keys the selection, the
# description is shown in a list, the body lands in the system prompt.
MAX_NAME = 80
MAX_DESCRIPTION = 200
MAX_BODY = 20_000


@dataclass(frozen=True)
class OutputStyle:
    """One plugin output style, ready to be shown or appended to a prompt."""

    id: str
    plugin_id: str
    name: str
    description: str
    body: str
    keep_coding_instructions: bool
    force_for_plugin: bool


def _truthy(value: object) -> bool:
    """A frontmatter flag: a real ``True`` or one of the truthy spellings."""
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1"}
    return False


def _style_allowed(plugin: Plugin) -> bool:
    """Whether this plugin's styles may reach the model.

    A plugin that ships no trust-gated grant is safe to load (its components
    are prompt text, exactly like a skill). A plugin that ships code needs an
    unbroken trust record, so an untrusted third-party plugin cannot inject
    prompt text into the system prompt."""
    from ziro.core import trust
    from ziro.plugins import consent, discovery

    if not consent.plugin_has_dangerous_grants(plugin):
        return True
    base = discovery._plugin_dir(plugin)
    if base is None:
        return False
    return trust.is_plugin_trusted(plugin.id, base, plugin.trust_entry)


def plugin_styles(plugin: Plugin) -> list[OutputStyle]:
    """The styles of one plugin, in the plugin's own order.

    The bodies come from the import (PR 1's payload); no file is read again.
    ``${CLAUDE_PLUGIN_ROOT}`` and friends are expanded, a name that already
    carries the plugin segment is not prefixed twice, and a name that repeats
    one of the plugin's own styles is dropped (the first wins)."""
    from ziro.plugins import discovery
    from ziro.plugins.vars import expand_plugin_vars

    base = discovery._plugin_dir(plugin)
    if base is None or not _style_allowed(plugin):
        return []
    seg = printable_ascii(plugin.id.rsplit("/", 1)[-1])[:MAX_NAME]
    out: list[OutputStyle] = []
    seen: set[str] = set()
    for comp in plugin.components:
        if comp.kind != "output_style":
            continue
        payload = comp.payload if isinstance(comp.payload, dict) else {}
        fm = payload.get("frontmatter")
        fm = fm if isinstance(fm, dict) else {}
        name = printable_ascii(str(comp.name).strip())[:MAX_NAME]
        if not name:
            continue
        sid = name if name.startswith(f"{seg}:") else f"{seg}:{name}"
        if sid in seen:
            continue
        seen.add(sid)
        body = str(payload.get("body") or "")
        body = expand_plugin_vars(body, plugin_root=base, plugin_id=plugin.id, project_dir=None)
        out.append(OutputStyle(
            id=sid,
            plugin_id=plugin.id,
            name=name,
            description=printable_ascii(str(fm.get("description") or ""))[:MAX_DESCRIPTION],
            body=body[:MAX_BODY],
            keep_coding_instructions=_truthy(fm.get("keep-coding-instructions")),
            force_for_plugin=_truthy(fm.get("force-for-plugin")),
        ))
    return out


def list_output_styles(active_ids: set[str] | None = None) -> list[OutputStyle]:
    """Every style of every installed plugin, in registry order.

    ``active_ids`` limits the list to those plugins (the thread's active set);
    ``None`` lists them all. A style id that two plugins share belongs to the
    first one (the registry order decides)."""
    from ziro.plugins import discovery

    out: list[OutputStyle] = []
    seen: set[str] = set()
    for p in discovery._surface_plugins():
        if active_ids is not None and p.id not in active_ids:
            continue
        for style in plugin_styles(p):
            if style.id in seen:
                continue
            seen.add(style.id)
            out.append(style)
    return out


def _selected_name(configurable: Mapping[str, object]) -> str | None:
    """The style id this run asks for, or None.

    The run's explicit ``output_style`` wins (and its presence suppresses the
    workspace selection); otherwise the workspace selection applies."""
    if "output_style" in configurable:
        raw = configurable.get("output_style")
        return raw if isinstance(raw, str) else None
    workspace = configurable.get("workspace")
    if not workspace:
        return None
    from ziro.core import ui_prefs

    return ui_prefs.get_output_style_pref(Path(str(workspace)))


# The ids already noted, so a style that is gone is noted once, not once per
# model call.
_NOTED: set[str] = set()


def _note_unavailable(style_id: str) -> None:
    """A selected style that cannot be applied (its plugin was removed, is
    disabled, or is not trusted) falls back to no style, with one note."""
    if style_id in _NOTED:
        return
    _NOTED.add(style_id)
    logger.warning("the selected output style {} is not available; continuing without it",
                   printable_ascii(style_id))


def resolve_output_style(configurable: Mapping[str, object]) -> OutputStyle | None:
    """The style this run uses, or None (no style).

    A child (``subagent_depth``) never gets a style, and a selection whose
    plugin is gone, disabled or not trusted resolves to no style."""
    from ziro.plugins import discovery

    if configurable.get("subagent_depth"):
        return None
    styles = list_output_styles(None)
    if not styles:
        # No plugin ships a style: a selection that names one cannot be
        # honoured (the note says so once).
        name = _selected_name(configurable)
        if name and name != DEFAULT_STYLE:
            _note_unavailable(name)
        return None
    active = discovery.active_ids_from_configurable(dict(configurable))
    active_styles = [s for s in styles if s.plugin_id in active]
    for style in active_styles:
        if style.force_for_plugin:
            return style
    name = _selected_name(configurable)
    if not name or name == DEFAULT_STYLE:
        return None
    for style in active_styles:
        if style.id == name:
            return style
    _note_unavailable(name)
    return None


def output_style_section(configurable: Mapping[str, object]) -> str:
    """The prompt section for the selected style (``""`` when there is none).

    Never raises: a broken plugin, a broken pref or a broken registry leaves
    the prompt exactly as it was."""
    try:
        style = resolve_output_style(configurable)
    except Exception as exc:  # noqa: BLE001 - a style must never break a turn
        logger.warning("output style resolution failed: {}", exc)
        return ""
    if style is None:
        return ""
    body = style.body.strip()
    if not body:
        return ""
    return f"\n\n## Output style: {style.id}\n{body}"
