"""Plugin installer (Track J F34.2).

Install / update / remove / enable / disable a plugin from a **git url or a local
path**, gated by the F34.1 consent manifest + trust records. Marketplace-resolved
sources (``name:plugin``) are F35; the CLI/TUI consent prompt is F34.3/F36 — this
module takes a ``consent`` callback so it stays UI-free and testable.

Install flow (design spec §6.2): resolve source → fetch (clone/copy) at pinned ref
into ``<scope>/.ziro/plugins/`` (verbatim CC layout) → import → build consent
manifest → ``consent(manifest)`` → on approval record trust + ledger + enable →
reload the registry so components surface. Dangerous grants are trusted only on a
full ``install`` decision; ``safe_only`` installs but leaves them inert; ``cancel``
removes the fetched tree and records nothing.

State: a single user-level ledger ``<USER_ROOT>/plugins/installed.json``
(``plugin_id -> {source, ref, scope, path, trusted}``). Trust lives in
``trusted.json`` (F34.1). Import-light (stdlib + git subprocess + the canonical
model); every failure is a returned ``InstallResult`` status, never a raised
exception to the caller.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from ziro.core import trust
from ziro.plugins import discovery, vars
from ziro.plugins.adapters.import_claude_code import import_claude_code
from ziro.plugins.consent import ConsentManifest, build_consent_manifest
from ziro.plugins.models import PluginSource

ConsentDecision = Literal["install", "safe_only", "cancel"]
ConsentFn = Callable[[ConsentManifest], ConsentDecision]
Scope = Literal["user", "project"]


@dataclass
class InstallResult:
    status: Literal["installed", "safe_only", "cancelled", "error"]
    plugin_id: str
    path: str | None
    message: str
    manifest: ConsentManifest | None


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
        data = json.loads(_ledger_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_ledger(data: dict[str, dict]) -> None:
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def list_installed() -> dict[str, dict]:
    """The install ledger: ``{plugin_id: {source, ref, scope, path, trusted}}``."""
    return _load_ledger()


# --- install ids ------------------------------------------------------------

def normalize_plugin_id(s: str) -> str:
    """Map an install id to the ledger id: ``plugin@market`` / ``market:plugin`` →
    ``market/plugin`` (D14). Anything else (a raw source, an unknown marketplace) is
    returned unchanged. Never raises."""
    from ziro.plugins.marketplace import parse_install_spec

    try:
        parsed = parse_install_spec(s)
    except Exception:  # noqa: BLE001 - a bad id is never a crash
        return s
    return f"{parsed[0]}/{parsed[1]}" if parsed else s


def _install_spec_error(source: str) -> str:
    """A clear message when the source looks like an install id but is not one."""
    from ziro.plugins.marketplace import install_spec_error

    try:
        return install_spec_error(source)
    except Exception:  # noqa: BLE001 - a bad id is never a crash
        return ""


# --- fetch ------------------------------------------------------------------

def _looks_git(source: str) -> bool:
    return source.startswith("git@") or source.endswith(".git") or "://" in source


def _fetch(source: str, ref: str | None, dest: Path) -> None:
    """Clone (git) or copy (local path) ``source`` into ``dest`` (must not exist)."""
    if _looks_git(source):
        cmd = ["git", "clone", "--depth", "1"]
        if ref:
            cmd += ["--branch", ref]
        cmd += [source, str(dest)]
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    else:
        p = Path(source)
        if not p.is_dir():
            raise FileNotFoundError(f"local source not found: {source}")
        shutil.copytree(p, dest)


# The slot is plugin-controlled (last segment of plugin.id): it must be ONE plain path segment
# that cannot alias the plugins root, the user root, the data root, the staging tree or the ledger.
_RESERVED_SLOTS = frozenset({"data", ".staging", "installed.json"})
_SLOT_OK = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")  # no leading dot, so never "." or ".."
MAX_SEGMENT_CHARS = 128  # a segment becomes a directory name: keep it inside every filesystem limit


def _slot_error(slot: str) -> str:
    if slot in _RESERVED_SLOTS:
        return f"a plugin named '{slot}' cannot be installed: that name is reserved"
    if not _SLOT_OK.fullmatch(slot):
        return "plugin name is not a safe install directory name"
    return ""


def segment_error(name: str) -> str:
    """Why ``name`` cannot be used as ONE install path segment ("" when it can).

    The PR 1 installer slot rules: one plain path segment (never ``.``/``..``, never a
    separator) and never a reserved name (``data``, ``.staging``, ``installed.json``).
    A segment is also a directory name, so it stays short.
    """
    if name in _RESERVED_SLOTS:
        return "is a reserved install name"
    if len(name) > MAX_SEGMENT_CHARS:
        return "is too long for an install name"
    if not _SLOT_OK.fullmatch(name):
        return "is not a safe install name"
    return ""


def _rmtree(path: Path, *, root: Path | None = None) -> None:
    # Only ever delete a strict child of the plugins dir, never the plugins root, the user
    # root or the shared data root (which holds every plugin's data).
    pdir = (root or _plugins_dir("user")).resolve()
    target = path.resolve()
    if target.parent != pdir or target == vars.data_root().resolve():
        return
    shutil.rmtree(path, ignore_errors=True)


# --- install / update / remove ---------------------------------------------

def stage(
    source: str,
    *,
    ref: str | None = None,
    scope: Scope = "user",
    plugins_dir: Path | None = None,
) -> StagedInstall | InstallResult:
    """Fetch + import a plugin into a staging tree and build its consent manifest,
    WITHOUT committing. Returns a ``StagedInstall`` (pass to ``commit``) or an
    ``error`` ``InstallResult``. Never raises."""
    spec_error = _install_spec_error(source)
    if spec_error:
        # an install id that cannot be one (a reserved name, a path in a name): a
        # clear message, not a confusing fetch failure.
        return InstallResult("error", "", None, spec_error, None)
    pdir = plugins_dir or _plugins_dir(scope)
    try:
        pdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return InstallResult("error", "", None, f"install directory is not usable: {exc}", None)
    staging = pdir / ".staging"
    _rmtree(staging, root=pdir)

    try:
        _fetch(source, ref, staging)
    except Exception as exc:  # noqa: BLE001 — surface as a status, don't crash the caller
        _rmtree(staging, root=pdir)
        return InstallResult("error", "", None, f"fetch failed: {exc}", None)

    kind: Literal["git", "local"] = "git" if _looks_git(source) else "local"
    try:
        plugin = import_claude_code(
            staging, source=PluginSource(kind=kind, locator=source, ref=ref), scope=scope)
    except Exception as exc:  # noqa: BLE001
        _rmtree(staging, root=pdir)
        return InstallResult("error", "", None, f"import failed: {exc}", None)

    slot = plugin.id.rsplit("/", 1)[-1]
    if err := _slot_error(slot):
        _rmtree(staging, root=pdir)
        return InstallResult("error", plugin.id, None, err, None)
    return StagedInstall(
        plugin_id=plugin.id, manifest=build_consent_manifest(plugin),
        staging=str(staging), dest=str(pdir / slot),
        source=source, ref=ref, scope=scope,
        persona_agent=str(plugin.settings.get("agent") or ""),
        trust_entry=plugin.trust_entry,
    )


def commit(staged: StagedInstall, decision: ConsentDecision) -> InstallResult:
    """Apply a consent decision to a ``StagedInstall``: ``cancel`` discards the
    staging tree; ``install``/``safe_only`` move it into place, record trust (only
    on a full ``install`` of a dangerous plugin), write the ledger, and reload the
    registry so components surface. Never raises."""
    staging = Path(staged.staging)
    pdir = staging.parent
    if decision == "cancel":
        _rmtree(staging, root=pdir)
        return InstallResult("cancelled", staged.plugin_id, None, "cancelled", staged.manifest)

    dest = Path(staged.dest)
    err = _slot_error(dest.name)
    if not err and (staging.name != ".staging" or dest.resolve().parent != pdir.resolve()):
        err = "install destination is outside the plugins directory"
    if err:
        _rmtree(staging, root=pdir)
        return InstallResult("error", staged.plugin_id, None, err, staged.manifest)
    if not staging.exists():
        return InstallResult("error", staged.plugin_id, None, "staging tree missing", staged.manifest)
    if dest.exists():
        _rmtree(dest, root=pdir)
    try:
        shutil.move(str(staging), str(dest))
    except OSError as exc:
        _rmtree(staging, root=pdir)
        return InstallResult("error", staged.plugin_id, None, f"install failed: {exc}", staged.manifest)

    trusted = decision == "install" and staged.manifest.has_dangerous
    if trusted:
        trust.record_plugin_trust(staged.plugin_id, dest)
    else:
        # A reinstall/downgrade must never leave a stale trust record standing.
        trust.revoke_plugin_trust(staged.plugin_id)

    # The persona consent (S1): a plugin that declares ``settings.agent`` sets the
    # ACTIVE PERSONA while it is on, so it needs a consent of its own. The user
    # gave one by approving the FULL plugin ("install"); a "safe_only" install
    # keeps the persona inert (the user declined the whole plugin). The consent
    # is a separate record from the dangerous trust: it never enables a hook or a
    # stdio MCP server.
    if staged.persona_agent and decision == "install":
        trust.record_plugin_persona_consent(staged.plugin_id, dest, staged.trust_entry)
    else:
        trust.revoke_plugin_persona_consent(staged.plugin_id)

    ledger = _load_ledger()
    ledger[staged.plugin_id] = {
        "source": staged.source, "ref": staged.ref, "scope": staged.scope,
        "path": str(dest), "trusted": trusted,
    }
    _save_ledger(ledger)
    discovery.set_enabled(staged.plugin_id, True)
    discovery.reload_registry()  # surface into the process registry

    status: Literal["installed", "safe_only"] = (
        "safe_only" if decision == "safe_only" else "installed")
    return InstallResult(status, staged.plugin_id, str(dest), "", staged.manifest)


def install(
    source: str,
    *,
    ref: str | None = None,
    scope: Scope = "user",
    consent: ConsentFn,
    plugins_dir: Path | None = None,
) -> InstallResult:
    """Fetch, consent-gate, and install a plugin in one call (stage → commit with
    the consent callback's decision). Never raises — failures are an ``error``
    status."""
    staged = stage(source, ref=ref, scope=scope, plugins_dir=plugins_dir)
    if isinstance(staged, InstallResult):
        return staged  # fetch/import error
    return commit(staged, consent(staged.manifest))


def update(plugin_id: str, *, consent: ConsentFn) -> InstallResult:
    """Re-fetch a plugin from its recorded source and re-run the install/consent
    flow. Because the content hash re-derives, any change re-revokes trust until
    re-consented (F34.1)."""
    entry = _load_ledger().get(plugin_id)
    if not isinstance(entry, dict):
        return InstallResult("error", plugin_id, None, "not installed", None)
    # Force re-consent: drop the old trust so an unchanged full-install re-records it.
    trust.revoke_plugin_trust(plugin_id)
    trust.revoke_plugin_persona_consent(plugin_id)
    return install(
        str(entry.get("source", "")),
        ref=entry.get("ref"),
        scope=entry.get("scope", "user"),
        consent=consent,
    )


def remove(plugin_id: str, *, keep_data: bool = False) -> bool:
    """Delete the plugin tree, its ledger entry, and its trust record. Returns
    False when the plugin is not in the ledger."""
    ledger = _load_ledger()
    entry = ledger.pop(plugin_id, None)
    if entry is None:
        return False
    path = entry.get("path")
    if isinstance(path, str):
        try:
            _rmtree(Path(path), root=_plugins_dir(entry.get("scope", "user")))
        except RuntimeError:  # project layer gone: nothing safe to delete
            pass
    if not keep_data:
        data = vars._data_dir_path(plugin_id)
        if data.is_dir():
            _rmtree(data, root=vars.data_root())
    _save_ledger(ledger)
    trust.revoke_plugin_trust(plugin_id)
    trust.revoke_plugin_persona_consent(plugin_id)
    discovery.reload_registry()
    return True


def enable(plugin_id: str) -> bool:
    """Enable an installed plugin (persists to plugins_state.json)."""
    if plugin_id not in _load_ledger():
        return False
    discovery.set_enabled(plugin_id, True)
    discovery.reload_registry()
    return True


def disable(plugin_id: str) -> bool:
    """Disable an installed plugin (unsurfaces its components)."""
    if plugin_id not in _load_ledger():
        return False
    discovery.set_enabled(plugin_id, False)
    discovery.reload_registry()
    return True
