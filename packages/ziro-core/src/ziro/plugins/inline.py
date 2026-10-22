"""Session-only "inline" plugins (``--plugin-dir`` / ``ZIRO_PLUGIN_DIRS``, D23, D60, D64).

An entry is a plugin directory or a ``.zip``; it loads for the session as
``inline/<8 hex of its resolved path>/<name>`` (the source is part of the id; the last segment stays the name every namespace uses, so two sources that
declare the same manifest name never share user config, keyring secrets, data dir or trust; the
disable flag stays ``<name>@inline``) and replaces an installed plugin with the same manifest name.
It writes no installed, enabled or trust ledger, and nothing here trusts anything:

* An inline plugin is NOT trusted by being named. It has a different id from any
  installed plugin, so no trust record carries over; every code-running part is
  gated by ``trust.plugin_dangerous_allowed("inline/<hex>/<name>", <dir>)`` (content
  hash, off under ``ZIRO_STRICT_SECURITY`` and in headless runs) like any other
  plugin, and ``/plugins trust inline/<hex>/<name>`` is how a user grants it (D65). The hash skips a
  root ``node_modules``, ``.mcpb-cache`` and ``.git`` because an installed tree is staged and
  stripped; an inline tree is loaded in place, so one that holds unhashed code there is never
  trusted (``trust.unhashed_root_content``).
* A ``.zip`` is UNTRUSTED input. It is extracted only through the PR 6 bundle
  machinery (:func:`ziro.plugins.bundles.ensure_extracted`), which uses PR 5's
  :func:`ziro.plugins.fetchers.safe_extract` (traversal, absolute names, links,
  devices, bombs and caps, a corrupt archive is a ``FetchError``) into a
  Ziro-owned cache dir (a state dir, created for it, plus a lock and a record in
  ``bundle-records.json``), binds the tree to the sha256 of the zip through a record
  OUTSIDE the tree, verifies the tree against the archive before every use and
  rebuilds it on a mismatch. The cache is never the user's cwd.
* The env list is bounded, and every entry is resolved and checked. A bad entry
  is logged and skipped; nothing here raises out of discovery.

Import-light (stdlib, loguru, ``ziro.plugins.*``); the heavy modules load inside
the functions that need them. It logs through loguru and never prints.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:  # pragma: no cover - only the types
    from ziro.plugins.models import Plugin

INLINE_MARKET = "inline"
# Marketplace names no marketplace may take: `<market>/<plugin>` under them is the id of a session
# (`inline`) or skills-dir plugin, so an installed plugin must never be able to hold such an id.
SYNTHETIC_MARKETS = frozenset({INLINE_MARKET, "skills-dir"})
ENV_VAR = "ZIRO_PLUGIN_DIRS"

# The most entries one session loads, and the longest entry that is looked at.
MAX_INLINE_PATHS = 16
MAX_PATH_CHARS = 4096
MAX_NAME_CHARS = 100
# A zip extraction nobody has loaded for this long is swept (a loaded one is touched on every use).
STALE_EXTRACTION_SECONDS = 14 * 24 * 3600

_BAD_NAME = re.compile(r"[\s/\\:@]")


class InlinePluginError(ValueError):
    """An inline entry cannot be loaded. The message is safe to show."""


def _show(value: object) -> str:
    """A path or message as a log fragment: ASCII only, no control characters, bounded."""
    return printable_ascii(str(value))[:300]


def plugin_dirs_from_env(environ: Mapping[str, str] | None = None) -> list[Path]:
    """The ``ZIRO_PLUGIN_DIRS`` entries (split on ``os.pathsep``, stripped, empties dropped, ``~`` expanded).

    At most ``MAX_INLINE_PATHS`` are kept; an entry that is too long, holds a NUL byte or is
    RELATIVE is skipped with a log line: a relative entry would resolve against the directory
    ziro happens to start in, and a repository must never load as a plugin without a decision.
    The remaining entries are NOT checked further here."""
    env = os.environ if environ is None else environ
    out: list[Path] = []
    for part in env.get(ENV_VAR, "").split(os.pathsep):
        part = part.strip()
        if not part:
            continue
        if len(out) >= MAX_INLINE_PATHS:
            logger.warning("{} holds more than {} entries; the rest are ignored", ENV_VAR, MAX_INLINE_PATHS)
            break
        if len(part) > MAX_PATH_CHARS or "\0" in part:
            logger.warning("{}: an entry is too long or holds a NUL byte and is skipped", ENV_VAR)
            continue
        try:
            entry = Path(part).expanduser()
        except (RuntimeError, ValueError):
            logger.warning("{}: {} cannot be expanded and is skipped", ENV_VAR, _show(part))
            continue
        if not entry.is_absolute():
            logger.warning("{}: {} is a relative path and is skipped; use an absolute path or ~/...", ENV_VAR, _show(part))
            continue
        out.append(entry)
    return out


def _looks_like_plugin(d: Path) -> bool:
    from ziro.plugins.discovery import _looks_like_plugin as looks

    return looks(d)


def _plugin_root(tree: Path, label: str) -> Path:
    """The plugin inside an extracted tree: the tree itself, else its one non-dot,
    non-link subdirectory, else an error naming ``label`` (the zip the user passed)."""
    if _looks_like_plugin(tree):
        return tree
    try:
        subs = [c for c in sorted(tree.iterdir())
                if c.is_dir() and not c.is_symlink() and not c.name.startswith(".")]
    except OSError as exc:
        raise InlinePluginError(f"{_show(label)}: {_show(exc)}") from exc
    if len(subs) == 1 and _looks_like_plugin(subs[0]):
        return subs[0]
    raise InlinePluginError(f"{_show(label)}: no plugin found in the archive")


def extract_plugin_zip(zip_path: Path, *, cache_root: Path | None = None) -> Path:
    """Extract an inline ``.zip`` once per content and return the plugin root inside.

    The tree lands in ``<USER_ROOT>/plugins/.inline/<stem>-<sha256[:12]>/`` (the
    leading dot keeps the native-root scan from listing it) through
    :func:`ziro.plugins.bundles.ensure_extracted`: the tree is bound to the zip's
    sha256 by a record outside the tree, checked against the archive on every
    call and rebuilt when it does not match; an edited zip is a new tree (and the
    superseded one is removed). Any failure is an ``InlinePluginError``."""
    from ziro.core.paths import resolve_user_root
    from ziro.plugins import bundles

    # Not resolved: ensure_extracted refuses a cache dir that is (or sits behind) a link.
    base = cache_root if cache_root is not None else resolve_user_root() / "plugins" / ".inline"
    try:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        tree, error = bundles.ensure_extracted(base, zip_path)
    except (OSError, RuntimeError, ValueError) as exc:
        raise InlinePluginError(f"{_show(zip_path.name)}: {_show(exc)}") from exc
    if tree is None:
        raise InlinePluginError(f"{_show(zip_path.name)}: {_show(error)}")
    try:
        root = _plugin_root(tree, zip_path.name)
    except InlinePluginError:
        bundles.remove_extraction(tree)  # a zip without a plugin leaves nothing behind
        raise
    _sweep_stale(base, keep=tree)
    return root


def _sweep_stale(base: Path, *, keep: Path) -> None:
    """Stamp the extraction in use and remove the ones nobody loaded for ``STALE_EXTRACTION_SECONDS``
    (a zip path that changes per run would leave a tree behind forever; its record goes with the tree).
    The stamp is a file NEXT TO the tree, so it never changes the tree's trust signature."""
    from ziro.plugins import bundles

    now = time.time()
    try:
        keep.with_name(keep.name + ".used").touch()
        for entry in os.scandir(base):
            if entry.name.endswith(".used"):
                if not (base / entry.name.removesuffix(".used")).is_dir():
                    Path(entry.path).unlink(missing_ok=True)
            elif entry.path != str(keep) and entry.is_dir(follow_symlinks=False) and bundles._TREE_NAME_RE.match(entry.name):
                stamp = Path(entry.path + ".used")
                last = (stamp if stamp.exists() else Path(entry.path)).stat().st_mtime
                if now - last > STALE_EXTRACTION_SECONDS:
                    bundles.remove_extraction(Path(entry.path))
                    stamp.unlink(missing_ok=True)
    except OSError:
        logger.debug("the inline extraction cache could not be swept")


def _is_whole_machine(path: Path) -> bool:
    """The filesystem root, the home dir and Ziro's and Claude Code's own config dirs are never a
    plugin (their ``bin``, ``skills`` or ``agents`` entry would make the whole tree "plugin content")."""
    from ziro.core.paths import resolve_user_root
    from ziro.plugins.cc_settings import user_settings_dir

    try:
        return path == Path(path.anchor) or path in {
            Path.home().resolve(), resolve_user_root().resolve(), user_settings_dir().resolve()}
    except (OSError, RuntimeError, ValueError):
        return False


def _resolve_entry(path: Path) -> Path:
    try:
        return path.expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise InlinePluginError(f"{_show(path)}: does not exist or cannot be resolved") from None


def materialize_plugin_path(path: Path, *, cache_root: Path | None = None) -> Path:
    """The plugin directory an entry names: a directory that looks like a plugin
    (returned resolved), or the root of an extracted ``.zip`` (suffix matched
    case-insensitively). Anything else is an ``InlinePluginError``."""
    resolved = _resolve_entry(path)
    if resolved.is_dir():
        if _is_whole_machine(resolved) or not _looks_like_plugin(resolved):
            raise InlinePluginError(f"{_show(path)}: not a plugin directory or .zip")
        return resolved
    if resolved.is_file() and resolved.suffix.lower() == ".zip":
        return extract_plugin_zip(resolved, cache_root=cache_root)
    raise InlinePluginError(f"{_show(path)}: not a plugin directory or .zip")


def disabled_inline_names(*, project_dir: Path | None, enabled_state: Mapping[str, bool]) -> set[str]:
    """The inline plugin names switched off: ``"<name>@inline": false`` in the CC
    ``enabledPlugins`` (PR 4 merges user, project and local; an untrusted project may
    only switch a plugin OFF), and ``<name>@inline`` ``false`` in Ziro's own state. Raises ``ValueError`` when a settings file exists but cannot be read, so a
    disable flag in a broken file is never taken for "enabled"."""
    from ziro.plugins.cc_settings import load_cc_settings

    suffix = f"@{INLINE_MARKET}"
    off = {key.removesuffix(suffix)
           for key, value in load_cc_settings(project_dir, raise_unreadable=True).enabled_plugins.items()
           if value is False and key.endswith(suffix)}
    for key, value in enabled_state.items():
        if value is not False:
            continue
        if key.endswith(suffix):
            off.add(key.removesuffix(suffix))
    return off


def name_problem(name: str) -> str | None:
    """Why a plugin name cannot become the inline id ``inline/<name>`` (None: it can).

    The id is a path component of state and data dirs and a key of the trust store,
    so a name that could escape the namespace (a separator, ``..``), forge another
    key (``@``, ``:``) or hide in a log (control and bidi characters) is refused."""
    if not name or not name.strip():
        return "the name is empty"
    if name in {".", ".."} or _BAD_NAME.search(name):
        return "the name holds a space, a separator, '@' or ':'"
    if len(name) > MAX_NAME_CHARS:
        return "the name is too long"
    if any(unicodedata.category(ch).startswith("C") for ch in name):
        return "the name holds a control or format character"
    from ziro.plugins.installer import segment_error  # the installer's own one-path-segment rule

    return segment_error(name) or None


def inline_id(name: str, root: Path) -> str:
    """``inline/<8 hex of the resolved plugin root>/<name>``: the id is the key of the user config, the
    keyring entries, the data dir and the trust record, so two sources that declare one manifest name
    must not share it. The root of a directory is the directory; the root of a zip is its extraction,
    named after the zip's sha256, so a rebuilt zip is a new identity (and asks for a new consent)."""
    return f"{INLINE_MARKET}/{hashlib.sha256(str(root).encode()).hexdigest()[:8]}/{name}"


def _zip_name_hint(entry: Path, root: Path) -> str | None:
    """The zip's stem for a manifest-less plugin that sits at the top of its extraction
    (the tree is named ``<stem>-<12 hex>``, which must not become the plugin name)."""
    if entry.suffix.lower() != ".zip":
        return None
    return entry.stem if re.fullmatch(re.escape(entry.stem) + r"-[0-9a-f]{12}", root.name) else None


def load_inline_plugins(
    paths: Sequence[Path],
    *,
    project_dir: Path | None,
    enabled_state: Mapping[str, bool],
    cache_root: Path | None = None,
    read_state: bool = False,
) -> list[Plugin]:
    """The inline plugins for ``paths``, as ``inline/<name>`` with ``origin="inline"``.

    Never raises and never writes a state file: a bad entry is logged and skipped,
    a disabled name is skipped, a name given twice keeps the first. When the disable
    flags cannot be read (a settings file or, with ``read_state``, ``plugins_state.json`` that exists
    but is unreadable or malformed), NOTHING is loaded (fail closed) and the reason is logged once."""
    from ziro.core import trust
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.discovery import load_enabled_state
    from ziro.plugins.models import PluginSource

    entries = list(paths)
    if not entries:
        return []
    if len(entries) > MAX_INLINE_PATHS:
        logger.warning("--plugin-dir: more than {} entries; the rest are ignored", MAX_INLINE_PATHS)
        entries = entries[:MAX_INLINE_PATHS]
    try:
        state = load_enabled_state(strict=True) if read_state else enabled_state
        disabled = disabled_inline_names(project_dir=project_dir, enabled_state=state)
    except Exception as exc:  # noqa: BLE001 - unreadable disable flags: load nothing rather than ignore a flag
        logger.warning("--plugin-dir plugins are not loaded: the disable flags could not be read ({})", _show(exc))
        return []

    out: list[Plugin] = []
    first_dir: dict[str, Path] = {}
    for path in entries:
        try:
            root = materialize_plugin_path(path, cache_root=cache_root)
            hint = _zip_name_hint(_resolve_entry(path), root)  # the tree is named after the RESOLVED archive
            plugin = import_claude_code(
                root, source=PluginSource(kind="local", locator=str(root)),
                scope="user", origin="inline", name_hint=hint)
            name = plugin.name
            problem = name_problem(name)
            if problem is not None:
                logger.warning("--plugin-dir {}: {}; it is skipped", _show(path), problem)
                continue
            if name in disabled:
                logger.info("--plugin-dir {}@inline is disabled by settings", _show(name))
                continue
            if name in first_dir:
                logger.warning("--plugin-dir {}@inline is given twice; keeping {}", _show(name), _show(first_dir[name]))
                continue
            unhashed = trust.unhashed_root_content(plugin.id, root)
            if unhashed:
                plugin.import_errors.append(
                    f"never trusted: {', '.join(unhashed)} at the plugin root would run code the trust hash does not "
                    "cover (a --plugin-dir tree is loaded in place); remove it or install the plugin")
            first_dir[name] = root
            out.append(plugin)
        except Exception as exc:  # noqa: BLE001 - one bad entry never sinks discovery
            logger.warning("--plugin-dir {}: {}", _show(path), _show(exc))
    return out


def fold_inline(seen: dict[str, Plugin], inline_dirs: Sequence[Path] | None, enabled_state: Mapping[str, bool],
                *, read_state: bool = False) -> None:
    """Add the inline plugins to the discovered ``seen`` map (``id`` -> plugin).

    ``inline_dirs`` None reads ``ZIRO_PLUGIN_DIRS``. An inline plugin removes every plugin with the same
    manifest name from the session (logged; the components are shadowed, nothing is changed on disk) and
    runs as ``inline/<hex>/<name>``, an id of its own that is bound to its source, so it never reads or writes the user config, secrets,
    data dir, trust record or enabled flag of the plugin it shadows. If ANY plugin already holds that id
    (a marketplace named ``inline`` added before the name was reserved) the inline plugin is skipped: an
    installed id is never taken over. Without entries this is a no-op that costs one env read."""
    dirs = plugin_dirs_from_env() if inline_dirs is None else list(inline_dirs)
    if not dirs:
        return
    from ziro.plugins.cc_settings import default_project_dir

    for ip in load_inline_plugins(dirs, project_dir=default_project_dir(), enabled_state=enabled_state,
                                  read_state=read_state):
        if ip.id in seen:
            logger.warning("--plugin-dir {}@inline is skipped: {} is an installed plugin and keeps its own id, "
                           "config and secrets", _show(ip.name), _show(ip.id))
            continue
        for pid in [pid for pid, p in seen.items() if p.name == ip.name]:
            del seen[pid]
            logger.info("--plugin-dir {}@inline replaces installed plugin {} for this session", _show(ip.name), _show(pid))
        seen[ip.id] = ip
