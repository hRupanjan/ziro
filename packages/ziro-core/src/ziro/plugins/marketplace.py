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

Registry: ``<USER_ROOT>/marketplaces.json`` = ``{name: {source, ref}}``. Fetched
marketplaces are cached under ``<USER_ROOT>/plugins/.marketplaces/<name>`` (git
clone / local copy; ``refresh`` re-fetches). All parsing is tolerant and every
failure is non-fatal (report/skip) — a bad marketplace never raises to a caller.

Import-light (stdlib + git subprocess + the canonical model). Reuses the
installer's fetch primitive; no graph/torch.
"""

from __future__ import annotations

import json
import math
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ziro.plugins.installer import _fetch, _looks_git, _rmtree, segment_error
from ziro.plugins.models import Marketplace, PluginSource
from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from ziro.spec import PluginConfig

_MARKETS_FILE = "marketplaces.json"
_MARKETPLACE_JSON_LOCATIONS = (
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


@dataclass
class PluginListing:
    """One plugin offered by a marketplace, with its install source resolved to a
    concrete git url or local path (what the installer fetches)."""
    marketplace: str
    name: str
    description: str
    source: str
    ref: str | None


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


def load_marketplaces() -> dict[str, dict]:
    """The registered marketplaces, or ``{}`` when absent/malformed (never raises)."""
    try:
        data = json.loads(_markets_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_marketplaces(data: dict[str, dict]) -> None:
    path = _markets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def add_marketplace(name: str, source: str, ref: str | None = None) -> None:
    """Register (or update) a marketplace: ``name → {source, ref}``.

    Raises ``MarketplaceRefused`` for a reserved name (D102: the reserved list and
    the allowed GitHub org live in the bundled vendor policy) and for a name that is
    not one safe install segment (the name becomes a directory name).
    """
    _check_reserved(name, source)
    problem = segment_error(name)
    if problem:
        raise MarketplaceRefused(f'Marketplace name "{printable_ascii(name)}" {problem}')
    data = load_marketplaces()
    data[name] = {"source": source, "ref": ref}
    _save_marketplaces(data)


def _check_reserved(name: str, source: str) -> None:
    """D102: the reserved list and the allowed org come from the bundled vendor
    policy. A reserved name is only allowed for a source of the official org."""
    from ziro.plugins.vendor_policy import load_vendor_policy

    rules = load_vendor_policy().reserved_marketplace_names
    if rules.is_reserved(name) and not rules.source_allowed(source):
        raise MarketplaceRefused(
            f'Marketplace name "{printable_ascii(name)}" is reserved for official Anthropic marketplaces')


def remove_marketplace(name: str) -> bool:
    """Unregister a marketplace + drop its cache. False when it wasn't registered."""
    data = load_marketplaces()
    if data.pop(name, None) is None:
        return False
    _save_marketplaces(data)
    _rmtree(_market_cache(name), root=_cache_root())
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


def _exists_as_path(text: str) -> bool:
    """Does this text name an existing path? (guarded: never raises)"""
    try:
        return Path(text).exists()
    except (OSError, ValueError):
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
    from ziro.plugins.vendor_policy import load_vendor_policy

    rules = load_vendor_policy().reserved_plugin_names
    n = name.lower()
    if n in rules.error_exact:
        return True
    if any(n.startswith(prefix) for prefix in rules.error_prefixes):
        return True
    return "official" in n and any(word in n for word in rules.official_with)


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
        if not text or _is_a_url_or_drive(text) or _exists_as_path(text):
            return ""
        parts = _install_spec_parts(text)
        if parts is None:
            return ""
        market, plugin = parts
        shown = printable_ascii(text)
        for part in (market, plugin):
            problem = segment_error(part)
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


def _find_marketplace_json(base: Path) -> Path | None:
    for rel in _MARKETPLACE_JSON_LOCATIONS:
        p = base / rel
        if p.is_file():
            return p
    return None


def _ensure_fetched(name: str, *, force: bool = False) -> Path | None:
    """Fetch the marketplace into its cache dir (clone/copy) if absent (or ``force``).
    Returns the cache dir, or None on a fetch/registration failure."""
    entry = load_marketplaces().get(name)
    if not isinstance(entry, dict):
        return None
    if segment_error(name):
        # a hand-edited registry cannot point the cache outside the marketplace root
        logger.debug("marketplace name is not a safe install segment: skipped")
        return None
    dest = _market_cache(name)
    if dest.is_dir() and not force:
        return dest
    try:
        _rmtree(dest, root=_cache_root())
        dest.parent.mkdir(parents=True, exist_ok=True)
        _fetch(str(entry.get("source", "")), entry.get("ref"), dest)
    except Exception:  # noqa: BLE001 — git/network/missing path → skip this marketplace
        _rmtree(dest, root=_cache_root())
        return None
    return dest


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
    except ValueError:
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
    (``index`` = the raw plugin entries). None on any failure."""
    dest = _ensure_fetched(name, force=force)
    if dest is None:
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
        name=_bounded_text(data.get("name"), MAX_METADATA_KEY_CHARS) or name,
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
    """Force a re-fetch + re-parse of one marketplace."""
    return parse_marketplace(name, force=True)


def _resolve_entry_source(
    entry: dict, market_dir: Path, market_ref: str | None
) -> tuple[str, str | None] | None:
    """Resolve a marketplace plugin entry's ``source`` to a concrete install source
    (git url or absolute local path). None for an unrecognized shape."""
    src = entry.get("source")
    if isinstance(src, str):
        s = src.strip()
        if s in ("", ".", "./", "local"):
            return (str(market_dir), None)  # plugin tree is the marketplace root
        if _looks_git(s):
            return (s, market_ref)
        return (str((market_dir / s).resolve()), None)  # relative path in the repo
    if isinstance(src, dict):
        kind = str(src.get("source", "")).lower()
        if kind in ("local", "") and src.get("path"):
            return (str((market_dir / str(src["path"])).resolve()), None)
        if kind in ("github", "git"):
            repo = src.get("repo") or src.get("url") or src.get("path")
            if repo:
                url = str(repo) if _looks_git(str(repo)) else f"https://github.com/{repo}.git"
                return (url, src.get("ref") or market_ref)
    return None


def list_plugins(name: str | None = None) -> list[PluginListing]:
    """Every plugin offered by a marketplace (or all registered marketplaces),
    with install sources resolved. A marketplace that fails to fetch/parse is
    skipped."""
    names = [name] if name is not None else list(load_marketplaces())
    out: list[PluginListing] = []
    for nm in names:
        mkt = parse_marketplace(nm)
        if mkt is None:
            continue
        market_dir = _market_cache(nm)
        market_ref = (load_marketplaces().get(nm) or {}).get("ref")
        for e in mkt.index:
            resolved = _resolve_entry_source(e, market_dir, market_ref)
            if resolved is None:
                continue
            out.append(PluginListing(
                marketplace=nm, name=_bounded_text(e.get("name"), MAX_METADATA_KEY_CHARS),
                description=_bounded_text(e.get("description"), MAX_DESCRIPTION_CHARS),
                source=resolved[0], ref=resolved[1],
            ))
    return out


def search(query: str) -> list[PluginListing]:
    """Case-insensitive substring match over listing name + description."""
    q = query.lower().strip()
    return [
        l for l in list_plugins()
        if q in l.name.lower() or q in l.description.lower()
    ]


def resolve(spec: str) -> tuple[str, str | None] | None:
    """Resolve an install id (``plugin@market`` / ``market:plugin``, D14) to
    ``(source, ref)`` for the installer. None when the spec isn't an install id for a
    REGISTERED marketplace with that plugin — so the installer can safely fall back
    to treating the arg as a raw git url / path (a Windows ``C:\\...`` path never
    matches)."""
    parsed = parse_install_spec(spec)
    if parsed is None:
        return None
    market, plugin = parsed
    for listing in list_plugins(market):
        if listing.name == plugin:
            return (listing.source, listing.ref)
    return None
