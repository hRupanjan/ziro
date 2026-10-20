"""The restricted Node dependency install of a Ziro-installed plugin (D93).

Claude Code installs the Node packages of a plugin itself. Ziro does it too, but
only for the plugins IT installed (the ones in the install ledger), and only
under strict rules:

* only a lockfile Ziro can verify: ``bun.lock``, ``npm-shrinkwrap.json`` or
  ``package-lock.json``. A tree resolved by another tool (``yarn.lock``,
  ``pnpm-lock.yaml``, ``bun.lockb``) is skipped: its resolution is not the one
  the lockfile states.
* every dependency is pinned to an EXACT version and is downloaded over https
  from a registry. A git, file, link, workspace or tarball dependency is
  refused.
* no ``overrides`` and no ``patchedDependencies``: both change what is installed
  behind the lockfile's back.
* the install runs in its OWN folder, holding only ``package.json`` and the
  lockfile (the plugin's own ``.npmrc``, ``bunfig.toml`` and code are never
  copied), with the lifecycle scripts disabled and a frozen lockfile.
* only for a TRUSTED plugin: an untrusted plugin, an unattended run or
  ``ZIRO_STRICT_SECURITY`` never runs a package manager.

``node_modules`` is OUTSIDE the trust hash (D103), so installing or repairing
the packages never touches the trust record: ``package.json`` and the lockfile
stay hashed, so the installed tree stays determined by the consented content.

**A node_modules the plugin SHIPS is never kept.** The trust hash excludes
``node_modules``, so a hashed ``hooks.json`` (or an MCP server) could point at
code the user never consented to. :func:`strip_node_modules` removes it from
every staged tree before the content hash is computed and before the tree is
committed, and the packages are rebuilt from the hashed lockfile instead. The
``present`` status therefore only ever applies to a ``node_modules`` Ziro
installed itself.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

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

    ``bun.lock`` is JSONC: the trailing commas are stripped before it is parsed."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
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
    elif registry is not None and not isinstance(registry, str):
        return f"{name} is not a registry package pinned to an exact version"
    return ""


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
    lockfile: Path | None = None
    manager: Literal["npm", "bun"] = "npm"
    for name in LOCKFILES:
        candidate = root / name
        if candidate.is_file():
            lockfile = candidate
            manager = "bun" if name == "bun.lock" else "npm"
            break
    if lockfile is None:  # pragma: no cover - the check above guarantees one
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
    if "overrides" in package:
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


# --- the shipped node_modules ------------------------------------------------

def strip_node_modules(tree: Path) -> int:
    """Remove every ``node_modules`` directory (and symlink) from a tree.

    A plugin that SHIPS its packages is never trusted with them: the trust
    hash excludes ``node_modules`` (D103), so a hashed ``hooks.json`` or MCP
    server could point at code the user never consented to. The packages Ziro
    installs are rebuilt from the hashed lockfile instead.

    Symlinks are never followed: a ``node_modules`` symlink is removed as a
    link and its target is left alone. Returns the number of removed entries.

    Raises ``OSError`` when a directory could not be removed (the caller must
    then refuse the tree: a tree that still ships its packages is not safe)."""
    root = Path(tree)
    removed = 0
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            if entry.name != "node_modules":
                continue
            path = Path(entry.path)
            if entry.is_symlink():
                path.unlink()
            elif entry.is_dir(follow_symlinks=False):
                shutil.rmtree(path, ignore_errors=True)
                if path.exists():
                    raise OSError(f"the shipped node_modules could not be removed: {path}")
            else:
                path.unlink()
            removed += 1
        for entry in entries:
            if entry.name == "node_modules":
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
            except OSError:
                continue
    return removed


# --- the install -------------------------------------------------------------

def _skip(reason: str) -> NodeDepsResult:
    """A skipped install (the reason is logged, never printed)."""
    logger.info("the Node dependencies of a plugin were not installed: %s", reason)
    return NodeDepsResult("skipped", reason)


def _failed(reason: str) -> NodeDepsResult:
    """A failed install (the reason is logged, never printed)."""
    logger.info("the Node dependencies of a plugin could not be installed: %s", reason)
    return NodeDepsResult("failed", reason)


def install_node_deps(plugin_id: str, plugin_dir: Path) -> NodeDepsResult:
    """Install the Node dependencies of a plugin, under the D93 rules.

    ``absent`` when the plugin is not a Node plugin, ``present`` when its
    ``node_modules`` is already there, ``installed`` after a successful run,
    and ``skipped``/``failed`` with the reason otherwise. Never raises."""
    root = Path(plugin_dir)
    try:
        plan, reason = check_node_install(root)
        if plan is None and not reason:
            return NodeDepsResult("absent")
        if (root / "node_modules").exists():
            return NodeDepsResult("present")
        from ziro.core import trust

        if not trust.plugin_dangerous_allowed(plugin_id, root):
            return _skip("plugin is not trusted")
        if plan is None:
            return _skip(reason)
        exe = shutil.which(plan.manager)
        if not exe:
            return _skip(f"{plan.manager} not found on PATH")
        args = _NPM_ARGS if plan.manager == "npm" else _BUN_ARGS
        with tempfile.TemporaryDirectory(
            prefix=".node-install-", dir=root.parent, ignore_cleanup_errors=True
        ) as tmp:
            folder = Path(tmp)
            shutil.copy2(root / "package.json", folder / "package.json")
            shutil.copy2(plan.lockfile, folder / plan.lockfile.name)
            try:
                done = subprocess.run(
                    [exe, *args], cwd=folder, capture_output=True, text=True,
                    timeout=NODE_INSTALL_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                return _failed(f"{plan.manager} timed out after {NODE_INSTALL_TIMEOUT_S:g} s")
            except OSError as exc:
                return _failed(str(exc))
            if done.returncode != 0:
                return _failed(f"{plan.manager} exited with code {done.returncode}")
            produced = folder / "node_modules"
            if not produced.is_dir():
                return _failed("node_modules was not created")
            # node_modules is outside the trust hash (D103): moving it in never
            # touches the trust record.
            shutil.move(str(produced), str(root / "node_modules"))
        return NodeDepsResult("installed")
    except OSError as exc:
        return _failed(str(exc))


def ensure_enabled_node_deps() -> list[str]:
    """Install the Node dependencies of every ENABLED plugin that misses them.

    Only the plugins in the install ledger are visited (a Claude Code install
    is never touched: Claude Code installed its own packages). Returns one
    notice per plugin whose packages were installed."""
    from ziro.plugins import discovery, installer

    notices: list[str] = []
    try:
        ledger = installer.list_installed()
    except Exception:  # noqa: BLE001 - a broken ledger never crashes a session
        return notices
    try:
        state = discovery.load_enabled_state()
    except Exception:  # noqa: BLE001
        state = {}
    for plugin_id in sorted(ledger):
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
            if not (path / "package.json").is_file() or (path / "node_modules").exists():
                continue
        except OSError:
            continue
        result = install_node_deps(plugin_id, path)
        if result.status == "installed":
            notices.append(
                f"Plugin dependencies installed: {plugin_id.rsplit('/', 1)[-1]}. "
                "Run /reload-plugins to apply")
    return notices
