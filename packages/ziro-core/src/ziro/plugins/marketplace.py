"""Marketplace client (Track J F35).

Register a Claude-Code marketplace (a git repo or local dir that carries a
``marketplace.json`` listing plugins), parse it, and search / list / resolve the
plugins it offers — the discovery surface the F34 installer resolves a
``<marketplace>:<plugin>`` spec against.

Registry: ``<USER_ROOT>/marketplaces.json`` = ``{name: {source, ref}}``. Fetched
marketplaces are cached under ``<USER_ROOT>/plugins/.marketplaces/<name>`` (git
clone / local copy; ``refresh`` re-fetches). All parsing is tolerant and every
failure is non-fatal (report/skip) — a bad marketplace never raises to a caller.

Import-light (stdlib + git subprocess + the canonical model). Reuses the
installer's fetch primitive; no graph/torch.
"""

from __future__ import annotations

import json
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ziro.plugins.installer import _fetch, _looks_git, _rmtree
from ziro.plugins.models import Marketplace, PluginSource

if TYPE_CHECKING:
    from ziro.spec import PluginConfig

_MARKETS_FILE = "marketplaces.json"
_MARKETPLACE_JSON_LOCATIONS = (
    ".claude-plugin/marketplace.json",
    ".agents/plugins/marketplace.json",
    "marketplace.json",
)


@dataclass
class PluginListing:
    """One plugin offered by a marketplace, with its install source resolved to a
    concrete git url or local path (what the installer fetches)."""
    marketplace: str
    name: str
    description: str
    source: str
    ref: str | None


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
    """Register (or update) a marketplace: ``name → {source, ref}``."""
    data = load_marketplaces()
    data[name] = {"source": source, "ref": ref}
    _save_marketplaces(data)


def remove_marketplace(name: str) -> bool:
    """Unregister a marketplace + drop its cache. False when it wasn't registered."""
    data = load_marketplaces()
    if data.pop(name, None) is None:
        return False
    _save_marketplaces(data)
    _rmtree(_market_cache(name))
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
                    f"already maps to {existing.get('source')!r} — skipping to avoid "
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
    dest = _market_cache(name)
    if dest.is_dir() and not force:
        return dest
    _rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        _fetch(str(entry.get("source", "")), entry.get("ref"), dest)
    except Exception:  # noqa: BLE001 — git/network/missing path → skip this marketplace
        _rmtree(dest)
        return None
    return dest


def parse_marketplace(name: str, *, force: bool = False) -> Marketplace | None:
    """Fetch + parse a marketplace's ``marketplace.json`` into the canonical model
    (``index`` = the raw plugin entries). None on any failure."""
    dest = _ensure_fetched(name, force=force)
    if dest is None:
        return None
    mj = _find_marketplace_json(dest)
    if mj is None:
        return None
    try:
        data = json.loads(mj.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    plugins = data.get("plugins")
    index = [e for e in plugins if isinstance(e, dict)] if isinstance(plugins, list) else []
    entry = load_marketplaces().get(name) or {}
    return Marketplace(
        name=str(data.get("name") or name),
        source=PluginSource(kind="local", locator=str(entry.get("source", "")),
                            ref=entry.get("ref")),
        index=index,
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
                marketplace=nm, name=str(e.get("name", "")),
                description=str(e.get("description", "")),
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
    """Resolve a ``<marketplace>:<plugin>`` spec to ``(source, ref)`` for the
    installer. None when ``spec`` isn't ``name:plugin`` for a REGISTERED marketplace
    with that plugin — so the installer can safely fall back to treating the arg as
    a raw git url / path (a Windows ``C:\\...`` path never matches)."""
    market, sep, plugin = spec.partition(":")
    if not sep or market not in load_marketplaces():
        return None
    for listing in list_plugins(market):
        if listing.name == plugin:
            return (listing.source, listing.ref)
    return None
