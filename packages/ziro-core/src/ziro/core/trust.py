"""Folder-trust gate for project-layer config (F19b, replan decision #2).

Running ``ziro`` in a directory with a ``./.ziro/`` layer means executing
config that directory's author wrote. An untrusted directory must not be able
to launch subprocesses or widen permissions just because you ``cd``'d into it.

The rule is **prompt + narrow-only**: the first interactive run in a new project
directory prompts to trust it; the decision is recorded in
``<USER_ROOT>/trusted.json`` (path + a hash of the ``.ziro`` config so a later
edit can be re-confirmed). Until a directory is trusted, the *dangerous* project
config — every section in ``DANGEROUS_SECTIONS`` (permissions, mcp, hooks, modes,
fs, guardrails, ...) — and the repo ``.env`` are ignored (they fall through to the
user / bundled layers). Safe overrides (personas, core tools, limits that only
narrow) still load. Headless runs default to **untrusted** (never prompt, never
widen).

This module is pure state (read/record/hash); the interactive prompt lives in
the driver loop (``ziro_cli/main.py``), which calls :func:`ensure_trust_decision`.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Protocol

from loguru import logger

from ziro.core.paths import CONFIG_DIRNAME, resolve_user_root
from ziro.core.safepath import is_link

# Project-layer files whose contents can cause a side effect or widen authority.
# These are skipped from an untrusted project ``.ziro`` layer (see
# ``AgentProfile._resolve``). Conservative: an untrusted project cannot ship any
# of these at all (so it can neither widen nor even narrow through them).
DANGEROUS_PROJECT_FILES: frozenset[str] = frozenset(
    {"permissions.yaml", "mcp_servers.yaml", "hooks.yaml", "plugin_config.yaml", "sandbox_policy.yaml",
     "modes_policy.yaml", "fs_policy.yaml", "webfetch_policy.yaml", "websearch_policy.yaml",
     "guardrails_policy.yaml", "voice_policy.yaml", "agents_md_policy.yaml", "system_info_policy.yaml",
     "memory_policy.yaml", "queue_policy.yaml", "compaction_policy.yaml", "attachment_policy.yaml"}
)

# The consolidated ``settings.yaml`` analog of ``DANGEROUS_PROJECT_FILES`` — the
# section names (file stem minus ``_policy``/``_servers``) whose contents can widen
# authority or launch a subprocess. Skipped from an untrusted project layer when
# merging per-agent sections (see ``AgentProfile._section``). Why the less obvious
# ones: ``modes`` can start in auto; ``fs`` and ``agents_md`` can read outside the
# project; ``webfetch`` can reach private hosts; ``websearch``, ``guardrails`` and
# ``voice`` can send queries or an API key to a URL of the project's choice;
# ``memory`` and ``compaction`` pick a model the conversation goes to; ``queue`` and
# ``attachments`` only hold limits.
DANGEROUS_SECTIONS: frozenset[str] = frozenset(
    {"permissions", "mcp", "hooks", "plugins", "sandbox", "modes", "fs", "webfetch", "websearch",
     "guardrails", "voice", "agents_md", "system_info", "memory", "queue", "compaction", "attachments"}
)

# Keys inside an otherwise safe section that an untrusted project layer may not
# set: ``subagents.routing`` would reopen routes the user's own policy closed,
# ``subagents.model_defaults`` would pick the models every child runs on, and the
# shell's keys would widen or move a boundary a lower layer set (the F53 sandbox, the
# command allow/deny lists) or pick the program that runs commands. ``tools.denylist``
# replaces on merge, so it would drop the user's own entries. ``meta`` picks where the
# conversation is sent; for an agent the user already has it is ignored whole (see
# ``agent_profiles._build_layered_profile``).
DANGEROUS_KEYS: dict[str, frozenset[str]] = {
    "subagents": frozenset({"routing", "model_defaults", "background", "notify_on_completion",
                            "transcript_max_chars"}),
    "shell": frozenset({"sandbox_launcher", "sandbox_image", "workdir", "env_passthrough", "secrets",
                        "allow", "deny", "use_shell", "shell_executable", "bash_path", "interpreter",
                        "session", "background", "persist_background", "bg_shell_ttl_hours", "max_background",
                        "timeout_s", "max_output_bytes"}),
    "tools": frozenset({"denylist", "max_active", "soft_tool_round_budget", "hard_tool_round_budget",
                        "recursion_limit"}),
    "meta": frozenset({"model", "provider", "reasoning_effort", "retry"}),
}

# Keys an untrusted project layer may set ONLY to the one value that tightens:
# ``shell.mode: sandbox`` never falls back to the host, so it is honoured, while
# any other mode is dropped. Applied next to ``DANGEROUS_KEYS`` (see
# ``AgentProfile._section``), never through ``narrow_untrusted``: that one keeps the
# stricter of two values, and here every other value is dropped.
TIGHTEN_ONLY_VALUES: dict[str, dict[str, object]] = {
    "shell": {"mode": "sandbox", "enabled": False, "confine": True},
}


def strip_untrusted(section: str, data: dict) -> dict:
    """``data`` minus what an untrusted layer may not set in ``section``: its
    ``DANGEROUS_KEYS``, and a ``TIGHTEN_ONLY_VALUES`` key unless at its tightening
    value. The one place the rule lives; callers must not re-derive it."""
    drop = DANGEROUS_KEYS.get(section, frozenset())
    tighten_only = TIGHTEN_ONLY_VALUES.get(section, {})
    return {
        k: v for k, v in data.items()
        if k not in drop and (k not in tighten_only or v == tighten_only[k])
    }


# Keys an untrusted project layer may only tighten (see ``narrow_untrusted``).
# A boolean narrows towards off (``False < True``).
NARROW_KEYS: dict[str, frozenset[str]] = {
    "subagents": frozenset({
        "enabled", "max_depth", "max_spawns_per_thread", "allowed_children", "denylist",
        "enable_parallel", "max_parallel", "max_background", "timeout_s", "auto_reinvoke",
        "child_recursion_count_default", "max_child_requests",
    }),
    "tools": frozenset({"core_tools"}),
    "code": frozenset({"mode", "approvals", "max_calls"}),
}

# The named values of ``NARROW_KEYS``, the strictest first.
_STRICTEST_FIRST: dict[tuple[str, str], tuple[str, ...]] = {
    ("code", "mode"): ("off", "mixed", "only"),
    ("code", "approvals"): ("call", "script"),
}


def _stricter(order: tuple[str, ...], lower: object, value: object) -> object:
    """The stricter of two named values; one that is not in ``order`` cannot narrow (fail closed)."""
    names = ["off" if v is False else v for v in (lower, value)]  # YAML reads a bare `off` as false
    return min(names, key=order.index) if all(isinstance(n, str) and n in order for n in names) else lower


def _tighter(lower: object, value: object) -> object:
    """The smaller limit; a value that is not a number cannot narrow (fail closed)."""
    if isinstance(lower, int | float) and isinstance(value, int | float):
        return min(lower, value)
    return lower


def narrow_untrusted(section: str, lower: dict, contribution: dict) -> dict:
    """``contribution`` from an untrusted project layer with each ``NARROW_KEYS``
    key clamped against ``lower`` (the lower layers merged; a key they leave unset
    takes the model default). Lists replace on merge, so each is combined here."""
    keys = NARROW_KEYS.get(section, frozenset()) & contribution.keys()
    if not keys:
        return contribution
    if section == "tools":  # a core tool is bound whatever the denylist says, so the lower denylist filters here
        denied = {str(x) for x in lower.get("denylist") or []}
        core = contribution["core_tools"]
        return {**contribution, "core_tools": [
            x for x in core if isinstance(x, str) and x not in denied
            and not ((":" not in x or x.endswith(":*")) and any(d.split(":")[0] == x.split(":")[0] for d in denied))
        ] if isinstance(core, list) else []}
    from pydantic import BaseModel

    from ziro.schemas.sections import section_model

    model = section_model(section)
    assert issubclass(model, BaseModel)
    fields = model.model_fields
    out = dict(contribution)
    no_child = False
    for key in keys:
        low = lower.get(key, fields[key].default)
        value = out[key]
        if key in ("denylist", "allowed_children"):
            low = low if isinstance(low, list) else []
        if key == "denylist":
            out[key] = low + [x for x in value if x not in low] if isinstance(value, list) else low
        elif key == "allowed_children":
            if not isinstance(value, list) or not value:
                out[key] = low  # ``[]`` means any child, so it would widen
            elif low:
                kept = [x for x in value if x in low]
                no_child = not kept  # ``[]`` would read back as "any child"
                out[key] = kept or low
        elif order := _STRICTEST_FIRST.get((section, key)):
            out[key] = _stricter(order, low, value)
        else:
            out[key] = _tighter(low, value)
    if no_child:
        out["enabled"] = False
    return out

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
    for section in ("trusted", "plugins", "personas"):  # a corrupt section is an empty one
        if section in data and not isinstance(data[section], dict):
            data[section] = {}
    return data


def _save(data: dict) -> None:
    from ziro.state.fileio import atomic_write_text

    atomic_write_text(_trust_path(), json.dumps(data, indent=2))


def _update(change: Callable[[dict], bool | None]) -> bool:
    """Read-modify-write the store under a lock, written atomically: two
    writers (the UI thread and the auto-update thread, two terminals) neither
    corrupt the file nor lose a record. ``change`` returns False for "nothing
    to write"; the result says whether the store was written."""
    from ziro.state.fileio import file_lock

    with file_lock(_trust_path()):
        data = _load()
        if change(data) is False:
            return False
        _save(data)
        if (running := _PASS.get()) is not None:
            running.proofs.clear()
        return True


def _key(project_dir: Path) -> str:
    return str(Path(project_dir).resolve())


@dataclass
class _TrustPass:
    open: bool = True
    proofs: dict[tuple[str, str], str] = field(default_factory=dict)  # see _proof


_PASS: ContextVar[_TrustPass | None] = ContextVar("ziro_trust_pass", default=None)


@contextmanager
def one_trust_pass() -> Iterator[None]:
    """Prove each folder's trust once for the whole block (also usable as a decorator). A graph build
    reads about 80 settings sections and each asks, and an answer hashes the project's whole ``.ziro``.

    For SYNC blocks only: nothing outlives the block, so an edited config revokes trust at the next one.
    A task started inside keeps the context, which is why a finished pass is closed, not just unset."""
    running = _PASS.get()
    if running is not None and running.open:
        yield
        return
    current = _TrustPass()
    token = _PASS.set(current)
    try:
        yield
    finally:
        current.open = False
        _PASS.reset(token)


def is_user_root(project_dir: Path) -> bool:
    """True when the folder's ``.ziro`` is the user root (the home folder, or the parent of a ``ZIRO_HOME``
    named ``.ziro``): it holds ziro's own state and installed versions, not project config."""
    config = _resolve(Path(project_dir) / CONFIG_DIRNAME)
    return config is not None and config == _resolve(resolve_user_root())


def config_hash(project_dir: Path) -> str:
    """Stable hash of the project's ``.ziro`` config files (sorted, content-based).

    Used to detect that a trusted directory's config changed since it was
    trusted, so the driver can re-confirm. Directory contents only — data/ and
    dot-files are skipped. ``""`` for the user root, which is never read as
    project config; :func:`is_recorded_current` accepts no record for it."""
    if is_user_root(project_dir):
        return ""
    ziro = Path(project_dir).resolve() / CONFIG_DIRNAME
    h = hashlib.sha256()
    if ziro.is_dir():
        files = [f for top in ziro.glob("*") if top.name != "data"  # chats and scratch: never even listed
                 for f in (top, *(top.rglob("*") if top.is_dir() and not top.is_symlink() else ()))]
        for f in sorted(files):
            if not f.is_file():
                continue
            rel = f.relative_to(ziro).as_posix()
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
    return is_recorded_current(project_dir)


def is_recorded_current(project_dir: Path) -> bool:
    """True when the user's recorded decision covers the config as it is now. Unlike
    :func:`is_trusted` no override counts, so it can guard a new record. Never true for
    the user root: ``trusted.json`` is part of it, so writing a record changed the hash it named."""
    return bool(_proof(project_dir))


def _proof(project_dir: Path) -> str:
    """The config hash the user's record covers, while it is still current; else ""."""
    running = _PASS.get()
    key = (_key(project_dir), str(_trust_path()))
    if running is not None and running.open and key in running.proofs:
        return running.proofs[key]
    entry = _load()["trusted"].get(key[0])
    proof = ""
    if isinstance(entry, dict) and not is_user_root(project_dir):
        current = config_hash(project_dir)
        proof = current if entry.get("hash") == current else ""
    if running is not None and running.open:
        running.proofs[key] = proof
    return proof


@one_trust_pass()
def trusted_hash(project_dir: Path) -> str:
    """The config hash while :func:`is_trusted`, else "", hashing the folder once (#228)."""
    if not is_trusted(project_dir):
        return ""
    return _proof(project_dir) or config_hash(project_dir)  # trusted by an override: no current record


def is_recorded(project_dir: Path | None) -> bool:
    """True if the directory has *any* recorded trust decision (hash may be
    stale). Distinguishes "never seen" from "seen but changed"."""
    if project_dir is None:
        return False
    return _key(project_dir) in _load()["trusted"]


def record_trust(project_dir: Path) -> None:
    """Trust ``project_dir`` at its current config hash."""
    h = config_hash(project_dir)
    _update(lambda data: data["trusted"].__setitem__(_key(project_dir), {"hash": h}))


def revoke_trust(project_dir: Path) -> None:
    _update(lambda data: data["trusted"].pop(_key(project_dir), None))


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
# stay hashed. The one exception is the bundle cache's download folder: the
# downloaded archive IS plugin content (the extracted MCP server derives from
# it), the extracted trees are cache.
#
# The exclusion applies to the ROOT of the plugin tree only: a nested
# ``.git``, ``.mcpb-cache`` or ``node_modules`` is plugin content and stays
# hashed, because a plugin's ``bin/`` can put an executable of a nested
# directory on the PATH and the consent has to cover it (D53).
#
# A record written by an older algorithm is migrated silently (once) instead
# of revoking trust: the old hash still has to match. The migration is
# fail-closed: a tree that holds something resolving OUTSIDE the plugin root
# keeps its legacy record, because the current hash does not cover that file
# while the legacy one does. Migrating it would weaken the coverage without a
# new consent, so the legacy comparison keeps applying instead. A record of
# algorithm 2 whose tree holds content under a NESTED excluded directory is
# NOT migrated: that content was never covered by the consent, so the hash
# changed and the plugin needs a new consent.

# Path components that never contribute to the plugin trust hash (D15, D103).
# They are skipped at the top level of the plugin tree (see ``_hash_excluded``).
HASH_EXCLUDED_DIRS: frozenset[str] = frozenset({".git", ".mcpb-cache", "node_modules"})

# The one exception to the exclusion above: the bundle cache's download folder
# at the top level of the plugin tree. The archive is hashed like any other
# file, the extracted trees next to it stay excluded (PR 6 decision 14).
HASH_INCLUDED_PATHS: tuple[str, ...] = (".mcpb-cache", "downloads")

# The trust-hash algorithm of a record. 4 = the current one: the excluded
# directories are skipped at the ROOT of the tree only, and every path and every
# content is LENGTH-PREFIXED, so two different trees can never share a hash.
# A record without the marker was written by algorithm 1 (every file of the tree
# was hashed), a record with 2 by algorithm 2 (the excluded names were skipped at
# ANY depth), a record with 3 by algorithm 3 (the root-only exclusion, with the
# ``path \0 bytes \0`` framing that two trees could share). All may be migrated
# (D15), but only when the tree still matches under the framing they were
# consented with.
TRUST_HASH_ALGO = 4


def _strict_security() -> bool:
    return os.environ.get("ZIRO_STRICT_SECURITY", "").strip().lower() in {"1", "true", "yes", "on"}


def strict_security() -> bool:
    """True when ``ZIRO_STRICT_SECURITY`` forbids third-party code (fail-closed)."""
    return _strict_security()


def _resolve(path: Path) -> Path | None:
    """The resolved path, or None when it cannot be resolved (symlink loop)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):  # symlink loop, unreadable path
        return None


def _hash_excluded(rel: str) -> bool:
    """True when the current algorithm skips this file.

    The excluded directory names are skipped at the ROOT of the plugin tree
    only, except the bundle cache's download folder: the archive is plugin
    content. A nested ``.git``, ``.mcpb-cache`` or ``node_modules`` is plugin
    content too: a plugin's ``bin/`` can reach into it, and the consent has to
    cover every executable the PATH can offer (D53)."""
    parts = tuple(rel.split("/"))
    return parts[0] in HASH_EXCLUDED_DIRS and parts[: len(HASH_INCLUDED_PATHS)] != HASH_INCLUDED_PATHS


def _algo2_excluded(rel: str) -> bool:
    """True when ALGORITHM 2 skipped this file: the excluded names were skipped
    at ANY depth back then.

    The gap between the two rules is what makes an algorithm 2 record stale: a
    file under a nested excluded directory was never covered by that consent,
    so the current algorithm hashes it and the old hash does not match."""
    parts = tuple(rel.split("/"))
    return not HASH_EXCLUDED_DIRS.isdisjoint(parts) and parts[: len(HASH_INCLUDED_PATHS)] != HASH_INCLUDED_PATHS


def _read_bytes(path: str) -> bytes | None:
    """The file's bytes, or None when it cannot be read (unreadable, symlink loop)."""
    try:
        with open(path, "rb") as f:
            return f.read()
    except (OSError, ValueError, RuntimeError):
        return None


class _Hasher(Protocol):
    """The part of ``hashlib``'s hash object the tree hashes use."""

    def update(self, data: bytes) -> None: ...


def _update_hash_unframed(h: _Hasher, rel: str, data: bytes | None) -> None:
    """The framing of algorithms 1 to 3: the path always, its bytes when readable.

    It is AMBIGUOUS (a file that ends in ``\\0<path>\\0<payload>`` hashes like
    the shortened file plus a new file), so it only serves to recognise a record
    written by those algorithms."""
    h.update(rel.encode("utf-8"))
    h.update(b"\0")
    if data is not None:
        h.update(data)
        h.update(b"\0")


def _update_hash(h: _Hasher, rel: str, data: bytes | None, *, tag: bytes = b"F") -> None:
    """Fold one entry into the tree hash (algorithm 4): a tag, the length-prefixed
    path, then the length-prefixed bytes (``U`` when the file is unreadable).

    Every field has a fixed-width length, so no two different trees hash alike."""
    path = rel.encode("utf-8")
    h.update(tag + len(path).to_bytes(8, "big") + path)
    if data is None:
        h.update(b"U")
    else:
        h.update(b"D" + len(data).to_bytes(8, "big") + data)


def _pruned_children(rel: str, entries: list[os.DirEntry[str]]) -> list[os.DirEntry[str]]:
    """The children the current algorithm hashes: under an excluded directory at the ROOT of the tree
    nothing is entered (a 20k-file ``node_modules`` costs seconds to list), but the bundle cache's
    download folder."""
    if rel in HASH_EXCLUDED_DIRS:
        return [e for e in entries if rel == HASH_INCLUDED_PATHS[0] and e.name == HASH_INCLUDED_PATHS[1]]
    return entries


def _iter_plugin_entries(base: Path, *, prune: bool = False) -> Iterator[tuple[os.DirEntry[str], str, bool]]:
    """Every entry under ``base`` with its posix path relative to ``base``, in path order (a directory's
    content follows the directory, the order ``sorted(base.rglob("*"))`` gave), and whether a link leads to it.

    Below a resolved ``base`` only a link (a symlink, or a Windows junction, which IS descended into before
    Python 3.12) can lead out of the tree, so an entry without one never needs its path resolved.

    Symlinked directories are not descended into (the walk the previous
    algorithm made). ``prune`` leaves the excluded root directories unlisted
    (only the current algorithm may: the legacy one covers every file)."""
    if not base.is_dir():
        return

    def children(directory: str, rel: str) -> Iterator[os.DirEntry[str]]:
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name.lower() if os.name == "nt" else e.name)
        except OSError:  # a directory the walk cannot enter (see _unreadable_dirs)
            return iter(())
        return iter(_pruned_children(rel, entries) if prune else entries)

    stack = [(children(str(base), ""), "", False)]
    while stack:
        siblings, parent, under_link = stack[-1]
        entry = next(siblings, None)
        if entry is None:
            stack.pop()
            continue
        rel = f"{parent}/{entry.name}" if parent else entry.name
        linked = under_link or is_link(entry)
        yield entry, rel, linked
        try:
            descend = entry.is_dir(follow_symlinks=False)
        except OSError:
            descend = False
        if descend:
            stack.append((children(entry.path, rel), rel, linked))


def _unreadable_dirs(base: Path) -> list[str]:
    """The relative paths of the directories of the tree that cannot be read.

    A directory the walk cannot enter holds content the hash does not cover,
    so it is part of the hash: a tree that gains one no longer matches the hash
    it was consented with, and a tree that holds one is never consented to (the
    trust record is refused). A tree that hides its content cannot be
    verified."""
    found: list[str] = []
    if not base.is_dir():
        return found
    stack = [(str(base), "")]
    while stack:
        current, parent = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            found.append(parent or ".")
            continue
        for entry in _pruned_children(parent, entries):
            rel = f"{parent}/{entry.name}" if parent else entry.name
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append((entry.path, rel))
            except OSError:
                found.append(rel)
    return sorted(found)


def _plugin_hashes(plugin_dir: Path, *, read_all: bool, framed: bool = True) -> tuple[str, str, bool, bool]:
    """The current tree hash, the legacy tree hash, whether the tree holds
    an entry that resolves OUTSIDE the plugin root, and whether the tree holds
    content that ALGORITHM 2 skipped but the current algorithm hashes.

    One walk of the tree, one read per file: the current algorithm hashes the
    plugin content only (the excluded directories at the root of the tree and
    the files that resolve outside the root are skipped), the legacy algorithm
    covers every file of the tree. A link that resolves outside the root is folded in
    as its link text (a distinct tag), so it can never be added to a consented tree unseen.

    ``read_all`` decides what is read: the current algorithm reads only the
    files it hashes, the legacy one reads every file (the targets of the
    symlinks that point outside the tree included). The legacy digest is the
    legacy one only with ``read_all=True`` (with ``read_all=False`` the legacy
    files are never read, so that digest means nothing).

    The current digest also covers the directories the walk cannot enter: the
    content behind them is not hashed, so the tree that holds one never matches
    the hash of the same tree without it.

    ``framed`` picks the framing of the CURRENT digest: algorithm 4 (the default)
    or the ambiguous one of algorithms 1 to 3, used only to recognise an old
    record. The legacy digest always uses the old framing.

    The last flag is the ALGORITHM 2 gap: a file that algorithm 2 skipped (an
    excluded name at any depth) and the current algorithm hashes. Such content
    was never covered by an algorithm 2 consent, so that record needs a NEW
    consent. It is computed without reading anything, so the cheap
    (``read_all=False``) walk reports it too.
    """
    base = Path(plugin_dir).resolve()
    current = hashlib.sha256()
    legacy = hashlib.sha256()
    out_of_tree = False
    algo2_gap = False
    fold = _update_hash if framed else _update_hash_unframed
    for entry, rel, linked in _iter_plugin_entries(base, prune=not read_all):
        outside = False
        if linked:
            resolved = _resolve(Path(entry.path))
            outside = resolved is None or not resolved.is_relative_to(base)
            if resolved is not None and outside and entry.is_symlink():
                out_of_tree = True
                if framed:
                    # The target lives outside the tree, so its bytes cannot be hashed. The link text is:
                    # a tree that holds such a link never matches a record of a tree that did not.
                    try:
                        target: bytes | None = os.readlink(entry.path).encode("utf-8", "surrogateescape")
                    except OSError:
                        target = None
                    _update_hash(current, rel, target, tag=b"O")
        try:
            if not entry.is_file():
                continue
        except OSError:  # a symlink loop, or a target that cannot be reached
            continue
        excluded = _hash_excluded(rel)
        if not excluded and _algo2_excluded(rel):
            algo2_gap = True
        data = _read_bytes(entry.path) if read_all or not (outside or excluded) else None
        if read_all:
            _update_hash_unframed(legacy, rel, data)
        if excluded or outside:
            continue
        fold(current, rel, data)
    for hidden in _unreadable_dirs(base):
        if framed:
            _update_hash(current, hidden, None, tag=b"X")
        else:
            _update_hash_unframed(current, f"!unreadable:{hidden}", None)
    return current.hexdigest(), legacy.hexdigest(), out_of_tree, algo2_gap


def plugin_content_hash(plugin_dir: Path) -> str:
    """Stable content hash of every file in the plugin tree (sorted, content-based).

    Editing/adding/removing any file changes the hash, which revokes trust until
    the new content is re-consented. The excluded directories (``.git``,
    ``.mcpb-cache`` except its download folder, ``node_modules``) are skipped at
    the ROOT of the tree only, and any file that resolves outside the plugin
    tree is skipped (D15, D103)."""
    return _plugin_hashes(plugin_dir, read_all=False)[0]


# --- the trust verdict cache --------------------------------------------------
#
# A trust check hashes the WHOLE plugin tree, which is far too expensive for a
# hot path: the output style is resolved on every model call and the plugin
# ``bin/`` set on every shell call. The verdict is therefore cached, keyed by
# what it was decided from (the recorded hash and the algorithm, the bound
# marketplace entry) and by a cheap SIGNATURE of the tree: the paths, the sizes
# and the timestamps of its entries, never their content.
#
# The tree is hashed again only when its signature changes (an edit, an added or
# removed file), when the trust record changes (a grant, a revoke, a migration)
# or when the marketplace entry changes. The cache is shared by every caller
# (the output styles, the ``bin/`` set, the hooks, the MCP servers), so one walk
# serves them all.
#
# The signature is a change detector, not a hash. It carries the mtime, the
# size, the ctime, the file id (inode) and the CHANGE STAMP of every entry, the
# mtime of every directory and the number of the files, so it changes whenever
# the tree changes in a way a content hash would see.
#
# The one hole a cheap signature cannot close is a WRITE that restores the size
# AND the mtime of the file it touches: on POSIX the ctime (the change stamp)
# moves with every write and ``utimes`` cannot put it back, so the edit is
# caught anyway. On Windows ``os.stat``'s ctime is the CREATION time, so no
# such stamp exists: the signature there is only a HINT (the directory mtimes
# still catch an added, removed or renamed file), and the verdict cache never
# serves a cached "trusted" verdict on such a platform - the tree is hashed
# again, so a stale "trusted" can never outlive an edit.

_VERDICT_CACHE_MAX = 512
# How long a cached "untrusted" verdict may be served on a platform whose
# signature is only a hint. It is fail-closed (it can only hold a plugin back,
# never let an edited one through), so the bound is generous.
_WEAK_VERDICT_TTL_S = 30.0
_verdict_cache: dict[tuple[object, ...], tuple[bool, float]] = {}


class TreeSignature(NamedTuple):
    """The cheap signature of a plugin tree and whether it is RELIABLE.

    ``digest`` is the change detector (the paths, the sizes, the timestamps and
    the file ids of the tree's entries, never their content). ``reliable`` says
    whether every entry carries a change stamp a writer cannot forge: on POSIX
    the ctime is such a stamp, on Windows there is none."""

    digest: str
    reliable: bool


# Two Windows stamps were rejected (#183), so there is none and "trusted" is hashed again:
# NTFS ChangeTime can be set by the file's owner, so a forged tree could look unchanged.
# The per-file USN does not move for repeated writes through a handle that stays open.
def _change_stamp_ns(path: Path, st: os.stat_result) -> int | None:
    """A change stamp a writer cannot forge, or ``None`` when the platform has none.

    POSIX: the ctime. It moves with every write and ``os.utime`` cannot put it
    back, so an in-place edit is always visible. Windows: ``os.stat``'s ctime is
    the CREATION time, so no such stamp exists there (the signature is a hint
    and the verdict cache never serves a cached "trusted" verdict)."""
    if os.name == "nt":
        return None
    value = getattr(st, "st_ctime_ns", None)
    return None if value is None else int(value)


def tree_signature_state(plugin_dir: Path) -> TreeSignature:
    """The cheap signature of the plugin tree and whether it is reliable.

    It covers the paths, the sizes, the mtimes, the ctimes, the file ids and
    the change stamps of the entries, the mtimes of the directories and the
    number of the files - never their content. It changes whenever the tree
    changes in a way a content hash would see, so it can key the trust verdict
    cache (see the note above). Never raises."""
    base = Path(plugin_dir).resolve()
    h = hashlib.sha256()
    stack: list[tuple[Path, str]] = [(base, "")]
    count = 0
    reliable = True
    while stack:
        current, parent = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda entry: entry.name)
        except OSError:
            h.update(f"!unreadable:{parent}\0".encode("utf-8"))
            continue
        # The directory itself: its mtime moves when an entry is added, removed
        # or renamed (the cheap detector of a change in the tree's shape).
        try:
            dst = current.stat()
        except OSError:
            dst = None
        if dst is not None:
            h.update(b"dir\0")
            h.update(parent.encode("utf-8"))
            h.update(b"\0")
            h.update(str(dst.st_mtime_ns).encode())
            h.update(b"\0")
            dstamp = _change_stamp_ns(current, dst)
            if dstamp is None:
                reliable = False
            else:
                h.update(str(dstamp).encode())
            h.update(b"\0")
            h.update(str(getattr(dst, "st_ino", 0)).encode())
            h.update(b"\0")
        if current == base:
            # The walk prunes what the hash skips (the root ``.git``, ``node_modules``
            # and ``.mcpb-cache``, but the bundle downloads): a server that writes
            # its state in its extraction dir must not change the signature.
            kept = []
            for entry in entries:
                if entry.name in HASH_EXCLUDED_DIRS:
                    if entry.name == HASH_INCLUDED_PATHS[0]:
                        downloads = Path(entry.path) / HASH_INCLUDED_PATHS[1]
                        if downloads.is_dir() and not downloads.is_symlink() and not Path(entry.path).is_symlink():
                            stack.append((downloads, "/".join(HASH_INCLUDED_PATHS)))
                    continue
                kept.append(entry)
            entries = kept
        for entry in entries:
            path = Path(entry.path)
            rel = f"{parent}/{entry.name}" if parent else entry.name
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            count += 1
            h.update(rel.encode("utf-8"))
            h.update(b"\0")
            h.update(str(st.st_mtime_ns).encode())
            h.update(b"\0")
            h.update(str(st.st_size).encode())
            h.update(b"\0")
            # The change stamp (the ctime on POSIX): it moves with every write
            # and cannot be forged. Where the platform has none (Windows, where
            # the ctime is the CREATION time) the ctime is left out: it would
            # be a constant, and a signature that pretends to be more than it
            # is would serve a stale verdict.
            stamp = _change_stamp_ns(path, st)
            if stamp is None:
                reliable = False
            else:
                h.update(str(stamp).encode())
            h.update(b"\0")
            # The file id: an atomic replace (a new inode with the same content
            # length and the same mtime) is a change the timestamps alone miss.
            h.update(str(getattr(st, "st_ino", 0)).encode())
            h.update(b"\0")
            h.update(str(getattr(st, "st_dev", 0)).encode())
            h.update(b"\0")
            if is_link(entry):  # a junction is hashed by its target too
                # A symlink is hashed by its TARGET's content, so the target's
                # own stamp belongs in the signature: editing the target must
                # change the signature even though the link itself did not.
                target = _resolve(path)
                if target is not None:
                    try:
                        tst = target.stat()
                    except OSError:
                        tst = None
                    if tst is not None:
                        h.update(str(tst.st_mtime_ns).encode())
                        h.update(b"\0")
                        h.update(str(tst.st_size).encode())
                        h.update(b"\0")
                        tstamp = _change_stamp_ns(target, tst)
                        if tstamp is None:
                            reliable = False
                        else:
                            h.update(str(tstamp).encode())
                        h.update(b"\0")
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                is_dir = False
            if is_dir:
                # a symlinked directory is not descended into (the hash walk does
                # not descend into one either)
                stack.append((path, rel))
    # The file count: a file that is added and removed between two walks
    # leaves the tree with the same paths, so the count is part of the shape.
    h.update(f"count:{count}\0".encode("utf-8"))
    return TreeSignature(h.hexdigest(), reliable)


def tree_signature(plugin_dir: Path) -> str:
    """A cheap signature of the plugin tree: the paths, the sizes and the
    timestamps of its entries, never their content.

    It changes whenever the tree changes in a way a content hash would see, so
    it can key the trust verdict cache (see the note above). Never raises."""
    return tree_signature_state(plugin_dir).digest


def _entry_key(entry: Mapping[str, object] | None) -> str:
    """The canonical JSON of a bound marketplace entry ("" when there is none)."""
    if not entry:
        return ""
    return json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def _verdict_key(
    plugin_id: str,
    plugin_dir: Path,
    entry: Mapping[str, object] | None,
    rec: Mapping[str, object],
    *,
    persona: bool,
    signature: TreeSignature,
) -> tuple[object, ...]:
    """The key of the cached trust verdict.

    It holds what the verdict was decided from: the plugin, its tree, the
    recorded hash and algorithm (a grant, a revoke or a migration changes one of
    them), the bound marketplace entry and the tree's signature (with whether
    that signature is reliable)."""
    return (
        plugin_id,
        str(plugin_dir),
        persona,
        rec.get("hash"),
        rec.get("algo"),
        _entry_key(entry),
        signature.digest,
        signature.reliable,
    )


def _cached_verdict(key: tuple[object, ...], *, reliable: bool) -> bool | None:
    """The cached verdict of this key, or ``None`` when it must not be served.

    A cached "trusted" verdict is served ONLY when the signature is RELIABLE: on
    a platform without a forge-proof change stamp (Windows) a cached "trusted"
    could outlive an edit, so the tree is hashed again instead. A cached
    "untrusted" verdict is fail-closed and may be served for the TTL."""
    entry = _verdict_cache.get(key)
    if entry is None:
        return None
    verdict, stored_at = entry
    if verdict:
        return verdict if reliable else None
    if reliable or (time.monotonic() - stored_at) <= _WEAK_VERDICT_TTL_S:
        return verdict
    return None


def _remember_verdict(key: tuple[object, ...], verdict: bool) -> None:
    if len(_verdict_cache) > _VERDICT_CACHE_MAX:
        _verdict_cache.clear()
    _verdict_cache[key] = (verdict, time.monotonic())


def _legacy_plugin_content_hash(plugin_dir: Path) -> str:
    """The hash of the previous algorithm: EVERY file of the tree, VCS metadata
    and installed packages included.

    Kept so a record written before D15 can be recognized (and migrated once)
    instead of silently revoking trust."""
    return _plugin_hashes(plugin_dir, read_all=True)[1]


def _algo3_content_hash(plugin_dir: Path) -> str:
    """The tree hash of algorithm 3 (root-only exclusion, the ambiguous framing)."""
    return _plugin_hashes(plugin_dir, read_all=False, framed=False)[0]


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


def _is_staged_tree(plugin_id: str, plugin_dir: Path) -> bool:
    """Whether the ledger owns the tree: a Ziro install, staged with its shipped
    ``node_modules``/``.mcpb-cache``/``.git`` stripped and the packages rebuilt from the hashed lockfile."""
    from ziro.plugins.installer import is_staged_tree

    return is_staged_tree(plugin_id, plugin_dir)


def unhashed_root_content(plugin_id: str, plugin_dir: Path) -> list[str]:
    """The root directories of a plugin tree loaded IN PLACE that hold code the trust hash does not cover.

    The hash skips a root ``node_modules``, ``.mcpb-cache`` and ``.git`` because an installed tree is
    staged (the shipped ones are stripped). Every other tree (a Claude Code install, an unledgered
    native plugin, a ``skills-dir`` plugin, an inline one) is loaded as it lies, so whatever sits there
    (``node server.js`` requires a package from it) could change after the consent. A non-empty
    ``node_modules``, a ``.mcpb-cache`` holding more than ``downloads/`` and any of the three as a link
    are listed; a real ``.git`` directory is not (a clone has one, it is not tracked content). A ledger
    install and an unreadable tree give ``[]``."""
    found: list[str] = []
    try:
        with os.scandir(plugin_dir) as it:
            entries = [e for e in it if e.name in HASH_EXCLUDED_DIRS]
        for entry in entries:
            if is_link(entry):
                found.append(entry.name)
            elif entry.is_dir(follow_symlinks=False) and entry.name != ".git":
                kept = [n for n in os.listdir(entry.path) if (entry.name, n) != HASH_INCLUDED_PATHS]
                if kept:
                    found.append(entry.name)
    except OSError:
        return []
    if found and _is_staged_tree(plugin_id, plugin_dir):
        return []
    return sorted(found)


def is_plugin_trusted(plugin_id: str, plugin_dir: Path, entry: Mapping[str, object] | None = None, *,
                      rechecked_at_run: bool = False) -> bool:
    """True only if ``plugin_id`` was explicitly trusted **and** its trust hash
    still matches what was trusted (any edit since → untrusted until re-consented).

    A record written by an older algorithm is migrated silently (D15): when
    the old-algorithm hash still matches, the record is rewritten with the new
    hash and the algorithm marker, and the plugin stays trusted. A migrated
    record never falls back to the old algorithm again, and a record of a
    future algorithm is never downgraded to this one. A record of algorithm 2
    whose tree holds content under a NESTED excluded directory is not migrated:
    that content was never covered by the consent, so the plugin needs a new
    consent (the record is marked, never silently re-trusted).

    The verdict is CACHED (see the note above): the tree is hashed again only
    when it changed, so a hot path (the output style on every model call, the
    ``bin/`` set on every shell call) never re-hashes an unchanged tree.

    ``rechecked_at_run`` is for a caller that only LISTS code: it promises that this check runs again,
    without the flag, right before anything of the plugin runs. Such a caller may reuse a "trusted"
    verdict on a platform whose signature is only a hint (Windows), where every other check hashes
    the whole tree each time."""
    rec = _load().get("plugins", {}).get(plugin_id)
    if not isinstance(rec, dict) or unhashed_root_content(plugin_id, plugin_dir):
        return False
    signature = tree_signature_state(Path(plugin_dir))
    key = _verdict_key(plugin_id, plugin_dir, entry, rec, persona=False, signature=signature)
    cached = _cached_verdict(key, reliable=signature.reliable or rechecked_at_run)
    if cached is not None:
        return cached
    if _is_legacy_record(rec):
        verdict = _legacy_record_state(plugin_id, rec, plugin_dir, entry)
    else:
        verdict = rec.get("hash") == plugin_trust_hash(plugin_dir, entry)
    _remember_verdict(key, verdict)
    return verdict


def _is_legacy_record(rec: Mapping[str, object]) -> bool:
    """True for a record written by an older algorithm: no marker at all (that
    is algorithm 1, every file hashed), or a marker below the current one. A
    record of a FUTURE algorithm is never legacy: it must not be rewritten with
    the current one (a silent downgrade)."""
    algo = rec.get("algo")
    if algo is None:
        return True
    return isinstance(algo, int) and algo < TRUST_HASH_ALGO


def _legacy_record_state(plugin_id: str, rec: Mapping[str, object], plugin_dir: Path,
                         entry: Mapping[str, object] | None, *, persona: bool = False) -> bool:
    """Whether a record written by an older algorithm still matches the tree.

    Algorithm 1 (no marker) hashed EVERY file of the tree: the record matches
    when the legacy hash of the tree equals the record. The record is
    then migrated to the current algorithm (D15), but ONLY when the tree holds
    nothing that resolves outside the plugin root: the current hash does not
    cover such a file while the legacy one does, so migrating would weaken the
    coverage without a new consent. Such a tree keeps its legacy record and the
    legacy comparison, so the stronger legacy coverage keeps applying.

    Algorithm 2 skipped the excluded names at ANY depth. A tree that holds
    nothing under a nested excluded directory hashes the same under both
    algorithms, so the record matches the current hash and is migrated. A tree
    that DOES hold such content hashes differently: the old consent never
    covered it, so the hash changed and the plugin needs a NEW consent (the
    record is marked, so the user is told, and it is NEVER silently re-trusted).

    The algorithm 2 branch does not read the excluded files at all: the cheap
    walk (``read_all=False``) yields the current digest and the gap flag, so a
    check never re-reads a tree the old consent never covered."""
    algo = rec.get("algo")
    if algo is None or algo == 1:
        current, legacy, out_of_tree, _gap = _plugin_hashes(plugin_dir, read_all=True, framed=False)
        if rec.get("hash") == _bind_entry(current, entry):
            # The legacy and the current hash agree (a tree with nothing excluded):
            # the record still has to move to the current algorithm, or a later
            # excluded directory would change the legacy digest and revoke it.
            if not out_of_tree:
                _migrate_record(plugin_id, plugin_dir, entry, persona=persona)
            return True
        if rec.get("hash") != _bind_entry(legacy, entry):
            return False  # the tree changed since the consent
        if out_of_tree:
            return True  # keep the legacy record, keep comparing with the legacy algorithm
        _migrate_record(plugin_id, plugin_dir, entry, persona=persona)  # D15 silent one-time migration
        return True
    # algorithms 2 and 3: recompute under the OLD framing; only a tree that still
    # matches it migrates (a changed tree needs a new consent)
    current, _legacy, out_of_tree, algo2_gap = _plugin_hashes(plugin_dir, read_all=False, framed=False)
    if rec.get("hash") == _bind_entry(current, entry):
        if out_of_tree:
            # the old hash skipped a link that leaves the tree: the consent never covered what it
            # points at, and migrating would only fold the link text in without a new consent
            _mark_needs_consent(plugin_id, persona=persona)
            return False
        # Algorithm 2: the tree holds nothing under a nested excluded directory,
        # so the current algorithm covers exactly what the old one did.
        _migrate_record(plugin_id, plugin_dir, entry, persona=persona)
        return True
    # Either the tree changed since the consent, or (algorithm 2) it holds content
    # under a nested excluded directory that the consent never covered: a changed
    # hash means a new consent, and the record is left in place.
    if algo == 2 and algo2_gap:
        _mark_needs_consent(plugin_id, persona=persona)
        logger.warning(
            "the plugin {} needs a new consent: its tree holds content the old "
            "consent never covered (a directory the hash algorithm now includes)",
            plugin_id,
        )
    return False


def _mark_needs_consent(plugin_id: str, *, persona: bool = False) -> None:
    """Mark the plugin's trust record as needing a NEW consent.

    The plugin stays untrusted (the record is never rewritten into a trusted
    one), but the marker is what the plugin list reads, so the user learns that
    the plugin went inert and how to fix it. Idempotent: the marker is written
    once, so a check never writes twice."""
    section = "personas" if persona else "plugins"

    def change(data: dict) -> bool:
        rec = data.get(section, {}).get(plugin_id)
        if not isinstance(rec, dict) or rec.get("needs_consent"):
            return False  # nothing to write
        rec["needs_consent"] = True
        rec["needs_consent_reason"] = (
            "the plugin tree holds content this consent never covered"
        )
        return True

    try:
        _update(change)
    except OSError:  # read-only or full trust store
        logger.debug("the plugin trust record could not be marked as needing a consent")


def plugin_needs_consent(plugin_id: str) -> bool:
    """True when the plugin's trust record asks for a NEW consent: its tree
    holds content the old consent never covered (an algorithm 2 record of a
    tree with a nested excluded directory).

    The plugin is untrusted until the user consents again; the marker is what
    the plugin list and the plugin info read, so the user is told."""
    data = _load()
    for section in ("plugins", "personas"):
        rec = data.get(section, {}).get(plugin_id)
        if isinstance(rec, dict) and rec.get("needs_consent"):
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
    user consented to) nothing is recorded, and False returned, when the plugin changed since.

    A tree that holds a directory the walk cannot enter is never consented to:
    its content is not hashed, so the consent would not cover it. Nothing is
    recorded and False is returned."""
    base = Path(plugin_dir).resolve()
    if _unreadable_dirs(base):
        logger.debug("the plugin trust record was not written: the plugin tree holds a directory that cannot be read")
        return False
    if unhashed_root_content(plugin_id, base):
        logger.debug("the plugin trust record was not written: the plugin tree holds code the hash does not cover")
        return False
    h = plugin_trust_hash(plugin_dir, entry)
    if expected_hash is not None and h != expected_hash:
        return False
    global _revision
    _update(lambda data: data.setdefault("plugins", {}).__setitem__(
        plugin_id, {"hash": h, "algo": TRUST_HASH_ALGO}))
    _revision += 1
    return True


def revoke_plugin_trust(plugin_id: str) -> None:
    global _revision
    _update(lambda data: data.get("plugins", {}).pop(plugin_id, None))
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
    re-revokes the consent exactly like the dangerous trust does. A tree that
    holds a directory the walk cannot enter is never consented to."""
    base = Path(plugin_dir).resolve()
    if _unreadable_dirs(base):
        logger.debug("the plugin persona consent was not written: the plugin tree holds a directory that cannot be read")
        return False
    h = plugin_trust_hash(plugin_dir, entry)
    global _revision
    _update(lambda data: data.setdefault("personas", {}).__setitem__(
        plugin_id, {"hash": h, "algo": TRUST_HASH_ALGO}))
    _revision += 1
    return True


def is_plugin_persona_consented(
    plugin_id: str, plugin_dir: Path, entry: Mapping[str, object] | None = None
) -> bool:
    """True only if the user consented to this plugin's persona AND the plugin is
    unchanged since (any edit re-revokes the consent).

    A record written by the previous hash algorithm is migrated silently, like
    the dangerous trust record (D15). The verdict is cached like that one."""
    rec = _load().get("personas", {}).get(plugin_id)
    if not isinstance(rec, dict):
        return False
    signature = tree_signature_state(Path(plugin_dir))
    key = _verdict_key(plugin_id, plugin_dir, entry, rec, persona=True, signature=signature)
    cached = _cached_verdict(key, reliable=signature.reliable)
    if cached is not None:
        return cached
    if _is_legacy_record(rec):
        verdict = _legacy_record_state(plugin_id, rec, plugin_dir, entry, persona=True)
    else:
        verdict = rec.get("hash") == plugin_trust_hash(plugin_dir, entry)
    _remember_verdict(key, verdict)
    return verdict


def revoke_plugin_persona_consent(plugin_id: str) -> None:
    """Forget a persona consent (an untrust, a removal, a re-install)."""
    global _revision
    def drop(data: dict) -> bool:
        personas = data.get("personas")
        return isinstance(personas, dict) and personas.pop(plugin_id, None) is not None

    if _update(drop):
        _revision += 1


def plugin_dangerous_allowed(
    plugin_id: str, plugin_dir: Path, *, headless: bool = False,
    entry: Mapping[str, object] | None = None, rechecked_at_run: bool = False,
) -> bool:
    """Whether a plugin's DANGEROUS components (shell_exec / process_spawn /
    permission_widen grants) may activate. Requires an unbroken trust record, and
    is force-inert under ``ZIRO_STRICT_SECURITY`` or a headless run (fail-closed —
    a non-interactive context can never consent). Safe components ignore this.

    The verdict is CACHED (see the note above): the tree is hashed again only
    when it changed, so a hot path (the output style on every model call, the
    ``bin/`` set on every shell call) never re-hashes an unchanged tree. One
    helper serves every caller."""
    if headless or _strict_security():
        return False
    return is_plugin_trusted(plugin_id, plugin_dir, entry, rechecked_at_run=rechecked_at_run)
