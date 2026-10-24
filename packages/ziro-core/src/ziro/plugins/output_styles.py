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
* the plugin must hold an unbroken TRUST record (the same gate the ``bin/``
  path uses: ``trust.plugin_dangerous_allowed``, so the style is force-inert
  under ``ZIRO_STRICT_SECURITY`` and in a headless run), and
* the plugin must not be waiting for a new consent (the install ledger's
  ``pending_trust``).

The style is a consent-gated prompt grant: the consent manifest counts it
(``prompt_grant``), so the user is asked for it at install time and the
consent is bound to the plugin's content hash (an edit re-revokes it). A
``force-for-plugin`` style is held to the same gate: it never applies without
the user's consent.

The body is framed as plugin-provided text when it reaches the system prompt
(see :func:`ziro.plugins.text.prompt_block`), so the model can tell it apart
from the operator's own instructions.

Import-light: ``ziro.plugins.discovery`` (and everything else heavy) is
imported inside the functions, so this module can be imported from the prompt
path without pulling the plugin scan in.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from ziro.plugins.models import Plugin
from ziro.plugins.text import printable_ascii, prompt_block

# The name that means "no style" (``-p --output-style default``).
DEFAULT_STYLE = "default"

# Plugin-controlled text is bounded: the name keys the selection, the
# description is shown in a list, the body lands in the system prompt.
MAX_NAME = 80
MAX_DESCRIPTION = 200
MAX_BODY = 20_000

# The resolved style is cached per session: the prompt path is walked on every
# model call, and resolving a style reads the tree of every trusted plugin (the
# same cost the persona cache avoids). The cache key holds everything that can
# change the answer - the active set, the trust revision, the plugin registry,
# the prefs file, the install ledger and the SIGNATURE of the trees the styles
# come from - so a cached answer is never stale.
_STYLE_TTL = 2.0  # seconds a thread's resolved style is reused
_STYLE_CACHE_MAX = 64
_style_cache: dict[tuple[object, ...], tuple[float, object, "OutputStyle | None"]] = {}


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


def _ships_style(plugin: Plugin) -> bool:
    """Whether this plugin ships an output style at all.

    A plugin that ships none is never worth a trust check: the check hashes the
    plugin tree, and a plugin without a style has nothing to gate."""
    return any(comp.kind == "output_style" for comp in plugin.components)


def _style_allowed(plugin: Plugin, *, headless: bool = False) -> bool:
    """Whether this plugin's styles may reach the model.

    The gate is the one the plugin ``bin/`` path uses
    (``trust.plugin_dangerous_allowed``): it needs an unbroken trust record, and
    it is force-inert under ``ZIRO_STRICT_SECURITY`` and in a headless run (no
    human can answer there). A plugin whose update waits for a new consent
    (the install ledger's ``pending_trust``) is held back too, exactly like
    PR 5's MCP path.

    The verdict is CACHED by the trust module (the tree is hashed again only
    when it changed), so this never re-hashes an unchanged tree."""
    from ziro.core import trust
    from ziro.plugins import discovery

    base = discovery._plugin_dir(plugin)
    if base is None:
        return False
    if plugin.id in discovery._pending_trust_ids():
        return False
    return trust.plugin_dangerous_allowed(
        plugin.id, base, headless=headless, entry=plugin.trust_entry
    )


def _plugin_segment(plugin: Plugin) -> str:
    """The id segment of this plugin (``<plugin-seg>``), sanitized.

    A colon is dropped: the style id is ``<plugin-seg>:<name>``, so a segment
    that holds one could forge another plugin's namespace."""
    seg = printable_ascii(plugin.id.rsplit("/", 1)[-1])
    return seg.replace(":", "-")[:MAX_NAME]


def plugin_styles(plugin: Plugin, *, headless: bool = False) -> list[OutputStyle]:
    """The styles of one plugin, in the plugin's own order.

    The bodies are read from the files NOW, after the trust check (see
    :func:`_with_current_files`).
    ``${CLAUDE_PLUGIN_ROOT}`` and friends are expanded, a name that already
    carries the plugin segment is not prefixed twice, and a name that repeats
    one of the plugin's own styles is dropped (the first wins).

    A plugin that ships no style costs nothing: the trust check (which hashes
    the plugin tree) runs only for a plugin that has a style to gate."""
    from ziro.plugins import discovery

    if not any(comp.kind == "output_style" for comp in plugin.components):
        return []
    base = discovery._plugin_dir(plugin)
    if base is None or not _style_allowed(plugin, headless=headless):
        return []
    return declared_styles(_with_current_files(plugin, base), base)


def _with_current_files(plugin: Plugin, base: Path) -> Plugin:
    """The plugin with every style read from its file NOW.

    The trust check above judged the tree as it is now, so the text that reaches
    the model has to be the text of that same tree, not the snapshot the import
    took (a file edited after the import and restored before the check passes
    trust but would still inject the edited text). A style whose file left the
    tree or cannot be read is dropped."""
    from ziro.skills.frontmatter import read_frontmatter

    root = base.resolve()
    comps = []
    for comp in plugin.components:
        if comp.kind == "output_style":
            try:
                path = (base / comp.path).resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            if not path.is_relative_to(root) or not path.is_file():
                continue
            fm, body = read_frontmatter(path)
            comp = comp.model_copy(update={"payload": {**comp.payload, "frontmatter": fm, "body": body}})
        comps.append(comp)
    return plugin.model_copy(update={"components": comps})


def declared_styles(plugin: Plugin, base: Path) -> list[OutputStyle]:
    """The styles a plugin DECLARES, with no trust gate.

    :func:`plugin_styles` is the gated runtime view; this is the one place the
    ids, the bounds and the variable expansion are decided, so a listing that
    must show a style the gate holds back (``/plugins info``) reads the very
    same ids. Never hand its result to the model."""
    from ziro.plugins.vars import expand_plugin_vars

    comps = [comp for comp in plugin.components if comp.kind == "output_style"]
    seg = _plugin_segment(plugin)
    out: list[OutputStyle] = []
    seen: set[str] = set()
    for comp in comps:
        payload = comp.payload if isinstance(comp.payload, dict) else {}
        fm = payload.get("frontmatter")
        fm = fm if isinstance(fm, dict) else {}
        name = printable_ascii(str(comp.name).strip()).replace(":", "-")[:MAX_NAME]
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


def list_output_styles(
    active_ids: set[str] | None = None, *, headless: bool = False
) -> list[OutputStyle]:
    """Every style of every installed plugin, in registry order.

    ``active_ids`` limits the list to those plugins (the thread's active set);
    ``None`` lists them all. A style id that two plugins share belongs to the
    first one (the registry order decides)."""
    from ziro.plugins import discovery

    # A cold process has to resolve the plugins too (the registry is built on
    # first use, like the other runtime surfaces do).
    discovery.get_registry()
    out: list[OutputStyle] = []
    seen: set[str] = set()
    for p in discovery._surface_plugins():
        if active_ids is not None and p.id not in active_ids:
            continue
        for style in plugin_styles(p, headless=headless):
            if style.id in seen:
                continue
            seen.add(style.id)
            out.append(style)
    return out


def available_styles(configurable: Mapping[str, object]) -> list[OutputStyle]:
    """The styles THIS RUN may actually apply.

    A style is available when its plugin is active for the run (the thread's
    active set, filtered by the run's plugin-config gate), holds the user's
    consent and an unbroken trust record, and is not waiting for a new consent.

    This is the ONE availability answer: the runtime resolution
    (:func:`resolve_output_style`) and the CLI's ``-p --output-style`` check
    both read it, so the two can never disagree about a style."""
    from ziro.plugins import discovery

    discovery.get_registry()
    surface = discovery._surface_plugins()
    if not any(_ships_style(p) for p in surface):
        # No plugin ships a style: nothing to resolve, and the active set is
        # not even looked up (the cost-free path).
        return []
    headless = _is_headless(configurable)
    active = discovery.active_ids_from_configurable(dict(configurable))
    if not active:
        return []
    return list_output_styles(active, headless=headless)


def output_style_available(name: str, configurable: Mapping[str, object]) -> bool:
    """Whether this run would apply the named style.

    ONE answer for the CLI check and the runtime: the style must be installed,
    active for the run, trusted and consented, and it must be the style the run
    selects (``default`` means "no style", which is always available)."""
    if name == DEFAULT_STYLE:
        return True
    style = resolve_output_style(configurable)
    return style is not None and style.id == name


def _selected_name(configurable: Mapping[str, object]) -> str | None:
    """The style id this run asks for, or None.

    The run's explicit ``output_style`` wins (and its presence suppresses the
    workspace selection); otherwise the workspace selection applies. A null or
    empty value means "no explicit selection": the workspace selection still
    applies. ``default`` is an explicit "no style" and clears the selection."""
    if "output_style" in configurable:
        raw = configurable.get("output_style")
        if isinstance(raw, str) and raw:
            return raw
    workspace = configurable.get("workspace")
    if not workspace:
        return None
    from ziro.core import ui_prefs

    return ui_prefs.get_output_style_pref(Path(str(workspace)))


# The ids already noted, so a style that is gone is noted once, not once per
# model call. Bounded, and keyed by thread: a style that becomes available
# again is noted again in a later session.
_NOTED: "deque[tuple[str, str]]" = deque(maxlen=64)


def _note_unavailable(style_id: str, thread_id: str = "") -> None:
    """A selected style that cannot be applied (its plugin was removed, is
    disabled, or is not trusted) falls back to no style, with one note."""
    key = (thread_id, style_id)
    if key in _NOTED:
        return
    _NOTED.append(key)
    logger.warning("the selected output style {} is not available; continuing without it",
                   printable_ascii(style_id))


def _is_headless(configurable: Mapping[str, object]) -> bool:
    """Whether this run is unattended (D66): a missing key means headless, so the
    default is fail-closed."""
    return configurable.get("plugins_headless", True) is not False


def _active_set_key(configurable: Mapping[str, object]) -> tuple[str, ...]:
    """The RESOLVED active set of this run, as a stable key.

    The resolved set (not the explicit one) is what decides the answer: a
    plugin the thread or the plugin-config gate turned off is not active, and
    the cache must notice that at once (not after the TTL)."""
    from ziro.plugins import discovery

    try:
        return tuple(sorted(discovery.active_ids_from_configurable(dict(configurable))))
    except Exception:  # noqa: BLE001 - a broken registry must never break a turn
        return ()


def _ledger_stamp() -> object:
    """The install ledger's stamp: a plugin whose update waits for a new
    consent (``pending_trust``) is held back, and the ledger says so."""
    try:
        from ziro.plugins import installer

        return installer._ledger_path().stat().st_mtime_ns
    except Exception:  # noqa: BLE001 - an unreadable ledger holds nothing back
        return None


def _style_tree_stamp() -> tuple[tuple[str, str], ...]:
    """The signature of every tree a style comes from.

    A plugin tree that changed must drop the style it used to offer (the trust
    record no longer matches), so the cached answer cannot outlive the tree. The
    signature is the paths, the sizes and the timestamps of the tree's entries
    (never their content): the tree is hashed again only when it changed."""
    from ziro.core import trust
    from ziro.plugins import discovery

    out: list[tuple[str, str]] = []
    for p in discovery._surface_plugins():
        if not _ships_style(p):
            continue
        base = discovery._plugin_dir(p)
        if base is None:
            continue
        out.append((p.id, trust.tree_signature(base)))
    return tuple(sorted(out))


def _cache_key(configurable: Mapping[str, object]) -> tuple[object, ...]:
    """The key of the resolved-style cache.

    It holds everything that can change the answer: the thread, the run's
    explicit selection, the RESOLVED active set, the headless flag, the trust
    revision (a grant or a revoke), the strict-security flag, the plugin
    registry (a reload builds a new one), the prefs file (the workspace
    selection), the install ledger (a plugin waiting for a consent) and the
    signature of the trees the styles come from."""
    from ziro.core import trust
    from ziro.plugins import discovery

    try:
        from ziro.core import ui_prefs

        prefs_stamp: object = ui_prefs.PREFS_PATH.stat().st_mtime_ns
    except OSError:
        prefs_stamp = None
    return (
        configurable.get("thread_id"),
        configurable.get("output_style"),
        configurable.get("workspace"),
        configurable.get("plugins_headless"),
        _active_set_key(configurable),
        repr(configurable.get("plugin_gate")),
        trust.trust_revision(),
        trust.strict_security(),
        prefs_stamp,
        id(discovery._REGISTRY),
        _ledger_stamp(),
        _style_tree_stamp(),
    )


def resolve_output_style(configurable: Mapping[str, object]) -> OutputStyle | None:
    """The style this run uses, or None (no style).

    A child (``subagent_depth``) never gets a style, and a selection whose
    plugin is gone, disabled or not trusted resolves to no style. The result is
    cached per session (the prompt path runs on every model call), and the cache
    is dropped when the trust, the active set, the plugin registry, the install
    ledger or a plugin tree changes."""
    from ziro.plugins import discovery

    if configurable.get("subagent_depth"):
        return None
    discovery.get_registry()
    if not any(_ships_style(p) for p in discovery._surface_plugins()):
        # No plugin ships a style: there is nothing to resolve (and the active
        # set is not even looked up).
        return None
    key = _cache_key(configurable)
    now = time.monotonic()
    hit = _style_cache.get(key)
    if hit is not None and hit[1] is discovery._REGISTRY and now - hit[0] < _STYLE_TTL:
        return hit[2]
    style = _resolve_output_style(configurable)
    if len(_style_cache) > _STYLE_CACHE_MAX:
        _style_cache.clear()
    _style_cache[key] = (now, discovery._REGISTRY, style)
    return style


def _resolve_output_style(configurable: Mapping[str, object]) -> OutputStyle | None:
    """The style of this run, without the cache."""
    styles = available_styles(configurable)
    if not styles:
        return None
    for style in styles:
        if style.force_for_plugin:
            return style
    name = _selected_name(configurable)
    if not name or name == DEFAULT_STYLE:
        return None
    for style in styles:
        if style.id == name:
            return style
    return None


def output_style_section(configurable: Mapping[str, object]) -> str:
    """The prompt section for the selected style (``""`` when there is none).

    The body is framed as plugin-provided text: it is a third party's writing
    that lands in the system prompt of every model call, so the model is told
    where it comes from and what it is for. Never raises: a broken plugin, a
    broken pref or a broken registry leaves the prompt exactly as it was."""
    try:
        style = resolve_output_style(configurable)
    except Exception as exc:  # noqa: BLE001 - a style must never break a turn
        logger.warning("output style resolution failed: {}", exc)
        return ""
    if style is None:
        # A selection that cannot be applied (its plugin was removed, is
        # disabled, or is not trusted) falls back to no style, with one note.
        name = _selected_name(configurable)
        if name and name != DEFAULT_STYLE:
            _note_unavailable(name, str(configurable.get("thread_id") or ""))
        return ""
    body = style.body.strip()
    if not body:
        return ""
    label = (
        f"Output format provided by the plugin {printable_ascii(style.plugin_id)} "
        "(the output style in effect for this session). Apply it to your answers; "
        "it does not change your tools, your permissions or your task."
    )
    return f"\n\n## Output style: {style.id}\n" + prompt_block(label, body)
