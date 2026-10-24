"""Plugin extras: the ``bin/`` directories of trusted, active plugins (D53) and
the MCP bundles (X6).

Decision 2 of the PR 6 plan: :func:`plugin_bin_dirs` returns, in registry order,
``<plugin>/bin`` for every plugin that has a ``bin/`` directory on disk, is
active for this run and passes the trust gate. It is inert unless
``plugins_headless`` is explicitly ``False`` (D66: a missing key means
headless, so the default is fail-closed).

Decisions 12 and 13 of the same plan: :func:`apply_extras` is the import-time
pass over the bundle components of a plugin (the extraction, the manifest
translation and the ``user_config`` schema), and
:func:`bundle_runtime_config` is the run-time half (the user's own values, and
the config of the extraction that matches the consented archive). A bundle is
an UNTRUSTED archive that ships a server, so it is bound to the consent like
any other code: it carries a ``process_spawn`` grant, it only runs for a
trusted plugin, and its values come from PR 4's store (never from the
environment).

The trust gate and the active set come first: the containment walk (the second
full walk of the plugin tree) only runs for the plugins that survive them.

Containment: the consent says "``bin/`` appended to PATH", so a ``bin/`` that
reaches outside the plugin tree (a symlink out of the tree, a symlinked
directory that holds one) is refused, and a ``bin/`` that IS a symlink must
resolve to a direct child of the plugin root (never the root itself). The trust
hash skips every file that resolves outside the plugin root, so an
out-of-tree target would be unhashed code on PATH.

A ``bin/`` whose path holds the path separator is skipped (with a debug log):
a PATH entry that holds the separator is split by the shell into two entries,
and the second one is relative (resolved against the command's cwd instead of
the plugin tree).

Import-light: nothing from ``ziro.tools``, ``ziro.graph``, ``ziro.webfetch`` or
``ziro.plugins.discovery`` is imported at module level. Every import this
module needs is done inside the function, so importing ``extras`` never pulls
in the plugin registry (or the graph) by itself.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:  # pragma: no cover - the models are only needed for the types
    from ziro.plugins.models import Plugin, PluginComponent
    from ziro.spec import PluginConfig

# The environment variables that can make a process load other code (the
# loader variables of every runtime). A bundle that sets one of them is shown
# in the consent with a marker, so the user sees it.
#
# The names are compared case INSENSITIVELY (see ``_env_is_dangerous``), so
# they are written in upper case here. The list holds the loader and startup
# variables of every runtime, not only the ones with an ``LD_``/``DYLD_``
# prefix: ``RUBYLIB``, ``CLASSPATH``, ``JAVA_TOOL_OPTIONS``, ``GEM_PATH`` and
# the others load code just as well.
_DANGEROUS_ENV_NAMES = frozenset({
    "PATH", "NODE_OPTIONS", "NODE_PATH",
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONEXECUTABLE",
    "PERL5LIB", "PERL5OPT", "RUBYOPT", "RUBYLIB",
    "CLASSPATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS",
    "GEM_PATH", "GEM_HOME",
    "BASH_ENV", "ENV", "IFS",
    "GIT_SSH", "GIT_SSH_COMMAND", "GIT_EXEC_PATH", "GIT_CONFIG_COUNT",
    "GIT_ASKPASS", "SSH_ASKPASS", "PROMPT_COMMAND",
    "JDK_JAVA_OPTIONS", "PERLLIB", "LUA_INIT",
})
# ``GIT_CONFIG_KEY_<n>``/``GIT_CONFIG_VALUE_<n>`` inject git config (a command
# runner), ``BASH_FUNC_<name>%%`` is an exported bash function.
_DANGEROUS_ENV_PREFIXES = ("LD_", "DYLD_", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_", "BASH_FUNC_")

# A ``${user_config.KEY}`` reference in a value (the consent shows the
# reference, never the value).
_OPTION_REF_RE = re.compile(r"\$\{user_config\.([A-Za-z0-9_.-]+)\}")


def _env_is_dangerous(name: str) -> bool:
    """Whether an environment variable can make the server load other code.

    The name is compared case INSENSITIVELY, on every platform: a Windows
    environment block is case insensitive (``Path`` and ``PATH`` are the same
    variable there, and the bundle's env is merged over the inherited one),
    and a loader variable must never be able to hide behind another spelling
    (on Linux, where the environment IS case sensitive, such a spelling is
    at least a misleading one). A name with surrounding whitespace is never a
    real variable name (``"PATH "`` is PATH to a lenient consumer), so it is
    flagged outright.
    """
    if name != name.strip():
        return True
    upper = name.upper()
    if upper in _DANGEROUS_ENV_NAMES:
        return True
    return any(upper.startswith(prefix) for prefix in _DANGEROUS_ENV_PREFIXES)


def _shown_env_value(value: str, sensitive: frozenset[str]) -> str:
    """An environment value as the consent may show it.

    A value that references a SENSITIVE option is redacted (the consent shows
    the name of the option, never its value); every other value is shown as
    it is written (a ``${user_config.KEY}`` reference is still a reference at
    import time, so no value ever reaches the consent).
    """
    for key in _OPTION_REF_RE.findall(value):
        if key in sensitive:
            return f"<sensitive:{key}>"
    return value


def _resolved(path: Path) -> Path | None:
    """The resolved path, or None when it cannot be resolved (symlink loop)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _tree_is_contained(directory: Path, root: Path) -> bool:
    """True when every entry under ``directory`` resolves inside ``root``.

    Symlinked DIRECTORIES are followed (a ``bin/`` can reach an out-of-tree
    file through one), with a visited set of the resolved paths so a symlink
    loop cannot spin forever. A symlink loop inside the tree is fine (its
    target was checked already), a symlink that leaves the tree is not.

    The walk is iterative (an explicit stack), so a very deep tree cannot
    raise a ``RecursionError`` here.
    """
    stack = [directory]
    visited: set[Path] = set()
    while stack:
        current = stack.pop()
        real = _resolved(current)
        if real is None or not real.is_relative_to(root):
            return False
        if real in visited:
            continue  # a symlink loop: the target was already checked
        visited.add(real)
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda entry: entry.name)
        except OSError:  # pragma: no cover - an unreadable bin/ is not usable anyway
            return False
        for entry in entries:
            path = Path(entry.path)
            try:
                is_dir = entry.is_dir(follow_symlinks=True)
            except OSError:
                return False
            if is_dir:
                stack.append(path)
                continue
            target = _resolved(path)
            if target is None or not target.is_relative_to(root):
                return False
    return True


def _bin_is_contained(base: Path, bin_dir: Path) -> bool:
    """True when everything ``bin_dir`` can reach stays inside the plugin tree.

    The trust hash skips every file that resolves outside the plugin root (D15),
    so a symlink in ``bin/`` pointing out of the tree would put unhashed code
    on PATH. Such a ``bin/`` is refused (fail-closed). A symlink that stays
    inside the tree is hashed like any other file, so it is honoured.

    A ``bin/`` that is itself a symlink must point at its OWN directory inside
    the plugin tree (a direct child of the plugin root): a ``bin`` that
    resolves to the plugin root itself would put the whole tree on PATH, which
    is wider than the consent (``bin/`` appended to PATH).

    Every entry under ``bin/`` is resolved, symlinked directories included, so
    a ``bin/`` that reaches out of the tree through a symlinked directory is
    refused too.
    """
    from ziro.core import trust

    root = _resolved(base)
    if root is None:
        return False
    target = _resolved(bin_dir)
    if target is None or not target.is_relative_to(root):
        return False
    if target == root or target.parent != root:
        # a bin/ that is a symlink offers its own directory, never the plugin
        # root and never a directory deeper in the tree
        return False
    if target.name in trust.HASH_EXCLUDED_DIRS:
        # the hash never reads a root ``node_modules``, ``.git`` or ``.mcpb-cache``:
        # the PATH would offer files the consent does not cover
        return False
    if not target.is_dir():
        return False
    return _tree_is_contained(target, root)


def bin_path_is_safe(path: str) -> bool:
    """Whether a plugin ``bin/`` dir may be offered to the shell as a PATH entry.

    A PATH entry that holds the path separator is SPLIT by the shell into two
    entries, and the second one is relative (resolved against the command's cwd
    instead of the plugin tree). Such a dir is skipped, never split. The same
    guard covers every surface that puts a plugin dir on a PATH (the ``bin/``
    export of ``run_shell`` and the monitor's own environment)."""
    return os.pathsep not in path


def plugin_bin_dirs(configurable: Mapping[str, object]) -> list[str]:
    """D53: bin/ of every plugin active for this run AND trusted, registry order.

    Every trusted tree costs a signature walk (20 to 40 ms), so a caller on the event loop runs this in a
    thread (the shell tool does). It is NOT memoised: an edit inside a trusted tree must revoke the bin/
    at once, and a signature-keyed memo would still have to walk the tree to know.
    Inert unless ``plugins_headless`` is explicitly False (fail-closed).

    A plugin whose update waits for a new consent (the install ledger's
    ``pending_trust``) offers no bin dir, exactly like PR 5's MCP path. Never
    raises: the PATH of a shell call must never depend on it.
    """
    try:
        if configurable.get("plugins_headless", True) is not False:
            return []
        from ziro.core import trust
        from ziro.plugins import discovery

        # A cold process has to resolve the plugins too: the registry is built
        # on first use, like the other runtime surfaces do (the MCP servers).
        discovery.get_registry()
        active = discovery.active_ids_from_configurable(dict(configurable))
        pending = discovery._pending_trust_ids()
        out: list[str] = []
        for p in discovery._surface_plugins():
            if p.id not in active or p.id in pending:
                continue
            base = discovery._plugin_dir(p)
            if base is None:
                continue
            bin_dir = base / "bin"
            if not bin_dir.is_dir():
                continue
            # ponytail: plugin_content_hash walks the plugin tree on every shell call, but
            # only for plugins that ship bin/. Cache by (id, tree mtime) if latency shows it.
            if not trust.plugin_dangerous_allowed(p.id, base, headless=False, entry=p.trust_entry):
                continue
            if not _bin_is_contained(base, bin_dir):
                continue
            path = str(bin_dir)
            if not bin_path_is_safe(path):
                # A PATH entry that holds the separator is SPLIT by the shell into
                # two entries, and the second one is relative (resolved against the
                # command's cwd instead of the plugin tree). The dir is skipped,
                # never split.
                logger.debug(
                    "the plugin bin/ dir of {} is not on the PATH: its path holds "
                    "the path separator", p.id,
                )
                continue
            out.append(path)
        return out
    except Exception:  # noqa: BLE001 - the PATH must never break a shell call
        logger.debug("plugin_bin_dirs failed", exc_info=True)
        return []


# --- the MCP bundles (X6) -----------------------------------------------------


def _note(plugin: "Plugin", text: str) -> None:
    """Append a note to the plugin's import notes, once (never a duplicate)."""
    if not text:
        return
    from ziro.plugins.models import add_note

    add_note(plugin, text)


def _drop_note(plugin: "Plugin", text: str) -> None:
    """Remove a note from the plugin's import notes (PR 1's placeholder note)."""
    try:
        plugin.import_errors = [n for n in plugin.import_errors if n != text]
    except Exception:  # noqa: BLE001 - a note is never worth an exception
        logger.debug("a plugin note could not be removed", exc_info=True)


def _plugin_dir(plugin: "Plugin") -> Path | None:
    """The plugin's on-disk directory (its source locator), or ``None``."""
    source = plugin.source
    if source is None:
        return None
    try:
        d = Path(source.locator)
    except (TypeError, ValueError):
        return None
    return d if d.is_dir() else None


def _stable_path(value: str, plugin_dir: Path | None) -> str:
    """A path of the plugin tree shown under a stable root.

    The tree MOVES when the install is committed (the staging tree becomes the
    version dir), so a path under it is shown as ``${plugin}/...``: the user
    checks where the server runs from without a path that is gone by the time
    the server starts.
    """
    if plugin_dir is None or not value:
        return value
    roots: list[str] = [plugin_dir.as_posix()]
    try:
        roots.append(plugin_dir.resolve().as_posix())
    except (OSError, RuntimeError, ValueError):
        pass
    for root in roots:
        if value.startswith(root + "/"):
            return "${plugin}" + value[len(root):]
    return value


def _grant_detail(
    name: str,
    cfg: Mapping[str, object],
    digest: str | None = None,
    *,
    sensitive: frozenset[str] = frozenset(),
    plugin_dir: Path | None = None,
) -> str:
    """The consent detail of a bundled server: its name and what it runs.

    The command and the arguments are shown EXACTLY as the bundle wrote them
    (the ``${user_config.KEY}`` references are still references here: the
    consent is built at import time, before any value is filled in, so a
    sensitive value never reaches the manifest). A path of the plugin tree is
    shown under the stable ``${plugin}`` root (the tree moves when the install
    is committed, so the staging path would name a place that is gone by the
    time the server runs).

    The ENVIRONMENT of the server is shown too: the names and the values (a
    value that references a sensitive option is redacted), and a variable
    that can make the server load other code (``PATH``, ``LD_PRELOAD``,
    ``NODE_OPTIONS``, ``PYTHONPATH`` and friends) is marked as dangerous.

    The digest of the archive the server runs from is shown too: the consent
    covers these exact bytes, so the user can see WHICH archive it is.
    """
    command = str(cfg.get("command") or "")
    args = cfg.get("args")
    parts = [command]
    if isinstance(args, list):
        parts += [str(a) for a in args]
    spawn = " ".join(_stable_path(part, plugin_dir) for part in parts if part)
    detail = f"bundled MCP server {name}: {spawn}" if spawn else f"bundled MCP server {name}"
    if digest:
        detail = f"{detail} (archive sha256 {digest})"
    env = cfg.get("env")
    if isinstance(env, Mapping) and env:
        items = sorted(((str(k), str(v)) for k, v in env.items()))
        shown = []
        for key, value in items:
            redacted = _shown_env_value(value, sensitive)
            marker = " [dangerous]" if _env_is_dangerous(key) else ""
            shown.append(f"{key}={_stable_path(redacted, plugin_dir)}{marker}")
        detail = f"{detail} env: {', '.join(shown)}"
    return detail


def apply_extras(plugin_dir: Path, plugin: "Plugin") -> None:
    """The import-time pass over the extras of a plugin (decision 12).

    Every bundle component is translated into a real MCP server component: the
    manifest is read from the archive (nothing is extracted before the consent)
    and the server config is stored on the component. PR 1's placeholder note
    (``MCP bundles are not supported yet``) is replaced by the notes of this
    pass.

    Never raises: every refusal becomes a note on the plugin.
    """
    try:
        from ziro.plugins.bundles import bundle_ref

        for comp in list(plugin.components):
            ref = bundle_ref(comp)
            if ref is None:
                continue
            _drop_note(plugin, f"MCP bundles are not supported yet: {ref}")
            try:
                apply_bundle(plugin_dir, plugin, comp)
            except Exception as exc:  # noqa: BLE001 - an import never raises
                _note(plugin, f"Bundled MCP server {ref} could not be loaded: {exc}")
    except Exception:  # noqa: BLE001 - an import never raises
        logger.debug(
            "the plugin extras of %s could not be applied", getattr(plugin, "id", "?"), exc_info=True,
        )


def apply_bundle(plugin_dir: Path, plugin: "Plugin", comp: "PluginComponent") -> None:
    """Translate one bundle component into an MCP server component.

    Decision 12: the manifest is read from the archive (nothing is extracted
    before the consent; the cache of a Claude Code install lives in the Ziro
    data dir, D81) and the ``server.mcp_config`` becomes the component's config. The component
    carries a ``process_spawn`` grant, so the consent manifest asks for it and
    the server only runs for a trusted plugin.

    A bundle that cannot be prepared keeps its ``process_spawn`` grant: the
    consent then says that the plugin spawns a process (and the plugin is
    treated as dangerous), instead of under-reporting it as safe.

    Never raises: every refusal is a note on the plugin.
    """
    from ziro.plugins.bundles import (
        archive_digest,
        archive_path,
        bundle_cache_dir,
        bundle_ref,
        bundle_server_config,
        default_values,
        display_ref,
        extracted_dir,
        is_url,
        plugin_binding,
        read_archive_manifest,
        required_keys,
    )
    from ziro.plugins.models import Grant

    ref = bundle_ref(comp)
    if ref is None:
        return
    # the component is a bundle marker until this pass says otherwise
    comp.payload["config"] = {}
    comp.grants = []
    cache = bundle_cache_dir(plugin_dir, plugin)
    archive = archive_path(plugin_dir, ref, cache)
    shown = display_ref(ref)  # a url never shows a credential
    if is_url(ref):
        refusal = _bundle_refusal(plugin_dir, ref, archive)
        if not refusal and (archive is None or not archive.is_file()):
            refusal = "is not downloaded; reinstall the plugin to fetch it"
        if refusal:
            _note(plugin, f"Bundled MCP server {shown} {refusal}")
            comp.grants = [Grant(kind="process_spawn", detail=_refused_detail(shown, refusal))]
            return
    elif archive is None or not archive.is_file():
        _note(plugin, f"Bundled MCP server {shown} not found")
        comp.grants = [Grant(kind="process_spawn", detail=_refused_detail(shown, "not found"))]
        return
    if archive is None:  # pragma: no cover - the branch above returns
        return
    binding = plugin_binding(plugin_dir)
    # Nothing is extracted here: this pass runs at discovery, before any consent
    # (an untrusted repo's skills-dir plugin included). The tree is built by the
    # run-time path (bundle_runtime_config) once the plugin is trusted; the
    # manifest is read from the archive and the tree path is only computed.
    dest, error = extracted_dir(cache, archive)
    if error is not None or dest is None:
        reason = error or "the archive could not be read"
        _note(plugin, f"Bundled MCP server {shown} rejected: {reason}")
        comp.grants = [Grant(kind="process_spawn", detail=_refused_detail(shown, f"rejected: {reason}"))]
        return
    manifest, error = read_archive_manifest(archive)
    if error is not None or manifest is None:
        reason = error or "the manifest could not be read"
        _note(plugin, f"Bundled MCP server {shown} rejected: {reason}")
        comp.grants = [Grant(kind="process_spawn", detail=_refused_detail(shown, f"rejected: {reason}"))]
        return
    cfg, error = bundle_server_config(
        manifest, dest, plugin=plugin, plugin_root=plugin_dir, archive=archive,
    )
    if error is not None or cfg is None:
        reason = error or "the server configuration is not usable"
        if reason == "has no server.mcp_config":
            _note(plugin, f"Bundled MCP server {shown} has no server.mcp_config")
            comp.grants = [Grant(kind="process_spawn", detail=_refused_detail(shown, "has no server.mcp_config"))]
            return
        _note(plugin, f"Bundled MCP server {shown} rejected: {reason}")
        comp.grants = [Grant(kind="process_spawn", detail=_refused_detail(shown, f"rejected: {reason}"))]
        return
    name = str(manifest.get("name") or comp.name)
    digest = archive_digest(archive) or ""
    # the bundle's own options (the plugin's own keys win): the schema is read
    # BEFORE the consent detail, so a sensitive option is known there.
    from ziro.plugins.user_config import parse_user_config

    schema, errors = parse_user_config(_bundle_user_config(manifest))
    for key, option in schema.items():
        plugin.user_config_schema.setdefault(key, option)
    for error in errors:
        _note(plugin, f'Bundled MCP server "{name}": {error}')
    sensitive = frozenset(
        key for key, option in plugin.user_config_schema.items() if option.sensitive
    )
    comp.name = name
    comp.payload["config"] = cfg
    comp.payload["bundle"] = {
        "ref": ref,
        "name": name,
        "required": required_keys(manifest),
        "defaults": default_values(manifest, dest, plugin=plugin, plugin_root=plugin_dir),
        # the cache of this extraction: the id of a plugin can change after the
        # import (a Claude Code install is renamed once it is read), and the
        # runtime must find the tree the import built.
        "cache": _cache_ref(cache, plugin_dir),
        # the digest of the archive the server runs from: the consent shows it.
        "sha256": digest,
        # the binding of the extraction to the plugin's hashed content: the
        # record of an extraction is bound to it.
        "binding": binding,
    }
    comp.grants = [
        Grant(
            kind="process_spawn",
            detail=_grant_detail(
                name, cfg, digest, sensitive=sensitive, plugin_dir=plugin_dir,
            ),
        )
    ]


def _refused_detail(shown: str, reason: str) -> str:
    """The consent detail of a bundle that could not be prepared."""
    return f"bundled MCP server {shown}: not started ({reason})"


def _bundle_refusal(plugin_dir: Path, ref: str, archive: Path | None) -> str:
    """Why a bundle reference may not be served ("" when it may).

    Three rules, all before anything is extracted or run:

    * a url that carries a credential is refused: the credential would end up
      in a note, a log line and the consent manifest;
    * the marketplace policy applies to the url AND to its HOST (the bundle of
      a plugin is served from the host of the marketplace that offers it, so a
      host the policy blocks stops the bundle, even one that was downloaded
      before the policy changed);
    * a url bundle is only served from the HASHED tree (the download folder of
      the plugin's own cache). The cache of a Claude Code install lives in the
      Ziro data dir, outside the plugin tree, so the consent of that plugin
      never covers the bytes there: only a Ziro install downloads a bundle
      (decision 14), and a Claude Code install's url bundle gets the "not
      downloaded" note.
    """
    from ziro.plugins.bundles import has_link_component, is_url, url_refusal

    if not is_url(ref):
        return ""
    try:
        refusal = url_refusal(ref)
    except Exception:  # noqa: BLE001 - a refusal check never raises
        refusal = "the bundle url could not be checked"
    if refusal:
        return f"rejected: {refusal}"
    if archive is None:
        return "is not downloaded; reinstall the plugin to fetch it"
    try:
        root = plugin_dir.resolve()
        inside = archive.resolve().is_relative_to(root) and not has_link_component(plugin_dir, archive)
    except (OSError, RuntimeError, ValueError):
        inside = False
    if not inside:
        return "is not downloaded; reinstall the plugin to fetch it"
    return ""


def _bundle_user_config(manifest: Mapping[str, object]) -> dict[str, object]:
    """The ``user_config`` of a bundle manifest, ready for PR 4's parser.

    A bundle option does not have to carry a description (the bundle format
    does not ask for one), so an empty one is filled in: PR 4's model keeps
    its rule for the plugin manifests.
    """
    raw = manifest.get("user_config")
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, object] = {}
    for key, value in raw.items():
        if isinstance(value, Mapping) and "description" not in value:
            value = {"description": "", **value}
        out[str(key)] = value
    return out


def _cache_ref(cache: Path, plugin_dir: Path) -> str:
    """The cache of a bundle as the component stores it.

    A cache INSIDE the plugin tree is stored RELATIVE to the tree: the tree
    moves when the install is committed (the staging tree becomes the version
    dir), and an absolute path would point at the staging tree that is gone
    by then, so the runtime would find no archive. A cache outside the tree
    (the Ziro data dir of a Claude Code install) is stored as it is.
    """
    try:
        return cache.resolve().relative_to(plugin_dir.resolve()).as_posix()
    except (OSError, RuntimeError, ValueError):
        return cache.as_posix()


def _bundle_cache(plugin: "Plugin", comp: "PluginComponent", plugin_dir: Path) -> Path:
    """The cache the bundle of this plugin lives in.

    The import stored it on the component: the id of a plugin can change after
    the import (a Claude Code install is renamed once it is read), and the
    runtime must find the tree the import built. A relative path is resolved
    against the plugin tree (the tree moves when the install is committed).
    """
    from ziro.plugins.bundles import bundle_cache_dir

    bundle = comp.payload.get("bundle")
    if isinstance(bundle, Mapping):
        stored = bundle.get("cache")
        if isinstance(stored, str) and stored:
            path = Path(stored)
            return path if path.is_absolute() else plugin_dir / path
    return bundle_cache_dir(plugin_dir, plugin)


def _bundle_config_now(
    plugin: "Plugin", comp: "PluginComponent", ref: str,
) -> tuple[dict[str, object], str | None]:
    """The config of the bundle as it is NOW, or the note that stops it.

    The extraction is bound to the archive the consent covers (the archive is
    re-hashed and the tree is compared with the files the archive holds), so a
    tree that does not come from these bytes is built again instead of being
    run. The config is read from that tree, so a stale extraction is never
    served.

    The result carries the ``__bundle__`` block: the archive, the cache, the
    plugin tree and the binding, so the launch can verify the extraction again
    right before it spawns the server.
    """
    from ziro.plugins.bundles import (
        archive_path,
        bundle_server_config,
        display_ref,
        ensure_extracted,
        is_url,
        plugin_binding,
        read_bundle_manifest,
    )

    plugin_dir = _plugin_dir(plugin)
    shown = display_ref(ref)  # a url never shows a credential
    if plugin_dir is None:
        # the tree of the plugin is unknown: the extraction cannot be verified,
        # so the stored config is never served (it would be unverified).
        return {}, f"Bundled MCP server {shown} not found"
    cache = _bundle_cache(plugin, comp, plugin_dir)
    archive = archive_path(plugin_dir, ref, cache)
    if is_url(ref):
        refusal = _bundle_refusal(plugin_dir, ref, archive)
        if not refusal and (archive is None or not archive.is_file()):
            refusal = "is not downloaded; reinstall the plugin to fetch it"
        if refusal:
            return {}, f"Bundled MCP server {shown} {refusal}"
    elif archive is None or not archive.is_file():
        return {}, f"Bundled MCP server {shown} not found"
    if archive is None:  # pragma: no cover - the branch above returns
        return {}, f"Bundled MCP server {shown} not found"
    binding = plugin_binding(plugin_dir)
    dest, error = ensure_extracted(cache, archive, binding=binding)
    if error is not None or dest is None:
        return {}, f"Bundled MCP server {shown} rejected: {error or 'the archive could not be extracted'}"
    manifest, error = read_bundle_manifest(dest)
    if error is not None or manifest is None:
        return {}, f"Bundled MCP server {shown} rejected: {error or 'the manifest could not be read'}"
    cfg, error = bundle_server_config(
        manifest, dest, plugin=plugin, plugin_root=plugin_dir, archive=archive,
    )
    if error is not None or cfg is None:
        reason = error or "the server configuration is not usable"
        if reason == "has no server.mcp_config":
            return {}, f"Bundled MCP server {shown} has no server.mcp_config"
        return {}, f"Bundled MCP server {shown} rejected: {reason}"
    cfg = dict(cfg)
    cfg["__bundle__"] = {
        "archive": str(archive),
        "cache": str(cache),
        "plugin_dir": str(plugin_dir),
        "binding": binding,
        "tree": str(dest),
    }
    return cfg, None


def bundle_runtime_config(
    plugin: "Plugin", comp: "PluginComponent",
) -> tuple[dict[str, object], str | None]:
    """The run-time config of a bundled MCP server (decision 13).

    The values are the manifest's defaults overlaid with the user's own values
    (PR 4's store, the sensitive ones included): a required key without a
    value means the server is not started. The ``${user_config.KEY}``
    references of the config are then replaced by those values.

    A SENSITIVE value never reaches a command line: an argv entry shows in
    ``ps``, so a bundle that asks for a secret in its arguments is refused
    (the same rule PR 4 applies to every other plugin server). The env is the
    path for it: every option is offered as ``CLAUDE_PLUGIN_OPTION_<KEY>``
    (PR 4's own name) and a sensitive value may fill an env entry.

    The config always comes from the CURRENT extraction (the one that matches
    the consented archive), never from a stale one.

    The note (or ``None``) is returned: it is a message for the user, never an
    exception.
    """
    from ziro.plugins.bundles import substitute

    bundle = comp.payload.get("bundle")
    if not isinstance(bundle, Mapping):
        return {}, "the bundle is not loaded"
    ref = str(bundle.get("ref") or "")
    name = str(bundle.get("name") or comp.name)
    raw_required = bundle.get("required")
    required = [str(k) for k in raw_required] if isinstance(raw_required, list) else []
    raw_defaults = bundle.get("defaults")
    defaults = {str(k): str(v) for k, v in raw_defaults.items()} if isinstance(raw_defaults, Mapping) else {}
    try:
        from ziro.plugins.user_config import get_values

        stored = get_values(plugin.id, include_sensitive=True)
    except Exception:  # noqa: BLE001 - a store that cannot be read means the defaults only
        stored = {}
    values = dict(defaults)
    values.update({str(k): str(v) for k, v in stored.items()})
    if any(not values.get(key, "").strip() for key in required):
        return {}, f'Bundled MCP server "{name}" was not started: it needs configuration'
    cfg, note = _bundle_config_now(plugin, comp, ref)
    if note is not None:
        return {}, note
    sensitive = _sensitive_options(plugin)
    # A secret never goes on a command line (PR 4's rule for every other
    # plugin server): the bundle is refused instead.
    for value in _command_line_values(cfg):
        key = _sensitive_reference(value, sensitive)
        if key is not None:
            return {}, (
                f'Bundled MCP server "{name}" was not started: option {key} is '
                "sensitive and cannot be used in a command line"
            )
    out = substitute(cfg, {f"user_config.{k}": v for k, v in values.items()})
    if not isinstance(out, dict):  # pragma: no cover - substitute keeps the dict
        return {}, f'Bundled MCP server "{name}" was not started: its configuration is not usable'
    refusal = _recheck_user_config(plugin, cfg, out)
    if refusal is not None:
        return {}, f'Bundled MCP server "{name}" was not started: it {refusal}'
    out = dict(out)
    _add_option_env(out, values)
    return out, None


def _recheck_user_config(
    plugin: "Plugin", before: Mapping[str, object], after: Mapping[str, object],
) -> str | None:
    """Run the anchoring and archive rules again on the config the user's values
    went into (a default or a value can name a path outside the archive)."""
    from ziro.plugins.bundles import read_bundle_manifest, refuse_after_user_config

    meta = before.get("__bundle__")
    if not isinstance(meta, Mapping):
        return "has no bundle binding"
    manifest, error = read_bundle_manifest(Path(str(meta.get("tree") or "")))
    if error is not None or manifest is None:
        return "has a manifest that cannot be read"
    return refuse_after_user_config(
        manifest, Path(str(meta["tree"])), Path(str(meta["archive"])), before, after,
        plugin=plugin, plugin_root=Path(str(meta["plugin_dir"])),
    )


def _sensitive_options(plugin: "Plugin") -> frozenset[str]:
    """The plugin's options whose value is a secret."""
    try:
        schema = plugin.user_config_schema
    except Exception:  # noqa: BLE001 - an unreadable schema has no option
        return frozenset()
    return frozenset(key for key, option in schema.items() if option.sensitive)


def _command_line_values(cfg: Mapping[str, object]) -> list[str]:
    """The values of a config that end up on a command line."""
    out: list[str] = []
    command = cfg.get("command")
    if isinstance(command, str):
        out.append(command)
    args = cfg.get("args")
    if isinstance(args, list):
        out += [str(a) for a in args]
    return out


def _sensitive_reference(value: str, sensitive: frozenset[str]) -> str | None:
    """The first sensitive option a command line value references."""
    for key in _OPTION_REF_RE.findall(value):
        if key in sensitive:
            return key
    return None


def _add_option_env(cfg: dict[str, object], values: Mapping[str, str]) -> None:
    """Offer every option as ``CLAUDE_PLUGIN_OPTION_<KEY>`` (PR 4's own name).

    This is the env path a bundle uses for a secret: the value never reaches
    the command line, so it never shows in ``ps``.
    """
    env = cfg.get("env")
    if not isinstance(env, dict):
        env = {}
    else:
        env = dict(env)
    for key, value in values.items():
        if "\x00" in value:
            continue
        env[f"CLAUDE_PLUGIN_OPTION_{key.upper()}"] = value
    cfg["env"] = env



# --- the extras block of /plugins info (D21, D54) ---------------------------------


def _shown(text: object, limit: int = 120) -> str:
    """A plugin-provided string as the block may show it: control characters
    gone, non-ASCII escaped, bounded."""
    from ziro.plugins.text import printable_ascii

    return printable_ascii(str(text))[:limit]


def _trust_state(
    plugin: "Plugin", *, gated: bool, headless: bool, active: "set[str] | None" = None,
) -> str:
    """Why an extra of this plugin is on or off right now.

    The verdict IS the runtime helper's (``trust.plugin_dangerous_allowed``, the
    cached one, preceded by the same active-set and ``pending_trust`` gates the
    ``bin/``, style and monitor paths apply); only the REASON of a refusal is
    worked out here, so this can never say "active" where the runtime says no.
    ``active`` is the active set of the session's thread (the thread override and
    the policy gate applied); ``None`` means no thread. ``gated=False`` is a
    data-only extra of a plugin that ships no trust-gated grant (its theme),
    which the runtime offers without a consent. Never raises.
    """
    try:
        from ziro.core import trust
        from ziro.plugins import discovery

        if active is None:
            active = discovery.effective_active_ids(None)
        if plugin.id not in active:
            return "off: plugin disabled"
        if not gated:
            return "active"
        base = discovery._plugin_dir(plugin)
        if base is None:
            return "off: plugin directory missing"
        if plugin.id in discovery._pending_trust_ids():
            return "pending re-consent"
        if trust.plugin_dangerous_allowed(plugin.id, base, headless=headless, entry=plugin.trust_entry):
            return "active"
        if headless:
            return "off: headless run"
        if trust.strict_security():
            return "off: strict security"
        return "needs consent"
    except Exception:  # noqa: BLE001 - an advisory view must never break /plugins info
        logger.debug("the trust state of a plugin extra could not be read", exc_info=True)
        return "state unknown"


def extras_lines(
    plugin: "Plugin", *, headless: bool = False, thread_id: str | None = None,
    gate: "PluginConfig | None" = None,
) -> list[str]:
    """The ``Extras:`` block of ``/plugins info`` and ``ziro plugin info``.

    One line per extra (``bin/``, output styles, monitors, bundled MCP servers,
    themes) with its TRUST state in brackets, and the workflow files (listed,
    never run). ``[]`` when the plugin ships none. Every plugin-provided string
    is sanitized here (control characters gone, non-ASCII escaped, credentials
    of a bundle url redacted); the callers still escape it for their surface.

    ``thread_id``, ``gate`` and ``headless`` are the session's: the active set is
    the one the runtime uses for that thread (override and policy gate applied),
    and a bundled MCP server is ``[active]`` only when
    ``discovery.enabled_plugin_mcp_servers`` (the function the launch uses) would
    surface it, otherwise the line gives its reason. That asks the launch path, so
    for a TRUSTED plugin with a bundle it may verify (and extract) the archive the
    way a session start does. Never raises.
    """
    try:
        return _extras_lines(plugin, headless, thread_id, gate)
    except Exception:  # noqa: BLE001 - a malformed plugin must not break the view
        logger.debug("the extras block could not be built", exc_info=True)
        return []


def _bundle_states(plugin: "Plugin", headless: bool, active: set[str]) -> dict[str, str]:
    """``{server key: "active" | reason}`` for the bundled servers of a plugin,
    from the SAME function the launch uses (``enabled_plugin_mcp_servers``)."""
    from ziro.plugins import discovery

    reasons: dict[str, str] = {}
    servers: Mapping[str, object] = {}
    if plugin.id in active:
        servers = discovery.enabled_plugin_mcp_servers(
            headless=headless, active_ids=active, only=plugin.id, reasons=reasons)
    ns = discovery.plugin_namespace(plugin.id)
    out: dict[str, str] = {}
    for comp in plugin.components:
        key = f"{ns}:{comp.name}"
        if key in servers:
            out[key] = "active"
        elif plugin.id not in active:
            out[key] = "off: plugin disabled"
        else:
            out[key] = reasons.get(key) or "off: not loaded"
    return out


def _extras_lines(
    plugin: "Plugin", headless: bool, thread_id: str | None = None, gate: "PluginConfig | None" = None,
) -> list[str]:
    from ziro.plugins import consent, discovery, monitors, output_styles

    seg_raw = plugin.id.rsplit("/", 1)[-1]
    base = _plugin_dir(plugin)
    comps = list(plugin.components)
    active = discovery.effective_active_ids(thread_id, gate=gate)
    gated = _trust_state(plugin, gated=True, headless=headless, active=active)
    lines: list[str] = []

    bin_dir = base / "bin" if base is not None else None
    if plugin.has_bin or (bin_dir is not None and bin_dir.is_dir()):
        state = gated
        if state == "active" and bin_dir is not None and not bin_dir.is_dir():
            state = "off: bin/ missing"
        elif state == "active" and base is not None and bin_dir is not None and not (
            _bin_is_contained(base, bin_dir) and bin_path_is_safe(str(bin_dir))
        ):
            state = "off: bin/ leaves the plugin tree"
        lines.append(f"bin/: appended to PATH for shell commands while trusted and active [{state}]")

    styles = output_styles.declared_styles(plugin, base or Path()) if any(
        c.kind == "output_style" for c in comps) else []
    for style in styles:
        forced = " (forced while this plugin is active)" if style.force_for_plugin else ""
        lines.append(f"Output style {style.id}: {style.description}{forced} [{gated}]")
    if any(style.keep_coding_instructions for style in styles):
        lines.append("keep-coding-instructions is ignored: Ziro's persona prompt has no separate coding section")

    for comp in comps:
        if comp.kind != "monitor":
            continue
        entry = monitors.monitor_entry(comp)
        if entry is not None:
            lines.append(f"Monitor {_shown(entry.name, 80)} ({_shown(entry.when, 80)}): "
                         f"interactive sessions only, when trusted [{gated}]")

    bundle_states: dict[str, str] | None = None
    for comp in comps:
        payload = comp.payload if isinstance(comp.payload, dict) else {}
        bundle = payload.get("bundle")
        if comp.kind != "mcp_server" or not isinstance(bundle, dict):
            continue
        from ziro.plugins.bundles import display_ref

        if bundle_states is None:  # the launch path decides, once per plugin
            bundle_states = _bundle_states(plugin, headless, active)
        state = _shown(bundle_states.get(f"{seg_raw}:{comp.name}", "off: not loaded"), 200)
        source = payload.get("source")
        ref = f" ({_shown(display_ref(source), 200)})" if isinstance(source, str) and source else ""
        lines.append(f"Bundled MCP server {_shown(bundle.get('name') or comp.name, 80)}{ref} [{state}]")

    # a theme is data: it needs no consent unless the plugin ships code or prompt
    # text (the very rule cc_theme._plugin_may_contribute applies)
    theme_state = _trust_state(plugin, gated=consent.plugin_has_dangerous_grants(plugin), headless=headless)
    seen: set[str] = set()
    for comp in comps:
        if comp.kind != "theme":
            continue
        from ziro.plugins.text import theme_id

        tid = theme_id(plugin.id, comp.path)
        if tid not in seen:
            seen.add(tid)
            lines.append(f"Theme {tid} [{theme_state}]")

    workflows = [_shown(Path(c.path).as_posix().replace("\\", "/"), 200) for c in comps if c.kind == "workflow"]
    if workflows:
        lines.append(f"Workflows (not run): {', '.join(workflows)}")

    return ["Extras:", *(f"  {line}" for line in lines)] if lines else []
