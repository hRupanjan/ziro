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
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from ziro.core import trust
from ziro.plugins import discovery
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


def _rmtree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


# --- install / update / remove ---------------------------------------------

def install(
    source: str,
    *,
    ref: str | None = None,
    scope: Scope = "user",
    consent: ConsentFn,
    plugins_dir: Path | None = None,
) -> InstallResult:
    """Fetch, consent-gate, and install a plugin. Never raises — failures are an
    ``error`` status."""
    pdir = plugins_dir or _plugins_dir(scope)
    pdir.mkdir(parents=True, exist_ok=True)
    staging = pdir / ".staging"
    _rmtree(staging)

    try:
        _fetch(source, ref, staging)
    except Exception as exc:  # noqa: BLE001 — surface as a status, don't crash the caller
        _rmtree(staging)
        return InstallResult("error", "", None, f"fetch failed: {exc}", None)

    kind: Literal["git", "local"] = "git" if _looks_git(source) else "local"
    try:
        plugin = import_claude_code(
            staging, source=PluginSource(kind=kind, locator=source, ref=ref), scope=scope)
    except Exception as exc:  # noqa: BLE001
        _rmtree(staging)
        return InstallResult("error", "", None, f"import failed: {exc}", None)

    manifest = build_consent_manifest(plugin)
    decision = consent(manifest)
    if decision == "cancel":
        _rmtree(staging)
        return InstallResult("cancelled", plugin.id, None, "cancelled", manifest)

    slot = plugin.id.rsplit("/", 1)[-1]
    dest = pdir / slot
    if dest.exists():
        _rmtree(dest)
    shutil.move(str(staging), str(dest))

    trusted = decision == "install" and manifest.has_dangerous
    if trusted:
        trust.record_plugin_trust(plugin.id, dest)
    else:
        # A reinstall/downgrade must never leave a stale trust record standing.
        trust.revoke_plugin_trust(plugin.id)

    ledger = _load_ledger()
    ledger[plugin.id] = {
        "source": source, "ref": ref, "scope": scope,
        "path": str(dest), "trusted": trusted,
    }
    _save_ledger(ledger)
    discovery.set_enabled(plugin.id, True)
    discovery.reload_registry()  # surface into the process registry

    status: Literal["installed", "safe_only"] = (
        "safe_only" if decision == "safe_only" else "installed")
    return InstallResult(status, plugin.id, str(dest), "", manifest)


def update(plugin_id: str, *, consent: ConsentFn) -> InstallResult:
    """Re-fetch a plugin from its recorded source and re-run the install/consent
    flow. Because the content hash re-derives, any change re-revokes trust until
    re-consented (F34.1)."""
    entry = _load_ledger().get(plugin_id)
    if not isinstance(entry, dict):
        return InstallResult("error", plugin_id, None, "not installed", None)
    # Force re-consent: drop the old trust so an unchanged full-install re-records it.
    trust.revoke_plugin_trust(plugin_id)
    return install(
        str(entry.get("source", "")),
        ref=entry.get("ref"),
        scope=entry.get("scope", "user"),
        consent=consent,
    )


def remove(plugin_id: str) -> bool:
    """Delete the plugin tree, its ledger entry, and its trust record. Returns
    False when the plugin is not in the ledger."""
    ledger = _load_ledger()
    entry = ledger.pop(plugin_id, None)
    if entry is None:
        return False
    path = entry.get("path")
    if isinstance(path, str):
        _rmtree(Path(path))
    _save_ledger(ledger)
    trust.revoke_plugin_trust(plugin_id)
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
