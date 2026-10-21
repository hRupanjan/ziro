"""MCP bundle archives (``.mcpb`` / ``.dxt``): safe extraction and manifest translation.

Decisions 12 to 14 of the PR 6 plan. A bundle is an UNTRUSTED archive that
ships an MCP server, so this module treats every byte of it as hostile:

* The extraction goes ONLY through PR 5's :func:`ziro.plugins.fetchers.safe_extract`
  (the D60 caps: the entry count, the file size, the total size and the
  compression ratio, every name through ``check_rel_path``, and no link, no
  device file and no duplicate). ``zipfile.extractall`` is never used. The
  caps live in PR 5's fetcher, one copy only; this module adds none.
* The extraction is ATOMIC: the tree is built in ``<dest>.tmp`` and moved into
  place with a single rename, so a failed or a half-finished extraction never
  leaves a usable tree behind.
* The extraction is BOUND to the bytes of the archive it came from. The
  extraction directory is named after the archive's sha256 and carries a
  marker file with the full digest AND the digest of every file the
  extraction produced. A tree whose marker is missing, does not match the
  archive, or whose files were edited after the extraction is extracted
  again, so nothing is ever run from an extraction that does not correspond to
  the archive the consent covers (the archive itself is plugin content, or a
  download under ``.mcpb-cache/downloads/``, so the consent covers its bytes).
* The manifest is untrusted too. Its values are plain strings, lists of
  strings and mappings of strings to strings. A command and its arguments stay
  SEPARATE (an argv list, never a shell string), and the ``${...}``
  expansion is closed: the bundle path variables come from a fixed table and
  the plugin variables from PR 1's ``expand_plugin_vars``. An unknown name (a
  ``${user_config.KEY}`` one, for example) stays exactly as written, so no
  environment variable and no shell syntax can enter a command.

Every function here returns an error STRING (or ``None``) instead of raising,
so an import never raises. The only exception is a corrupt archive inside the
fetcher, which is a ``FetchError`` and is turned into a string here.

Import-light: the standard library only. PR 5's fetcher and PR 1's vars are
imported inside the functions that need them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from loguru import logger

if TYPE_CHECKING:  # pragma: no cover - the models are only needed for the types
    from ziro.plugins.models import Plugin, PluginComponent

__all__ = [
    "BUNDLE_SUFFIXES",
    "CACHE_DIR",
    "archive_path",
    "bundle_cache_dir",
    "bundle_ref",
    "bundle_server_config",
    "default_values",
    "ensure_extracted",
    "extracted_dir",
    "is_url",
    "read_bundle_manifest",
    "required_keys",
    "safe_extract",
    "substitute",
]

# The bundle suffixes Claude Code accepts (case-insensitive on the wire).
BUNDLE_SUFFIXES = (".mcpb", ".dxt")
# The cache dir inside a plugin tree (D81: a Claude Code install never writes
# inside its own tree, its cache lives in the Ziro data dir instead).
CACHE_DIR = ".mcpb-cache"
# The cache dir in the Ziro data dir (the same cache, outside any plugin tree).
DATA_CACHE_DIR = "mcpb-cache"

# The manifest of a bundle is a small JSON file. A bigger one is refused
# (the archive caps allow a 512 MiB file, which is no manifest).
MAX_MANIFEST_BYTES = 1024 * 1024

_CHUNK_BYTES = 1024 * 1024
# The marker that ties an extracted tree to the archive it came from.
_MARKER_NAME = ".ziro-bundle-sha256"
# The one variable pattern: ``${name}``. The name is looked up in a closed
# table, never in the environment.
_VAR_RE = re.compile(r"\$\{([^}]+)\}")
# Any C0 control character (and DEL): a value that holds one can never reach
# an argv list or an environment.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _has_control_chars(value: str) -> bool:
    """Whether a string holds a control character (or a DEL)."""
    return bool(_CONTROL_RE.search(value))


# --- the bundle marker --------------------------------------------------------


def bundle_ref(comp: "PluginComponent") -> str | None:
    """The bundle reference of a component, or ``None`` when it is not a bundle.

    PR 1's marker: a ``mcp_server`` component whose payload holds a ``source``
    string and no server configuration. A component that already carries a
    configuration is not a bundle reference any more.
    """
    if comp.kind != "mcp_server":
        return None
    payload = comp.payload
    if not isinstance(payload, Mapping):
        return None
    src = payload.get("source")
    if not isinstance(src, str) or not src.strip():
        return None
    if "config" in payload and payload["config"] != {}:
        return None
    return src


def is_url(ref: str) -> bool:
    """Whether a bundle reference is a URL (only ``https://`` is one)."""
    return ref.startswith("https://")


def bundle_cache_dir(plugin_dir: Path, plugin: "Plugin") -> Path:
    """Where the bundles of a plugin are cached (decision 12, D81).

    A Claude Code install never writes inside ``~/.claude/plugins/...``, so its
    cache is the Ziro data dir. Every other origin caches inside the plugin
    tree, under ``.mcpb-cache/``.
    """
    if plugin.origin == "claude-code":
        from ziro.plugins.vars import plugin_data_dir

        return plugin_data_dir(plugin.id) / DATA_CACHE_DIR
    return plugin_dir / CACHE_DIR


def _url_suffix(ref: str) -> str:
    """The suffix of a bundle URL (the query is ignored)."""
    try:
        path = urlsplit(ref).path
    except ValueError:  # a malformed authority
        path = ""
    return ".dxt" if path.lower().endswith(".dxt") else ".mcpb"


def archive_path(plugin_dir: Path, ref: str, cache: Path) -> Path | None:
    """The archive a reference points at, or ``None`` when it points nowhere.

    A URL has no file yet: the path is where the download goes (PR 5's
    installer puts it there, decision 14). A local reference resolves against
    the plugin dir and is refused when it leaves the tree.
    """
    if is_url(ref):
        digest = hashlib.sha256(ref.encode()).hexdigest()[:16]
        return cache / "downloads" / f"{digest}{_url_suffix(ref)}"
    try:
        root = plugin_dir.resolve()
        candidate = (plugin_dir / ref).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not candidate.is_relative_to(root):
        return None
    return candidate


def _archive_sha256(archive: Path) -> str:
    """The sha256 of the archive bytes (streamed, so a big file costs no memory)."""
    digest = hashlib.sha256()
    try:
        with archive.open("rb") as fh:
            for chunk in iter(lambda: fh.read(_CHUNK_BYTES), b""):
                digest.update(chunk)
    except OSError as exc:
        from ziro.plugins.fetchers import FetchError

        raise FetchError(f"could not read the bundle archive: {exc}") from None
    return digest.hexdigest()


def extracted_dir(cache: Path, archive: Path) -> Path:
    """Where the extraction of an archive goes.

    The name carries the sha256 of the archive bytes, so a different archive
    never reuses the tree of another one.
    """
    return cache / f"{archive.stem}-{_archive_sha256(archive)[:12]}"


# --- the extraction -----------------------------------------------------------


def _marker_path(dest: Path) -> Path:
    return dest / _MARKER_NAME


def _file_digest(path: Path) -> str:
    """The sha256 of a file (streamed, so a big file costs no memory)."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_manifest(root: Path) -> list[str]:
    """``<sha256>  <relative path>`` for every file of an extracted tree.

    The marker holds this list, so a file that was EDITED after the extraction
    is detected (a file that was ADDED is not: a server may write its own
    state next to its code).
    """
    out: list[str] = []
    try:
        files = sorted(p for p in root.rglob("*") if p.is_file() and p.name != _MARKER_NAME)
    except OSError:  # pragma: no cover - an unreadable tree is not a tree
        return out
    for path in files:
        try:
            rel = path.relative_to(root).as_posix()
            out.append(f"{_file_digest(path)}  {rel}")
        except (OSError, ValueError):  # pragma: no cover - a file that cannot be read
            continue
    return out


def _write_marker(dest: Path, digest: str) -> None:
    """Write the marker of an extracted tree (the archive digest and the files)."""
    try:
        lines = [digest, *_tree_manifest(dest)]
        _marker_path(dest).write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:  # pragma: no cover - the tree stays, it is extracted again
        logger.debug("the bundle marker could not be written: {}", exc)


def _marker_matches(dest: Path, digest: str) -> bool:
    """Whether an extracted tree is the one of the archive with this digest.

    The marker holds the digest of the archive AND the digest of every file the
    extraction produced, so a tree that was edited after the extraction is
    refused (it is extracted again instead of being run).
    """
    try:
        text = _marker_path(dest).read_text(encoding="utf-8")
    except OSError:
        return False
    lines = text.splitlines()
    if not lines or lines[0].strip() != digest:
        return False
    recorded = lines[1:]
    if not recorded:
        # a marker without the file list is not enough: the tree could have
        # been edited
        return False
    for line in recorded:
        parts = line.split("  ", 1)
        if len(parts) != 2:
            return False
        want, rel = parts
        path = dest / rel
        try:
            # a recorded path stays inside the tree: a marker that names a file
            # outside it is not a marker this module wrote
            if not path.resolve().is_relative_to(dest.resolve()):
                return False
            if not path.is_file() or _file_digest(path) != want:
                return False
        except (OSError, RuntimeError, ValueError):
            return False
    return True


def _remove_path(path: Path) -> None:
    """Remove a file or a tree, ignoring what cannot be removed."""
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:  # pragma: no cover - the caller checks the result anyway
        logger.debug("the bundle path {} could not be removed: {}", path, exc)


def safe_extract(archive: Path, dest: Path) -> str | None:
    """Extract a bundle archive into ``dest``; the error text or ``None``.

    The extraction is PR 5's :func:`fetchers.safe_extract` (the D60 caps), into
    ``<dest>.tmp``, and the tree is moved into place with one rename. A hostile
    archive (a zip-slip name, a link, a device file, too many entries, too
    much data, too high a ratio) is refused as a whole: the temporary tree is
    removed and ``dest`` never appears.

    The tree carries a marker with the digest of the archive it came from, so
    :func:`ensure_extracted` can tell it from a tree of another archive.
    """
    from ziro.plugins import fetchers

    try:
        is_zip = zipfile.is_zipfile(archive)
    except (OSError, RuntimeError, ValueError):
        is_zip = False
    if not is_zip:
        return "not a zip archive"
    try:
        digest = _archive_sha256(archive)
    except Exception as exc:  # noqa: BLE001 - an unreadable archive is an error text
        return str(exc)
    tmp = dest.with_name(dest.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        fetchers.safe_extract(archive, tmp, strip_top=False)
    except (fetchers.FetchError, OSError) as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        return str(exc)
    if dest.exists():
        if dest.is_dir() and not dest.is_symlink():
            # Another process won the race: its tree is the one that stays.
            shutil.rmtree(tmp, ignore_errors=True)
            return None
        # Something that is not a tree sits where the tree goes: it is removed.
        _remove_path(dest)
    try:
        tmp.replace(dest)
    except OSError as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        return str(exc)
    _write_marker(dest, digest)
    return None


def ensure_extracted(cache: Path, archive: Path) -> tuple[Path | None, str | None]:
    """The extracted tree of an archive, extracted once.

    An existing tree is reused only when it holds a ``manifest.json`` AND its
    marker matches the digest of the archive: a tree that does not come from
    these bytes is extracted again. The error text or ``None`` is returned.
    """
    try:
        dest = extracted_dir(cache, archive)
        digest = _archive_sha256(archive)
    except Exception as exc:  # noqa: BLE001 - an unreadable archive is a note, not a crash
        return None, str(exc)
    if (dest / "manifest.json").is_file() and _marker_matches(dest, digest):
        return dest, None
    if dest.exists():
        # The tree does not come from these bytes: it is removed and built again.
        _remove_path(dest)
    error = safe_extract(archive, dest)
    if error is not None:
        return None, error
    return dest, None


# --- the manifest -------------------------------------------------------------


def read_bundle_manifest(root: Path) -> tuple[dict[str, object] | None, str | None]:
    """The ``manifest.json`` of an extracted bundle, or the error text.

    The manifest must be a JSON object with a non-empty ``name``: a bundle
    without a name has no server to surface.
    """
    path = root / "manifest.json"
    try:
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise OSError("the manifest is too large")
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug("the bundle manifest of {} could not be read: {}", root, exc)
        return None, "manifest.json is missing or has no name"
    if not isinstance(raw, dict):
        return None, "manifest.json is missing or has no name"
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, "manifest.json is missing or has no name"
    return raw, None


def _path_vars(root: Path) -> dict[str, str]:
    """The bundle path variables (the closed table of decision 12)."""
    home = Path.home().as_posix()
    return {
        "__dirname": root.as_posix(),
        "HOME": home,
        "DESKTOP": f"{home}/Desktop",
        "DOCUMENTS": f"{home}/Documents",
        "DOWNLOADS": f"{home}/Downloads",
        "pathSeparator": os.sep,
        "/": os.sep,
    }


def _expand_text(
    text: str,
    table: Mapping[str, str],
    plugin: "Plugin | None",
    plugin_root: Path | None,
    project_dir: Path | None,
) -> str:
    """The variables of one string: the bundle table, then the plugin variables.

    The bundle table is CLOSED: a name that is not in it stays exactly as
    written, so no environment variable and no shell syntax can enter a
    command. The plugin variables (``${CLAUDE_PLUGIN_ROOT}`` and friends) are
    expanded by PR 1's ``expand_plugin_vars``, and only when a plugin context
    is given; a ``${user_config.KEY}`` stays literal (it is filled in later,
    from the user's own values).
    """
    out = _VAR_RE.sub(lambda m: table.get(m.group(1), m.group(0)), text)
    if plugin is None or "${" not in out:
        return out
    from ziro.plugins.vars import expand_plugin_vars

    try:
        return expand_plugin_vars(
            out,
            plugin_root=plugin_root if plugin_root is not None else Path.cwd(),
            plugin_id=plugin.id,
            project_dir=project_dir if project_dir is not None else _workspace_root(),
            extra=dict(table),
        )
    except Exception as exc:  # noqa: BLE001 - a variable that cannot expand stays literal
        logger.debug("a bundle variable could not be expanded: {}", exc)
        return out


def _workspace_root() -> Path:
    """The workspace root (the anchor of the plugin variables)."""
    from ziro.core.paths import resolve_workspace_root

    try:
        return resolve_workspace_root()
    except Exception:  # noqa: BLE001 - the workspace is optional
        return Path.cwd()


def substitute(
    value: object,
    table: Mapping[str, str],
    *,
    plugin: "Plugin | None" = None,
    plugin_root: Path | None = None,
    project_dir: Path | None = None,
) -> object:
    """Replace the ``${name}`` variables of a value, recursively.

    Only the names of ``table`` (and, with a plugin context, the plugin
    variables) are replaced; every other ``${...}`` stays exactly as written
    (a ``${user_config.KEY}`` one is filled in later, from the user's own
    values). The process environment is never read.
    """
    if isinstance(value, str):
        return _expand_text(value, table, plugin, plugin_root, project_dir)
    if isinstance(value, list):
        return [
            substitute(item, table, plugin=plugin, plugin_root=plugin_root, project_dir=project_dir)
            for item in value
        ]
    if isinstance(value, dict):
        return {
            key: substitute(item, table, plugin=plugin, plugin_root=plugin_root, project_dir=project_dir)
            for key, item in value.items()
        }
    return value


def _mcp_config(manifest: Mapping[str, object]) -> Mapping[str, object] | None:
    """The ``server.mcp_config`` of a manifest, or ``None``."""
    server = manifest.get("server")
    if not isinstance(server, Mapping):
        return None
    mc = server.get("mcp_config")
    if not isinstance(mc, Mapping):
        return None
    return mc


def _merge_platform(cfg: dict[str, object]) -> dict[str, object]:
    """Merge ``platform_overrides[sys.platform]`` over the base config.

    The values of the platform override replace the base ones, except for
    ``env``, which is merged key-wise (the base keys stay).
    """
    overrides = cfg.pop("platform_overrides", None)
    if not isinstance(overrides, Mapping):
        return cfg
    platform = overrides.get(sys.platform)
    if not isinstance(platform, Mapping):
        return cfg
    env = cfg.get("env")
    merged_env: dict[str, object] = dict(env) if isinstance(env, Mapping) else {}
    for key, value in platform.items():
        if key == "env" and isinstance(value, Mapping):
            for env_key, env_value in value.items():
                merged_env[str(env_key)] = env_value
            continue
        cfg[str(key)] = value
    if merged_env:
        cfg["env"] = merged_env
    return cfg


def _as_arg(value: object) -> str | None:
    """One argument as a string, or ``None`` when it cannot be one."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return None


def bundle_server_config(
    manifest: Mapping[str, object],
    root: Path,
    *,
    plugin: "Plugin | None" = None,
    plugin_root: Path | None = None,
) -> tuple[dict[str, object] | None, str | None]:
    """The Claude Code shaped server config of a bundle manifest.

    The result is ``{"command", "args", "env"}``: a command and its arguments
    stay SEPARATE, so nothing a manifest holds can become a shell string. The
    error text (or ``None``) is returned when the manifest has no usable
    server.
    """
    label = ""
    name = manifest.get("name") if isinstance(manifest, Mapping) else None
    if isinstance(name, str):
        label = name
    mc = _mcp_config(manifest)
    if mc is None:
        return None, f"Bundled MCP server {label} has no server.mcp_config"
    cfg: dict[str, object] = {str(key): value for key, value in mc.items()}
    cfg = _merge_platform(cfg)
    command = cfg.get("command")
    if not isinstance(command, str) or not command.strip() or _has_control_chars(command):
        return None, f"Bundled MCP server {label} has no server.mcp_config"
    raw_args = cfg.get("args")
    args: list[str] = []
    if isinstance(raw_args, list):
        for item in raw_args:
            text = _as_arg(item)
            if text is None or _has_control_chars(text):
                continue
            args.append(text)
    raw_env = cfg.get("env")
    env: dict[str, str] = {}
    if isinstance(raw_env, Mapping):
        for key, value in raw_env.items():
            if not isinstance(key, str) or _has_control_chars(key):
                continue
            text = _as_arg(value)
            if text is None or _has_control_chars(text):
                continue
            env[key] = text
    out: dict[str, object] = {"command": command, "args": args}
    if env:
        out["env"] = env
    substituted = substitute(out, _path_vars(root), plugin=plugin, plugin_root=plugin_root)
    if not isinstance(substituted, dict):  # pragma: no cover - substitute keeps the dict
        return None, f"Bundled MCP server {label} has no server.mcp_config"
    return substituted, None


def _user_options(manifest: Mapping[str, object]) -> dict[str, Mapping[str, object]]:
    """The ``user_config`` options of a manifest, in manifest order."""
    raw = manifest.get("user_config")
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Mapping[str, object]] = {}
    for key, value in raw.items():
        if isinstance(value, Mapping):
            out[str(key)] = value
    return out


def required_keys(manifest: Mapping[str, object]) -> list[str]:
    """The option keys that need a value before the server can start."""
    out: list[str] = []
    for key, option in _user_options(manifest).items():
        if option.get("required") is True and option.get("default") in (None, ""):
            out.append(key)
    return out


def default_values(
    manifest: Mapping[str, object],
    root: Path,
    *,
    plugin: "Plugin | None" = None,
    plugin_root: Path | None = None,
) -> dict[str, str]:
    """The default value of every option that has one."""
    out: dict[str, str] = {}
    for key, option in _user_options(manifest).items():
        default = option.get("default")
        if default is None:
            continue
        if isinstance(default, str):
            value = default
        else:
            try:
                value = json.dumps(default, default=str)
            except (TypeError, ValueError):  # pragma: no cover - json never fails here
                value = str(default)
        out[key] = value
    substituted = substitute(out, _path_vars(root), plugin=plugin, plugin_root=plugin_root)
    if not isinstance(substituted, dict):  # pragma: no cover - substitute keeps the dict
        return {}
    return {str(key): str(value) for key, value in substituted.items()}
