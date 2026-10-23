"""Path variables for plugin text and the Ziro-owned plugin data dir.

Three tokens carry a path: ``${CLAUDE_PLUGIN_ROOT}`` (the plugin tree),
``${CLAUDE_PLUGIN_DATA}`` (a per-plugin dir under the user root that survives
updates) and ``${CLAUDE_PROJECT_DIR}`` (the workspace). ``${user_config.KEY}``
and caller-supplied ``extra`` names expand too. Any other ``${NAME}`` stays as
written (process env is never expanded into plugin text). Paths render with
forward slashes on every OS.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
from collections.abc import Callable, Mapping
from pathlib import Path

from loguru import logger

from ziro.core.paths import resolve_user_root
from ziro.core.readonly import is_read_only
from ziro.core.safepath import windows_name_problem


_MAX_NAME = 100  # keeps the dir name far below NAME_MAX; a hash suffix keeps truncated ids distinct
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_.]*)\}")
# The file that records which plugin id owns a data dir. Two different ids can
# sanitize to the same name (``m/a/b`` and ``m/a-b``), so the name alone is
# not an identity.
_ID_MARKER = ".plugin-id"


def sanitize_plugin_id(plugin_id: str) -> str:
    # "_" for an empty id so it never maps onto the shared data root
    name = re.sub(r"[^A-Za-z0-9_-]", "-", plugin_id) or "_"
    if windows_name_problem(name):  # ``nul`` or ``com1`` cannot be a folder on Windows
        name = f"_{name}"
    if len(name) > _MAX_NAME:
        name = f"{name[:_MAX_NAME]}-{hashlib.sha256(plugin_id.encode()).hexdigest()[:8]}"
    return name


def data_root() -> Path:
    return resolve_user_root() / "plugins" / "data"


def _data_dir_path(plugin_id: str) -> Path:
    return data_root() / sanitize_plugin_id(plugin_id)


def _split_claim(claim: str) -> tuple[str, str]:
    """``(plugin id, source key)`` of a marker text (``id`` or ``id#<32 hex>``)."""
    head, sep, key = claim.rpartition("#")
    return (head, key) if sep and len(key) == 32 and all(c in "0123456789abcdef" for c in key) else (claim, "")


def _taken_by_other(directory: Path, plugin_id: str) -> bool:
    """Whether ``directory`` is claimed by ANOTHER plugin (``plugin_id`` or ``id#source key``).

    A bound claim and a bare owner (or the reverse) of the same id agree: the bare side predates the
    source key, and the first bound claim adopts the dir for its source. Two different source keys
    under one id never share a dir.

    The claim is the id marker and nothing else: a dir without one is claimed
    by writing it (``open("x")``, atomic), unless it already holds files. Such
    a dir was made before the marker existed and its owner is unknown, so it
    is never handed to whoever asks first: it stays unmarked, shared the way
    it always was."""
    marker = directory / _ID_MARKER
    try:
        directory.mkdir(parents=True, exist_ok=True)
        if not marker.exists() and any(directory.iterdir()):
            return False
        with marker.open("x", encoding="utf-8") as fh:
            fh.write(plugin_id)
        return False
    except FileExistsError:
        pass
    except OSError:
        return False
    try:
        owner = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if not owner:
        return False
    (owner_id, owner_key), (want_id, want_key) = _split_claim(owner), _split_claim(plugin_id)
    if owner_id != want_id:
        return True
    if owner_key and want_key and owner_key != want_key:
        return True
    if want_key and not owner_key:  # a dir made before the source key existed: this source adopts it
        with contextlib.suppress(OSError):
            marker.write_text(plugin_id, encoding="utf-8")
    return False


def _claim_data_dir(directory: Path, plugin_id: str) -> Path:
    """The data dir of a plugin id, disambiguated when the name is taken.

    Two different ids can sanitize to the same name (``m/a/b`` and
    ``m/a-b``): they would share one data dir, one bundle cache and one
    bundle record key. The dir that holds the marker of ANOTHER id is not
    used: the name gets a short digest of the id instead (a longer one when
    that name is taken too), and the disambiguated dir is claimed with the
    very same marker, so every id keeps its own dir.
    """
    digest = hashlib.sha256(plugin_id.encode()).hexdigest()
    candidate = directory
    for size in (0, 8, 16, 32, 64):
        if size:
            candidate = directory.with_name(f"{directory.name}-{digest[:size]}")
        if not _taken_by_other(candidate, plugin_id):
            return candidate
    return candidate


def _origin_key(plugin_id: str) -> str:
    """The source key of a discovered plugin ("" before discovery or for a plugin with none)."""
    try:
        from ziro.plugins import discovery

        return next((p.origin_key for p in discovery._surface_plugins() if p.id == plugin_id), "")
    except Exception:  # noqa: BLE001 - a data dir must never block on the registry
        return ""


def plugin_data_dir(plugin_id: str) -> Path:
    if is_read_only():  # a validation run computes the path; it never creates or claims it
        return _data_dir_path(plugin_id)
    key = _origin_key(plugin_id)
    d = _claim_data_dir(_data_dir_path(plugin_id), f"{plugin_id}#{key}" if key else plugin_id)
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as exc:  # never let a data dir block discovery or a session start
        logger.debug("plugin data dir {} not created: {}", d, exc)
    return d


def expand_plugin_vars(
    text: str,
    *,
    plugin_root: Path,
    plugin_id: str,
    project_dir: Path | None,
    user_config: Mapping[str, str] | None = None,
    allow_sensitive: bool = False,
    extra: Mapping[str, str] | None = None,
    quote: "Callable[[str], str] | None" = None,
    quote_at: "Callable[[str, str], str] | None" = None,
) -> str:
    """``allow_sensitive`` is part of the contract: callers pass only values they may expand.

    A mapping that HOLDS SECRETS (the code view of a plugin's options) is refused
    unless ``allow_sensitive`` is set: the flag is the gate, not a comment. The
    message never carries a value.

    ``quote`` transforms the expanded PATH values (the plugin root, the plugin
    data dir and the project dir) before they are substituted: a caller that
    puts the result into a shell command passes a quoting function, so a path
    with a space or a metacharacter can never become shell syntax. The other
    values are not paths and are never quoted. ``quote_at`` is ``quote`` for a
    caller that must know WHERE the path lands (inside the plugin's own quotes
    or not): it gets the value and the text before the reference, and it wins."""
    if "${" not in text:
        return text

    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        if name == "CLAUDE_PLUGIN_ROOT":
            return _quoted(plugin_root.as_posix(), quote, quote_at, m)
        if name == "CLAUDE_PLUGIN_DATA":
            return _quoted(plugin_data_dir(plugin_id).as_posix(), quote, quote_at, m)
        if name == "CLAUDE_PROJECT_DIR" and project_dir is not None:
            return _quoted(project_dir.as_posix(), quote, quote_at, m)
        if user_config and name.startswith("user_config.") and name[12:] in user_config:
            if not allow_sensitive and getattr(user_config, "holds_secrets", False):
                raise ValueError("a sensitive plugin option cannot be expanded into this text")
            return user_config[name[12:]]
        if extra and name in extra:
            return extra[name]
        return m.group(0)

    return _VAR.sub(sub, text)


def _quoted(
    value: str,
    quote: "Callable[[str], str] | None",
    quote_at: "Callable[[str, str], str] | None" = None,
    match: "re.Match[str] | None" = None,
) -> str:
    """The value as the caller wants it (quoted, or as it is)."""
    if quote_at is not None and match is not None:
        return quote_at(value, match.string[: match.start()])
    if quote is None:
        return value
    return quote(value)
