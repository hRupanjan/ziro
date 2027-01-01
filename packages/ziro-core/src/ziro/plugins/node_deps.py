"""The restricted Node dependency install of a Ziro-installed plugin (D93).

Claude Code installs the Node packages of a plugin itself. Ziro does it too, but
only for the plugins IT installed (the ones in the install ledger), and only
under strict rules:

* only a lockfile Ziro can verify: ``bun.lock``, ``npm-shrinkwrap.json`` or
  ``package-lock.json``. A tree resolved by another tool (``yarn.lock``,
  ``pnpm-lock.yaml``, ``bun.lockb``) is skipped: its resolution is not the one
  the lockfile states.
* every dependency is pinned to an EXACT version and is downloaded over https
  from the DEFAULT registry (``registry.npmjs.org``). A git, file, link,
  workspace or tarball dependency is refused, and so is a package that is
  resolved anywhere else than the registry: the install runs isolated (the
  user's own npm/bun config is never read and the registry is pinned), so the
  default registry is the only host the child can reach.
* no ``overrides`` (npm), no ``resolutions`` (yarn/bun) and no
  ``pnpm.overrides``: every spelling of an override changes what is installed
  behind the lockfile's back. No ``patchedDependencies`` either.
* the install runs in its OWN folder, holding only ``package.json`` and the
  lockfile (the plugin's own ``.npmrc``, ``bunfig.toml`` and code are never
  copied), with the lifecycle scripts disabled and a frozen lockfile.
* only for a CONSENTED plugin (:func:`consent_block`): the install ledger holds
  the user's ``install`` or ``safe_only`` decision for this very tree. Not a
  dangerous-trust record: the install itself runs no plugin code (no scripts, a
  frozen lockfile), so what gates it is the consent, never the absence of a
  dangerous component. A tree that is not consented to, an unattended run or
  ``ZIRO_STRICT_SECURITY`` never runs a package manager.

``node_modules`` is OUTSIDE the trust hash (D103), so installing or repairing
the packages never touches the trust record: ``package.json`` and the lockfile
stay hashed, so the installed tree stays determined by the consented content.

**A node_modules the plugin SHIPS is never kept.** The trust hash excludes
``node_modules``, so a hashed ``hooks.json`` (or an MCP server) could point at
code the user never consented to. :func:`strip_node_modules` removes it from
every staged tree before the content hash is computed and before the tree is
committed, and the packages are rebuilt from the hashed lockfile instead. The
strip FAILS CLOSED: a directory that cannot be read (and a tree that cannot be
walked) is an error, never a skip, because a tree that hides its content
cannot be verified. The ``present`` status therefore only ever applies to a
``node_modules`` Ziro installed itself (the marker it writes next to the tree).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal
from urllib.parse import urlparse

from loguru import logger

from ziro.core.proctree import CREATE_NEW_PROCESS_GROUP, kill_tree, spawning, track, untrack
from ziro.core.rmtree import rmtree as force_rmtree
from ziro.core.safepath import which_on_path
from ziro.plugins.fetchers import NPM_DEFAULT_REGISTRY, npm_isolated_env
from ziro.state.fileio import file_lock


# How long a package manager may run (a frozen lockfile install is quick; a
# hung registry is not).
NODE_INSTALL_TIMEOUT_S: float = 60.0

# The lockfiles Ziro can verify, first present wins.
LOCKFILES: tuple[str, ...] = ("bun.lock", "npm-shrinkwrap.json", "package-lock.json")

# The lockfiles of the tools Ziro does not drive: the tree was resolved by
# another tool, so Ziro does not know what it resolved.
UNSUPPORTED_LOCKFILES: tuple[str, ...] = ("bun.lockb", "yarn.lock", "pnpm-lock.yaml")

# The dependency maps a package.json and a lockfile root are compared through.
DEP_KEYS: tuple[str, ...] = ("dependencies", "devDependencies", "optionalDependencies")

# Every lockfile that makes a plugin a Node plugin (D60): the import note of a
# plugin whose packages are not installed comes from it.
NODE_LOCKFILES: tuple[str, ...] = (
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb",
)

# The registry the packages may come from: the npm/bun DEFAULT registry. The
# install runs isolated (the user's own npm/bun config is never read and the
# registry is pinned in the child's environment), so this is the only host the
# child can reach. A lockfile that resolves a package anywhere else is refused.
DEFAULT_REGISTRY: str = NPM_DEFAULT_REGISTRY

# The hosts a ``resolved`` url may point at (the default registry).
REGISTRY_HOSTS: tuple[str, ...] = ("registry.npmjs.org",)

# The name of the marker file a plugin could SHIP. The record of the packages
# Ziro installed lives OUTSIDE the tree (see :func:`_records_path`), so a shipped
# marker is never honoured; the shared strip removes it anyway, so no tree keeps
# a file that looks like Ziro's own bookkeeping.
MARKER_SUFFIX: str = ".node-deps.json"

# The legacy in-tree marker (the first shape this record had).
LEGACY_MARKER_NAME: str = ".ziro-node-deps"

# The state file that holds the record of every installed tree: it is keyed by
# the install id and lives in the Ziro-owned plugins root, never in (or next to)
# a plugin tree, so a tree can never vouch for its own packages.
RECORD_FILE: str = "node-deps.json"

# The prefix of the folder the install runs in (inside the plugin's slot).
INSTALL_DIR_PREFIX: str = ".node-install-"

# The prefix of the folder the npm/bun config of the install lives in.
CONFIG_DIR_PREFIX: str = ".node-config-"

# An exact version: no range, no tag, no url.
_EXACT = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$")

# A trailing comma of a JSONC file (bun.lock is JSONC).
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")

# The arguments of the two package managers.
_NPM_ARGS: tuple[str, ...] = ("ci", "--ignore-scripts", "--no-audit", "--no-fund")
_BUN_ARGS: tuple[str, ...] = ("install", "--frozen-lockfile", "--ignore-scripts")


@dataclass(frozen=True)
class NodePlan:
    """What a plugin's Node dependencies would be installed with."""
    manager: Literal["npm", "bun"]
    lockfile: Path


@dataclass(frozen=True)
class NodeDepsResult:
    """The outcome of a Node dependency install."""
    status: Literal["absent", "present", "installed", "skipped", "failed"]
    reason: str = ""


# --- reading the tree --------------------------------------------------------

def _read_json(path: Path) -> dict[str, object] | None:
    """A JSON object (None when the file is missing, unreadable or not an object)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_lockfile(path: Path, manager: str) -> tuple[dict[str, object] | None, str]:
    """The parsed lockfile (and the reason when it cannot be parsed).

    ``bun.lock`` is JSONC: the trailing commas are stripped before it is parsed.
    A lockfile that is not valid UTF-8 (a binary one) is a parse failure, never
    an exception."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None, f"{path.name} could not be parsed"
    if manager == "bun":
        # ponytail: trailing-comma strip; a real JSONC parser if bun.lock strings ever contain ",}"
        text = _TRAILING_COMMA.sub(r"\1", text)
    try:
        data = json.loads(text)
    except ValueError:
        return None, f"{path.name} could not be parsed"
    if not isinstance(data, dict):
        return None, f"{path.name} could not be parsed"
    return data, ""


def _dep_map(value: object) -> dict[str, str]:
    """One dependency map as ``{name: spec}`` ({} when it is not a map)."""
    if not isinstance(value, Mapping):
        return {}
    return {str(k): str(v) for k, v in value.items()}


def _version_text(value: object) -> str:
    """A lockfile version as it is shown in a reason (never raises)."""
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value)
    try:
        return json.dumps(value, sort_keys=True, default=str)
    except (TypeError, ValueError):  # pragma: no cover - json.dumps is total here
        return str(value)


def _lock_root(data: Mapping[str, object], manager: str) -> Mapping[str, object]:
    """The root entry of a lockfile (``packages[""]`` for npm, ``workspaces[""]``
    for Bun): the map that holds the direct dependencies."""
    if manager == "bun":
        workspaces = data.get("workspaces")
        root = workspaces.get("") if isinstance(workspaces, Mapping) else None
        return root if isinstance(root, Mapping) else {}
    packages = data.get("packages")
    root = packages.get("") if isinstance(packages, Mapping) else None
    return root if isinstance(root, Mapping) else {}


# --- the rules ---------------------------------------------------------------

def _registry_host(url: str) -> str:
    """The host of a resolved url ("" when it has none, or when parsers could
    disagree about it).

    A backslash is a slash to a WHATWG parser (npm) and userinfo to Python's, so
    ``https://evil.com\\@registry.npmjs.org/x`` names two different hosts: such a
    url, one with userinfo and one with whitespace or a control character has no
    host here."""
    if "\\" in url or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    if "@" in parsed.netloc:
        return ""
    return (parsed.hostname or "").lower().rstrip(".")


def _host_reason(name: str, url: str) -> str:
    """Why a resolved url does not point at the registry ("" when it does)."""
    if _registry_host(url) not in REGISTRY_HOSTS:
        return f"{name} is not downloaded from the npm registry"
    return ""


def _npm_package_reason(name: str, entry: object) -> str:
    """Why one npm lockfile package is not a registry package at an exact
    version ("" when it is one)."""
    if not isinstance(entry, Mapping):
        return f"{name} is not a registry package pinned to an exact version"
    if entry.get("link"):
        # a workspace or a link: the code comes from outside the registry
        return f"{name} is not a registry package pinned to an exact version"
    resolved = entry.get("resolved")
    if isinstance(resolved, str) and resolved:
        if resolved.startswith("http://"):
            return f"{name} is not downloaded over https"
        if not resolved.startswith("https://"):
            # git, file, a tarball path: not a registry package
            return f"{name} is not a registry package pinned to an exact version"
        reason = _host_reason(name, resolved)
        if reason:
            return reason
    elif resolved is not None and not isinstance(resolved, str):
        return f"{name} is not a registry package pinned to an exact version"
    version = entry.get("version")
    if not isinstance(version, str) or not _EXACT.fullmatch(version):
        return f"{name} is not pinned to an exact version"
    return ""


def _bun_package_reason(name: str, entry: object) -> str:
    """Why one Bun lockfile package is not a registry package at an exact
    version ("" when it is one)."""
    if not isinstance(entry, list) or not entry:
        return f"{name} is not a registry package pinned to an exact version"
    ident = entry[0]
    if not isinstance(ident, str) or "@" not in ident:
        return f"{name} is not a registry package pinned to an exact version"
    version = ident.rsplit("@", 1)[1]
    if not _EXACT.fullmatch(version):
        return f"{name} is not pinned to an exact version"
    registry = entry[1] if len(entry) > 1 else ""
    if isinstance(registry, str) and registry:
        if registry.startswith("http://"):
            return f"{name} is not downloaded over https"
        if not registry.startswith("https://"):
            return f"{name} is not a registry package pinned to an exact version"
        reason = _host_reason(name, registry)
        if reason:
            return reason
    elif registry is not None and not isinstance(registry, str):
        return f"{name} is not a registry package pinned to an exact version"
    return ""


def _check_lockfiles(root: Path, names: tuple[str, ...]) -> tuple[NodePlan | None, str]:
    """The plan of the first lockfile of ``names`` that is present.

    The rules of :func:`check_node_install`, for one set of candidates."""
    lockfile: Path | None = None
    manager: Literal["npm", "bun"] = "npm"
    for name in names:
        candidate = root / name
        if candidate.is_file():
            lockfile = candidate
            manager = "bun" if name == "bun.lock" else "npm"
            break
    if lockfile is None:
        return None, ""
    package = _read_json(root / "package.json") or {}
    data, parse_error = _read_lockfile(lockfile, manager)
    if data is None:
        return None, parse_error
    version = data.get("lockfileVersion")
    if manager == "npm":
        if isinstance(version, bool) or not isinstance(version, int) or version not in (2, 3):
            return None, f"{lockfile.name} lockfileVersion {_version_text(version)} is not supported"
    else:
        if isinstance(version, bool) or not isinstance(version, int) or version > 2:
            return None, f"{lockfile.name} lockfileVersion {_version_text(version)} is not supported"
    # every spelling of an override changes what is installed behind the
    # lockfile's back: npm's ``overrides``, yarn/bun's ``resolutions`` and
    # pnpm's ``pnpm.overrides``.
    if "overrides" in package:
        return None, "npm overrides are set"
    if "resolutions" in package:
        return None, "npm overrides are set"
    pnpm = package.get("pnpm")
    if isinstance(pnpm, Mapping) and "overrides" in pnpm:
        return None, "npm overrides are set"
    if "patchedDependencies" in package:
        return None, "patchedDependencies are set"
    if manager == "bun" and "patchedDependencies" in data:
        return None, "patchedDependencies are set"
    root_entry = _lock_root(data, manager)
    for key in DEP_KEYS:
        if _dep_map(package.get(key)) != _dep_map(root_entry.get(key)):
            return None, f"package.json and {lockfile.name} list different dependencies"
    for key in DEP_KEYS:
        for name, spec in sorted(_dep_map(package.get(key)).items()):
            if not _EXACT.fullmatch(spec):
                return None, f"{name} is not pinned to an exact version"
    packages = data.get("packages")
    if not isinstance(packages, Mapping):
        packages = {}
    for key in sorted(packages):
        if key == "":
            continue
        if manager == "npm":
            name = str(key).rsplit("node_modules/", 1)[-1]
            reason = _npm_package_reason(name, packages[key])
        else:
            name = str(key)
            reason = _bun_package_reason(name, packages[key])
        if reason:
            return None, reason
    return NodePlan(manager, lockfile), ""


def check_node_install(plugin_dir: Path) -> tuple[NodePlan | None, str]:
    """What Ziro would install for the plugin in ``plugin_dir``.

    Returns ``(None, "")`` when there is nothing to do (no ``package.json`` or
    no lockfile), ``(None, reason)`` when the plugin is skipped, and
    ``(plan, "")`` when the install may run.

    Pure: it reads files only, and never runs anything."""
    root = Path(plugin_dir)
    if not (root / "package.json").is_file():
        return None, ""
    if not any((root / name).is_file() for name in NODE_LOCKFILES):
        return None, ""
    for name in UNSUPPORTED_LOCKFILES:
        if (root / name).is_file():
            return None, f"{name} is not supported"
    return _check_lockfiles(root, LOCKFILES)


# --- the shipped node_modules ------------------------------------------------

# What a freshly fetched tree must not keep: the directories the trust hash
# skips (D103) that a plugin can ship. Anything the plugin runs from there would
# be code nobody hashed (a shipped ``.git/run.sh`` included: nothing in the engine
# reads an installed tree's ``.git``, and a git source has its version from
# ``rev-parse`` before the strip). The runtime writes its own ``.mcpb-cache``
# only AFTER the commit.
SHIPPED_UNHASHED: frozenset[str] = frozenset({"node_modules", ".mcpb-cache", ".git"})


def _is_marker_file(name: str) -> bool:
    """Whether a file name is one of the marker shapes Ziro used to write.

    The record of the packages Ziro installed lives outside the tree now, so a
    marker file in a tree is never honoured. It is still removed: a tree that
    keeps a file that looks like Ziro's own bookkeeping is a tree that can
    confuse a later reader (and the tree hash would cover it)."""
    lowered = name.casefold()
    return lowered == LEGACY_MARKER_NAME.casefold() or lowered.endswith(MARKER_SUFFIX.casefold())


def holds_shipped_cache(tree: Path) -> bool:
    """Whether the tree holds a ``.mcpb-cache`` (the trust hash excludes it).

    A tree that holds one is consented to with unhashed content in it, so the
    caller strips it and tells the user."""
    root = Path(tree)
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            if entry.name.casefold() == ".mcpb-cache":
                return True
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
            except OSError:
                continue
    return False


def _kept_children(directory: Path, root: Path, keep: frozenset[str]) -> set[str]:
    """The names of the children of ``directory`` that the strip keeps.

    A kept path is relative to the root of the tree (posix), so
    ``{".mcpb-cache/downloads"}`` keeps the download folder of the bundle
    cache when the cache itself is stripped.
    """
    if not keep:
        return set()
    kept: set[str] = set()
    try:
        rel = directory.resolve().relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return kept
    try:
        children = list(directory.iterdir())
    except OSError:
        return kept
    for child in children:
        child_rel = (rel / child.name).as_posix()
        if child_rel in keep:
            kept.add(child.name)
    return kept


def _remove_children(directory: Path, kept: set[str]) -> None:
    """Remove everything in ``directory`` but the kept children."""
    try:
        children = list(directory.iterdir())
    except OSError as exc:
        raise OSError(f"could not read {directory}") from exc
    for child in children:
        if child.name in kept:
            continue
        try:
            if child.is_symlink() or not child.is_dir():
                child.unlink()
            else:
                force_rmtree(child, ignore_errors=True)
                if child.exists():
                    raise OSError(f"could not remove {child}")
        except OSError as exc:
            raise OSError(f"could not remove {child}") from exc


def strip_node_modules(
    tree: Path,
    names: frozenset[str] = frozenset({"node_modules"}),
    *,
    keep: frozenset[str] = frozenset(),
) -> int:
    """Remove every ``node_modules`` directory (and symlink) from a tree.

    ``names`` widens the set of removed names: a freshly fetched tree also loses
    a shipped ``.mcpb-cache`` (see :data:`SHIPPED_UNHASHED`), the other directory
    the trust hash skips that a plugin can choose to ship.

    ``keep`` names the RELATIVE paths (posix, from the root of the tree) that
    survive the strip: the download folder of the bundle cache is plugin
    CONTENT (the trust hash covers it), so a re-consent must not remove it (the
    extracted trees next to it are cache, and they are built again on demand).

    A plugin that SHIPS its packages is never trusted with them: the trust
    hash excludes ``node_modules`` (D103), so a hashed ``hooks.json`` or MCP
    server could point at code the user never consented to. The packages Ziro
    installs are rebuilt from the hashed lockfile instead.

    A marker FILE (the shape the node-deps record used to have) is removed as
    well: the record lives outside the tree now, so a shipped marker is only
    noise that would look like Ziro's own bookkeeping.

    Symlinks are never followed: a ``node_modules`` symlink is removed as a
    link and its target is left alone. The name is matched case-insensitively:
    on a case-insensitive filesystem a ``Node_Modules`` would be loaded as
    ``node_modules``.

    Returns the number of removed entries.

    Raises ``OSError`` when the tree cannot be walked (a directory that cannot
    be read) or when an entry cannot be removed: the caller must then refuse
    the tree. A tree that hides its content cannot be verified, so the walk
    fails closed instead of skipping what it cannot see."""
    root = Path(tree)
    removed = 0
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError as exc:
            raise OSError(f"could not read {current}") from exc
        for entry in entries:
            path = Path(entry.path)
            named = entry.name.casefold() in names
            if not named and not entry.is_dir(follow_symlinks=False) and _is_marker_file(entry.name):
                named = True
            if not named:
                continue
            try:
                if entry.is_symlink():
                    path.unlink()
                elif entry.is_dir(follow_symlinks=False):
                    kept = _kept_children(path, root, keep)
                    if kept:
                        # the folder survives: only what it holds (apart from
                        # the kept subfolders) is removed.
                        _remove_children(path, kept)
                    else:
                        force_rmtree(path, ignore_errors=True)
                        if path.exists():
                            raise OSError(f"could not remove {path}")
                else:
                    path.unlink()
            except OSError as exc:
                raise OSError(f"could not remove {path}") from exc
            removed += 1
        for entry in entries:
            if entry.name.casefold() in names:
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
            except OSError as exc:
                raise OSError(f"could not read {entry.path}") from exc
    return removed


# --- the installed tree ------------------------------------------------------

def _lockfile_digest(lockfile: Path) -> str:
    """The digest of the lockfile that produced an installed tree."""
    try:
        return hashlib.sha256(lockfile.read_bytes()).hexdigest()
    except OSError:
        return ""


def _file_digest(path: Path) -> str:
    """The digest of a file ("" when it cannot be read)."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


# --- the record (OUTSIDE the plugin tree) ------------------------------------

def _records_path() -> Path:
    """The Ziro-owned state file that records what Ziro installed.

    It lives in the user root, never in (or next to) a plugin tree: the tree is
    what a plugin ships, so a record in there could be shipped too and would
    make a planted node_modules pass for Ziro's own."""
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / RECORD_FILE


def _read_records() -> dict[str, dict]:
    """Every recorded install ({} when the file is absent or unreadable)."""
    try:
        data = json.loads(_records_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update_records(change: Callable[[dict[str, dict]], None]) -> None:
    """Re-read the records under their lock, apply ``change``, write them back.

    The file is only written when the change really changed something, so a
    read-only pass never touches it, and the records of trees that are GONE are
    dropped, so the file does not grow without bound. Never raises: a record
    that cannot be written only costs a rebuild."""
    from ziro.state.fileio import atomic_write_json, file_lock

    path = _records_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(path):
            records = _read_records()
            before = json.dumps(records, sort_keys=True, default=str)
            change(records)
            _prune_records(records)
            if json.dumps(records, sort_keys=True, default=str) == before:
                return
            atomic_write_json(path, records)
    except OSError:
        logger.debug("the plugin node-deps record could not be written")


def _prune_records(records: dict[str, dict]) -> None:
    """Drop the records of the trees that are gone (an update orphans them)."""
    for plugin_id, record in list(records.items()):
        if not isinstance(record, Mapping):
            records.pop(plugin_id, None)
            continue
        tree = record.get("path")
        if not isinstance(tree, str) or not tree:
            records.pop(plugin_id, None)
            continue
        try:
            if not Path(tree).is_dir():
                records.pop(plugin_id, None)
        except OSError:
            records.pop(plugin_id, None)


def _same_tree(recorded: object, root: Path) -> bool:
    """Whether a recorded tree path is the tree at hand."""
    if not isinstance(recorded, str) or not recorded:
        return False
    try:
        return Path(recorded).resolve() == root.resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def _installed_by_ziro(plugin_id: str, root: Path) -> bool:
    """Whether the node_modules of the tree is the one Ziro installed.

    The record lives OUTSIDE the tree and is bound to the install id, the tree
    path and the digests of the lockfile and of package.json: a tree (or a
    file next to it) can never vouch for its own packages."""
    modules = root / "node_modules"
    if modules.is_symlink() or not modules.is_dir():
        return False
    record = _read_records().get(plugin_id)
    if not isinstance(record, Mapping):
        return False
    if not _same_tree(record.get("path"), root):
        return False
    name = record.get("lockfile")
    digest = record.get("lockfile_sha256")
    package = record.get("package_sha256")
    if not isinstance(name, str) or not isinstance(digest, str):
        return False
    lockfile = root / name
    if not lockfile.is_file() or _lockfile_digest(lockfile) != digest:
        return False
    if isinstance(package, str) and package != _file_digest(root / "package.json"):
        return False
    return True


def _write_record(plugin_id: str, root: Path, plan: NodePlan) -> None:
    """Record the node_modules Ziro installed for this install id."""
    payload = {
        "path": str(root),
        "lockfile": plan.lockfile.name,
        "lockfile_sha256": _lockfile_digest(plan.lockfile),
        "package_sha256": _file_digest(root / "package.json"),
        "manager": plan.manager,
    }

    def change(records: dict[str, dict]) -> None:
        records[plugin_id] = payload

    _update_records(change)


def forget_record(plugin_id: str) -> None:
    """Drop the record of an install (its tree is gone)."""
    def change(records: dict[str, dict]) -> None:
        records.pop(plugin_id, None)

    _update_records(change)


def _remove_node_modules(plugin_id: str, root: Path) -> None:
    """Remove the node_modules of the tree (the one Ziro did not install)."""
    path = root / "node_modules"
    forget_record(plugin_id)
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        path.unlink()
        return
    if path.is_dir():
        force_rmtree(path)


# --- the install -------------------------------------------------------------

def _skip(reason: str) -> NodeDepsResult:
    """A skipped install (the reason is logged, never printed)."""
    logger.info("the Node dependencies of a plugin were not installed: {}", reason)
    return NodeDepsResult("skipped", reason)


def _failed(reason: str) -> NodeDepsResult:
    """A failed install (the reason is logged, never printed)."""
    logger.info("the Node dependencies of a plugin could not be installed: {}", reason)
    return NodeDepsResult("failed", reason)


def _sweep_install_dirs(slot: Path) -> None:
    """Remove the leftovers of an earlier install (a run that was killed)."""
    try:
        for entry in slot.iterdir():
            if entry.name.startswith(INSTALL_DIR_PREFIX) and entry.is_dir():
                force_rmtree(entry, ignore_errors=True)
    except OSError:
        pass


def _manager_on_path(root: Path, plan: NodePlan) -> tuple[NodePlan, str] | None:
    """The plan of the first lockfile whose manager is installed.

    The lockfile order is fixed (bun, shrinkwrap, package-lock), but a plugin
    that ships both a bun and an npm lockfile is installed with the manager
    that is actually on PATH."""
    for name in LOCKFILES:
        if name == plan.lockfile.name:
            continue
        if not (root / name).is_file():
            continue
        candidate, _ = _check_lockfiles(root, (name,))
        if candidate is None:
            continue
        exe = which_on_path(candidate.manager)
        if exe:
            return candidate, os.path.abspath(exe)
    return None


def _run_manager(
    exe: str, args: tuple[str, ...], folder: Path, env: Mapping[str, str],
) -> tuple[int, str, str, bool]:
    """Run the package manager: ``(exit code, stdout, stderr, timed out)``.

    The child runs in its own process group, so a timeout kills the whole
    tree: a bare kill would leave the grandchildren of a hung (or hostile)
    package manager running."""
    with spawning():
        proc = subprocess.Popen(
            [exe, *args],
            cwd=str(folder),
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=os.name != "nt",
            creationflags=CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        track(proc)  # a hangup or a quit kills it with the rest of the session's children
    try:
        out, err = proc.communicate(timeout=NODE_INSTALL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001 - the process is already killed
            pass
        return -1, "", "", True
    finally:
        untrack(proc)
    return proc.returncode, out or "", err or "", False


def _log_stderr(manager: str, err: str) -> None:
    """Log the last lines of the package manager's stderr (never its stdout)."""
    lines = [line.strip() for line in err.splitlines() if line.strip()]
    if not lines:
        return
    logger.info("{} said: {}", manager, " | ".join(lines[-5:])[:500])


def consent_block(plugin_id: str, root: Path, *, headless: bool = False) -> str:
    """Why the packages of this plugin may not be installed, or ``""`` when they may.

    The ONE gate of every path (install, ``retrust``, session repair, auto-update):
    strict security and a headless run never run a package manager; otherwise the
    ledger must hold an ``install`` or ``safe_only`` decision that is not waiting
    for a renewal and that still matches the tree (the content hash, and the trust
    record when the plugin has one)."""
    from ziro.core import trust
    from ziro.plugins import installer

    if trust.strict_security():
        return "blocked by strict security"
    if headless:
        return "not installed in a non-interactive run"
    from ziro.plugins import marketplace

    if marketplace.check_source_host({"source": "url", "url": DEFAULT_REGISTRY}):
        # the registry is a host the install talks to: a host policy that covers it applies (like the npm source kind)
        return "the npm registry is blocked by the marketplace policy"
    entry = installer.list_installed().get(plugin_id)
    if isinstance(entry, dict) and "consent" not in entry:
        # an entry written before the field existed: the one-time backfill (a no-op otherwise)
        installer.backfill_consent(plugin_id)
        entry = installer.list_installed().get(plugin_id)
    if not isinstance(entry, dict) or entry.get("consent") not in ("install", "safe_only"):
        return "not consented"
    if (entry.get("pending_trust")
            or trust.plugin_content_hash(root) != entry.get("content_hash")
            or (entry.get("trusted") and not trust.is_plugin_trusted(plugin_id, root))):
        return "consent needs renewal"
    return ""


def install_node_deps(plugin_id: str, plugin_dir: Path, *, headless: bool = False) -> NodeDepsResult:
    """Install the Node dependencies of a plugin, under the D93 rules.

    ``absent`` when the plugin is not a Node plugin, ``present`` when the
    ``node_modules`` in the tree is the one Ziro installed, ``installed`` after
    a successful run, and ``skipped``/``failed`` with the reason otherwise.
    Never raises."""
    root = Path(plugin_dir)
    try:
        plan, reason = check_node_install(root)
        if plan is None and not reason:
            return NodeDepsResult("absent")
        # The consent check comes FIRST: a tree Ziro may not touch is never
        # touched, not even to remove a node_modules it does not own.
        blocked = consent_block(plugin_id, root, headless=headless)
        if blocked:
            return _skip(blocked)
        if plan is None:
            return _skip(reason)
        # ONE install per plugin at a time (this process's repair thread, an interactive update and a
        # second Ziro process all end here): the sweep below would delete a running install's folder.
        with _install_lock(root.parent):
            return _install_locked(plugin_id, root, plan)
    except Exception as exc:  # noqa: BLE001 - the packages are never worth an exception
        return _failed(str(exc))


def _install_lock(slot: Path) -> "contextlib.AbstractContextManager[None]":
    """The cross-process lock of one plugin slot's Node install (the lock file lives outside the tree)."""
    from ziro.core.paths import resolve_user_root

    name = hashlib.sha256(str(slot.resolve()).encode()).hexdigest()[:24]
    return file_lock(slot / INSTALL_DIR_PREFIX, lock_path=resolve_user_root() / "locks" / f"node-install-{name}.lock")


def _install_locked(plugin_id: str, root: Path, plan: NodePlan) -> NodeDepsResult:
    """The install proper, under :func:`_install_lock`. Never raises."""
    try:
        if _installed_by_ziro(plugin_id, root):
            return NodeDepsResult("present")
        # A node_modules Ziro did not install is removed: the packages are
        # rebuilt from the hashed lockfile.
        _remove_node_modules(plugin_id, root)
        exe = which_on_path(plan.manager)
        if exe:
            # absolute: a relative PATH entry would be resolved against the
            # folder the install runs in.
            exe = os.path.abspath(exe)
        else:
            found = _manager_on_path(root, plan)
            if found is None:
                return _skip(f"{plan.manager} not found on PATH")
            plan, exe = found
        args = _NPM_ARGS if plan.manager == "npm" else _BUN_ARGS
        _sweep_install_dirs(root.parent)
        with tempfile.TemporaryDirectory(
            prefix=INSTALL_DIR_PREFIX, dir=root.parent, ignore_cleanup_errors=True
        ) as tmp:
            folder = Path(tmp)
            shutil.copy2(root / "package.json", folder / "package.json")
            shutil.copy2(plan.lockfile, folder / plan.lockfile.name)
            # the npm/bun config lives in its own folder: the install folder
            # holds the package.json and the lockfile, nothing else.
            with tempfile.TemporaryDirectory(
                prefix=CONFIG_DIR_PREFIX, dir=root.parent, ignore_cleanup_errors=True
            ) as cfg:
                env = npm_isolated_env(folder, config_dir=Path(cfg))
                env["npm_config_registry"] = DEFAULT_REGISTRY
                env["BUN_CONFIG_REGISTRY"] = DEFAULT_REGISTRY
                code, _out, err, timed_out = _run_manager(exe, args, folder, env)
            if timed_out:
                return _failed(f"{plan.manager} timed out after {NODE_INSTALL_TIMEOUT_S:g} s")
            if code != 0:
                _log_stderr(plan.manager, err)
                return _failed(f"{plan.manager} exited with code {code}")
            produced = folder / "node_modules"
            if not produced.is_dir():
                return _failed("node_modules was not created")
            destination = root / "node_modules"
            if destination.exists() or destination.is_symlink():
                # something else put a node_modules there while the install
                # ran: it is never moved into.
                return _failed("node_modules already exists")
            # node_modules is outside the trust hash (D103): moving it in never
            # touches the trust record.
            shutil.move(str(produced), str(destination))
            _write_record(plugin_id, root, plan)
        return NodeDepsResult("installed")
    except Exception as exc:  # noqa: BLE001 - the packages are never worth an exception
        return _failed(str(exc))


def prepare_node_deps(plugin_id: str, plugin_dir: Path, *, headless: bool = False) -> NodeDepsResult:
    """Strip what the plugin ships and install its packages.

    The ONE path of the install (``installer.commit``) and of the re-consent
    (``installer.retrust``): the strip comes first, so a tree that still ships
    its packages never keeps them, and the packages are rebuilt from the hashed
    lockfile. Never raises."""
    try:
        with _install_lock(Path(plugin_dir).parent):  # the strip and the install are one step per plugin
            strip_node_modules(plugin_dir)
            return install_node_deps(plugin_id, plugin_dir, headless=headless)
    except OSError as exc:
        return _failed(f"the shipped node_modules could not be removed: {exc}")


def ensure_enabled_node_deps(stop: "threading.Event | None" = None) -> list[str]:
    """Install the Node dependencies of every ENABLED plugin that misses them.

    Only the plugins in the install ledger are visited (a Claude Code install
    is never touched: Claude Code installed its own packages). A plugin whose
    node_modules is the one Ziro installed is left alone; any other one is
    removed and rebuilt. Returns one notice per plugin whose packages were
    installed. ``stop`` ends the pass between two plugins (the session is over)."""
    from ziro.plugins import discovery, installer

    notices: list[str] = []
    try:
        ledger = installer.list_installed()
    except Exception:  # noqa: BLE001 - a broken ledger never crashes a session
        return notices
    try:
        state = discovery.load_enabled_state(strict=True)
    except Exception:  # noqa: BLE001 - disable flags that cannot be read: install nothing for any plugin
        return notices
    for plugin_id in sorted(ledger):
        if stop is not None and stop.is_set():
            break
        entry = ledger[plugin_id]
        if not isinstance(entry, dict):
            continue
        if not state.get(plugin_id, True):
            continue
        raw = entry.get("path")
        if not isinstance(raw, str) or not raw:
            continue
        path = Path(raw)
        try:
            if not path.is_dir():
                continue
            if not (path / "package.json").is_file():
                continue
        except OSError:
            continue
        result = install_node_deps(plugin_id, path)
        if result.status == "installed":
            notices.append(
                f"Plugin dependencies installed: {plugin_id.rsplit('/', 1)[-1]}. "
                "Run /reload-plugins to apply")
    return notices
