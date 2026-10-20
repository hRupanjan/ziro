"""Folder-trust gate for project-layer config (F19b, replan decision #2).

Running ``ziro`` in a directory with a ``./.ziro/`` layer means executing
config that directory's author wrote. An untrusted directory must not be able
to launch subprocesses or widen permissions just because you ``cd``'d into it.

The rule is **prompt + narrow-only**: the first interactive run in a new project
directory prompts to trust it; the decision is recorded in
``<USER_ROOT>/trusted.json`` (path + a hash of the ``.ziro`` config so a later
edit can be re-confirmed). Until a directory is trusted, the *dangerous* project
config files — ``permissions.yaml`` (permission widening), ``mcp_servers.yaml``
(stdio subprocess launch), ``hooks.yaml`` (shell hooks) — and the repo ``.env``
are ignored (they fall through to the user / bundled layers). Safe overrides
(personas, tool policy, guardrails that only narrow) still load. Headless runs
default to **untrusted** (never prompt, never widen).

This module is pure state (read/record/hash); the interactive prompt lives in
the driver loop (``ziro_cli/main.py``), which calls :func:`ensure_trust_decision`.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path

from loguru import logger

from ziro.core.paths import CONFIG_DIRNAME, resolve_user_root

# Project-layer files whose contents can cause a side effect or widen authority.
# These are skipped from an untrusted project ``.ziro`` layer (see
# ``AgentProfile._resolve``). Conservative: an untrusted project cannot ship any
# of these at all (so it can neither widen nor even narrow through them).
DANGEROUS_PROJECT_FILES: frozenset[str] = frozenset(
    {"permissions.yaml", "mcp_servers.yaml", "hooks.yaml", "plugin_config.yaml"}
)

# The consolidated ``settings.yaml`` analog of ``DANGEROUS_PROJECT_FILES`` — the
# section names (file stem minus ``_policy``/``_servers``) whose contents can widen
# authority or launch a subprocess. Skipped from an untrusted project layer when
# merging per-agent sections (see ``AgentProfile._section``).
DANGEROUS_SECTIONS: frozenset[str] = frozenset(
    {"permissions", "mcp", "hooks", "plugins"}
)

_TRUST_VERSION = 1


def _trust_path() -> Path:
    return resolve_user_root() / "trusted.json"


def _load() -> dict:
    try:
        data = json.loads(_trust_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing / corrupt → empty (nothing trusted)
        return {"version": _TRUST_VERSION, "trusted": {}}
    if not isinstance(data, dict) or "trusted" not in data:
        return {"version": _TRUST_VERSION, "trusted": {}}
    return data


def _save(data: dict) -> None:
    path = _trust_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _key(project_dir: Path) -> str:
    return str(Path(project_dir).resolve())


def config_hash(project_dir: Path) -> str:
    """Stable hash of the project's ``.ziro`` config files (sorted, content-based).

    Used to detect that a trusted directory's config changed since it was
    trusted, so the driver can re-confirm. Directory contents only — data/ and
    dot-files are skipped."""
    ziro = Path(project_dir).resolve() / CONFIG_DIRNAME
    h = hashlib.sha256()
    if ziro.is_dir():
        for f in sorted(ziro.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(ziro).as_posix()
            if rel.startswith("data/"):
                continue  # runtime data isn't config
            h.update(rel.encode("utf-8"))
            h.update(b"\0")
            try:
                h.update(f.read_bytes())
            except OSError:
                continue
            h.update(b"\0")
    return h.hexdigest()


def is_trusted(project_dir: Path | None) -> bool:
    """True only if ``project_dir`` was explicitly trusted **and** its config
    hash still matches what was trusted (an edit since then → untrusted until
    re-confirmed). ``None`` (no project layer) is trivially not-untrusted, but
    callers should treat "no project" separately."""
    if project_dir is None:
        return False
    if os.environ.get("ZIRO_TRUST_ALL") == "1":  # test / power-user escape hatch
        return True
    # A dev checkout owns its own source tree — never gate the developer's repo.
    from ziro.core.paths import PACKAGE_ROOT, _is_dev_checkout

    if _is_dev_checkout() and Path(project_dir).resolve() == PACKAGE_ROOT.resolve():
        return True
    entry = _load()["trusted"].get(_key(project_dir))
    if not isinstance(entry, dict):
        return False
    return entry.get("hash") == config_hash(project_dir)


def is_recorded(project_dir: Path | None) -> bool:
    """True if the directory has *any* recorded trust decision (hash may be
    stale). Distinguishes "never seen" from "seen but changed"."""
    if project_dir is None:
        return False
    return _key(project_dir) in _load()["trusted"]


def record_trust(project_dir: Path) -> None:
    """Trust ``project_dir`` at its current config hash."""
    data = _load()
    data["trusted"][_key(project_dir)] = {"hash": config_hash(project_dir)}
    _save(data)


def revoke_trust(project_dir: Path) -> None:
    data = _load()
    data["trusted"].pop(_key(project_dir), None)
    _save(data)


# --- plugin trust (Track J F34) --------------------------------------------
#
# A plugin installed/discovered on disk is third-party code. Its *dangerous*
# components (hooks that run shell, stdio MCP servers that spawn processes,
# permissions.yaml that widens authority) stay inert until the plugin is
# explicitly trusted. Trust is keyed ``plugin_id -> content-hash of the whole
# plugin tree`` in the SAME ``trusted.json`` (a separate ``plugins`` section), so
# editing any file in the plugin re-revokes trust — the same "edit re-confirms"
# rule as folder trust above. Safe components (skills, agents, non-``!bash``
# prompt-commands, http MCP) never need trust.
#
# The hash covers the plugin's CONTENT only. VCS metadata (``.git``), the
# marketplace cache (``.mcpb-cache``) and the installed node packages
# (``node_modules``) are EXCLUDED (D15, D103): they are not plugin content,
# they churn on their own (a ``git fetch`` must not untrust a plugin), and the
# packages are fully determined by ``package.json`` and the lockfile, which
# stay hashed. A record written by the previous algorithm is migrated silently
# (once) instead of revoking trust: the old hash still has to match.

# Path components that never contribute to the plugin trust hash (D15, D103).
HASH_EXCLUDED_DIRS: frozenset[str] = frozenset({".git", ".mcpb-cache", "node_modules"})

# The trust-hash algorithm of a record. 2 = the current one (excluded dirs).
# A record without the marker was written by the previous algorithm and may be
# migrated (D15).
TRUST_HASH_ALGO = 2


def _strict_security() -> bool:
    return os.environ.get("ZIRO_STRICT_SECURITY", "").strip().lower() in {"1", "true", "yes", "on"}


def strict_security() -> bool:
    """True when ``ZIRO_STRICT_SECURITY`` forbids third-party code (fail-closed)."""
    return _strict_security()


def _inside(base: Path, path: Path) -> bool:
    """True when ``path`` really lives inside ``base``.

    A plugin tree may hold a symlink that points outside it. The hash covers
    plugin content only, so such a file is skipped instead of being read."""
    try:
        return path.resolve().is_relative_to(base)
    except (OSError, RuntimeError, ValueError):  # symlink loop, unreadable path
        return False


def plugin_content_hash(plugin_dir: Path) -> str:
    """Stable content hash of every file in the plugin tree (sorted, content-based).

    Editing/adding/removing any file changes the hash, which revokes trust until
    the new content is re-consented. The excluded directories (``.git``,
    ``.mcpb-cache``, ``node_modules``) and any file that resolves outside the
    plugin tree are skipped (D15, D103)."""
    base = Path(plugin_dir).resolve()
    h = hashlib.sha256()
    if base.is_dir():
        for f in sorted(base.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(base)
            if any(part in HASH_EXCLUDED_DIRS for part in rel.parts):
                continue
            if not _inside(base, f):
                continue
            h.update(rel.as_posix().encode("utf-8"))
            h.update(b"\0")
            try:
                h.update(f.read_bytes())
            except OSError:
                continue
            h.update(b"\0")
    return h.hexdigest()


def _legacy_plugin_content_hash(plugin_dir: Path) -> str:
    """The hash of the previous algorithm: EVERY file of the tree, VCS metadata
    and installed packages included.

    Kept so a record written before D15 can be recognized (and migrated once)
    instead of silently revoking trust."""
    base = Path(plugin_dir).resolve()
    h = hashlib.sha256()
    if base.is_dir():
        for f in sorted(base.rglob("*")):
            if not f.is_file():
                continue
            h.update(f.relative_to(base).as_posix().encode("utf-8"))
            h.update(b"\0")
            try:
                h.update(f.read_bytes())
            except OSError:
                continue
            h.update(b"\0")
    return h.hexdigest()


def _bind_entry(tree_hash: str, entry: Mapping[str, object] | None) -> str:
    """Fold a marketplace entry into a tree hash (canonical JSON)."""
    if not entry:
        return tree_hash
    canon = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha256(f"{tree_hash}\0entry\0{canon}".encode()).hexdigest()


def _migrate_record(plugin_id: str, plugin_dir: Path, entry: Mapping[str, object] | None, *,
                    persona: bool = False) -> None:
    """Rewrite a record written by the previous hash algorithm with the current
    one (D15). A trust store that cannot be written must not break the check:
    the plugin keeps its (still matching) trust and the migration is retried
    later."""
    try:
        if persona:
            record_plugin_persona_consent(plugin_id, plugin_dir, entry)
        else:
            record_plugin_trust(plugin_id, plugin_dir, entry)
    except OSError:  # read-only or full trust store
        logger.debug("plugin trust record could not be migrated")


def plugin_trust_hash(plugin_dir: Path, entry: Mapping[str, object] | None = None) -> str:
    """What plugin trust records and checks: the tree hash, plus the canonical JSON of a
    marketplace entry that lives OUTSIDE the tree (Claude Code discovered plugins), so a
    changed entry re-requires consent. No entry: exactly ``plugin_content_hash``."""
    return _bind_entry(plugin_content_hash(plugin_dir), entry)


def _legacy_plugin_trust_hash(plugin_dir: Path, entry: Mapping[str, object] | None = None) -> str:
    """The trust hash of the previous algorithm: the legacy tree hash with the
    same entry binding."""
    return _bind_entry(_legacy_plugin_content_hash(plugin_dir), entry)


def is_plugin_trusted(plugin_id: str, plugin_dir: Path, entry: Mapping[str, object] | None = None) -> bool:
    """True only if ``plugin_id`` was explicitly trusted **and** its trust hash
    still matches what was trusted (any edit since → untrusted until re-consented).

    A record written by the previous algorithm is migrated silently (D15): when
    the old-algorithm hash still matches, the record is rewritten with the new
    hash and the algorithm marker, and the plugin stays trusted. A migrated
    record never falls back to the old algorithm again."""
    rec = _load().get("plugins", {}).get(plugin_id)
    if not isinstance(rec, dict):
        return False
    if rec.get("hash") == plugin_trust_hash(plugin_dir, entry):
        return True
    if rec.get("algo") != TRUST_HASH_ALGO and rec.get("hash") == _legacy_plugin_trust_hash(plugin_dir, entry):
        _migrate_record(plugin_id, plugin_dir, entry)  # D15 silent one-time migration
        return True
    return False


def is_plugin_recorded(plugin_id: str) -> bool:
    """True if the plugin has *any* recorded trust decision (hash may be stale)."""
    return plugin_id in _load().get("plugins", {})


_revision = 0  # bumped on every trust change so a run-time verdict cache never outlives a grant or revoke


def trust_revision() -> tuple[int, int]:
    """This process's change counter plus the mtime of ``trusted.json``, so an untrust from another terminal
    misses a run-time verdict cache too."""
    try:
        stamp = _trust_path().stat().st_mtime_ns
    except OSError:
        stamp = 0
    return _revision, stamp


def record_plugin_trust(
    plugin_id: str, plugin_dir: Path, entry: Mapping[str, object] | None = None, *,
    expected_hash: str | None = None,
) -> bool:
    """Trust ``plugin_id`` at its current trust hash. With ``expected_hash`` (the hash the
    user consented to) nothing is recorded, and False returned, when the plugin changed since."""
    h = plugin_trust_hash(plugin_dir, entry)
    if expected_hash is not None and h != expected_hash:
        return False
    global _revision
    data = _load()
    data.setdefault("plugins", {})[plugin_id] = {"hash": h, "algo": TRUST_HASH_ALGO}
    _save(data)
    _revision += 1
    return True


def revoke_plugin_trust(plugin_id: str) -> None:
    global _revision
    data = _load()
    data.get("plugins", {}).pop(plugin_id, None)
    _save(data)
    _revision += 1


# --- plugin persona consent (PR 4, S1) --------------------------------------
#
# A plugin's ``settings.agent`` sets the ACTIVE PERSONA while the plugin is on
# (it replaces the composed soul), so it needs a consent of its own. The
# dangerous-trust record is the wrong record: a plugin whose only component is an
# agent carries no dangerous grant, so the installer never records a trust hash
# for it, and reusing the "plugins" section would let a persona consent switch
# the plugin's DANGEROUS parts on. The persona consent therefore lives in its own
# section: it says "the user approved this plugin's persona", nothing else.


def record_plugin_persona_consent(
    plugin_id: str, plugin_dir: Path, entry: Mapping[str, object] | None = None
) -> bool:
    """Record the user's consent to a plugin's persona at its current trust hash.

    The hash is the plugin's tree hash (plus its marketplace entry), so an edit
    re-revokes the consent exactly like the dangerous trust does."""
    h = plugin_trust_hash(plugin_dir, entry)
    global _revision
    data = _load()
    data.setdefault("personas", {})[plugin_id] = {"hash": h, "algo": TRUST_HASH_ALGO}
    _save(data)
    _revision += 1
    return True


def is_plugin_persona_consented(
    plugin_id: str, plugin_dir: Path, entry: Mapping[str, object] | None = None
) -> bool:
    """True only if the user consented to this plugin's persona AND the plugin is
    unchanged since (any edit re-revokes the consent).

    A record written by the previous hash algorithm is migrated silently, like
    the dangerous trust record (D15)."""
    rec = _load().get("personas", {}).get(plugin_id)
    if not isinstance(rec, dict):
        return False
    if rec.get("hash") == plugin_trust_hash(plugin_dir, entry):
        return True
    if rec.get("algo") != TRUST_HASH_ALGO and rec.get("hash") == _legacy_plugin_trust_hash(plugin_dir, entry):
        _migrate_record(plugin_id, plugin_dir, entry, persona=True)  # D15 silent one-time migration
        return True
    return False


def revoke_plugin_persona_consent(plugin_id: str) -> None:
    """Forget a persona consent (an untrust, a removal, a re-install)."""
    global _revision
    data = _load()
    personas = data.get("personas")
    if isinstance(personas, dict) and personas.pop(plugin_id, None) is not None:
        _save(data)
        _revision += 1


def plugin_dangerous_allowed(
    plugin_id: str, plugin_dir: Path, *, headless: bool = False,
    entry: Mapping[str, object] | None = None,
) -> bool:
    """Whether a plugin's DANGEROUS components (shell_exec / process_spawn /
    permission_widen grants) may activate. Requires an unbroken trust record, and
    is force-inert under ``ZIRO_STRICT_SECURITY`` or a headless run (fail-closed —
    a non-interactive context can never consent). Safe components ignore this."""
    if headless or _strict_security():
        return False
    return is_plugin_trusted(plugin_id, plugin_dir, entry)
