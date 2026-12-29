"""Plugin installer (Track J F34.2).

Install / update / remove / enable / disable a plugin from a **git url, a local
path or a marketplace listing**, gated by the F34.1 consent manifest + trust
records. The CLI/TUI consent prompt is F34.3/F36 - this module takes a
``consent`` callback so it stays UI-free and testable.

Install flow (design spec §6.2): resolve source -> fetch (clone/copy) at pinned
ref into ``<scope>/.ziro/plugins/`` -> import -> build consent manifest ->
``consent(manifest)`` -> on approval record trust + ledger + enable -> reload
the registry so components surface. Dangerous grants are trusted only on a full
``install`` decision; ``safe_only`` installs but leaves them inert; ``cancel``
removes the fetched tree and records nothing.

**Versioned layout (PR 5).** An install lives in
``<plugins>/.versions/<slot>/<version>-<hash8>/``: the slot is the last segment
of the install id, the version key is the sanitised version plus the first
eight hex of the new content hash. A previous tree is never deleted on update:
it gets a sibling marker ``<dir>.orphaned_at`` (ISO-8601 UTC, written OUTSIDE
the tree so the tree's hash does not change) and is removed 14 days later by
:func:`cleanup_orphans`. A slot owned by a different ledger id is refused.

**The ledger is the source of truth for the ids and the paths.** Discovery
takes both from ``<USER_ROOT>/plugins/installed.json`` instead of re-deriving
them, so the id the installer records is the id discovery surfaces (and the
trust and the enabled state finally apply to git and marketplace installs).

State: a single user-level ledger ``<USER_ROOT>/plugins/installed.json``
(``plugin_id -> {source, ref, scope, path, trusted, version, marketplace,
entry_name, spec, content_hash, pending_trust, consent, installed_at}``). Trust lives in
``trusted.json`` (F34.1). Import-light (stdlib + git subprocess + the canonical
model); every failure is a returned ``InstallResult`` status, never a raised
exception to the caller.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import shutil
import sys
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator, Literal

from loguru import logger

from ziro.core import trust
from ziro.core.safepath import windows_name_problem
from ziro.plugins import discovery, fetchers, vars
from ziro.plugins.adapters.import_claude_code import import_claude_code
from ziro.plugins.consent import ConsentManifest, build_consent_manifest
from ziro.plugins.fetchers import SourceSpec
from ziro.plugins.fetchers import fetch_raw as _fetch
from ziro.plugins.fetchers import looks_git as _looks_git
from ziro.plugins.models import PluginDependency, PluginSource
from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:  # pragma: no cover - the import is only for the types
    from ziro.plugins.marketplace import PluginListing
    from ziro.plugins.models import Plugin


ConsentDecision = Literal["install", "safe_only", "cancel"]
ConsentFn = Callable[[ConsentManifest], ConsentDecision]
ApproveFn = Callable[[str], bool]
Scope = Literal["user", "project"]

# The versioned layout: ``<plugins>/.versions/<slot>/<version>-<hash8>/``.
VERSIONS_DIR = ".versions"
# The marker a superseded version dir carries (it lives NEXT TO the dir, so it
# never changes the tree's content hash).
ORPHAN_SUFFIX = ".orphaned_at"
# How long an orphaned version dir is kept before the cleanup removes it.
ORPHAN_MAX_AGE_DAYS = 14
# The marketplace entry written into the installed tree (so the trust hash
# covers it and a changed entry re-requires consent).
ENTRY_FILE = ".ziro-entry.json"
# The download folder of the bundle cache survives a re-consent: it is plugin
# CONTENT (the trust hash covers it, PR 6 decision 14), so the archive the
# consent covers must not be removed with the cache around it.
_KEPT_DOWNLOADS = frozenset({".mcpb-cache/downloads"})
# A version string is plugin-controlled: it becomes ONE directory name.
MAX_VERSION_CHARS = 64
_UNSAFE_VERSION = re.compile(r"[^A-Za-z0-9._-]")


@dataclass
class InstallResult:
    status: Literal[
        "installed", "safe_only", "cancelled", "error", "unchanged", "needs_approval", "refused"
    ]
    plugin_id: str
    path: str | None
    message: str
    manifest: ConsentManifest | None
    # The command a human has to approve (the ask-first flow, D18).
    command: str | None = None
    # The notes the resolution produced (a rename notice, a skipped entry...).
    notes: list[str] = field(default_factory=list)
    # A retrust's dry run: the content hash of the tree whose grants it showed, so the
    # confirm can refuse a tree that changed since (``retrust(expected_hash=...)``).
    content_hash: str = ""


@dataclass
class StagedInstall:
    """A fetched-but-not-committed install, awaiting a consent decision. The
    ``staging`` tree is on disk; ``commit`` moves it into place (or discards it)."""
    plugin_id: str
    manifest: ConsentManifest
    staging: str
    dest: str
    source: str
    ref: str | None
    scope: Scope
    # the plugin's ``settings.agent`` ("" when it declares none) and its trust
    # entry: the persona consent is recorded with the same hash the runtime uses.
    persona_agent: str = ""
    trust_entry: dict[str, object] | None = None
    # the installed version (D60), the marketplace it came from and the entry
    # name inside it, the source spec (the ledger shape) and the content hash
    # of the staged tree.
    version: str = ""
    marketplace: str | None = None
    entry_name: str | None = None
    spec: dict[str, object] = field(default_factory=dict)
    # the marketplace's own source as registered at install time: the session-start
    # policy checks THIS, so re-pointing or renaming the registry name cannot un-block it.
    market_source: dict[str, object] = field(default_factory=dict)
    content_hash: str = ""
    notes: list[str] = field(default_factory=list)
    # the ledger id this install replaces (an update keeps the id).
    replaces: str | None = None


# --- consent helpers --------------------------------------------------------

def auto_deny_dangerous(manifest: ConsentManifest) -> ConsentDecision:
    """Headless / fail-closed consent: install safe plugins fully, but demote a
    plugin that carries dangerous grants to ``safe_only`` (never trusts unattended)."""
    return "safe_only" if manifest.has_dangerous else "install"


# --- paths + ledger ---------------------------------------------------------

def _plugins_dir(scope: Scope) -> Path:
    from ziro.core.paths import project_config_dir, resolve_user_root

    if scope == "project":
        cfg = project_config_dir()
        if cfg is None:
            raise RuntimeError("no project (.ziro) layer for a project-scope install")
        return cfg / "plugins"
    return resolve_user_root() / "plugins"


def _ledger_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / "plugins" / "installed.json"


def _load_ledger() -> dict[str, dict]:
    try:
        from ziro.state.fileio import read_text_retry

        data = json.loads(read_text_retry(_ledger_path()))
    except (OSError, ValueError):  # ValueError covers JSONDecodeError and UnicodeDecodeError
        return {}
    return data if isinstance(data, dict) else {}


# The ledger is written under an exclusive lock (in-process and cross-process),
# so a read-modify-write never loses a concurrent install.
_LEDGER_LOCK = threading.RLock()
_LEDGER_LOCK_DEPTH = 0


@contextlib.contextmanager
def _ledger_guard() -> Iterator[None]:
    """Hold the ledger lock for the duration of the block.

    Re-entrant inside one thread (the read-modify-write helpers nest), and
    exclusive across processes (the lock file is flocked). A lock file that
    cannot be created is not fatal: the write is still atomic.
    """
    global _LEDGER_LOCK_DEPTH
    with _LEDGER_LOCK:
        depth = _LEDGER_LOCK_DEPTH
        _LEDGER_LOCK_DEPTH += 1
        fd: int | None = None
        try:
            if depth == 0:
                fd = _open_lock_file()
                if fd is not None:
                    _lock_fd(fd)
            yield
        finally:
            _LEDGER_LOCK_DEPTH = depth
            if fd is not None:
                try:
                    os.close(fd)  # closing releases the lock
                except OSError:
                    pass


def _open_lock_file() -> int | None:
    """The ledger lock file's descriptor (None when it cannot be opened)."""
    lock = _ledger_path().with_name(_ledger_path().name + ".lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        return os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None


def _lock_fd(fd: int) -> None:
    """Take the exclusive lock on ``fd`` (best effort: a failure is not fatal)."""
    try:
        if sys.platform == "win32":
            import msvcrt

            from ziro.state.fileio import _lock_windows

            if os.fstat(fd).st_size == 0:  # msvcrt locks a byte: give it one, as ``file_lock`` does
                os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
            _lock_windows(fd, msvcrt.locking, msvcrt.LK_LOCK)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        logger.debug("the plugin ledger lock could not be taken")


def _save_ledger(data: dict[str, dict]) -> None:
    """Write the ledger atomically, under the lock.

    Raises ``OSError`` when the ledger could not be written: the caller turns
    it into a status (an install that cannot be recorded is not an install).
    """
    from ziro.state.fileio import atomic_write_text

    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, sort_keys=True)
    with _ledger_guard():
        atomic_write_text(path, text)


def _update_ledger(change: Callable[[dict[str, dict]], bool]) -> bool:
    """Re-read the ledger under the lock, apply ``change`` (True = modified),
    write it atomically. False when the ledger could not be written."""
    try:
        with _ledger_guard():
            data = _load_ledger()
            if not change(data):
                return True
            _save_ledger(data)
        return True
    except OSError:
        logger.debug("the plugin install ledger could not be written")
        return False


def list_installed() -> dict[str, dict]:
    """The install ledger: ``{plugin_id: {source, ref, scope, path, trusted, ...}}``."""
    return _load_ledger()


def is_staged_tree(plugin_id: str, plugin_dir: Path) -> bool:
    """Whether ``plugin_dir`` is the tree the ledger recorded for ``plugin_id`` (a Ziro install:
    staged, shipped ``node_modules``/``.mcpb-cache``/``.git`` stripped). Never raises."""
    entry = _load_ledger().get(plugin_id)
    raw = entry.get("path") if isinstance(entry, dict) else None
    if not isinstance(raw, str) or not raw:
        return False
    a, b = _resolved(Path(raw)), _resolved(Path(plugin_dir))
    return a is not None and a == b


# --- install ids ------------------------------------------------------------

def normalize_plugin_id(s: str) -> str:
    """Map an install id to the ledger id: ``plugin@market`` / ``market:plugin`` →
    ``market/plugin`` (D14). A ledger id is returned as is, and the two forms still
    resolve once the marketplace is unregistered, as long as the ledger holds the
    plugin (the ledger owns the ids). Anything else (a raw source, an unknown
    marketplace) is returned unchanged. Never raises."""
    from ziro.plugins.marketplace import (
        _install_spec_parts,
        _vendor_plugin_name_reserved,
        parse_install_spec,
    )

    try:
        ledger = _load_ledger()          # one read: the two branches must not disagree
        if s in ledger:
            return s
        parsed = parse_install_spec(s)
        if parsed is None:
            # the marketplace is unregistered (or the text is not an install id): the
            # ledger still owns the ids, but the same segment and vendor rules apply.
            parsed = _install_spec_parts(s.strip())
            if parsed is None:
                return s
            market, plugin = parsed
            if segment_error(market) or segment_error(plugin):
                return s
            if _vendor_plugin_name_reserved(plugin):
                return s
            if f"{market}/{plugin}" not in ledger:
                return s
    except Exception:  # noqa: BLE001 - a bad id is never a crash
        return s
    return f"{parsed[0]}/{parsed[1]}"


def _install_spec_error(source: str) -> str:
    """A clear message when the source looks like an install id but is not one."""
    from ziro.plugins.marketplace import install_spec_error

    try:
        return install_spec_error(source)
    except Exception:  # noqa: BLE001 - a bad id is never a crash
        return ""


# --- fetch ------------------------------------------------------------------

# The fetch itself lives in ``ziro.plugins.fetchers`` (PR 5): one git runner
# with a non-interactive environment, validated refs and urls, and a sha pin.
# ``_fetch`` clones (git) or copies (local path) into a destination that must
# not exist yet.


# The slot is plugin-controlled (last segment of plugin.id): it must be ONE plain path segment
# that cannot alias the plugins root, the user root, the data root, the staging tree or the ledger.
_RESERVED_SLOTS = frozenset({"data", ".staging", "installed.json", VERSIONS_DIR})
_SLOT_OK = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")  # no leading dot, so never "." or ".."
MAX_SEGMENT_CHARS = 128  # a segment becomes a directory name: keep it inside every filesystem limit


def _slot_error(slot: str, *, new: bool = False) -> str:
    """Why ``slot`` is no install directory. ``new`` is a plugin being installed now: only then is a name Windows
    cannot create refused. A tree that is already there (uninstall, cleanup) keeps working under any name."""
    if slot.casefold() in _RESERVED_SLOTS:  # case-insensitive filesystems: DATA is the data root
        return f"a plugin named '{slot}' cannot be installed: that name is reserved"
    if not _SLOT_OK.fullmatch(slot):
        return "plugin name is not a safe install directory name"
    if new and windows_name_problem(slot):
        return f"a plugin named '{slot}' cannot be installed: the name {windows_name_problem(slot)} on Windows"
    return ""


def segment_error(name: str, *, new: bool = False) -> str:
    """Why ``name`` cannot be used as ONE install path segment ("" when it can).

    The PR 1 installer slot rules: one plain path segment (never ``.``/``..``, never a
    separator) and never a reserved name (``data``, ``.staging``, ``installed.json``).
    A segment is also a directory name, so it stays short. ``new`` (something is being added, not looked up)
    also refuses a name Windows cannot create (``aux``, ``com1``, a trailing dot), on every OS.
    """
    if name.casefold() in _RESERVED_SLOTS:
        return "is a reserved install name"
    if len(name) > MAX_SEGMENT_CHARS:
        return "is too long for an install name"
    if not _SLOT_OK.fullmatch(name):
        return "is not a safe install name"
    if new and windows_name_problem(name):
        return f"is not a safe install name on Windows (it {windows_name_problem(name)})"
    return ""


def _resolved(path: Path) -> Path | None:
    """The resolved form of a path (None when it cannot be resolved)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _same_path(a: Path, b: Path) -> bool:
    """Equal paths, compared case-insensitively too: on macOS and Windows ``DATA`` is the data root."""
    return a == b or str(a).casefold() == str(b).casefold()


def _rmtree(path: Path, *, root: Path | None = None) -> None:
    # Only ever delete a strict child of the plugins dir, never the plugins root, the user
    # root or the shared data root (which holds every plugin's data).
    pdir = (root or _plugins_dir("user")).resolve()
    target = path.resolve()
    if target.parent != pdir or _same_path(target, vars.data_root().resolve()):
        return
    fetchers.rmtree(path)


def _install_path_allowed(path: Path, root: Path) -> bool:
    """Whether ``path`` is an install tree this module may delete.

    Two layouts count: a strict child of the plugins root (the legacy layout)
    and a version dir under ``<root>/.versions/<slot>/``. The shared data root
    (every plugin's data) is never one of them. Nothing else is ever a delete
    candidate.
    """
    target = _resolved(path)
    base = _resolved(root)
    if target is None or base is None or target == base:
        return False
    data_root = _resolved(vars.data_root())
    if data_root is not None and _same_path(target, data_root):
        return False
    if target.parent == base:
        # <root>/<slot> (the legacy layout); a reserved or dotted name (.versions,
        # .marketplaces, data...) is a Ziro dir, never an install tree.
        return not _slot_error(target.name)
    versions = _resolved(base / VERSIONS_DIR)
    if versions is None:
        return False
    if target.parent.parent != versions:
        return False
    return not _slot_error(target.parent.name)


def _rmtree_install(path: Path, *, root: Path) -> None:
    """Delete an install tree (the legacy or the versioned layout). Never raises
    and never touches anything outside the plugins root."""
    if path.is_symlink() or not _install_path_allowed(path, root):
        logger.debug("refused to delete an install tree outside the plugins root")
        return
    fetchers.rmtree(path)


def _rmdir_empty_slot(tree: Path, root: Path) -> None:
    """Remove the ``.versions/<slot>`` dir of a deleted version tree once it is empty. Never raises.

    The rmdir fails (and is ignored) while another version of the plugin is still there. On
    Windows the extended-length form lets a reserved device name (``aux``, ``nul``) go too: a
    slot made by an older Ziro or on another OS cannot be deleted by its plain path."""
    versions = _resolved(root / VERSIONS_DIR)
    if versions is None or _resolved(tree.parent.parent) != versions:
        return  # the legacy layout: the tree's parent is the plugins root itself
    slot = os.path.join(versions, tree.parent.name)
    if os.name == "nt" and not slot.startswith("\\\\?\\"):
        slot = "\\\\?\\UNC\\" + slot[2:] if slot.startswith("\\\\") else "\\\\?\\" + slot
    try:
        os.rmdir(slot)
    except OSError:
        pass


def _safe_version(version: str) -> str:
    """A version string as ONE safe directory name.

    The version is plugin-controlled, so it never becomes a path: every
    character outside ``[A-Za-z0-9._-]`` becomes a dash, the name is capped and
    the leading dots are dropped (so it can never be ``.`` or ``..``)."""
    name = _UNSAFE_VERSION.sub("-", version)[:MAX_VERSION_CHARS].strip(".")
    return name or "unknown"


def _utc_now() -> str:
    """The current UTC time as an ISO-8601 stamp (the ledger and the markers)."""
    return datetime.now(timezone.utc).isoformat()


def _slot_owner(slot: str, plugin_id: str) -> str:
    """The ledger id that already owns ``slot`` ("" when the slot is free)."""
    for pid in _load_ledger():
        if pid != plugin_id and pid.rsplit("/", 1)[-1] == slot:
            return pid
    return ""


# --- install / update / remove ---------------------------------------------

def _fetch_error_result(
    exc: fetchers.FetchError, spec: SourceSpec, approve_command: ApproveFn | None
) -> InstallResult:
    """The status of a failed fetch.

    A command (or a ``headersHelper``) is ask-first (D18): without an approval
    callback the install waits for a human (``needs_approval``), under
    ``ZIRO_STRICT_SECURITY`` or after a refusal it is ``refused``. Every other
    failure is an ``error``.
    """
    text = str(exc)
    if text == fetchers.COMMAND_REFUSED:
        if trust.strict_security():
            return InstallResult("refused", "", None, fetchers.COMMAND_REFUSED, None)
        if approve_command is None:
            return InstallResult(
                "needs_approval", "", None, fetchers.COMMAND_REFUSED, None,
                command=fetchers.approval_text(spec) or "")
        return InstallResult("refused", "", None, fetchers.COMMAND_REFUSED, None)
    if text in (fetchers.COMMAND_NOT_ALLOWED, "command not approved"):
        return InstallResult("refused", "", None, text, None)
    return InstallResult("error", "", None, f"fetch failed: {text}", None)


def _policy_refusal(
    spec: SourceSpec, *, market: str | None, display_source: str
) -> str:
    """The marketplace policy refusal for this install ("" when it is allowed).

    A marketplace listing is checked against its MARKETPLACE (D58) and its own
    entry source (against the blocklist: the allowlist names marketplaces); a raw
    install is checked as the source it fetches (decision 19). The check runs
    BEFORE the fetch: a source the policy forbids is never downloaded.
    """
    from ziro.plugins import marketplace

    try:
        name = display_source or spec.display()
        if market:
            refusal = marketplace.check_marketplace(market)
            return refusal or marketplace.spec_refusal(spec, name, allowlist=False) or ""
        return marketplace.spec_refusal(spec, name, allowlist=True) or ""
    except Exception:  # noqa: BLE001 - a policy check must never raise
        logger.debug("the marketplace policy check failed")
        return marketplace.not_allowed_message(market or display_source)


def installed_policy_refusal(entry: dict) -> str:
    """The marketplace policy refusal for an INSTALLED plugin ("" when it is
    allowed). Fails closed.

    A marketplace install is checked against the marketplace source recorded at
    install time AND the registry's current one, and against its own recorded
    entry source (blocklist); a raw install against its recorded source (D58)."""
    from ziro.plugins import marketplace

    market = entry.get("marketplace")
    try:
        if isinstance(market, str) and market:
            recorded = entry.get("market_source")
            refusal = (marketplace.check_marketplace(market, recorded)
                       if isinstance(recorded, dict) and recorded else None)
            refusal = refusal or marketplace.check_marketplace(market)
            raw = entry.get("spec")
            if refusal or not isinstance(raw, dict):
                return refusal or ""
            return marketplace.spec_refusal(SourceSpec.from_json(raw), market, allowlist=False) or ""
        source_text = str(entry.get("source") or "")
        spec = SourceSpec("git", url=source_text) if _looks_git(source_text) else SourceSpec("local", path=source_text)
        return marketplace.spec_refusal(spec, source_text, allowlist=True) or ""
    except Exception:  # noqa: BLE001 - a policy check must never raise
        logger.debug("the marketplace policy check failed")
        return marketplace.not_allowed_message(str(market or entry.get("source") or ""))


def _market_source(market: str | None) -> dict[str, object]:
    """The registered source of a marketplace, to record in the ledger ({} for a raw install)."""
    if not market:
        return {}
    from ziro.plugins import marketplace

    return marketplace.marketplace_source_spec(market)


def _stage_spec(
    spec: SourceSpec,
    *,
    scope: Scope = "user",
    plugins_dir: Path | None = None,
    approve_command: ApproveFn | None = None,
    entry: dict[str, object] | None = None,
    market: str | None = None,
    market_dir: Path | None = None,
    plugin_id: str | None = None,
    display_source: str = "",
    ref: str | None = None,
    allow_commands: bool = True,
    staging_name: str | None = None,
) -> StagedInstall | InstallResult:
    """Fetch one source into the staging tree and build the consent manifest.

    The install tree is ``<plugins>/.versions/<slot>/<version>-<hash8>/``; the
    marketplace entry (when there is one) is written into the tree first, so
    the trust hash covers it.

    A source the Claude Code marketplace policy refuses is refused before the
    fetch (D58).

    ``allow_commands`` is False in the paths where no command may run at all
    (a dependency install, D60): a command source is refused there instead of
    being asked about.

    ``staging_name`` is the staging dir under the plugins root: by default
    every staging gets its own unique dir (a second surface never wipes the
    tree a first one waits to confirm); the background auto-update names its
    own.
    """
    # A source that carries a credential is never stored (ledger, registry,
    # logs): refused before anything is fetched or checked. The WHOLE spec is
    # scanned (the url, the command, the argv, the headers), not only its url:
    # a token in a header or in a command argument is as much of a secret.
    refusal = fetchers.source_credential_refusal(spec.to_json())
    if not refusal:
        refusal = fetchers.credential_refusal(display_source)
    if not refusal:
        refusal = _policy_refusal(spec, market=market, display_source=display_source)
    if refusal:
        pid = plugin_id or ""
        if not pid and market and entry:
            raw_name = entry.get("name")
            if isinstance(raw_name, str) and raw_name:
                pid = f"{market}/{raw_name}"
        return InstallResult("refused", pid, None, refusal, None)
    pdir = plugins_dir or _plugins_dir(scope)
    try:
        pdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return InstallResult("error", "", None, f"install directory is not usable: {exc}", None)
    # Every staging gets its own dir: a second surface (another terminal, the
    # TUI) never wipes the tree a first one is waiting to confirm.
    staging = pdir / (staging_name or f".staging-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    _rmtree(staging, root=pdir)

    fetch_notes: list[str] = []
    try:
        hint = fetchers.fetch(spec, staging, approve=approve_command, market_dir=market_dir,
                              allow_commands=allow_commands, notes=fetch_notes)
    except fetchers.FetchError as exc:
        _rmtree(staging, root=pdir)
        return _fetch_error_result(exc, spec, approve_command)
    except Exception as exc:  # noqa: BLE001 - a fetch failure is a status, not a crash
        _rmtree(staging, root=pdir)
        return InstallResult("error", "", None, f"fetch failed: {exc}", None)

    # A node_modules, .mcpb-cache or .git the PLUGIN ships is never kept (D93, D103):
    # the trust hash excludes all three at the root, so a hashed hooks.json (or MCP
    # server) could point at code the user never consented to. The packages Ziro installs are
    # rebuilt from the hashed lockfile after the commit. The strip happens here,
    # in the one place every staged tree goes through (install, update, every
    # source).
    try:
        from ziro.plugins import node_deps

        node_deps.strip_node_modules(staging, node_deps.SHIPPED_UNHASHED)
    except OSError as exc:
        _rmtree(staging, root=pdir)
        return InstallResult("error", "", None, f"the shipped node_modules could not be removed: {exc}", None)

    # A link that resolves outside the staged tree is refused for EVERY source kind:
    # the trust hash cannot cover what lives outside the tree, so a hashed hooks.json
    # could run code that changes after the consent (a relative link that dangles in
    # the staging dir resolves into the marketplace cache once the tree is moved).
    try:
        fetchers.refuse_escaping_links(staging, f"{spec.kind} source")
    except fetchers.FetchError as exc:
        _rmtree(staging, root=pdir)
        return _fetch_error_result(exc, spec, approve_command)

    if entry is not None:
        try:
            (staging / ENTRY_FILE).write_text(
                json.dumps(entry, indent=2, sort_keys=True), encoding="utf-8")
        except (OSError, TypeError, ValueError) as exc:
            _rmtree(staging, root=pdir)
            return InstallResult("error", "", None, f"the marketplace entry was not stored: {exc}", None)

    # D14: a bundle whose reference is an https url is DOWNLOADED here, at
    # stage time, so the consent manifest is built from the bytes that are on
    # disk: the archive lands in the tree (under the download folder of the
    # bundle cache, which the trust hash covers), so the consent covers the
    # bytes the server runs from. It happens after the strip of a shipped
    # .mcpb-cache (that strip would remove the download) and before the
    # import (the import extracts the archive and builds the consent). A
    # failed download is a note, never a failed install: the bundle is simply
    # not there, and the server never starts.
    download_notes: list[str] = []
    try:
        from ziro.plugins.bundles import download_url_bundles

        download_notes = download_url_bundles(staging)
    except Exception as exc:  # noqa: BLE001 - a failed download is a note, not a crash
        logger.debug("the bundle download failed: {}", exc)

    kind: Literal["git", "local", "marketplace"]
    if market:
        kind = "marketplace"
    elif spec.kind in ("git", "git-subdir"):
        kind = "git"
    else:
        kind = "local"
    entry_name = ""
    if entry is not None:
        raw_name = entry.get("name")
        entry_name = raw_name if isinstance(raw_name, str) else ""
    # the id the tree is installed under: the ledger id. It is known before the
    # import, so the plugin data dir of the Node note is the one the runtime
    # uses (the id the plugin is installed under, not the import-time one).
    pid_hint = plugin_id or (f"{market}/{entry_name}" if market and entry_name else None)
    try:
        plugin = import_claude_code(
            staging, source=PluginSource(kind=kind, locator=display_source or spec.display(), ref=ref),
            scope=scope, entry=entry, name_hint=entry_name or None, origin="marketplace",
            plugin_id=pid_hint)
    except Exception as exc:  # noqa: BLE001
        _rmtree(staging, root=pdir)
        return InstallResult("error", "", None, f"import failed: {exc}", None)

    # the notes of a download that failed (the reason, with the url redacted):
    # they belong to the consent, so the user sees why the bundle is missing.
    if download_notes:
        from ziro.plugins.models import add_note

        for message in download_notes:
            add_note(plugin, f"a bundle was not downloaded: {message}")

    if plugin_id:
        pid = plugin_id
    elif market:
        pid = f"{market}/{entry_name or plugin.name}"
    else:
        pid = plugin.id

    slot = pid.rsplit("/", 1)[-1]
    err = _slot_error(slot, new=True)
    if not err:
        owner = _slot_owner(slot, pid)
        if owner:
            err = f'plugin directory "{slot}" is already used by {owner}'
    if err:
        _rmtree(staging, root=pdir)
        return InstallResult("error", pid, None, err, None)

    version = fetchers.compute_version(
        plugin.version, str(entry.get("version", "")) if entry else "", spec, hint)
    content_hash = trust.plugin_content_hash(staging)
    dest = pdir / VERSIONS_DIR / slot / f"{_safe_version(version)}-{content_hash[:8]}"
    manifest = dataclasses.replace(build_consent_manifest(plugin), plugin_id=pid)
    return StagedInstall(
        plugin_id=pid, manifest=manifest,
        staging=str(staging), dest=str(dest),
        source=display_source or spec.display(), ref=ref, scope=scope,
        persona_agent=str(plugin.settings.get("agent") or ""),
        trust_entry=plugin.trust_entry,
        version=version, marketplace=market, entry_name=entry_name or None,
        spec=spec.to_json(), content_hash=content_hash,
        market_source=_market_source(market), notes=fetch_notes,
    )


def stage(
    source: str,
    *,
    ref: str | None = None,
    scope: Scope = "user",
    plugins_dir: Path | None = None,
    approve_command: ApproveFn | None = None,
    plugin_id: str | None = None,
) -> StagedInstall | InstallResult:
    """Fetch + import a raw plugin (a git url or a local path) into a staging
    tree and build its consent manifest, WITHOUT committing. Returns a
    ``StagedInstall`` (pass to ``commit``) or an ``error`` ``InstallResult``.
    Never raises.

    ``plugin_id`` forces the ledger id (an update keeps the id it was
    installed under, even when the plugin renames itself)."""
    spec_error = _install_spec_error(source)
    if spec_error:
        # an install id that cannot be one (a reserved name, a path in a name): a
        # clear message, not a confusing fetch failure.
        return InstallResult("error", "", None, spec_error, None)
    if _looks_git(source):
        spec = SourceSpec("git", url=source, ref=ref)
    else:
        # the resolved path is what the ledger records: an update (and its policy
        # check) from another working directory must name the same tree.
        resolved = _resolved(Path(source).expanduser())
        source = resolved.as_posix() if resolved is not None else source
        spec = SourceSpec("local", path=source)
    return _stage_spec(
        spec, scope=scope, plugins_dir=plugins_dir, approve_command=approve_command,
        entry=None, market=None, market_dir=None, plugin_id=plugin_id,
        display_source=source, ref=ref)


def stage_listing(
    listing: "PluginListing",
    *,
    scope: Scope = "user",
    plugins_dir: Path | None = None,
    approve_command: ApproveFn | None = None,
    plugin_id: str | None = None,
    allow_commands: bool = True,
    staging_name: str | None = None,
) -> StagedInstall | InstallResult:
    """Stage a marketplace listing (every CC source kind). Never raises."""
    from ziro.plugins.marketplace import PluginListing
    from ziro.plugins.models import Plugin

    if not isinstance(listing, PluginListing):
        return InstallResult("error", "", None, "not a marketplace listing", None)
    if plugin_id is None:
        # an entry already installed (under the name it had before a rename) keeps its
        # ledger id: one plugin never lives under two ids.
        plugin_id = _id_of_entry(_load_ledger(), listing.marketplace, listing.name)
    spec = listing.spec
    if spec is None:
        return InstallResult("error", "", None, "the marketplace entry has no source", None)
    market_dir: Path | None = None
    try:
        from ziro.plugins import marketplace

        market_dir = marketplace._market_base(listing.marketplace)
    except Exception:  # noqa: BLE001 - the headers helper just runs in the cwd
        market_dir = None
    staged = _stage_spec(
        spec, scope=scope, plugins_dir=plugins_dir, approve_command=approve_command,
        entry=dict(listing.entry), market=listing.marketplace, market_dir=market_dir,
        plugin_id=plugin_id, display_source=listing.source, ref=listing.ref,
        allow_commands=allow_commands, staging_name=staging_name)
    if isinstance(staged, StagedInstall):
        staged.notes.extend(listing.notes)
    return staged


def stage_from_arg(
    arg: str,
    *,
    ref: str | None = None,
    scope: Scope = "user",
    plugins_dir: Path | None = None,
    approve_command: ApproveFn | None = None,
) -> StagedInstall | InstallResult:
    """Stage an install argument: a marketplace install id (``plugin@market`` /
    ``market:plugin``) or a raw source (a git url or a local path). Never raises."""
    from ziro.plugins import marketplace

    try:
        parsed = marketplace.parse_install_spec(arg)
    except Exception:  # noqa: BLE001 - a bad id is never a crash
        parsed = None
    if parsed is not None:
        market, name = parsed
        try:
            # the policy is checked BEFORE the marketplace is fetched: a
            # marketplace the policy forbids is never downloaded (D58).
            refusal = marketplace.check_marketplace(market) or ""
        except Exception:  # noqa: BLE001 - a policy that cannot be checked refuses
            refusal = marketplace.not_allowed_message(market)
        if refusal:
            return InstallResult("refused", f"{market}/{name}", None, refusal, None)
        try:
            listing, notes = marketplace.find_listing(market, name)
        except Exception:  # noqa: BLE001 - a broken marketplace is a status
            listing, notes = None, []
        if listing is None:
            # the marketplace is registered but does not offer the plugin (it was
            # removed, or the name is wrong): a clear message, not a fetch error.
            message = notes[0] if notes else (
                f'plugin "{printable_ascii(name)}" is not offered by '
                f'marketplace "{printable_ascii(market)}"')
            return InstallResult("error", f"{market}/{name}", None, message, None,
                                 notes=list(notes))
        staged = stage_listing(
            listing, scope=scope, plugins_dir=plugins_dir, approve_command=approve_command)
        if isinstance(staged, StagedInstall):
            staged.notes.extend(notes)
        return staged
    return stage(arg, ref=ref, scope=scope, plugins_dir=plugins_dir, approve_command=approve_command)


def _dest_error(dest: Path, pdir: Path, plugin_id: str) -> str:
    """The reason ``dest`` is not a valid install destination ("" when it is).

    The destination is ``<plugins>/.versions/<slot>/<version>-<hash8>/``: every
    name in it is checked (a reserved or unsafe name is refused) and the whole
    path must stay inside the plugins root."""
    target = _resolved(dest)
    base = _resolved(pdir)
    if target is None or base is None:
        return "install destination is not usable"
    for name in (target.name, target.parent.name):
        err = _slot_error(name, new=True)
        if err:
            return err
    versions = _resolved(base / VERSIONS_DIR)
    if versions is None or target.parent.parent != versions:
        return "install destination is outside the plugins directory"
    if target.parent.name != plugin_id.rsplit("/", 1)[-1]:
        return "install destination does not match the plugin"
    return ""


def commit(
    staged: StagedInstall, decision: ConsentDecision, *, pending_trust: bool = False,
    headless: bool = False,
) -> InstallResult:
    """Apply a consent decision to a ``StagedInstall``: ``cancel`` discards the
    staging tree; ``install``/``safe_only`` move it into place, record trust (only
    on a full ``install`` of a dangerous plugin), write the ledger, and reload the
    registry so components surface. Never raises.

    ``pending_trust`` marks an update that must NOT be trusted yet (the
    auto-update path): the old trust record is kept (it no longer matches the
    new content, so the plugin stays inert) and the ledger says the plugin
    waits for a new consent. It never grants trust.

    ``headless`` marks an install nobody was asked about: its Node packages are
    not installed.
    """
    staging = Path(staged.staging)
    pdir = staging.parent
    if decision not in ("install", "safe_only"):  # cancel, and anything unknown
        _rmtree(staging, root=pdir)
        return InstallResult("cancelled", staged.plugin_id, None, "cancelled", staged.manifest)

    dest = Path(staged.dest)
    err = _dest_error(dest, pdir, staged.plugin_id)
    if err:
        _rmtree(staging, root=pdir)
        return InstallResult("error", staged.plugin_id, None, err, staged.manifest)
    if not staging.exists():
        return InstallResult("error", staged.plugin_id, None, "staging tree missing", staged.manifest)

    created = False
    if dest.exists():
        # the same content is already installed (the version key holds the
        # content hash): the staging tree is dropped, the installed one kept.
        if not dest.is_dir():
            _rmtree(staging, root=pdir)
            return InstallResult("error", staged.plugin_id, None, "install destination is not a directory",
                                 staged.manifest)
        _rmtree(staging, root=pdir)
    else:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(staging), str(dest))
            created = True
        except OSError as exc:
            _rmtree(staging, root=pdir)
            return InstallResult("error", staged.plugin_id, None, f"install failed: {exc}", staged.manifest)

    # The consent was given for the staged tree: whatever sits at dest must be it.
    if trust.plugin_content_hash(dest) != staged.content_hash:
        if created:
            _rmtree_install(dest, root=pdir)
        return InstallResult("error", staged.plugin_id, None,
                             "the installed tree does not match the staged one", staged.manifest)

    previous = _load_ledger().get(staged.plugin_id)
    prev_path = previous.get("path") if isinstance(previous, dict) else None
    # A pending trust keeps the old record (it no longer matches the new
    # content, so the plugin is inert) and never records a new one.
    trusted = decision == "install" and staged.manifest.has_dangerous and not pending_trust

    entry: dict[str, object] = {
        "source": staged.source, "ref": staged.ref, "scope": staged.scope,
        "path": str(dest), "trusted": trusted,
        "version": staged.version, "marketplace": staged.marketplace,
        "entry_name": staged.entry_name, "spec": staged.spec,
        "content_hash": staged.content_hash, "pending_trust": pending_trust,
        "consent": decision,
        "market_source": staged.market_source,
        "installed_at": _utc_now(),
    }
    if not _update_ledger(lambda data: _set_entry(data, staged.plugin_id, entry)):
        # the install is not recorded, so it is not an install: undo the move.
        if created:
            _rmtree_install(dest, root=pdir)
        return InstallResult("error", staged.plugin_id, None,
                             "the install ledger could not be written", staged.manifest)
    # this tree is the active one again (a roll-back): it is no longer an orphan.
    try:
        Path(str(dest) + ORPHAN_SUFFIX).unlink(missing_ok=True)
    except OSError:
        logger.debug("the orphan marker could not be removed")

    if not pending_trust:
        try:
            if trusted:
                trust.record_plugin_trust(staged.plugin_id, dest)
            else:
                # A reinstall/downgrade must never leave a stale trust record standing.
                trust.revoke_plugin_trust(staged.plugin_id)
        except OSError:
            logger.debug("the plugin trust record could not be written")
        # The persona consent (S1): a plugin that declares ``settings.agent`` sets the
        # ACTIVE PERSONA while it is on, so it needs a consent of its own. The user
        # gave one by approving the FULL plugin ("install"); a "safe_only" install
        # keeps the persona inert (the user declined the whole plugin). The consent
        # is a separate record from the dangerous trust: it never enables a hook or a
        # stdio MCP server.
        try:
            if staged.persona_agent and decision == "install":
                trust.record_plugin_persona_consent(staged.plugin_id, dest, staged.trust_entry)
            else:
                trust.revoke_plugin_persona_consent(staged.plugin_id)
        except OSError:
            logger.debug("the plugin persona consent could not be written")

    _mark_orphan(prev_path, dest)
    if staged.replaces != staged.plugin_id:
        # a fresh install is on; an UPDATE keeps the user's on/off choice (a plugin
        # they disabled is never re-enabled, not even for the reload below).
        try:
            discovery.set_enabled(staged.plugin_id, True)
        except OSError:
            logger.debug("the plugin enabled state could not be written")

    # The Node packages of the plugin (D93): only for a consented plugin (the
    # ledger), and only from a hashed lockfile. A skip or a failure never fails the install: the
    # plugin stays loaded and the note says why its packages are missing.
    notes = list(staged.notes)
    try:
        from ziro.plugins import node_deps

        result = node_deps.prepare_node_deps(staged.plugin_id, dest, headless=headless)
        if result.status in ("skipped", "failed"):
            notes.append(f"dependencies not installed: {result.reason}")
    except Exception:  # noqa: BLE001 - the packages are never worth a failed install
        logger.debug("the plugin Node dependencies could not be installed")

    try:
        discovery.reload_registry()  # surface into the process registry
    except Exception:  # noqa: BLE001 - a scan failure never fails the install
        logger.debug("the plugin registry could not be reloaded")

    status: Literal["installed", "safe_only"] = (
        "safe_only" if decision == "safe_only" else "installed")
    return InstallResult(status, staged.plugin_id, str(dest), "", staged.manifest,
                          notes=notes)


def _mark_orphan(previous_path: object, dest: Path) -> None:
    """Mark the superseded install tree as an orphan (it is removed 14 days
    later). The marker lives NEXT TO the tree, so the tree's hash is unchanged."""
    if not isinstance(previous_path, str) or not previous_path:
        return
    if previous_path == str(dest):
        return
    old = Path(previous_path)
    try:
        if not old.is_dir():
            return
        Path(str(old) + ORPHAN_SUFFIX).write_text(_utc_now(), encoding="utf-8")
    except OSError:
        logger.debug("the orphan marker could not be written")


def install(
    source: str,
    *,
    ref: str | None = None,
    scope: Scope = "user",
    consent: ConsentFn,
    plugins_dir: Path | None = None,
    approve_command: ApproveFn | None = None,
) -> InstallResult:
    """Fetch, consent-gate, and install a plugin in one call (stage → commit with
    the consent callback's decision). Never raises — failures are an ``error``
    status."""
    staged = stage(source, ref=ref, scope=scope, plugins_dir=plugins_dir,
                   approve_command=approve_command)
    if isinstance(staged, InstallResult):
        return staged  # fetch/import error
    return commit(staged, _ask(consent, staged.manifest))


def _ask(consent: ConsentFn, manifest: ConsentManifest) -> ConsentDecision:
    """The consent answer; a prompt that fails is a refusal, never an exception
    (the commit then discards the staged tree)."""
    try:
        return consent(manifest)
    except Exception:  # noqa: BLE001
        return "cancel"


def install_from_arg(
    arg: str,
    *,
    ref: str | None = None,
    scope: Scope = "user",
    consent: ConsentFn,
    plugins_dir: Path | None = None,
    approve_command: ApproveFn | None = None,
    headless: bool = False,
) -> InstallResult:
    """Install an install id (``plugin@market`` / ``market:plugin``) or a raw
    source (a git url or a local path). Never raises.

    The dependencies of the installed plugin are installed with it (D60): each
    one goes through the same install path (the same policy check, the same
    staging, the same consent), so a dependency is never installed with less
    consent than a direct install of the same plugin would ask for.
    """
    staged = stage_from_arg(arg, ref=ref, scope=scope, plugins_dir=plugins_dir,
                             approve_command=approve_command)
    if isinstance(staged, InstallResult):
        return staged
    result = commit(staged, _ask(consent, staged.manifest), headless=headless)
    if result.status in ("installed", "safe_only"):
        result.notes.extend(_install_dependencies(
            result.plugin_id, consent=consent, approve_command=approve_command,
            plugins_dir=plugins_dir, headless=headless))
    return result


# --- dependencies (D60) ------------------------------------------------------

# One install command installs the plugin you named and its OWN dependencies, one
# level (the plan: "stops when next_dependency_stage returns None"). The dependencies
# of a dependency are left alone with a note, so ``--yes`` never trusts a tree of
# plugins nobody named.
MAX_DEPENDENCY_INSTALLS = 32
# The most tag names read from one remote: a remote answering with a flood of tags
# costs the memory of the whole list otherwise. A longer name is never a plugin tag.
MAX_REMOTE_TAGS = 2000
MAX_TAG_CHARS = 200
# The timeout of the ``git ls-remote`` that reads a dependency's tags.
LS_REMOTE_TIMEOUT_S = 30.0


def _dep_fields(dep: PluginDependency) -> tuple[str, str | None, str | None]:
    """The (name, marketplace, version) of a dependency.

    An unset field is None (the marketplace of a bare name is the dependent's
    own marketplace, an unset version means "no range").
    """
    return (dep.name, dep.marketplace or None, dep.version or None)


def _installed_dependencies(plugin_id: str) -> list[PluginDependency]:
    """The dependencies an INSTALLED plugin declares.

    The manifest of the installed tree is the source; the marketplace entry fills the
    gap when the manifest declares none (the way Claude Code declares them there).
    An empty list when the plugin is not installed, its tree is gone or it cannot be
    read. Never raises.
    """
    entry = _load_ledger().get(plugin_id)
    if not isinstance(entry, dict):
        return []
    raw = entry.get("path")
    path = Path(raw) if isinstance(raw, str) and raw else None
    if path is None or not path.is_dir():
        return []
    scope: Scope = "user" if entry.get("scope") != "project" else "project"
    kind: Literal["git", "local", "marketplace"] = (
        "marketplace" if entry.get("marketplace") else
        "git" if _looks_git(str(entry.get("source", ""))) else "local")
    try:
        plugin = import_claude_code(
            path, source=PluginSource(kind=kind, locator=str(path), ref=entry.get("ref")),
            scope=scope, entry=_read_entry_file(path),
            name_hint=plugin_id.rsplit("/", 1)[-1], origin="marketplace",
            plugin_id=plugin_id)
    except Exception:  # noqa: BLE001 - a tree that cannot be read has no deps
        logger.debug("the dependencies of the installed plugin could not be read")
        return []
    return list(plugin.dependencies)


def _cross_marketplace_allowed(own: str, other: str) -> bool:
    """Whether the marketplace ``own`` allows a dependency from ``other``.

    The allowlist is the dependent marketplace's
    ``allowCrossMarketplaceDependenciesOn`` (D60). A marketplace that cannot be
    read allows nothing: the rule fails closed.
    """
    from ziro.plugins import marketplace

    try:
        parsed = marketplace.parse_marketplace(own)
    except Exception:  # noqa: BLE001 - a broken marketplace allows nothing
        logger.debug("the marketplace allowlist could not be read")
        return False
    if parsed is None:
        return False
    return other in (parsed.allow_cross_marketplace_dependencies_on or [])


def _git_tags(url: str, pattern: str) -> list[str]:
    """The names of the tags of a git remote that match ``pattern``.

    An empty list when the remote cannot be read (no network, no such repo):
    a dependency that cannot be resolved is a note, never a crash.
    """
    try:
        safe = fetchers.validate_git_url(url)
        proc = fetchers.run_git(["ls-remote", "--tags", safe, pattern],
                                timeout=LS_REMOTE_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - a remote that fails has no tags
        logger.debug("the tags of a dependency source could not be read")
        return []
    names: list[str] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and 0 < len(parts[1].strip()) <= MAX_TAG_CHARS:
            names.append(parts[1].strip())
            if len(names) >= MAX_REMOTE_TAGS:
                break
    return names


def _note_unsatisfied(notes: list[str], name: str, have: dict, version: str | None) -> None:
    """Note an installed dependency whose version the declared range does not accept."""
    from ziro.plugins import semver

    installed_version = str(have.get("version") or "")
    if version and not semver.satisfies(installed_version, version):
        notes.append(f'dependency "{printable_ascii(name)}" is installed at '
                     f'{printable_ascii(installed_version)[:MAX_VERSION_CHARS] or "an unknown version"}'
                     f', which does not satisfy {printable_ascii(version)[:MAX_VERSION_CHARS]}')


def _id_of_entry(ledger: dict[str, dict], market: str, entry_name: str) -> str | None:
    """The ledger id a marketplace entry is installed under (None when it is not).

    An entry installed under the name it had before a rename is the same entry:
    its recorded name is followed through the marketplace's ``renames`` (one id,
    one tree, one consent)."""
    mine = [(pid, entry) for pid, entry in ledger.items()
            if isinstance(entry, dict) and entry.get("marketplace") == market]
    for pid, entry in mine:
        if entry.get("entry_name") == entry_name:
            return pid
    if not mine:
        return None
    from ziro.plugins import marketplace

    try:
        mkt = marketplace.parse_marketplace(market)
    except Exception:  # noqa: BLE001 - an unreadable marketplace has no renames
        return None
    if mkt is None:
        return None
    for pid, entry in mine:
        old = entry.get("entry_name")
        if isinstance(old, str) and marketplace.resolve_rename(mkt, old) == entry_name:
            return pid
    return None


def next_dependency_stage(
    plugin_id: str,
    *,
    approve_command: ApproveFn | None = None,
    plugins_dir: Path | None = None,
) -> tuple[StagedInstall | None, list[str]]:
    """The next dependency of an installed plugin that can be installed now.

    The dependencies are walked in order. A dependency that is already in the
    ledger is skipped: that is what ends a dependency cycle. The
    cross-marketplace rule (D60) and the version range (the highest
    ``<name>--v<version>`` tag that satisfies it) are applied, and every
    refusal or skip becomes a note.

    Returns the first dependency that could be staged, with the notes gathered
    on the way, or ``(None, notes)`` when there is nothing left to install.
    Never raises.
    """
    from ziro.plugins import marketplace, semver

    pid = normalize_plugin_id(plugin_id)
    entry = _load_ledger().get(pid)
    if not isinstance(entry, dict):
        return None, []
    raw_market = entry.get("marketplace")
    own = raw_market if isinstance(raw_market, str) and raw_market else ""
    scope: Scope = "user" if entry.get("scope") != "project" else "project"
    notes: list[str] = []
    installed = _load_ledger()
    for dep in _installed_dependencies(pid):
        name, dep_market, version = _dep_fields(dep)
        if not name:
            continue
        if not own:
            # A raw install has no marketplace: a bare name resolves nowhere.
            notes.append(f'dependency "{printable_ascii(name)}" has no marketplace to resolve from')
            continue
        target = dep_market or own
        if target != own and not _cross_marketplace_allowed(own, target):
            notes.append(f'dependency "{printable_ascii(name)}" from marketplace '
                         f'"{printable_ascii(target)}" is not allowed by marketplace '
                         f'"{printable_ascii(own)}"')
            continue
        dep_id = f"{target}/{name}"
        have = installed.get(dep_id)
        if isinstance(have, dict):
            # already installed (that is what ends a dependency cycle), but the
            # installed version may not be the one the range asks for.
            _note_unsatisfied(notes, name, have, version)
            continue
        try:
            refusal = marketplace.check_marketplace(target) or ""
        except Exception:  # noqa: BLE001 - a broken policy fails closed
            refusal = marketplace.not_allowed_message(target)
        if refusal:
            # the same policy check a direct install of that plugin gets
            notes.append(refusal)
            continue
        try:
            listing, listing_notes = marketplace.find_listing(target, name)
        except Exception:  # noqa: BLE001 - a broken marketplace is a note
            listing, listing_notes = None, []
        if listing is None:
            if listing_notes:
                notes.extend(listing_notes)
            else:
                notes.append(f'plugin "{printable_ascii(name)}" is not offered by '
                             f'marketplace "{printable_ascii(target)}"')
            continue
        notes.extend(listing_notes)
        twin = _id_of_entry(installed, target, listing.name)
        if twin is not None:
            # a marketplace rename: the plugin is already installed under its other
            # name. One plugin never lives under two ledger ids (two trees, two
            # consents), so it is not installed again.
            notes.append(f'dependency "{printable_ascii(name)}" is already installed as '
                         f'"{printable_ascii(twin)}"')
            _note_unsatisfied(notes, name, installed[twin], version)
            continue
        spec = listing.spec
        if spec is None:
            notes.append(f'dependency "{printable_ascii(name)}" has no source')
            continue
        if spec.headers_helper:
            # the headers helper is ask-first: a dependency install never asks,
            # so the dependency is left alone (D60).
            notes.append(f'dependency "{printable_ascii(name)}" needs a headersHelper '
                         f'and is not installed automatically')
            continue
        # An entry that pins a commit keeps the pin (a direct install honours it):
        # the range is then checked against the version the pinned commit carries.
        pinned = bool(version and spec.kind == "git" and spec.sha)
        if version and not pinned:
            if spec.kind == "git":
                try:
                    # the entry's own source is judged BEFORE git contacts it: a refused source is never fetched
                    refused = marketplace.spec_refusal(spec, target, allowlist=False)
                except Exception:  # noqa: BLE001 - a broken policy fails closed
                    refused = marketplace.not_allowed_message(target)
                if refused:
                    notes.append(refused)
                    continue
                try:
                    tags = _git_tags(spec.url, f"refs/tags/{name}--v*")
                    tag = semver.best_tag(tags, name, version)
                except Exception:  # noqa: BLE001 - a hostile remote is a note, never a crash
                    tag = None
                if tag is None:
                    notes.append(f'no tag of "{printable_ascii(name)}" satisfies '
                                 f'{printable_ascii(version)}')
                    continue
                spec = dataclasses.replace(spec, ref=tag, sha=None)
                listing = dataclasses.replace(listing, spec=spec, ref=tag)
            else:
                notes.append(f"version range ignored for {printable_ascii(name)} "
                             f"(not a git source)")
        try:
            staged = stage_listing(
                listing, scope=scope, plugins_dir=plugins_dir,
                approve_command=approve_command, plugin_id=dep_id, allow_commands=False)
        except Exception:  # noqa: BLE001 - e.g. the project layer is gone: a note, not a crash
            staged = InstallResult("error", dep_id, None, "", None)
        if isinstance(staged, InstallResult):
            notes.append(staged.message
                         or f'dependency "{printable_ascii(name)}" could not be installed')
            continue
        if pinned and version and not semver.satisfies(staged.version, version):
            commit(staged, "cancel")  # drops the staging tree
            notes.append(f'dependency "{printable_ascii(name)}" is pinned to a commit at version '
                         f'{printable_ascii(staged.version)[:MAX_VERSION_CHARS]}, which does not '
                         f'satisfy {printable_ascii(version)[:MAX_VERSION_CHARS]}')
            continue
        return staged, notes
    return None, notes


def _install_dependencies(
    plugin_id: str,
    *,
    consent: ConsentFn,
    approve_command: ApproveFn | None = None,
    plugins_dir: Path | None = None,
    headless: bool = False,
) -> list[str]:
    """Install the dependencies the named plugin declares (ONE level).

    Every dependency goes through the normal install path: the same policy
    check (the marketplace AND the entry source), the same staging (the shipped
    node_modules are stripped) and the same consent callback, so a dependency
    is never installed with less consent than a direct install of the same
    plugin would ask for. The dependencies of a dependency are not installed
    here: one command trusts the plugin it names and what that plugin asks for,
    and a dependency with dependencies of its own gets a note.

    A dependency that cannot be installed never leaves a half-installed plugin
    behind: the install of the dependency itself is atomic, and the plugin that
    depends on it stays OFF at runtime (the runtime drops a plugin whose
    dependency is missing).

    Returns the notes the chain produced (each once). Never raises.
    """
    notes: list[str] = []

    def add(new: list[str]) -> None:
        notes.extend(n for n in new if n not in notes)

    installs = 0
    try:
        while True:
            staged, dep_notes = next_dependency_stage(
                plugin_id, approve_command=approve_command, plugins_dir=plugins_dir)
            add(dep_notes)
            if staged is None:
                break
            try:
                decision = consent(staged.manifest)
            except Exception:  # noqa: BLE001 - a failing prompt is a refusal
                decision = "cancel"
            result = commit(staged, decision, headless=headless)
            add(result.notes)
            if result.status not in ("installed", "safe_only"):
                add([f'dependency "{printable_ascii(staged.plugin_id)}" was not installed'])
                break
            ledger = _load_ledger()
            if any(discovery.dependency_id(d, staged.plugin_id) not in ledger
                   for d in _installed_dependencies(staged.plugin_id)):
                add([f'"{printable_ascii(staged.plugin_id)}" has dependencies of its own: '
                     f'they are not installed automatically'])
            installs += 1
            if installs >= MAX_DEPENDENCY_INSTALLS:
                add(["too many dependencies were installed"])
                break
    except Exception:  # noqa: BLE001 - the plugin itself is installed: a dependency problem is a note
        logger.debug("the dependencies of a plugin could not be installed")
        add([f'the dependencies of "{printable_ascii(plugin_id)}" could not be installed'])
    return notes


def update(
    plugin_id: str, *, consent: ConsentFn, approve_command: ApproveFn | None = None,
    headless: bool = False,
) -> InstallResult:
    """Re-fetch a plugin and re-run the install/consent flow (``stage_update``, then
    ``commit`` with the consent answer).

    A marketplace install re-resolves its listing (a rename re-points the entry
    name, a removed entry is an error); a raw install re-fetches its source.
    When the new version equals the recorded one the update is a no-op
    (``unchanged``, no trust change): the manifest version pins the update. When
    both versions are ``unknown`` the content hash decides. Any other change
    re-revokes the trust until it is re-consented (F34.1)."""
    staged = stage_update(plugin_id, approve_command=approve_command)
    if isinstance(staged, InstallResult):
        return staged
    # A changed tree is inert until the user consents to it: ``commit`` records or
    # revokes the trust itself, so a cancelled update leaves the installed one alone.
    return commit(staged, _ask(consent, staged.manifest), headless=headless)


def stage_update(
    plugin_id: str, *, approve_command: ApproveFn | None = None
) -> StagedInstall | InstallResult:
    """Fetch the update of an installed plugin WITHOUT committing it.

    Returns the ``StagedInstall`` to pass to ``commit``, or an ``InstallResult``
    for everything that stops short of one (``unchanged``, ``refused``, ``error``,
    ``needs_approval``). Never raises.

    A marketplace install re-resolves its listing (a rename re-points the entry
    name, a removed entry is an error); a raw install re-fetches its source."""
    pid = normalize_plugin_id(plugin_id)
    entry = _load_ledger().get(pid)
    if not isinstance(entry, dict):
        return InstallResult("error", pid, None, "not installed", None)
    scope: Scope = "user" if entry.get("scope") != "project" else "project"
    market = entry.get("marketplace")
    entry_name = entry.get("entry_name")
    notes: list[str] = []
    # The policy is re-checked first: a marketplace that is no longer allowed
    # must not be fetched again (D58).
    refusal = installed_policy_refusal(entry)
    if refusal:
        return InstallResult("refused", pid, None, refusal, None)
    if isinstance(market, str) and market and isinstance(entry_name, str) and entry_name:
        from ziro.plugins import marketplace

        try:
            listing, notes = marketplace.find_listing(market, entry_name)
        except Exception:  # noqa: BLE001 - a broken marketplace is a status
            listing, notes = None, []
        if listing is None:
            message = notes[0] if notes else (
                f'plugin "{entry_name}" is not offered by marketplace "{market}"')
            return InstallResult("error", pid, None, message, None, notes=list(notes))
        staged = stage_listing(listing, scope=scope, approve_command=approve_command, plugin_id=pid)
    else:
        staged = stage(str(entry.get("source", "")), ref=entry.get("ref"), scope=scope,
                       approve_command=approve_command, plugin_id=pid)
    if isinstance(staged, InstallResult):
        return staged
    staged.replaces = pid
    staged.notes.extend(notes)

    previous_version = str(entry.get("version") or "")
    if is_unchanged(staged, entry):
        # unchanged: the staging tree is dropped and nothing is touched.
        _rmtree(Path(staged.staging), root=Path(staged.staging).parent)
        if staged.entry_name and staged.entry_name != entry.get("entry_name"):
            # a rename re-points the entry name (the content did not change)
            repoint_entry_name(pid, staged.entry_name)
        return InstallResult("unchanged", pid, str(entry.get("path") or ""),
                             f"already at {staged.version}", staged.manifest,
                             notes=list(staged.notes))
    if is_older(staged.version, previous_version):
        staged.notes.append(f"version {printable_ascii(staged.version)[:MAX_VERSION_CHARS]} is older than "
                            f"the installed {printable_ascii(previous_version)[:MAX_VERSION_CHARS]}")
    return staged


def is_unchanged(staged: StagedInstall, entry: dict) -> bool:
    """Whether a staged update is the version already installed (K6): the
    version pins the update, and only two ``unknown`` versions fall back to the
    content hash."""
    previous_version = str(entry.get("version") or "")
    return staged.version == previous_version and (
        staged.version != "unknown" or staged.content_hash == str(entry.get("content_hash") or ""))


def repoint_entry_name(plugin_id: str, entry_name: str) -> bool:
    """Record the new entry name of a renamed marketplace plugin (the id stays)."""
    return _update_ledger(lambda data_: _set_flag(data_, plugin_id, "entry_name", entry_name))


def mark_unlisted(plugin_id: str, unlisted: bool) -> bool:
    """Record that the plugin's marketplace no longer lists it (the unattended
    auto-update never deletes a plugin: it marks it, the user decides). True when
    the flag changed."""
    changed = False

    def change(data: dict[str, dict]) -> bool:
        nonlocal changed
        entry = data.get(plugin_id)
        if not isinstance(entry, dict) or bool(entry.get("unlisted")) == unlisted:
            return False
        entry["unlisted"] = unlisted
        changed = True
        return True

    _update_ledger(change)
    return changed


def mcp_server_set(path: Path, entry: dict | None = None) -> frozenset[str] | None:
    """The MCP servers a plugin tree declares, one canonical string each (name plus
    config). None when the tree cannot be read. Never raises."""
    try:
        plugin = import_claude_code(
            path, source=PluginSource(kind="local", locator=str(path)), scope="user",
            entry=entry if entry is not None else _read_entry_file(path),
            name_hint=path.parent.name, origin="marketplace")
    except Exception:  # noqa: BLE001 - an unreadable tree is "unknown", which callers treat as changed
        return None
    return frozenset(
        json.dumps([c.name, c.payload.get("config", {})], sort_keys=True, default=str)
        for c in plugin.components if c.kind == "mcp_server")


def is_older(new: str, old: str) -> bool:
    """Whether version ``new`` sorts below ``old`` (False when either is not a version)."""
    try:
        from packaging.version import Version

        return Version(new) < Version(old)
    except Exception:  # noqa: BLE001 - "unknown" or a free-form string is not comparable
        return False


def retrust(plugin_id: str, *, consent: ConsentFn, expected_hash: str | None = None,
            headless: bool = False) -> InstallResult:
    """Consent to the INSTALLED tree again (no refetch): the answer to a
    "pending trust" update. ``install`` records the trust at the current hash
    and clears the pending flag; ``safe_only`` revokes the trust, clears the pending flag and records the
    ``safe_only`` consent (the plugin ends as a fresh safe_only install);
    ``cancel`` changes nothing. Never raises.

    The consent is bound to the tree the user was shown: ``InstallResult.content_hash``
    carries its hash, ``expected_hash`` (a confirm that follows a dry run) refuses a
    tree that differs (the auto-update thread can commit a newer version in between),
    and the tree is checked again after the consent returns, before anything is recorded."""
    pid = normalize_plugin_id(plugin_id)
    entry = _load_ledger().get(pid)
    if not isinstance(entry, dict):
        return InstallResult("error", pid, None, "not installed", None)
    raw_path = entry.get("path")
    path = Path(raw_path) if isinstance(raw_path, str) and raw_path else None
    if path is None or not path.is_dir():
        return InstallResult("error", pid, None, "the installed tree is missing", None)
    try:
        plugin = _import_installed(pid, entry, path)
    except Exception as exc:  # noqa: BLE001
        return InstallResult("error", pid, None, f"import failed: {exc}", None)
    manifest = dataclasses.replace(build_consent_manifest(plugin), plugin_id=pid)
    seen = trust.plugin_content_hash(path)
    changed = InstallResult("error", pid, str(path),
                            "the plugin changed since its grants were shown, run retrust again", manifest)
    if expected_hash is not None and seen != expected_hash:
        return changed
    try:
        decision = consent(manifest)
    except Exception:  # noqa: BLE001 - a failing prompt is a refusal
        decision = "cancel"
    if decision not in ("install", "safe_only"):  # cancel, and anything unknown
        return InstallResult("cancelled", pid, str(path), "cancelled", manifest, content_hash=seen)
    now = _load_ledger().get(pid)
    if not isinstance(now, dict) or now.get("path") != raw_path or trust.plugin_content_hash(path) != seen:
        return changed  # the tree (or the version the ledger points at) moved while the user decided
    if decision == "safe_only":
        try:
            trust.revoke_plugin_trust(pid)
            trust.revoke_plugin_persona_consent(pid)
        except OSError:
            logger.debug("the plugin trust record could not be written")
        # the user's answer is final, like a fresh safe_only install: no dangerous component runs (trust is
        # revoked), nothing waits for a renewal, and the recorded consent is the one just given
        _update_ledger(lambda data_: _set_flags(data_, pid, pending_trust=False, trusted=False, consent="safe_only"))
        return InstallResult("safe_only", pid, str(path), "", manifest)
    # A node_modules or .mcpb-cache the plugin SHIPS is never kept (D93): the
    # tree is stripped BEFORE the re-consent, so the consent covers the tree
    # without its packages and a tree that cannot be walked is never consented
    # to. The .mcpb-cache is stripped here too (the update path strips it at
    # staging): the trust hash excludes it, so a tree that still holds one
    # would be consented to with unhashed content in it. The download folder of
    # the bundle cache is the exception: it is plugin CONTENT (the trust hash
    # covers it, PR 6 decision 14), so the archive the consent covers stays.
    try:
        from ziro.plugins import node_deps

        had_cache = node_deps.holds_shipped_cache(path)
        node_deps.strip_node_modules(path, node_deps.SHIPPED_UNHASHED, keep=_KEPT_DOWNLOADS)
    except OSError as exc:
        return InstallResult("error", pid, str(path),
                             f"the shipped node_modules could not be removed: {exc}", manifest)
    try:
        trust.record_plugin_trust(pid, path)
        if plugin.settings.get("agent"):
            trust.record_plugin_persona_consent(pid, path, plugin.trust_entry)
    except OSError:
        logger.debug("the plugin trust record could not be written")
        return InstallResult("error", pid, str(path), "the trust record could not be written", manifest)
    _update_ledger(lambda data_: _set_flags(
        data_, pid, pending_trust=False, trusted=True, consent="install"))
    # The Node packages of the plugin (D93): the same install the commit does,
    # now that the tree is consented to. A skip or a failure never fails the
    # re-consent: the note says why the packages are missing.
    notes: list[str] = []
    if had_cache:
        notes.append("a shipped .mcpb-cache was removed from the tree")
    try:
        from ziro.plugins import node_deps

        result = node_deps.prepare_node_deps(pid, path, headless=headless)
        if result.status in ("skipped", "failed"):
            notes.append(f"dependencies not installed: {result.reason}")
    except Exception:  # noqa: BLE001 - the packages are never worth a failed consent
        logger.debug("the plugin Node dependencies could not be installed")
    return InstallResult("installed", pid, str(path), "", manifest, notes=notes)


def _import_installed(pid: str, entry: dict, path: Path) -> Plugin:
    """The plugin of an INSTALLED tree, imported the way ``retrust`` shows it."""
    scope: Scope = "user" if entry.get("scope") != "project" else "project"
    kind: Literal["git", "local", "marketplace"] = (
        "marketplace" if entry.get("marketplace") else
        "git" if _looks_git(str(entry.get("source", ""))) else "local")
    return import_claude_code(
        path, source=PluginSource(kind=kind, locator=str(path), ref=entry.get("ref")),
        scope=scope, entry=_read_entry_file(path), name_hint=pid.rsplit("/", 1)[-1],
        origin="marketplace", plugin_id=pid)


def backfill_consent(plugin_id: str) -> None:
    """One-time, conservative ``consent`` for a ledger entry written before the field
    existed (the Node packages gate reads it). Never raises, writes nothing sensitive.

    An installed entry exists only because the consent flow completed, so a legacy
    entry is given ``install`` when it is ``trusted`` or has no dangerous grants (the
    screen offered install only), else ``safe_only`` (a dangerous plugin installed
    untrusted). Never for a ``pending_trust`` entry, a tree whose content hash no
    longer matches the ledger, or a source the policy now refuses: those stay
    unconsented. The field's presence is the marker, so it happens at most once."""
    try:
        entry = _load_ledger().get(plugin_id)
        if not isinstance(entry, dict) or "consent" in entry or entry.get("pending_trust"):
            return
        raw = entry.get("path")
        path = Path(raw) if isinstance(raw, str) and raw else None
        recorded = entry.get("content_hash")
        if (path is None or not path.is_dir() or not isinstance(recorded, str) or not recorded
                or trust.plugin_content_hash(path) != recorded or installed_policy_refusal(entry)):
            return
        decision: ConsentDecision = "install"
        if not entry.get("trusted"):
            manifest = build_consent_manifest(_import_installed(plugin_id, entry, path))
            decision = "safe_only" if manifest.has_dangerous else "install"

        def change(data: dict[str, dict]) -> bool:
            # re-checked under the lock: a concurrent writer's entry is never overwritten
            now = data.get(plugin_id)
            if (not isinstance(now, dict) or "consent" in now or now.get("pending_trust")
                    or now.get("path") != raw or now.get("content_hash") != recorded):
                return False
            now["consent"] = decision
            return True

        _update_ledger(change)
    except Exception:  # noqa: BLE001 - a backfill is never worth an exception
        logger.debug("the plugin consent backfill failed")


def _set_entry(data: dict[str, dict], plugin_id: str, entry: dict[str, object]) -> bool:
    """Write one ledger entry (the change callback of :func:`_update_ledger`)."""
    data[plugin_id] = entry
    return True


def _set_flag(data: dict[str, dict], plugin_id: str, key: str, value: object) -> bool:
    """Set one flag of a ledger entry (the change callback of
    :func:`_update_ledger`). A missing entry is left alone."""
    entry = data.get(plugin_id)
    if not isinstance(entry, dict):
        return False
    entry[key] = value
    return True


def _set_flags(data: dict[str, dict], plugin_id: str, **flags: object) -> bool:
    """Set several flags of a ledger entry at once (a missing entry is left alone)."""
    entry = data.get(plugin_id)
    if not isinstance(entry, dict):
        return False
    entry.update(flags)
    return True


def _read_entry_file(path: Path) -> dict[str, object] | None:
    """The marketplace entry stored in an installed tree (None when there is
    none). Never raises."""
    try:
        data = json.loads((path / ENTRY_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# --- the orphan cleanup ------------------------------------------------------

def _orphan_markers(root: Path) -> list[Path]:
    """Every orphan marker of a plugins root: ``<root>/*.orphaned_at`` (the
    legacy layout) and ``<root>/.versions/*/*.orphaned_at`` (the versioned one)."""
    out: list[Path] = []
    try:
        out.extend(p for p in root.glob(f"*{ORPHAN_SUFFIX}") if p.is_file())
    except OSError:
        pass
    try:
        versions = root / VERSIONS_DIR
        for slot in sorted(versions.iterdir()) if versions.is_dir() else []:
            if not slot.is_dir():
                continue
            out.extend(p for p in slot.glob(f"*{ORPHAN_SUFFIX}") if p.is_file())
    except OSError:
        pass
    return out


def _marker_stamp(marker: Path) -> datetime | None:
    """When a marker was written (None when it cannot be read or parsed: such a
    marker never removes anything)."""
    try:
        text = marker.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def _staging_owner_pid(name: str) -> int | None:
    """The pid that owns a staging dir (the name carries it), else None."""
    parts = name.split("-")
    if len(parts) < 3 or parts[0] != ".staging":
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def _sweep_stale_staging(root: Path, cutoff: datetime) -> None:
    """Remove the staging dirs a killed run left behind (each stage has its own).

    A staging dir whose owner is STILL ALIVE is never swept: a user who left an
    install waiting for a consent overnight must still be able to confirm it.
    Only the dirs of a process that is gone (and that are older than the
    cutoff) are removed."""
    from ziro.tools.procinfo import is_alive

    try:
        entries = [e for e in root.iterdir() if e.name.startswith(".staging-")]
    except OSError:
        return
    for entry in entries:
        owner = _staging_owner_pid(entry.name)
        if owner is not None and is_alive(owner):
            continue  # the owner is alive: the install is still pending
        try:
            stale = datetime.fromtimestamp(entry.stat().st_mtime, timezone.utc) < cutoff
        except OSError:
            continue
        if stale and entry.is_dir() and not entry.is_symlink():
            _rmtree(entry, root=root)


def cleanup_orphans(
    now: datetime | None = None, *, max_age_days: int = ORPHAN_MAX_AGE_DAYS
) -> list[Path]:
    """Remove the install trees that were orphaned more than ``max_age_days``
    ago (14 days by default).

    Only a dir that carries Ziro's own marker is ever removed, and only inside a
    plugins root. Returns the removed dirs."""
    moment = now or datetime.now(timezone.utc)
    cutoff = moment - timedelta(days=max_age_days)
    removed: list[Path] = []
    active = {r for e in _load_ledger().values() if isinstance(e, dict)
              and isinstance(e.get("path"), str) and (r := _resolved(Path(e["path"]))) is not None}
    for root in discovery._native_plugin_roots():
        _sweep_stale_staging(root, moment - timedelta(days=1))
        for marker in _orphan_markers(root):
            stamp = _marker_stamp(marker)
            if stamp is None or stamp >= cutoff:
                continue
            target = Path(str(marker)[: -len(ORPHAN_SUFFIX)])
            if not target.is_dir():
                try:
                    marker.unlink()
                except OSError:
                    pass
                continue
            if not _install_path_allowed(target, root) or _resolved(target) in active:
                continue
            _rmtree_install(target, root=root)
            try:
                marker.unlink()
            except OSError:
                pass
            removed.append(target)
    return sorted(removed)


def remove(plugin_id: str, *, keep_data: bool = False) -> bool:
    """Delete the plugin tree, its ledger entry, and its trust record. Returns
    False when the plugin is not in the ledger, the ledger cannot be written
    (then nothing is deleted) or the tree cannot be deleted (then the ledger entry
    stays, so the tree keeps its slot and a retry can finish). Never raises."""
    plugin_id = normalize_plugin_id(plugin_id)
    found: list[dict] = []

    def drop(data: dict[str, dict]) -> bool:
        entry = data.get(plugin_id)
        if not isinstance(entry, dict):
            return False
        found.append(entry)
        del data[plugin_id]
        return True

    if not _update_ledger(drop) or not found:
        return False
    entry = found[0]
    path = entry.get("path")
    if isinstance(path, str):
        try:
            root = _plugins_dir("project" if entry.get("scope") == "project" else "user")
            if _install_path_allowed(Path(path), root):
                _rmtree_install(Path(path), root=root)
                if os.path.lexists(path):
                    # a tree that survives must not become invisible: put its entry back
                    _update_ledger(lambda data: _set_entry(data, plugin_id, entry))
                    return False
                # the orphan marker of that tree goes with it
                Path(path + ORPHAN_SUFFIX).unlink(missing_ok=True)
                _rmdir_empty_slot(Path(path), root)
        except (OSError, RuntimeError):  # project layer gone: nothing safe to delete
            pass
    if not keep_data:
        try:
            data_dir = vars._data_dir_path(plugin_id)
            if data_dir.is_dir():
                _rmtree(data_dir, root=vars.data_root())
        except (OSError, RuntimeError, ValueError):
            logger.debug("the plugin data dir could not be removed")
    try:
        from ziro.plugins import node_deps

        node_deps.forget_record(plugin_id)
    except Exception:  # noqa: BLE001 - a stale record only costs a rebuild
        logger.debug("the plugin node-deps record could not be removed")
    try:
        trust.revoke_plugin_trust(plugin_id)
        trust.revoke_plugin_persona_consent(plugin_id)
    except OSError:
        logger.debug("the plugin trust record could not be removed")
    if not keep_data:
        from ziro.plugins import user_config

        user_config.forget_plugin(plugin_id)  # stored secrets and options must not outlive the plugin
    try:
        discovery.reload_registry()
    except Exception:  # noqa: BLE001 - a scan failure never fails the removal
        logger.debug("the plugin registry could not be reloaded")
    return True


def enable(plugin_id: str) -> bool:
    """Enable an installed plugin (persists to plugins_state.json)."""
    plugin_id = normalize_plugin_id(plugin_id)
    if plugin_id not in _load_ledger():
        return False
    discovery.set_enabled(plugin_id, True)
    discovery.reload_registry()
    return True


def disable(plugin_id: str) -> bool:
    """Disable an installed plugin (unsurfaces its components)."""
    plugin_id = normalize_plugin_id(plugin_id)
    if plugin_id not in _load_ledger():
        return False
    discovery.set_enabled(plugin_id, False)
    discovery.reload_registry()
    return True
