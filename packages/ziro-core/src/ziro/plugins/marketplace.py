"""Marketplace client (Track J F35).

Register a Claude-Code marketplace (a git repo or local dir that carries a
``marketplace.json`` listing plugins), parse it, and search / list / resolve the
plugins it offers — the discovery surface the F34 installer resolves an
install id against.

Install ids (D14): ``plugin@market`` (Claude Code) and ``market:plugin`` (Ziro's
own form). Both parts are ONE install segment: the PR 1 installer slot rules
(never ``.``/``..``, never a separator, never a reserved name) plus the vendor
policy's reserved plugin names. Parsing never raises: an id that cannot be one is
a clear error message, not an exception.

Registry: ``<USER_ROOT>/marketplaces.json`` = ``{name: {source, ref, spec}}``. The
``spec`` is the CC source dict of the marketplace (decision 16): a GitHub repo, a
git url, a local dir, a ``marketplace.json`` file or a url that serves one. Fetched
marketplaces are cached under ``<USER_ROOT>/plugins/.marketplaces/<name>`` (git
clone / local copy / guarded download; ``refresh`` re-fetches and keeps the old
checkout when the fetch fails). All parsing is tolerant and every failure is
non-fatal (report/skip) — a bad marketplace never raises to a caller.

A marketplace entry names its plugin in one of the CC source kinds (``github``,
``url``, ``git``, ``git-subdir``, ``archive``, ``npm``, ``command`` or a local
path). Every relative path stays inside the marketplace dir: a ``..``, an
absolute path or a symlink that points out of the dir is skipped with a note.

Claude Code's settings may list marketplaces Ziro does not know yet
(``extraKnownMarketplaces``). They are never added silently: an interactive
session offers them once (``session_start_notices``) and the user accepts
(``register_extra_marketplaces``) or declines them
(``decline_extra_marketplaces``). An accepted marketplace keeps the source it
was consented to (the CC source dict is the registry's spec), goes through the
same reserved-name rules and the same marketplace policy as a hand-added one,
and the consent is keyed by the name AND the source (a changed source is
offered again).

Import-light (stdlib + git subprocess + the canonical model). Reuses the
fetchers' primitives; no graph/torch.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import posixpath
import re
import threading
import warnings
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from loguru import logger

from ziro.core.safepath import UnsafePathError, check_rel_path
from ziro.plugins import fetchers
from ziro.plugins.entry_source import ROOT_SOURCE, source_resolves_to_root
from ziro.plugins.fetchers import SourceSpec
from ziro.plugins.installer import _lock_fd, _rmtree, segment_error
from ziro.plugins.models import Marketplace, PluginSource
from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from ziro.plugins.cc_settings import CCSettings
    from ziro.spec import PluginConfig

_MARKETS_FILE = "marketplaces.json"
MARKETPLACE_JSON_LOCATIONS = (
    ".claude-plugin/marketplace.json",
    ".agents/plugins/marketplace.json",
    "marketplace.json",
)

# A marketplace.json is untrusted input: the read is bounded and every value that
# leaves the parser is bounded and ASCII-safe.
MAX_MARKETPLACE_JSON_BYTES = 5 * 1024 * 1024
MAX_DESCRIPTION_CHARS = 1000
MAX_OWNER_KEYS = 16
MAX_OWNER_KEY_CHARS = 64
MAX_OWNER_VALUE_CHARS = 256
MAX_METADATA_KEYS = 64
MAX_METADATA_KEY_CHARS = 64
MAX_METADATA_VALUE_CHARS = 512
MAX_METADATA_DEPTH = 3
MAX_METADATA_ITEMS = 32
MAX_RENAMES = 256
MAX_CROSS_MARKETPLACES = 64
# The headers an entry may carry (a string map, bounded).
MAX_HEADERS = 32
MAX_HEADER_KEY_CHARS = 128
MAX_HEADER_VALUE_CHARS = 1024
# How many ``renames`` hops are followed (a chain is bounded, a cycle stops it).
MAX_RENAME_HOPS = 10
# The note a source that needs a marketplace dir gets when there is none.
RELATIVE_SOURCE_NOTE = "relative plugin sources need a git or local marketplace"
# A header value must not carry a control character (CRLF injection).
_HEADER_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class PluginListing:
    """One plugin offered by a marketplace, with its install source resolved to a
    concrete git url or local path (what the installer fetches).

    ``spec`` is the source as the fetchers see it (every CC source kind),
    ``entry`` the raw marketplace entry (the trust hash covers it) and ``notes``
    the remarks the resolution produced.
    """
    marketplace: str
    name: str
    description: str
    source: str
    ref: str | None
    spec: SourceSpec | None = None
    entry: dict[str, object] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


class MarketplaceRefused(ValueError):
    """``add_marketplace`` refused a name or source (reserved name, unsafe name,
    enterprise policy). The only exception this module raises on purpose."""


class _Drop:
    """The sentinel for a metadata value that is dropped."""


_DROP = _Drop()


# --- registry ---------------------------------------------------------------

def _markets_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / _MARKETS_FILE


# The state files (the registry, the consent records) are read-modify-write, so a
# write holds their lock: two terminals that accept a marketplace at the same time
# cannot lose a record.
_STATE_LOCK = threading.RLock()


@contextlib.contextmanager
def _state_guard(path: Path) -> Iterator[None]:
    """Hold a state file's lock (a thread lock plus an exclusive file lock).

    A lock file that cannot be created is not fatal: the write is still atomic.
    """
    with _STATE_LOCK:
        fd: int | None = None
        try:
            lock = path.with_name(path.name + ".lock")
            try:
                lock.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
                _lock_fd(fd)
            except OSError:
                fd = None
            yield
        finally:
            if fd is not None:
                try:
                    os.close(fd)  # closing releases the lock
                except OSError:
                    pass


def load_marketplaces() -> dict[str, dict]:
    """The registered marketplaces, or ``{}`` when absent/malformed (never raises)."""
    try:
        data = json.loads(_markets_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _update_marketplaces(change: Callable[[dict[str, dict]], bool]) -> bool:
    """Re-read the registry under the lock, apply ``change`` (True = modified),
    write it atomically. The one write path of the registry: the read is inside
    the lock, so two terminals cannot lose each other's record.

    Returns False when ``change`` modified nothing. Raises ``OSError`` when the
    registry could not be written: the caller turns it into a message (a
    marketplace that cannot be recorded is not registered).
    """
    from ziro.state.fileio import atomic_write_text

    path = _markets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _state_guard(path):
        data = load_marketplaces()
        if not change(data):
            return False
        atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True))
    return True


def add_marketplace(name: str, source: str, ref: str | None = None) -> None:
    """Register (or update) a marketplace: ``name → {source, ref, spec}``.

    Raises ``MarketplaceRefused`` for a reserved name (D102: the reserved list and
    the allowed GitHub org live in the bundled vendor policy), for a name that is
    not one safe install segment (the name becomes a directory name) and for a
    source the Claude Code marketplace policy refuses (D58).
    """
    spec = source_dict_for(source, ref)
    helper = fetchers._TRANSPORT_RE.match(source.strip()) is not None  # ``ext::sh -c ...``: a git transport helper
    if helper or (spec.get("source") == "git" and _remote_git_url(str(spec.get("url") or "")) is None):
        # plaintext (http, git), file: and transport helpers (ext::) are refused, like an entry's git source
        raise MarketplaceRefused(
            f'Marketplace "{printable_ascii(name)}" must use an https or ssh git url (or git@host:path)')
    _register_marketplace(name, source, spec)


def add_marketplace_spec(name: str, spec: Mapping[str, object]) -> None:
    """Register (or update) a marketplace from a CC source dict.

    The spec IS the source the user consented to: its kind is kept as it is (a
    GitHub repo is never re-typed as a local directory, a ``url`` stays a
    ``url``), so the policy check and the later fetch see exactly that source.

    Raises ``MarketplaceRefused`` for a source Ziro cannot register, for a
    reserved name, for an unsafe name and for a source the marketplace policy
    refuses (D58).
    """
    clean = _clean_source_spec(spec)
    if not clean:
        raise MarketplaceRefused(
            f'Marketplace "{printable_ascii(name)}" has an unsupported source')
    _register_marketplace(name, _source_string(clean), clean)


def _register_marketplace(name: str, source: str, spec: Mapping[str, object]) -> None:
    """The shared write path of ``add_marketplace`` and ``add_marketplace_spec``."""
    _check_reserved(name, source)
    # The WHOLE spec is scanned (the url, the command, the argv, the headers),
    # not only its url: a token in a header or in a command argument is as much
    # of a secret as one in the url, and the spec is stored in the registry.
    credential = fetchers.source_credential_refusal(spec)
    if not credential:
        credential = fetchers.credential_refusal(source)
    if credential:
        raise MarketplaceRefused(credential)
    problem = segment_error(name, new=True)
    if problem:
        raise MarketplaceRefused(f'Marketplace name "{printable_ascii(name)}" {problem}')
    refusal = check_marketplace(name, spec)
    if refusal:
        raise MarketplaceRefused(refusal)
    ref = spec.get("ref")

    def register(data: dict[str, dict]) -> bool:
        if name in data and _market_spec(name) != dict(spec):
            # another source under the same name: the old checkout must never be served for it.
            _rmtree(_market_cache(name), root=_cache_root())
            _rmtree(_market_staging(name), root=_cache_root())
        data[name] = {"source": source, "ref": ref if isinstance(ref, str) else None,
                      "spec": dict(spec)}
        return True

    _update_marketplaces(register)


# --- the CC source kinds (decision 16) ---------------------------------------

# A GitHub ``owner/repo``.
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


def _resolve_path(path: Path) -> Path | None:
    """The resolved form of a path (None when it cannot be resolved: a symlink
    loop, an unreadable parent)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _is_json_url(text: str) -> bool:
    """A url that names a json file (the ``url`` marketplace kind)."""
    head = text.split("?")[0].split("#")[0].lower()
    return "://" in text and head.endswith(".json")


def _is_existing_path(text: str) -> bool:
    """Does this text name an existing path? (guarded: never raises)"""
    try:
        return Path(text).exists()
    except (OSError, ValueError):
        return False


def source_dict_for(source: str, ref: str | None) -> dict[str, object]:
    """The CC source dict of a marketplace registry string (decision 16).

    ``owner/repo`` (that is not an existing path) is a GitHub repo, a ``.json``
    url is the ``url`` kind, a git-looking string is ``git``, an existing
    ``.json`` file is ``file`` and anything else is a local ``directory``. Never
    raises.
    """
    text = (source or "").strip()
    spec: dict[str, object]
    if not text:
        spec = {"source": "directory", "path": ""}
    elif _is_json_url(text):
        spec = {"source": "url", "url": text}
    elif fetchers.looks_git(text):
        spec = {"source": "git", "url": text}
    elif _is_existing_path(text):
        resolved = _resolve_path(Path(text))
        path = resolved.as_posix() if resolved is not None else text
        kind = "file" if path.lower().endswith(".json") and resolved is not None and resolved.is_file() else "directory"
        spec = {"source": kind, "path": path}
    elif _GITHUB_REPO_RE.fullmatch(text):
        spec = {"source": "github", "repo": text}
    else:
        resolved = _resolve_path(Path(text))
        spec = {"source": "directory", "path": resolved.as_posix() if resolved is not None else text}
    if ref:
        spec["ref"] = ref
    return spec


def _clean_source_spec(spec: Mapping[str, object]) -> dict[str, object]:
    """The CC source dict to register (known keys only, bounded values).

    The kind is kept as it is: a GitHub repo stays a GitHub repo and a ``url``
    stays a ``url`` (a source kind Ziro cannot fetch is refused, never re-typed).
    ``ref``, ``sha`` and ``headers`` are kept: they are part of the source the
    user consented to.
    """
    source = dict(spec)
    kind = str(source.get("source", "")).strip().lower()
    out: dict[str, object] = {}
    if kind == "github":
        repo = _entry_text(source.get("repo"))
        if repo is None or not _GITHUB_REPO_RE.fullmatch(repo):
            return {}
        out["source"] = "github"
        out["repo"] = repo
    elif kind == "git":
        url = _entry_text(source.get("url"))
        if url is None:
            return {}
        validated = _remote_git_url(url)
        if validated is None:
            return {}
        out["source"] = "git"
        out["url"] = validated
    elif kind == "url":
        url = _entry_text(source.get("url"))
        if url is None or not url.lower().startswith("https://"):
            return {}
        out["source"] = "url"
        out["url"] = url
    elif kind in ("directory", "file"):
        path = _entry_text(source.get("path"))
        if path is None:
            return {}
        out["source"] = kind
        out["path"] = path
    else:
        return {}
    ref = _entry_text(source.get("ref"))
    if ref:
        out["ref"] = ref
    sha = _entry_text(source.get("sha"))
    if sha:
        out["sha"] = sha
    headers = _entry_headers(source, {})
    if headers:
        out["headers"] = dict(headers)
    return out


def _source_string(spec: Mapping[str, object]) -> str:
    """The registry's source string of a CC source dict (the locator it names)."""
    kind = str(spec.get("source", "")).strip().lower()
    if kind == "github":
        return str(spec.get("repo", ""))
    if kind in ("git", "url"):
        return str(spec.get("url", ""))
    return str(spec.get("path", ""))


def _market_spec(name: str) -> dict[str, object]:
    """The CC source dict of a registered marketplace.

    The registry's own ``spec`` wins; a hand-edited registry without one falls
    back to the source string (the same mapping ``add_marketplace`` stores).
    Never raises.
    """
    entry = load_marketplaces().get(name)
    if not isinstance(entry, dict):
        return {}
    spec = entry.get("spec")
    if isinstance(spec, dict) and spec:
        return spec
    ref = entry.get("ref")
    return source_dict_for(str(entry.get("source", "")), ref if isinstance(ref, str) else None)


def _check_reserved(name: str, source: str) -> None:
    """D102: the reserved list and the allowed org come from the bundled vendor
    policy. A reserved name is only allowed for a source of the official org."""
    from ziro.plugins.inline import SYNTHETIC_MARKETS
    from ziro.plugins.vendor_policy import load_vendor_policy

    if name.casefold() in SYNTHETIC_MARKETS:  # `<market>/<plugin>` ids under these belong to session and skills-dir plugins
        raise MarketplaceRefused(f'Marketplace name "{printable_ascii(name)}" is reserved for built-in plugin sources')
    rules = load_vendor_policy().reserved_marketplace_names
    if rules.is_reserved(name) and not rules.source_allowed(source):
        raise MarketplaceRefused(
            f'Marketplace name "{printable_ascii(name)}" is reserved for official Anthropic marketplaces')


# --- the Claude Code marketplace policy (D58) --------------------------------

# The policy of the running pass: None outside one, [] until its first read.
_PASS_POLICY: ContextVar["list[CCSettings] | None"] = ContextVar("ziro_marketplace_pass_policy", default=None)


@contextlib.contextmanager
def one_policy_read() -> Iterator[None]:
    """Every policy check inside the block shares one read: a read hashes the project's whole
    ``.ziro``. Nothing outlives the block, so an edited config still revokes trust at the next pass."""
    token = _PASS_POLICY.set([])
    try:
        yield
    finally:
        _PASS_POLICY.reset(token)


def _market_policy() -> "CCSettings":
    """The Claude Code settings the marketplace policy is read from.

    The user file always counts. The project (and local) file counts only when
    the workspace is TRUSTED: a cloned repo must not be able to lock the user
    out of every marketplace (its own allowlist or a catch-all blocklist) nor to
    widen the policy, so an untrusted workspace contributes neither list
    (``load_cc_settings`` checks the trust).
    """
    from ziro.plugins import cc_settings

    shared = _PASS_POLICY.get()
    if shared:
        return shared[0]
    policy = cc_settings.load_cc_settings(cc_settings.default_project_dir())
    if shared is not None:
        shared.append(policy)
    return policy


def marketplace_source_spec(name: str) -> dict[str, object]:
    """The CC source dict of a registered marketplace (the registry's own spec
    wins; a hand-edited registry falls back to its source string). The name is
    the marketplace name: it is what the policy messages name."""
    spec = dict(_market_spec(name))
    spec["name"] = name
    return spec


def check_marketplace(name: str, spec: Mapping[str, object] | None = None) -> str | None:
    """The marketplace policy verdict (D58): the refusal message, or ``None``
    when the marketplace is allowed. Never raises: a failure fails closed."""
    from ziro.plugins import cc_settings

    try:
        source: dict[str, object] = dict(spec) if spec is not None else marketplace_source_spec(name)
        source["name"] = name
        allowed, message = cc_settings.marketplace_allowed(source, _market_policy())
        return None if allowed else message
    except Exception:  # noqa: BLE001 - a policy check must never raise
        logger.debug("the marketplace policy check failed closed")
        return not_allowed_message(name)


def not_allowed_message(name: str) -> str:
    """The fail-closed policy message (one text for every check that cannot decide)."""
    return f'Marketplace "{printable_ascii(fetchers.redact(name))[:200]}" is not in the allowed marketplace list'


def check_source(source: Mapping[str, object], *, allowlist: bool = True) -> str | None:
    """The marketplace policy verdict for a RAW (non-marketplace) source: the
    refusal message, or ``None`` when it is allowed (decision 19). Never raises:
    a failure fails closed.

    ``allowlist=False`` checks the blocklist only: the source is a marketplace
    entry's own source, and the allowlist names marketplaces, not their plugins."""
    from ziro.plugins import cc_settings

    try:
        policy = _market_policy()
        if not allowlist:
            policy = replace(policy, strict_known_marketplaces=None)
        allowed, message = cc_settings.marketplace_allowed(source, policy)
        return None if allowed else message
    except Exception:  # noqa: BLE001 - a policy check must never raise
        logger.debug("the marketplace policy check failed closed")
        name = ""
        try:
            name = str(source.get("name") or source.get("path") or source.get("url") or "")[:200]
        except Exception:  # noqa: BLE001
            pass
        return not_allowed_message(name)


def check_source_host(source: Mapping[str, object]) -> str | None:
    """The refusal when the HOST of a source is blocked by the policy, or
    ``None`` when the host is allowed.

    A blocked url entry names ONE url, but the assets of a plugin are served
    from the same host by other paths, so the block covers the host too (the
    blocklist is a host list in effect). Never raises: a failure fails
    closed."""
    from ziro.plugins import cc_settings

    try:
        policy = _market_policy()
        if not cc_settings.source_host_blocked(source, policy):
            return None
        name = ""
        try:
            name = str(source.get("url") or source.get("name") or "")[:200]
        except Exception:  # noqa: BLE001
            pass
        return f'Marketplace "{printable_ascii(fetchers.redact(name))}" is blocked by enterprise policy'
    except Exception:  # noqa: BLE001 - a policy check never raises
        logger.debug("the marketplace host policy check failed closed")
        name = ""
        try:
            name = str(source.get("url") or "")[:200]
        except Exception:  # noqa: BLE001
            pass
        return not_allowed_message(name)


def source_dict_for_spec(spec: SourceSpec, name: str = "") -> dict[str, object]:
    """The CC source dict of a fetched spec (decision 19: a raw install is
    checked as the git url or the local directory it fetches).

    A ``git-subdir`` source is checked as its repository: the blocklist matches
    a git url, and the subdirectory must not make a blocked repository look
    like another one. An ``archive`` is checked as its url (the policy
    canonicalises a GitHub archive path to the repository) and an ``npm``
    package as its registry url; a ``command`` has no source the policy can
    read (see :func:`spec_refusal`)."""
    out: dict[str, object] = {}
    if spec.kind in ("git", "git-subdir"):
        out = {"source": "git", "url": spec.url}
    elif spec.kind == "archive":
        out = {"source": "url", "url": spec.url}
    elif spec.kind == "npm":
        out = {"source": "url", "url": spec.registry or fetchers.NPM_DEFAULT_REGISTRY}
    elif spec.kind == "local":
        resolved = _resolve_path(Path(spec.path)) if spec.path else None
        out = {"source": "directory", "path": resolved.as_posix() if resolved is not None else spec.path}
    if name:
        out["name"] = name
    return out


def policy_active() -> bool:
    """True when a blocklist or an allowlist is in force."""
    policy = _market_policy()
    return bool(policy.blocked_marketplaces) or policy.strict_known_marketplaces is not None


def spec_refusal(spec: SourceSpec, name: str, *, allowlist: bool) -> str | None:
    """The policy refusal for the source a spec fetches, or ``None``. Covers every kind: a repository, an
    archive url, an npm registry host and (fail closed) a ``command``, which can fetch anything, so no
    policy can be evaluated for it."""
    if spec.kind == "command":
        if policy_active():
            return (f'Plugin source "{printable_ascii(fetchers.redact(name))[:120]}" runs a command, which the marketplace '
                    "policy cannot check, so it is not allowed while a marketplace policy is set")
        return None
    source = source_dict_for_spec(spec, name)
    if not source.get("source"):
        return None
    if spec.kind == "npm":
        return check_source_host(source)  # a registry url has no repository path to canonicalise: judge its host
    refusal = check_source(source, allowlist=allowlist)
    if refusal is None and spec.kind == "archive":
        refusal = check_source_host(source)  # a blocked url also blocks its host
    return refusal


# --- the Claude Code extra known marketplaces (D24, D58) ----------------------
#
# Claude Code's settings may list marketplaces Ziro does not know yet
# (``extraKnownMarketplaces``). They are never added silently: the user is
# offered them once (an interactive session only) and accepts or declines them.
# An accepted marketplace KEEPS the source it was consented to (the CC source
# dict IS the registry's spec, so a GitHub repo is never re-typed as a local
# directory), goes through the SAME policy as a hand-added one (the reserved-name
# rules and the D58 allowlist/blocklist), and a project-level entry stays
# invisible until the project is trusted (PR 4's reader drops the project and
# local entries of an untrusted workspace).
#
# The consent is keyed by the name AND the canonical form of the source: a
# marketplace whose source changed in the settings is a DIFFERENT marketplace and
# is offered again.

_PROMPTS_FILE = "marketplace_prompts.json"
# The consent records are capped: a settings file with thousands of entries must
# not fill the state file.
MAX_PROMPT_RECORDS = 200
# How many pending marketplaces the notice names (the rest are counted).
MAX_NOTICE_NAMES = 10
# How long a shown name or source may be.
MAX_DISPLAY_CHARS = 200
# How long a recorded refusal reason may be.
MAX_REASON_CHARS = 200


def _prompts_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / _PROMPTS_FILE


def _prompt_records() -> dict[str, dict]:
    """The recorded consent decisions (never raises).

    ``{"declined": {name: consent key}, "refused": {name: {"source": key,
    "reason": ...}}}``. The old list format (``{"declined": ["team"]}``) is read
    as a decline for ANY source of that name (the empty key is that wildcard),
    so a decision taken before the source was part of the key is never forgotten.
    """
    try:
        data = json.loads(_prompts_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    declined: dict[str, str] = {}
    raw_declined = data.get("declined")
    if isinstance(raw_declined, dict):
        declined = {str(k): str(v) for k, v in raw_declined.items() if isinstance(v, str)}
    elif isinstance(raw_declined, list):
        declined = {str(k): "" for k in raw_declined if isinstance(k, str)}
    refused: dict[str, dict] = {}
    raw_refused = data.get("refused")
    if isinstance(raw_refused, dict):
        for key, value in raw_refused.items():
            if not isinstance(key, str):
                continue
            if isinstance(value, dict):
                refused[key] = {
                    "source": str(value.get("source", "")),
                    "reason": str(value.get("reason", ""))[:MAX_REASON_CHARS],
                }
            elif isinstance(value, str):
                refused[key] = {"source": value, "reason": ""}
    return {"declined": declined, "refused": refused}


def _update_prompt_records(change: Callable[[dict[str, str], dict[str, dict]], None]) -> None:
    """Re-read the consent records under the lock, let ``change`` edit the
    ``declined`` and ``refused`` maps in place, write them atomically.

    Raises ``OSError`` when the file could not be written: the caller turns it
    into a message (a decision that cannot be recorded is not a decision).
    """
    from ziro.state.fileio import atomic_write_text

    path = _prompts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _state_guard(path):
        records = _prompt_records()
        declined, refused = records.get("declined", {}), records.get("refused", {})
        change(declined, refused)
        payload = {
            "declined": dict(sorted(declined.items())[:MAX_PROMPT_RECORDS]),
            "refused": dict(sorted(refused.items())[:MAX_PROMPT_RECORDS]),
        }
        atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True))


def _record_key(name: str) -> str:
    """The key a consent record is stored under.

    The name itself when it is a safe install segment (that is what the user
    sees), else a hash of it: an unbounded or unsafe name is never written to
    the state file.
    """
    if not segment_error(name) and name.isascii():
        return name
    return "#" + hashlib.sha256(name.encode("utf-8", "replace")).hexdigest()[:16]


def _slashed(raw: str) -> str:
    """A local path with forward slashes and no ``.``/``..``, the case kept.

    A directory source is stored with ``as_posix()`` (``C:/x/m``) but a Claude Code settings file spells the
    same folder with backslashes: with those the two canonical forms (and so the consent key and the
    auto-update match) differed. The case is NOT folded: that would change the key under which an existing
    record of a Windows directory marketplace is stored."""
    from ziro.plugins.cc_settings import _WIN_PATH

    return posixpath.normpath(raw.replace("\\", "/") if _WIN_PATH.match(raw) else raw)


def _canonical_source(spec: Mapping[str, object]) -> str:
    """One canonical form per source (half of the consent key).

    A network source is canonicalised the way the policy matches it (one form
    per repository, so a GitHub repo and its clone url are one source), a local
    path is its normalised spelling.
    """
    kind = str(spec.get("source", "")).strip().lower()
    if kind in ("github", "git", "url"):
        from ziro.plugins import cc_settings

        try:
            canon = cc_settings.canonical_source(spec)
        except Exception:  # noqa: BLE001 - a canonical form is best effort
            canon = None
        if canon:
            return canon
        locator = spec.get("repo") if kind == "github" else spec.get("url")
        return f"{kind}:{str(locator or '').strip().lower()}"
    if kind in ("directory", "file"):
        raw = str(spec.get("path") or "")
        return f"{kind}:{_slashed(raw)}" if raw else f"{kind}:"
    return f"{kind}:"


def source_key(source: Mapping[str, object] | None) -> str:
    """The identity of a marketplace SOURCE: a hash of its canonical form ("" when there is none).

    A marketplace alias is a local name, so ``acme/deploy`` from two different sources is two
    plugins; stored options, secrets and data belong to this key as well as to the id."""
    if not source:
        return ""
    return hashlib.sha256(_canonical_source(source).encode("utf-8", "replace")).hexdigest()[:32]


def _consent_key(name: str, canonical: str) -> str:
    """The consent key of a marketplace: its name and the canonical source.

    A changed source is a different key, so it is offered again.
    """
    return hashlib.sha256(f"{name}\x00{canonical}".encode("utf-8", "replace")).hexdigest()


def _raw_source_text(entry: Mapping[str, object]) -> str:
    """A stable text for an entry whose source Ziro cannot register."""
    try:
        return json.dumps(entry.get("source"), sort_keys=True, default=str)[:MAX_DISPLAY_CHARS]
    except (TypeError, ValueError):
        return ""


def _entry_consent_key(name: str, entry: Mapping[str, object]) -> str:
    """The consent key of an extra known marketplace entry."""
    spec = _extra_spec(entry)
    if spec is None:
        return _consent_key(name, f"raw:{_raw_source_text(entry)}")
    return _consent_key(name, _canonical_source(spec))


def _registered_consent_key(name: str) -> str:
    """The consent key of a registered marketplace (the source it was given)."""
    return _consent_key(name, _canonical_source(_market_spec(name)))


def _extra_marketplaces(project_dir: Path | None) -> dict[str, dict[str, object]]:
    """The Claude Code ``extraKnownMarketplaces`` entries (D24).

    PR 4's reader keeps the project and local entries only for a TRUSTED
    workspace, so a cloned repo cannot add a marketplace before the user trusts
    it. This function adds no trust check of its own.
    """
    from ziro.plugins import cc_settings

    try:
        settings = cc_settings.load_cc_settings(project_dir)
    except Exception:  # noqa: BLE001 - an unreadable settings file offers nothing
        logger.debug("the Claude Code settings could not be read")
        return {}
    return {str(name): dict(entry) for name, entry in settings.extra_known_marketplaces.items()}


def pending_extra_marketplaces(project_dir: Path | None) -> dict[str, dict[str, object]]:
    """The extra known marketplaces that are neither registered nor declined.

    The consent is keyed by the name AND the canonical form of the source: a
    marketplace that is registered with a DIFFERENT source, or that was declined
    for a different source, is pending again (the settings changed under it).
    """
    registered = load_marketplaces()
    records = _prompt_records()
    declined = records.get("declined", {})
    refused = records.get("refused", {})
    out: dict[str, dict[str, object]] = {}
    for name, entry in _extra_marketplaces(project_dir).items():
        key = _record_key(name)
        consent = _entry_consent_key(name, entry)
        if name in registered and _registered_consent_key(name) == consent:
            continue  # registered with exactly this source
        decision = declined.get(key)
        if decision is not None and decision in ("", consent):
            continue  # declined (the empty key is the legacy "any source" decline)
        refusal = refused.get(key)
        if refusal is not None and refusal.get("source", "") in ("", consent):
            continue  # refused and recorded: it is not offered again
        out[name] = entry
    return out


def _extra_spec(entry: Mapping[str, object]) -> dict[str, object] | None:
    """The CC source dict of an extra known marketplace entry.

    The entry's source dict IS the registry's spec (decision 16), so it is kept
    as it is: the kind is never re-typed (a GitHub repo stays a GitHub repo, a
    ``url`` stays a ``url``) and ``ref``/``sha``/``headers`` are kept. The
    parser's own source handling vets the fields.

    None when the entry names no source Ziro can register.
    """
    source = entry.get("source")
    if not isinstance(source, Mapping):
        return None
    kind = str(source.get("source", "")).strip().lower()
    spec: dict[str, object]
    if kind == "github":
        repo = _entry_text(source.get("repo"))
        if repo is None or not _GITHUB_REPO_RE.fullmatch(repo):
            return None
        spec = {"source": "github", "repo": repo}
    elif kind == "git":
        url, _notes = _dict_git_url(dict(source), "")
        if url is None:
            return None
        spec = {"source": "git", "url": url}
    elif kind == "url":
        url = _entry_text(source.get("url"))
        if url is None or not url.lower().startswith("https://"):
            return None
        spec = {"source": "url", "url": url}
    elif kind in ("directory", "file"):
        path = _entry_text(source.get("path"))
        if path is None:
            return None
        spec = {"source": kind, "path": path}
    else:
        return None
    ref = _entry_text(source.get("ref"))
    if ref:
        spec["ref"] = ref
    sha = _entry_text(source.get("sha"))
    if sha:
        spec["sha"] = sha
    headers = _entry_headers(dict(source), {})
    if headers:
        spec["headers"] = dict(headers)
    return spec


def set_auto_update(name: str, enabled: bool) -> bool:
    """Set the auto-update toggle of a registered marketplace (decision 22).

    False when the marketplace is not registered, when the marketplace policy
    refuses it (the flag is the switch for an unattended re-fetch, so a refused
    marketplace is never armed) or when the registry could not be written.
    """
    if not isinstance(load_marketplaces().get(name), dict):
        return False
    refusal = check_marketplace(name)
    if refusal:
        logger.debug("the auto-update of a refused marketplace is not armed")
        return False
    found: list[bool] = []

    def arm(data: dict[str, dict]) -> bool:
        entry = data.get(name)
        if not isinstance(entry, dict):
            return False
        entry["auto_update"] = bool(enabled)
        found.append(True)
        return True

    try:
        _update_marketplaces(arm)
    except OSError:
        logger.debug("the marketplace registry could not be written")
        return False
    return bool(found)


def auto_update_enabled(name: str, settings: "CCSettings | None" = None) -> bool:
    """Whether a marketplace auto-updates (D59, decision 22).

    The user's own record (``set_auto_update``) wins, so an explicit opt-out is never
    undone by a settings file (a trusted project can ship one). The Claude Code
    ``extraKnownMarketplaces[<name>].autoUpdate`` only fills in a missing record, then
    the vendor default (the official marketplaces). A settings entry that names a
    DIFFERENT source than the registered one describes another marketplace and does
    not count. Never raises.
    """
    from ziro.plugins.vendor_policy import load_vendor_policy

    try:
        registered = load_marketplaces().get(name)
        if isinstance(registered, dict) and isinstance(registered.get("auto_update"), bool):
            return registered["auto_update"]
        cc = (settings if settings is not None else _market_policy()).extra_known_marketplaces.get(name)
        if isinstance(cc, Mapping) and isinstance(cc.get("autoUpdate"), bool) and (
                not isinstance(registered, dict)
                or _entry_consent_key(name, cc) == _registered_consent_key(name)):
            return bool(cc["autoUpdate"])
        return load_vendor_policy().official_auto_update(name)
    except Exception:  # noqa: BLE001 - an unreadable setting means no auto-update
        logger.debug("the auto-update setting could not be read")
        return False


def _register_extra(name: str, entry: Mapping[str, object]) -> str:
    """Register one extra known marketplace; the line the caller reports."""
    spec = _extra_spec(entry)
    if spec is None:
        raise MarketplaceRefused(
            f'Marketplace "{printable_ascii(name)}" has an unsupported source')
    add_marketplace_spec(name, spec)
    auto_update = entry.get("autoUpdate")
    if isinstance(auto_update, bool):
        set_auto_update(name, auto_update)
    return f"added marketplace {_display_text(name)}"


def _record_refusal(name: str, entry: Mapping[str, object], reason: str) -> None:
    """Remember a refusal, so the entry is not offered again (a refusal that
    cannot be recorded is logged, never raised)."""
    try:
        record = {"source": _entry_consent_key(name, entry), "reason": reason[:MAX_REASON_CHARS]}
        _update_prompt_records(lambda declined, refused: refused.__setitem__(_record_key(name), record))
    except OSError:
        logger.debug("the marketplace refusal could not be recorded")


def register_extra_marketplaces(
    project_dir: Path | None, *, consent: bool, headless: bool = False
) -> list[str]:
    """Register every pending extra known marketplace.

    One line per name: ``added marketplace <name>`` or the refusal that kept it
    out (the reserved-name rule, the D58 policy, an unusable source). The
    marketplace is registered only; nothing is fetched here.

    ``consent`` must be True: it says a HUMAN answered the prompt. The call is
    refused under ``ZIRO_STRICT_SECURITY`` (there is no human to answer there)
    and in a headless run (nobody can answer), so an automatic caller can never
    inherit the consent of an interactive one.
    """
    if _strict_security():
        return ["no marketplace was added: Ziro runs in strict security mode"]
    if headless:
        return ["no marketplace was added: a headless run cannot ask for consent"]
    if not consent:
        return ["no marketplace was added: the user did not consent"]
    lines: list[str] = []
    for name, entry in sorted(pending_extra_marketplaces(project_dir).items()):
        try:
            lines.append(_register_extra(name, entry))
        except MarketplaceRefused as exc:
            lines.append(str(exc))
            _record_refusal(name, entry, str(exc))
        except OSError as exc:
            lines.append(
                f'Marketplace "{_display_text(name)}" could not be registered: {exc}')
    return lines


def decline_extra_marketplaces(project_dir: Path | None) -> list[str]:
    """Remember the pending extra known marketplaces as declined.

    The names are written to ``<USER_ROOT>/marketplace_prompts.json`` (with the
    source they were declined for, so a changed source is offered again) and are
    not offered again. A state file that cannot be written is a message, never
    an exception: the names that could not be recorded are reported.
    """
    pending = pending_extra_marketplaces(project_dir)
    names = sorted(pending)
    if not names:
        return []
    keys = {_record_key(name): _entry_consent_key(name, pending[name]) for name in names}
    try:
        _update_prompt_records(lambda declined, refused: declined.update(keys))
    except OSError as exc:
        logger.debug("the declined marketplaces could not be recorded")
        return [f'Marketplace "{_display_text(name)}" could not be declined: {exc}'
                for name in names]
    return names


def _policy_blocked_notices() -> list[str]:
    """A notice per plugin the marketplace policy keeps off.

    The set is the ACTIVATION's (``discovery.POLICY_BLOCKED``, the set
    ``effective_active_ids`` drops), so the notice and the activation can never
    disagree about which plugins are off. The discovery pass that fills it is
    the one the activation reads.
    """
    from ziro.plugins import discovery

    try:
        discovery.get_registry()
        pairs = discovery.policy_blocked_pairs()
    except Exception:  # noqa: BLE001 - a broken policy check is no notice
        logger.debug("the policy-blocked plugin notices could not be built")
        return []
    return [f"{message} ({_display_text(plugin_id)} stays off)" for plugin_id, message in pairs]


def _display_text(text: str) -> str:
    """Untrusted text for a console line: ASCII-safe, bounded and free of markup
    brackets (a renderer must never read a name or a source as markup)."""
    return printable_ascii(text)[:MAX_DISPLAY_CHARS].replace("[", "(").replace("]", ")")


def _source_display(spec: Mapping[str, object]) -> str:
    """The source of a marketplace as the prompt shows it."""
    kind = str(spec.get("source", "")).strip().lower()
    if kind == "github":
        return f"github {_display_text(str(spec.get('repo', '')))}"
    if kind in ("git", "url"):
        return f"{kind} {_display_text(str(spec.get('url', '')))}"
    if kind in ("directory", "file"):
        return f"{kind} {_display_text(str(spec.get('path', '')))}"
    return kind


def pending_label(name: str, entry: Mapping[str, object]) -> str:
    """One pending marketplace as the prompt shows it: the name, its source and
    whether it asks for auto-updates (the consent must be informed)."""
    spec = _extra_spec(entry)
    source = _source_display(spec) if spec is not None else "an unsupported source"
    label = f"{_display_text(name)} ({source})"
    if entry.get("autoUpdate") is True:
        label += ", auto-update"
    return label


def _consent_prompt(project_dir: Path | None) -> str:
    """The one consent prompt (every pending marketplace with its source)."""
    pending = pending_extra_marketplaces(project_dir)
    if not pending:
        return ""
    names = sorted(pending)
    shown = [pending_label(name, pending[name]) for name in names[:MAX_NOTICE_NAMES]]
    rest = len(names) - len(shown)
    if rest > 0:
        shown.append(f"and {rest} more")
    return (
        "Claude Code settings list marketplaces not registered in Ziro: "
        f"{', '.join(shown)}. Run /plugins marketplace accept to add them or "
        "/plugins marketplace decline to skip."
    )


def session_start_notices(project_dir: Path | None, *, interactive: bool) -> list[str]:
    """The notices a session start shows (D24: one consent prompt).

    A plugin the marketplace policy keeps off is reported (the activation's own
    set), and the extra known marketplaces Claude Code lists are offered once
    (``interactive`` only, never under ``ZIRO_STRICT_SECURITY``: there is no human
    to answer there). Every pending marketplace is named with its source, so the
    consent is informed.

    Never raises: a failure returns an empty list."""
    lines: list[str] = []
    try:
        lines.extend(_policy_blocked_notices())
    except Exception:  # noqa: BLE001 - a notice never breaks a session start
        logger.debug("the policy notices could not be built")
    try:
        if interactive and not _strict_security():
            prompt = _consent_prompt(project_dir)
            if prompt:
                lines.append(prompt)
    except Exception:  # noqa: BLE001 - a notice never breaks a session start
        logger.debug("the marketplace consent prompt could not be built")
    return lines


def _strict_security() -> bool:
    """Whether ``ZIRO_STRICT_SECURITY`` forbids third-party code (fail-closed)."""
    from ziro.core import trust

    try:
        return trust.strict_security()
    except Exception:  # noqa: BLE001 - an unreadable setting means strict
        return True


def remove_marketplace(name: str) -> bool:
    """Unregister a marketplace + drop its cache. False when it wasn't registered."""
    if not _update_marketplaces(lambda data: data.pop(name, None) is not None):
        return False
    _rmtree(_market_cache(name), root=_cache_root())
    _rmtree(_market_staging(name), root=_cache_root())
    return True


def list_marketplaces() -> dict[str, dict]:
    return load_marketplaces()


def _market_name_from_source(source: str) -> str:
    """A registry name for a preapproved origin: the last path segment, minus a
    trailing ``.git``. ``https://github.com/acme/ziro-marketplace`` → ``ziro-marketplace``."""
    name = source.rstrip("/").rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".git") else name


def register_preapproved(gate: "PluginConfig | None") -> int:
    """Auto-register a ``PluginConfig``'s ``preapproved_marketplaces`` as fetch
    origins. Returns how many were registered (a name-collision skip, below,
    does not count).

    **Discovery-only** (plugin-config decision 3): this registers *where plugins may
    be fetched from*, nothing more. It does NOT skip the consent manifest and does
    NOT grant trust — ``install`` still stages, renders the manifest, and requires an
    explicit human decision. Auto-trust was rejected precisely because it would chain
    ``.ziro/plugin_config.yaml`` in a trusted folder → remote URL → arbitrary shell
    execution with no human in the loop.

    The registry name is derived from each source's last path segment
    (``_market_name_from_source``), so two distinct origins that happen to share one
    (``.../acme/market`` and ``.../other/market`` both derive ``market``) would
    otherwise silently clobber one another under ``add_marketplace``'s last-write-wins
    upsert while still being counted as registered. Instead: when the derived name is
    already registered to a genuinely DIFFERENT source, the new origin is skipped with
    a loud warning (mirroring ``load_plugin_config``'s warn-on-data-loss posture, not
    its fail-closed one — a bad/colliding origin is skipped, never raised) and NOT
    counted. Re-registering the SAME name→source — the common case, since this runs on
    every build — stays a silent, idempotent no-op, as before.

    Never raises (marketplace tolerance): a bad origin, or the collision check
    itself failing, never breaks a build.
    """
    if gate is None or not getattr(gate, "preapproved_marketplaces", ()):
        return 0
    n = 0
    for source in gate.preapproved_marketplaces:
        try:
            src = str(source)
            name = _market_name_from_source(src)
            existing = load_marketplaces().get(name)
            if isinstance(existing, dict) and existing.get("source") not in (None, src):
                warnings.warn(
                    f"preapproved_marketplaces: derived name {name!r} for {src!r} "
                    f"already maps to {existing.get('source')!r}. Skipping to avoid "
                    f"silently dropping one of them. Register it under an explicit "
                    f"name with `marketplace add` instead.",
                    UserWarning,
                    stacklevel=2,
                )
                continue
            add_marketplace(name, src)
            n += 1
        except Exception:  # noqa: BLE001 — a bad origin never breaks a build
            continue
    return n


# --- install ids ------------------------------------------------------------

# An install id is ``plugin@market`` (Claude Code) or ``market:plugin`` (Ziro).
# Both parts are ONE install segment: the PR 1 slot rules (never ``.``/``..``,
# never a separator, never a reserved name) plus the vendor policy's reserved
# plugin names (D102).
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
_SCP_LIKE = re.compile(r"^[^/@:]+@[^/@:]+:")


def _is_a_url_or_drive(text: str) -> bool:
    """Is this text clearly a URL or a drive path (never an install id)?"""
    if "://" in text or text.startswith("git@"):
        return True
    if _WINDOWS_DRIVE.match(text) or _SCP_LIKE.match(text):
        return True
    return False


def _install_spec_parts(text: str) -> tuple[str, str] | None:
    """The two parts of an install id, unvalidated: ``(marketplace, plugin)``."""
    plugin, at, market = text.rpartition("@")
    if at and plugin and market and ":" not in market:
        return (market, plugin)
    market, colon, plugin = text.partition(":")
    if colon and plugin and market:
        return (market, plugin)
    return None


def _vendor_plugin_name_reserved(name: str) -> bool:
    """Is this plugin name reserved by the vendor policy (D102)?"""
    from ziro.plugins.vendor_policy import plugin_name_verdict

    return plugin_name_verdict(name) == "error"


def parse_install_spec(spec: str) -> tuple[str, str] | None:
    """``plugin@market`` or ``market:plugin`` → ``(marketplace, plugin)``.

    None when the text is not an install id: a path or a URL, an unknown
    marketplace, or a part that is not one safe install segment. Never raises.
    """
    try:
        text = spec.strip()
        if not text or _is_a_url_or_drive(text) or "/" in text or "\\" in text:
            return None
        parts = _install_spec_parts(text)
        if parts is None:
            return None
        market, plugin = parts
        if segment_error(market) or segment_error(plugin):
            return None
        if _vendor_plugin_name_reserved(plugin):
            return None
        if market not in load_marketplaces():
            return None
        return (market, plugin)
    except Exception as exc:  # noqa: BLE001 — a malformed id never raises
        logger.debug("install id not parsed: {}", type(exc).__name__)
        return None


def install_spec_error(spec: str) -> str:
    """A clear message when ``spec`` looks like an install id but is not one.

    "" when the text is a raw source (a path or a URL) or a usable install id.
    Never raises: an invalid install id is a message, not an exception.
    """
    try:
        text = spec.strip()
        if not text or _is_a_url_or_drive(text) or _is_existing_path(text):
            return ""
        parts = _install_spec_parts(text)
        if parts is None:
            return ""
        market, plugin = parts
        shown = printable_ascii(text)
        for part in (market, plugin):
            problem = segment_error(part, new=True)
            if problem:
                return f'invalid install id "{shown}": "{printable_ascii(part)}" {problem}'
        if _vendor_plugin_name_reserved(plugin):
            return (f'invalid install id "{shown}": "{printable_ascii(plugin)}" '
                    "is a reserved plugin name")
        if market not in load_marketplaces():
            return (f'invalid install id "{shown}": marketplace "{printable_ascii(market)}" '
                    "is not registered")
        return ""
    except Exception as exc:  # noqa: BLE001 — a malformed id never raises
        logger.debug("install id not checked: {}", type(exc).__name__)
        return ""


# --- fetch + parse ----------------------------------------------------------

def _cache_root() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / "plugins" / ".marketplaces"


def _market_cache(name: str) -> Path:
    return _cache_root() / name


def _market_staging(name: str) -> Path:
    """The dir a marketplace is fetched into before it is swapped in.

    The leading dot keeps it apart from a marketplace whose name ends in
    ``.new`` (a marketplace name never starts with a dot, so the two can never
    be the same dir).
    """
    return _cache_root() / f".{name}.new"


def _find_marketplace_json(base: Path) -> Path | None:
    for rel in MARKETPLACE_JSON_LOCATIONS:
        p = base / rel
        if p.is_file():
            return p
    return None


def _market_base(name: str) -> Path | None:
    """The dir a marketplace's relative plugin sources are resolved against.

    The cache copy for a fetched marketplace, the original dir for a ``file``
    marketplace (its json lives in a repo) and None for a ``url`` marketplace
    (it has no dir at all).
    """
    spec = _market_spec(name)
    kind = str(spec.get("source", "")).strip().lower()
    if kind == "url":
        return None
    if kind == "file":
        raw = str(spec.get("path", ""))
        if not raw:
            return None
        json_path = Path(raw)
        if json_path.parent.name == ".claude-plugin":
            return json_path.parent.parent
        return json_path.parent
    return _market_cache(name)


def _copy_marketplace_json(src: Path, dest: Path) -> None:
    """Copy a marketplace.json file into the cache (the ``file`` kind).

    The read is bounded: a huge file is refused, never copied.
    """
    with src.open("rb") as fh:
        raw = fh.read(MAX_MARKETPLACE_JSON_BYTES + 1)
    if len(raw) > MAX_MARKETPLACE_JSON_BYTES:
        raise fetchers.FetchError("marketplace.json is too large")
    target = dest / ".claude-plugin" / "marketplace.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)


def _fetch_marketplace(spec: dict[str, object], dest: Path) -> bool:
    """Fetch a marketplace into ``dest`` (which must not exist yet).

    False for an unknown kind; a failed fetch raises ``FetchError`` (the caller
    turns it into a status).
    """
    kind = str(spec.get("source", "")).strip().lower()
    raw_ref = spec.get("ref")
    ref = raw_ref if isinstance(raw_ref, str) and raw_ref else None
    raw_sha = spec.get("sha")
    sha = raw_sha if isinstance(raw_sha, str) and raw_sha else None  # the pinned commit the user consented to
    if kind == "github":
        url = fetchers.github_clone_url(str(spec.get("repo", "")))
        fetchers.fetch(SourceSpec("git", url=url, ref=ref, sha=sha), dest)
        return True
    if kind == "git":
        fetchers.fetch(SourceSpec("git", url=str(spec.get("url", "")), ref=ref, sha=sha), dest)
        return True
    if kind == "directory":
        fetchers.fetch(SourceSpec("local", path=str(spec.get("path", ""))), dest)
        return True
    if kind == "file":
        _copy_marketplace_json(Path(str(spec.get("path", ""))), dest)
        return True
    if kind == "url":
        # the guarded downloader (https only, every hop vetted, bounded)
        raw_headers = spec.get("headers")
        headers = {str(k): str(v) for k, v in raw_headers.items()} if isinstance(raw_headers, dict) else None
        fetchers.fetch_marketplace_json(str(spec.get("url", "")), dest, headers=headers)
        return True
    return False


def _ensure_fetched_status(name: str, *, force: bool = False) -> tuple[Path | None, bool]:
    """The cache dir of a marketplace and whether the fetch succeeded.

    The fetch always goes into ``<cache>.new`` and is swapped in only when it
    succeeded, so a failed refresh keeps the old checkout (D59).
    """
    entry = load_marketplaces().get(name)
    if not isinstance(entry, dict):
        return None, False
    if segment_error(name):
        # a hand-edited registry cannot point the cache outside the marketplace root
        logger.debug("marketplace name is not a safe install segment: skipped")
        return None, False
    try:
        refused = check_marketplace(name)
    except Exception:  # noqa: BLE001 - a policy that cannot be checked refuses
        refused = "the marketplace policy could not be checked"
    if refused:
        # D58: a marketplace the policy refuses is never fetched, read or listed
        # (search, refresh and install all come through here).
        return None, False
    dest = _market_cache(name)
    if dest.is_dir() and not force:
        return dest, True
    new = _market_staging(name)
    _rmtree(new, root=_cache_root())
    ok = False
    try:
        ok = _fetch_marketplace(_market_spec(name), new)
    except Exception as exc:  # noqa: BLE001 — git/network/missing path → skip this marketplace
        logger.debug("marketplace fetch failed: {}", type(exc).__name__)
    if not ok:
        _rmtree(new, root=_cache_root())
        return (dest if dest.is_dir() else None), False
    # The old checkout is moved aside, not deleted, until the new one is in place (D59).
    old = _cache_root() / f".{name}.old"
    _rmtree(old, root=_cache_root())
    moved = False
    try:
        if dest.is_dir():
            dest.rename(old)
            moved = True
        new.rename(dest)
    except OSError as exc:
        logger.debug("marketplace cache swap failed: {}", type(exc).__name__)
        if moved and not dest.exists():
            try:
                old.rename(dest)
            except OSError:
                logger.debug("marketplace cache could not be restored")
        _rmtree(new, root=_cache_root())
        return (dest if dest.is_dir() else None), False
    _rmtree(old, root=_cache_root())
    return dest, True


def _read_marketplace_json(path: Path) -> dict | None:
    """The marketplace.json object (bounded read, never raises)."""
    try:
        with path.open("rb") as fh:
            raw: bytes = fh.read(MAX_MARKETPLACE_JSON_BYTES + 1)
    except (OSError, ValueError, RuntimeError):
        return None
    if len(raw) > MAX_MARKETPLACE_JSON_BYTES:
        logger.debug("marketplace.json is larger than the read limit: skipped")
        return None
    try:
        # json.loads raises ValueError (JSONDecodeError) and UnicodeDecodeError alike
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):  # a deeply nested file must not abort a search of every marketplace
        return None
    return data if isinstance(data, dict) else None


def _clean_text(value: object, limit: int) -> str:
    """A marketplace-controlled string: ASCII-safe and length-bounded.

    Used for the values that are shown (the description, the owner, the metadata):
    the console output of Ziro is ASCII-only and a marketplace must never repaint a
    line. Identity strings (the names a lookup matches on) are only bounded, so a
    lookup still matches what the marketplace lists; their renderers sanitize them.
    """
    if not isinstance(value, str):
        return ""
    return printable_ascii(value)[:limit]


def _bounded_text(value: object, limit: int) -> str:
    """A marketplace string, length-bounded only (its renderer sanitizes it)."""
    if not isinstance(value, str):
        return ""
    return value[:limit]


def _clean_json_value(value: object, depth: int) -> object:
    """A bounded, ASCII-safe JSON value (scalars and small containers)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else _DROP
    if isinstance(value, str):
        return _clean_text(value, MAX_METADATA_VALUE_CHARS)
    if depth <= 0:
        return _DROP
    if isinstance(value, list):
        out: list[object] = []
        for item in value[:MAX_METADATA_ITEMS]:
            cleaned = _clean_json_value(item, depth - 1)
            if cleaned is not _DROP:
                out.append(cleaned)
        return out
    if isinstance(value, dict):
        out_map: dict[str, object] = {}
        for key, item in list(value.items())[:MAX_METADATA_ITEMS]:
            if not isinstance(key, str):
                continue
            clean_key = _clean_text(key, MAX_METADATA_KEY_CHARS)
            if not clean_key:
                continue
            cleaned = _clean_json_value(item, depth - 1)
            if cleaned is not _DROP:
                out_map[clean_key] = cleaned
        return out_map
    return _DROP


def _clean_description(value: object) -> str:
    return _clean_text(value, MAX_DESCRIPTION_CHARS)


def _clean_owner(value: object) -> dict[str, str]:
    """The marketplace owner (name/email/url): a plain string map, bounded."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, str] = {}
    for key, item in list(value.items())[:MAX_OWNER_KEYS]:
        if not isinstance(key, str):
            continue
        clean_key = _clean_text(key, MAX_OWNER_KEY_CHARS)
        if not clean_key:
            continue
        out[clean_key] = "" if item is None else _clean_text(str(item), MAX_OWNER_VALUE_CHARS)
    return out


def _clean_metadata(value: object) -> dict[str, object]:
    """The marketplace metadata: a bounded, ASCII-safe JSON object."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, object] = {}
    for key, item in list(value.items())[:MAX_METADATA_KEYS]:
        if not isinstance(key, str):
            continue
        clean_key = _clean_text(key, MAX_METADATA_KEY_CHARS)
        if not clean_key:
            continue
        cleaned = _clean_json_value(item, MAX_METADATA_DEPTH)
        if cleaned is not _DROP:
            out[clean_key] = cleaned
    return out


def _clean_renames(value: object) -> dict[str, str | None]:
    """``renames``: an old entry name → its new name (None = removed)."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, str | None] = {}
    for key, item in list(value.items())[:MAX_RENAMES]:
        if not isinstance(key, str):
            continue
        clean_key = _clean_text(key, MAX_METADATA_KEY_CHARS)
        if not clean_key:
            continue
        if item is None:
            out[clean_key] = None
        elif isinstance(item, str):
            out[clean_key] = _clean_text(item, MAX_METADATA_KEY_CHARS)
    return out


def _clean_cross_marketplaces(value: object) -> list[str]:
    """``allowCrossMarketplaceDependenciesOn``: the marketplace names."""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value[:MAX_CROSS_MARKETPLACES]:
        if not isinstance(item, str):
            continue
        name = _clean_text(item, MAX_METADATA_KEY_CHARS)
        if name and name not in out:
            out.append(name)
    return out


def parse_marketplace(name: str, *, force: bool = False) -> Marketplace | None:
    """Fetch + parse a marketplace's ``marketplace.json`` into the canonical model
    (``index`` = the raw plugin entries). None on any failure.

    A forced fetch that failed parses to None: the old checkout is kept on disk,
    but the refresh itself did not happen.
    """
    dest, fetched = _ensure_fetched_status(name, force=force)
    if dest is None or (force and not fetched):
        return None
    mj = _find_marketplace_json(dest)
    if mj is None:
        return None
    data = _read_marketplace_json(mj)
    if data is None:
        return None
    plugins = data.get("plugins")
    index = [e for e in plugins if isinstance(e, dict)] if isinstance(plugins, list) else []
    entry = load_marketplaces().get(name) or {}
    return Marketplace(
        name=name,  # the registry name is the identity; the json name is only a label
        source=PluginSource(kind="local", locator=str(entry.get("source", "")),
                            ref=entry.get("ref")),
        index=index,
        description=_clean_description(data.get("description")),
        owner=_clean_owner(data.get("owner")),
        metadata=_clean_metadata(data.get("metadata")),
        renames=_clean_renames(data.get("renames")),
        force_remove_deleted_plugins=data.get("forceRemoveDeletedPlugins") is True,
        allow_cross_marketplace_dependencies_on=_clean_cross_marketplaces(
            data.get("allowCrossMarketplaceDependenciesOn")),
    )


def refresh(name: str) -> Marketplace | None:
    """Force a re-fetch + re-parse of one marketplace.

    None when the fetch failed: the old checkout is kept, but the refresh did
    not happen (D59).
    """
    return parse_marketplace(name, force=True)


def _escape_note(name: str) -> str:
    """The note an entry that leaves the marketplace dir gets."""
    return f'plugin "{printable_ascii(name)}" source escapes the marketplace directory'


def _unsupported_note(name: str) -> str:
    """The note an entry with a source kind Ziro does not know gets."""
    return f'plugin "{printable_ascii(name)}" has an unsupported source'


def _contained_local(base: Path | None, raw: str, name: str) -> tuple[Path | None, list[str]]:
    """The absolute path of a local plugin source, when it stays inside the
    marketplace dir. (path, notes)

    A relative source must pass the relative-path check and resolve inside the
    dir; an absolute one must resolve inside it too. A symlink that points out
    of the dir resolves out of it and is refused. A marketplace without a dir
    (a ``url`` marketplace) cannot resolve a local source at all.
    """
    if base is None:
        return None, [RELATIVE_SOURCE_NOTE]
    text = raw.strip()
    if not text:
        return None, [_escape_note(name)]
    root = _resolve_path(base)
    candidate = Path(text)
    if candidate.is_absolute():
        target = _resolve_path(candidate)
    else:
        try:
            rel = check_rel_path(text.removeprefix("./"))
        except UnsafePathError:
            return None, [_escape_note(name)]
        target = _resolve_path(base / rel)
    if target is None or root is None or not target.is_relative_to(root):
        return None, [_escape_note(name)]
    return target, []


def _header_text(value: str, limit: int) -> str:
    """A header value: no control character (a CRLF would inject a header)."""
    return _HEADER_CONTROL.sub("", value)[:limit]


def _entry_headers(src: dict, entry: dict) -> tuple[tuple[str, str], ...]:
    """The entry's HTTP headers (decision 14).

    Read from the source object, falling back to the entry top level: the
    source's own header wins, the entry's fills the gaps.
    """
    merged: dict[str, str] = {}
    for source in (entry.get("headers"), src.get("headers")):
        if not isinstance(source, dict):
            continue
        for key, value in list(source.items())[:MAX_HEADERS]:
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            name = _header_text(key, MAX_HEADER_KEY_CHARS)
            if not name:
                continue
            merged[name] = _header_text(value, MAX_HEADER_VALUE_CHARS)
    return tuple(merged.items())


def _entry_headers_helper(src: dict, entry: dict) -> str:
    """The entry's headers helper (decision 14).

    Read from the source object, falling back to the entry top level.
    """
    for source in (src.get("headersHelper"), entry.get("headersHelper")):
        if isinstance(source, str) and source.strip():
            return source
    return ""


def _entry_text(value: object) -> str | None:
    """A marketplace string field, when it is one."""
    return value if isinstance(value, str) and value.strip() else None


def _dict_source_spec(
    src: dict, entry: dict, name: str, base: Path | None
) -> tuple[SourceSpec | None, list[str]]:
    """The source of an entry that names a CC source kind."""
    kind = str(src.get("source", "")).strip().lower()
    headers = _entry_headers(src, entry)
    helper = _entry_headers_helper(src, entry)
    ref = _entry_text(src.get("ref"))
    sha = _entry_text(src.get("sha"))

    def unsupported() -> tuple[SourceSpec | None, list[str]]:
        return None, [_unsupported_note(name)]

    if kind in ("", "local"):
        raw = _entry_text(src.get("path"))
        if raw is None:
            return unsupported()
        local_path, notes = _contained_local(base, raw, name)
        if local_path is None:
            return None, notes
        return SourceSpec("local", path=str(local_path), headers=headers, headers_helper=helper), []
    if kind == "github":
        repo = _entry_text(src.get("repo"))
        if repo is None:
            return unsupported()
        try:
            github_url = fetchers.github_clone_url(repo)
        except Exception:  # noqa: BLE001 - an invalid repo is a skipped entry
            return unsupported()
        return SourceSpec("git", url=github_url, ref=ref, sha=sha,
                          headers=headers, headers_helper=helper), []
    if kind in ("url", "git", "git-subdir"):
        git_url, notes = _dict_git_url(src, name)
        if git_url is None:
            return None, notes
        if kind != "git-subdir":
            return SourceSpec("git", url=git_url, ref=ref, sha=sha,
                              headers=headers, headers_helper=helper), []
        sub_path = _entry_text(src.get("path"))
        if sub_path is None:
            return unsupported()
        return SourceSpec("git-subdir", url=git_url, path=sub_path, ref=ref, sha=sha,
                          headers=headers, headers_helper=helper), []
    if kind == "npm":
        package = _entry_text(src.get("package"))
        if package is None:
            return unsupported()
        return SourceSpec("npm", package=package,
                          version=_entry_text(src.get("version")),
                          registry=_entry_text(src.get("registry")),
                          headers=headers, headers_helper=helper), []
    if kind == "archive":
        archive_url = _entry_text(src.get("url"))
        if archive_url is None:
            return unsupported()
        return SourceSpec("archive", url=archive_url, sha256=_entry_text(src.get("sha256")),
                          headers=headers, headers_helper=helper), []
    if kind == "command":
        command = src.get("command")
        if isinstance(command, str):
            if not command.strip():
                return unsupported()
            value: str | tuple[str, ...] = command
        elif isinstance(command, (list, tuple)):
            parts = [part for part in command if isinstance(part, str)]
            if len(parts) != len(command) or not parts:
                return unsupported()
            value = tuple(parts)
        else:
            return unsupported()
        return SourceSpec("command", command=value, headers=headers, headers_helper=helper), []
    return unsupported()


_REMOTE_GIT_SCHEMES = frozenset({"https", "ssh"})  # a plaintext transport lets the network swap the plugin before the consent hash
_SCHEME_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+:")


def _remote_git_url(text: str) -> str | None:
    """``text`` when it is a real remote git url (``https``/``ssh``
    or ``git@host:path``) the fetcher accepts; None for a path, ``file:`` or
    anything else. A marketplace entry never reaches a local repo through this."""
    url = text.strip()
    if url.startswith("git@") and ":" in url:
        ok = True
    else:
        try:
            ok = "://" in url and urlparse(url).scheme.lower() in _REMOTE_GIT_SCHEMES
        except ValueError:
            ok = False
    if not ok:
        return None
    try:
        return fetchers.validate_git_url(url)
    except fetchers.FetchError:
        return None


def _dict_git_url(src: dict, name: str) -> tuple[str | None, list[str]]:
    """The remote git url of a ``url``/``git``/``git-subdir`` source (or its
    GitHub ``repo``). (url, notes): a local path or ``file:`` url is refused."""
    raw = _entry_text(src.get("url"))
    if raw is None:
        repo = _entry_text(src.get("repo"))
        if repo is None:
            return None, [_unsupported_note(name)]
        try:
            return fetchers.github_clone_url(repo), []
        except Exception:  # noqa: BLE001 - an invalid repo is a skipped entry
            return None, [_unsupported_note(name)]
    url = _remote_git_url(raw)
    return (url, []) if url is not None else (None, [_escape_note(name)])


def _entry_spec(
    entry: dict, base: Path | None, market_ref: str | None
) -> tuple[SourceSpec | None, list[str]]:
    """The source of one marketplace entry (D60: every CC source kind).

    Returns ``(spec, notes)``. A None spec means the entry is skipped and the
    notes say why. Never raises: a hostile entry is a note, not an exception.
    """
    name = _bounded_text(entry.get("name"), MAX_METADATA_KEY_CHARS)
    src = entry.get("source")
    if isinstance(src, str):
        text = src.strip()
        if text in ("", ".", "./", "local"):
            if base is None:
                return None, [RELATIVE_SOURCE_NOTE]
            return SourceSpec("local", path=str(base)), []
        url = _remote_git_url(text)
        if url is not None:
            return SourceSpec("git", url=url, ref=market_ref), []
        if _SCHEME_PREFIX.match(text) or text.startswith("git@"):
            return None, [_escape_note(name)]  # file:, ext::, any other scheme: not a path
        path, notes = _contained_local(base, text, name)
        if path is None:
            return None, notes
        return SourceSpec("local", path=str(path)), []
    if isinstance(src, dict):
        return _dict_source_spec(src, entry, name, base)
    return None, [_unsupported_note(name)]


def _market_listings(nm: str) -> tuple[Marketplace | None, list[PluginListing]]:
    """The parsed marketplace and the listings its entries resolve to."""
    mkt = parse_marketplace(nm)
    if mkt is None:
        return None, []
    base = _market_base(nm)
    record = load_marketplaces().get(nm)
    raw_ref = record.get("ref") if isinstance(record, dict) else None
    market_ref = raw_ref if isinstance(raw_ref, str) and raw_ref else None
    out: list[PluginListing] = []
    for e in mkt.index:
        name = _bounded_text(e.get("name"), MAX_METADATA_KEY_CHARS)
        if segment_error(name):
            # the entry name becomes the install id part (Task 2's rule: one safe
            # install segment), so a name that could not be installed is skipped
            note = f'plugin "{printable_ascii(name)}" is not a safe install name'
            logger.info("marketplace {}: {}", printable_ascii(nm), note)
            continue
        spec, notes = _entry_spec(e, base, market_ref)
        if spec is None:
            for note in notes:
                logger.info("marketplace {}: {}", printable_ascii(nm), note)
            continue
        entry = dict(e)
        if source_resolves_to_root(e.get("source"), base):
            # every spelling of the marketplace root is the root ("./", "local",
            # "./.", the object form): the entry is stored with the canonical
            # spelling, so the rule that reads it (and the tree it is installed
            # into) cannot be bypassed by another spelling of the same path.
            entry["source"] = ROOT_SOURCE
        out.append(PluginListing(
            marketplace=nm, name=name,
            description=_bounded_text(e.get("description"), MAX_DESCRIPTION_CHARS),
            source=spec.display(), ref=spec.ref,
            spec=spec, entry=entry, notes=notes,
        ))
    return mkt, out


def list_plugins(name: str | None = None) -> list[PluginListing]:
    """Every plugin offered by a marketplace (or all registered marketplaces),
    with install sources resolved. A marketplace that fails to fetch/parse is
    skipped, and an entry whose source cannot be resolved is skipped with a
    note."""
    names = [name] if name is not None else list(load_marketplaces())
    out: list[PluginListing] = []
    for nm in names:
        _mkt, listings = _market_listings(nm)
        out.extend(listings)
    return out


def search(query: str) -> list[PluginListing]:
    """Case-insensitive substring match over listing name + description."""
    q = query.lower().strip()
    return [
        l for l in list_plugins()
        if q in l.name.lower() or q in l.description.lower()
    ]


def resolve_rename(mkt: Marketplace, name: str) -> str | None:
    """The name a plugin has after the marketplace's ``renames`` (itself when it
    was never renamed); None when the chain ends in a removal. At most ten hops,
    a cycle stops it, so a hostile marketplace can never loop (D60)."""
    seen = {name}
    for _hop in range(MAX_RENAME_HOPS):
        if name not in mkt.renames:
            break
        target = mkt.renames[name]
        if target is None:
            return None
        if target in seen:
            break
        seen.add(target)
        name = target
    return name


def find_listing(market: str, plugin: str) -> tuple[PluginListing | None, list[str]]:
    """The listing of a plugin in a marketplace, following the ``renames``.

    The chain is followed at most ten hops and a cycle stops it, so a hostile
    marketplace can never loop (D60). A renamed plugin reports one notice (the
    first name to the last); a removed one (``null``) reports the removal and
    resolves to nothing. Never raises.
    """
    mkt, listings = _market_listings(market)
    if mkt is None:
        return None, []
    name = resolve_rename(mkt, plugin)
    if name is None:
        return None, [f'Plugin "{printable_ascii(plugin)}" was removed from '
                      f'marketplace "{printable_ascii(market)}"']
    listing = {l.name: l for l in listings}.get(name)
    if listing is None:
        return None, []
    if name != plugin:
        return listing, [f'Plugin "{printable_ascii(plugin)}" was renamed to '
                         f'"{printable_ascii(name)}" in marketplace "{printable_ascii(market)}"']
    return listing, []


def resolve_listing(spec: str) -> PluginListing | None:
    """The listing an install id points at (D14: ``plugin@market`` / ``market:plugin``).

    None when the spec is not an install id of a registered marketplace, or when
    the marketplace does not offer that plugin (a removed one included).
    """
    parsed = parse_install_spec(spec)
    if parsed is None:
        return None
    market, plugin = parsed
    listing, _notes = find_listing(market, plugin)
    return listing


def resolve(spec: str) -> tuple[str, str | None] | None:
    """Resolve an install id (``plugin@market`` / ``market:plugin``, D14) to
    ``(source, ref)`` for the installer. None when the spec isn't an install id for a
    REGISTERED marketplace with that plugin — so the installer can safely fall back
    to treating the arg as a raw git url / path (a Windows ``C:\\...`` path never
    matches)."""
    listing = resolve_listing(spec)
    if listing is None:
        return None
    return (listing.source, listing.ref)
