"""F28 — the per-workspace threads index (``<DATA_DIR>/threads.json``).

Metadata only (user, agent, title, timestamps) — checkpoints remain the source
of truth for content. Written at turn completion; backfilled once from an
existing checkpoint DB so pre-F28 installs see their old threads."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from ziro.state.fileio import atomic_write_json, file_lock, load_json, monotonic_now

_TITLE_MAX = 60
# {user}_{agent}_{8 hex} — user/agent may themselves contain '_', so backfill
# matches the agent segment against the KNOWN agent ids instead of guessing.
_SUFFIX_RE = re.compile(r"^(?P<base>.+)_(?P<hex>[0-9a-f]{8})$")

_TURN_MARKER_KEY = "turn_marker"


@dataclass(frozen=True)
class TurnMarker:
    """A turn that is still open (f45 4.5): written when it starts, cleared however it ends.

    ``pid``/``create_time`` are the OWNER's identity, so a marker left behind by a
    crashed process reads as cut off only when that process is gone; a turn the user
    stopped, that errored or hit the step limit has no marker left at all."""

    turn_id: str
    pid: int
    create_time: float | None  # None: the owner's start time was unreadable, so a live pid counts as the owner


def index_path() -> Path:
    from ziro.core.paths import resolve_workspace_data_dir

    return resolve_workspace_data_dir() / "threads.json"


def load_index() -> dict[str, dict]:
    return _vetted(load_json(index_path()))[0]


# What an index entry may switch on: a mode that runs without asking, a plugin, the model.
_POWERS = ("mode", "plugins", "provider", "model")


def _seal_path() -> Path:
    from ziro.core.paths import resolve_project_dir

    return resolve_project_dir() / "threads.sha256"


def _digest(idx: dict[str, dict]) -> str:
    return hashlib.sha256(json.dumps(idx, sort_keys=True).encode()).hexdigest()


def _vetted(idx: dict[str, dict]) -> tuple[dict[str, dict], bool]:
    """``(idx, known)``: whether ziro wrote this index. One that came with an untrusted project loses
    its ``_POWERS``, so opening a thread the repo shipped cannot start in auto mode."""
    if not any(isinstance(e, dict) and any(k in e for k in _POWERS) for e in idx.values()):
        return idx, True
    from ziro.core.agent_profiles import _untrusted_project_ziro

    try:
        if _digest(idx) in _seal_path().read_text(encoding="utf-8").split():
            return idx, True
    except (OSError, ValueError):
        pass
    if _untrusted_project_ziro() is None:
        return idx, True
    return {t: {k: v for k, v in e.items() if k not in _POWERS} if isinstance(e, dict) else e
            for t, e in idx.items()}, False


def _seal(*indexes: dict[str, dict]) -> None:
    """Remember, in the user's own folder, the indexes ziro wrote."""
    from ziro.state.fileio import atomic_write_text

    path = _seal_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, " ".join(_digest(i) for i in indexes))
    except OSError:  # the choices then hold in a trusted project only
        logger.debug("the thread index seal could not be written")


@contextlib.contextmanager
def _edit() -> Iterator[dict[str, dict]]:
    """Read, change and atomically write the index under a cross-process lock: a fork and a delete in
    two processes must not drop each other's entry (#223)."""
    path = index_path()
    with file_lock(path):
        raw = load_json(path)
        idx, known = _vetted(raw)
        before = [copy.deepcopy(idx)] if known else []
        yield idx
        _seal(*before, idx)  # first, with the old one: a reader sees a known index before and after the write
        atomic_write_json(path, idx)


def _minimal_entry() -> dict:
    """A flavour-aware placeholder entry: a pre-turn write must not read as legacy data."""
    return {
        "user": "", "agent": "", "title": "", "created_at": monotonic_now(),
        "last_at": monotonic_now(), "title_source": "fallback", "flavour": None,
    }


def _marker_value(marker: TurnMarker) -> dict[str, object]:
    return {"turn_id": marker.turn_id, "pid": marker.pid, "create_time": marker.create_time}


def _as_marker(raw: object) -> TurnMarker | None:
    """A stored marker, or None when it is missing/corrupt (a hand-edited index is tolerated)."""
    if not isinstance(raw, dict):
        return None
    turn_id = raw.get("turn_id")
    pid = raw.get("pid")
    create_time = raw.get("create_time")
    if not isinstance(turn_id, str) or not turn_id:
        return None
    if not isinstance(pid, int) or isinstance(pid, bool):
        return None
    if create_time is not None and (not isinstance(create_time, (int, float)) or isinstance(create_time, bool)):
        return None
    return TurnMarker(turn_id=turn_id, pid=pid, create_time=None if create_time is None else float(create_time))


def open_turn(thread_id: str, marker: TurnMarker) -> None:
    """Record the turn starting on ``thread_id`` (creates the entry for a new thread).
    Namespaced ids (subagent/job threads) are never indexed: a job's ``RUNNING`` status is its marker."""
    if "::" in thread_id:
        return
    with _edit() as idx:
        idx.setdefault(thread_id, _minimal_entry())[_TURN_MARKER_KEY] = _marker_value(marker)


def close_turn(thread_id: str, turn_id: str) -> bool:
    """Clear the marker of exactly ``turn_id`` (a later turn's marker stays). True when cleared."""
    with _edit() as idx:
        entry = idx.get(thread_id)
        if not isinstance(entry, dict):
            return False
        marker = _as_marker(entry.get(_TURN_MARKER_KEY))
        if marker is None or marker.turn_id != turn_id:
            return False
        del entry[_TURN_MARKER_KEY]
        return True


def turn_marker(thread_id: str) -> TurnMarker | None:
    """The turn still marked open on ``thread_id``, or None (never marked, or closed)."""
    entry = load_index().get(thread_id)
    return _as_marker(entry.get(_TURN_MARKER_KEY)) if isinstance(entry, dict) else None


def take_over(thread_id: str, old_turn_id: str, new: TurnMarker) -> bool:
    """Compare-and-swap the open turn: install ``new`` only while the marker is still
    ``old_turn_id``'s. Runs inside ``_edit()``'s cross-process file lock, so of two
    processes offering to continue the same cut-off turn exactly one wins (f45 4.5)."""
    with _edit() as idx:
        entry = idx.get(thread_id)
        if not isinstance(entry, dict):
            return False
        marker = _as_marker(entry.get(_TURN_MARKER_KEY))
        if marker is None or marker.turn_id != old_turn_id:
            return False
        entry[_TURN_MARKER_KEY] = _marker_value(new)
        return True


def fork_root(thread_id: str) -> str:
    """The first thread of a forked_from chain (F44); the id itself before F44 or when unforked."""
    idx, cur, seen = load_index(), thread_id, {thread_id}
    while True:
        entry = idx.get(cur)
        origin = entry.get("forked_from") if isinstance(entry, dict) else None
        parent = origin.get("thread") if isinstance(origin, dict) else None
        if not isinstance(parent, str) or not parent or parent in seen:
            return cur
        seen.add(parent)
        cur = parent


def threads_for(user_id: str, flavour: str | None = None) -> list[tuple[str, dict]]:
    """This user's threads, most recent activity first.

    ``flavour`` (flavour-core, Phase C), when given, filters down to that
    flavour's threads only — ``None`` (the default) returns every thread for
    the user, unchanged from before this parameter existed."""
    idx = load_index()
    rows = [
        (tid, e) for tid, e in idx.items()
        if isinstance(e, dict) and e.get("user") == user_id
        and (flavour is None or e.get("flavour") == flavour)
    ]
    rows.sort(key=lambda r: r[1].get("last_at", ""), reverse=True)
    return rows


def title_from_content(content: object) -> str:
    """First-message text → a ≤60-char, whitespace-collapsed title.

    Accepts a raw content value (str / multimodal block-list) OR a message-like object.
    A plugin-command message (carrying a ``ziro_plugin_command`` tag in
    ``additional_kwargs``) titles as ``▶ <command>`` — otherwise its huge
    note+template body would become the title (ugly, and its ``[...]`` brackets used
    to crash the footer). Any other message-like object is unwrapped to its
    ``.content``."""
    kwargs = getattr(content, "additional_kwargs", None)
    if isinstance(kwargs, dict):
        pname = kwargs.get("ziro_plugin_command")
        if pname:
            return f"▶ {pname}"[:_TITLE_MAX]
        content = getattr(content, "content", content)
    if isinstance(content, list):
        text = " ".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    else:
        text = str(content or "")
    return " ".join(text.split())[:_TITLE_MAX]


def record_turn(
    thread_id: str, user_id: str, agent_id: str, content: object,
    flavour: str | None = None,
) -> None:
    """Upsert at turn completion: ``created_at``/``title`` once, ``last_at``
    every turn. Namespaced ids (subagent/job threads) are never indexed.

    ``flavour`` (flavour-core, Phase C) is written every call (even ``None``) —
    an explicit key distinguishes a thread recorded by this code (flavour-aware,
    even if unscoped) from a genuinely pre-flavour-core entry that never had the
    key at all (see ``_migrate_legacy_index``)."""
    if "::" in thread_id:
        return
    with _edit() as idx:
        entry = idx.setdefault(thread_id, {
            "user": user_id, "agent": agent_id, "title": "", "created_at": monotonic_now(),
            "title_source": "fallback",
        })
        if not entry.get("title"):
            entry["title"] = title_from_content(content)
            entry["title_source"] = "fallback"
        entry["user"], entry["agent"] = user_id, agent_id
        entry["flavour"] = flavour
        entry["last_at"] = monotonic_now()


def set_thread_llm(thread_id: str, provider: str | None, model: str | None) -> None:
    """Persist a thread's explicit ``(provider, model)`` choice (coupling). Written
    only on a live provider/model switch. Creates a minimal, flavour-aware entry
    when the switch happens before the thread's first turn (``record_turn`` fills
    user/agent/title later); ``"flavour": None`` keeps the pre-turn entry from
    being mistaken for pre-flavour-core legacy data. Namespaced ids are never
    indexed. Best-effort atomic write; never raises."""
    if "::" in thread_id:
        return
    with _edit() as idx:
        entry = idx.setdefault(thread_id, _minimal_entry())
        entry["provider"] = provider
        entry["model"] = model


def fork_entry(
    source: str, target: str, *, title: str | None, message_id: str, lineage: list[list[str]] | None = None,
    require_source: bool = False,
) -> None:
    """Index a session fork (F44): ``target`` copies ``source``'s entry (user, flavour,
    provider/model, mode, plugin overrides) and records ``forked_from``. ``root`` is
    stored, not walked later, so media cleanup still sees it once a middle fork is
    deleted. ``title_source="fork"`` keeps auto-titling off the fork title. ``lineage``
    (see ``fork_lineage``) is stored when given."""
    if "::" in target:
        return
    with _edit() as idx:
        src = idx.get(source)
        if isinstance(src, dict):
            entry = copy.deepcopy(src)
        elif require_source:  # deleted since the fork began: its media may be gone already (#234)
            raise KeyError(source)
        else:
            entry = {"user": "", "agent": "", "title": "", "flavour": None}
        origin = entry.get("forked_from")
        root = origin.get("root") if isinstance(origin, dict) else None
        chain = origin.get("ancestors") if isinstance(origin, dict) else None
        entry.pop(_TURN_MARKER_KEY, None)  # a fork never inherits a turn in flight (f45 4.5)
        entry["title"] = title or f"{entry.get('title') or source} (fork)"
        entry["title_source"] = "fork"
        entry["created_at"] = entry["last_at"] = monotonic_now()
        entry["forked_from"] = {
            "thread": source, "message_id": message_id,
            "root": root if isinstance(root, str) and root else fork_root(source),
            # every thread up the chain: their media is the fork's too, even once a middle fork is deleted
            "ancestors": [*(t for t in chain if isinstance(t, str)), source] if isinstance(chain, list) else [source],
            **({"lineage": lineage} if lineage is not None else {}),
        }
        idx[target] = entry


def forked_from(thread_id: str) -> str | None:
    """The thread ``thread_id`` was forked from, or ``None``."""
    entry = load_index().get(thread_id)
    origin = entry.get("forked_from") if isinstance(entry, dict) else None
    parent = origin.get("thread") if isinstance(origin, dict) else None
    return parent if isinstance(parent, str) and parent else None


def fork_ancestors(thread_id: str) -> list[str]:
    """Every thread ``thread_id`` was forked from, nearest first, read from its own stored
    ``ancestors`` so a deleted middle fork does not cut the chain. ``[]`` when not a fork."""
    entry = load_index().get(thread_id)
    origin = entry.get("forked_from") if isinstance(entry, dict) else None
    if not isinstance(origin, dict):
        return []
    chain = origin.get("ancestors")
    # an entry written before ``ancestors`` was stored names only its parent and root
    named = chain if isinstance(chain, list) else [origin.get("root"), origin.get("thread")]
    return list(dict.fromkeys(t for t in reversed(named) if isinstance(t, str) and t))


def fork_lineage(thread_id: str) -> list[tuple[str, str]] | None:
    """Which thread saved each of a fork's inherited replies (#223): ``(thread, reply)`` pairs, nearest
    first; each thread saved the replies from the next pair's reply up to its own, and the fork saved
    the first pair's reply onwards. ``[]`` when not a fork, ``None`` for a fork indexed before this."""
    entry = load_index().get(thread_id)
    origin = entry.get("forked_from") if isinstance(entry, dict) else None
    if not isinstance(origin, dict):
        return []
    chain = origin.get("lineage")
    if not isinstance(chain, list) or not all(
        isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) for x in p) for p in chain
    ):
        return None
    return [(t, m) for t, m in chain]


def fork_sources() -> set[str]:
    """Every thread an indexed fork descends from (parent, root or any ancestor): its media is shared."""
    out: set[str] = set()
    for entry in load_index().values():
        origin = entry.get("forked_from") if isinstance(entry, dict) else None
        if not isinstance(origin, dict):
            continue
        chain = origin.get("ancestors")
        named = [origin.get("thread"), origin.get("root"), *(chain if isinstance(chain, list) else [])]
        out.update(t for t in named if isinstance(t, str))
    return out


def is_fork_source(thread_id: str) -> bool:
    """Whether any indexed fork descends from ``thread_id`` (its media is shared)."""
    return thread_id in fork_sources()


def thread_llm(thread_id: str) -> tuple[str | None, str | None]:
    """A thread's stored ``(provider, model)`` choice, or ``(None, None)`` when
    unset/legacy (follow the agent/global defaults)."""
    entry = load_index().get(thread_id)
    if not isinstance(entry, dict):
        return (None, None)
    return (entry.get("provider"), entry.get("model"))


def set_thread_mode(thread_id: str, mode: str) -> None:
    """Persist a thread's live execution-mode choice (Shift+Tab / ``/mode``).
    Creates a minimal, flavour-aware entry when the switch precedes the thread's
    first turn (mirrors ``set_thread_llm``). Namespaced ids are never indexed.
    Best-effort atomic write; never raises."""
    if "::" in thread_id:
        return
    with _edit() as idx:
        entry = idx.setdefault(thread_id, _minimal_entry())
        entry["mode"] = mode


def thread_mode(thread_id: str, default: str = "normal") -> str:
    """A thread's stored execution-mode name, or ``default`` (the agent's start mode) when unset/legacy."""
    entry = load_index().get(thread_id)
    return entry.get("mode", default) if isinstance(entry, dict) else default


def set_thread_plugin(thread_id: str, plugin_id: str, active: bool) -> None:
    """Persist ONE per-thread plugin activation override (thread-scoped plugins).
    Only the plugins a thread explicitly toggled are stored; unset plugins fall
    through to the global default at resolve time. Creates a minimal, flavour-aware
    entry when the toggle precedes the thread's first turn (mirrors set_thread_llm).
    Namespaced ids are never indexed. Best-effort atomic write; never raises."""
    if "::" in thread_id:
        return
    with _edit() as idx:
        entry = idx.setdefault(thread_id, _minimal_entry())
        plugins = entry.setdefault("plugins", {})
        if not isinstance(plugins, dict):
            plugins = {}
            entry["plugins"] = plugins
        plugins[plugin_id] = bool(active)


def thread_plugin_overrides(thread_id: str) -> dict[str, bool]:
    """A thread's explicit ``{plugin_id: active}`` overrides, or ``{}`` when unset/
    legacy. The resolver merges these onto the global default."""
    entry = load_index().get(thread_id)
    if not isinstance(entry, dict):
        return {}
    plugins = entry.get("plugins")
    if not isinstance(plugins, dict):
        return {}
    return {str(k): bool(v) for k, v in plugins.items()}


def set_title(thread_id: str, title: str, *, source: str = "llm") -> bool:
    """Upgrade a fallback title (LLM-generated names, spec §6). Never overwrites
    an existing "llm" title; empty/unknown → no write. Returns True if applied."""
    clean = " ".join(title.split()).strip("'\"").strip()[:_TITLE_MAX]
    if not clean:
        return False
    with _edit() as idx:
        entry = idx.get(thread_id)
        if not isinstance(entry, dict) or entry.get("title_source") == "llm":
            return False
        entry["title"] = clean
        entry["title_source"] = source
        return True


def delete_entry(thread_id: str) -> bool:
    """Drop ``thread_id`` from the index (atomic write). Returns whether it
    existed. Config-free, no new imports — never raises."""
    with _edit() as idx:
        existed = thread_id in idx
        idx.pop(thread_id, None)
        return existed


def _parse_thread_id(thread_id: str, agent_ids: list[str]) -> tuple[str, str] | None:
    """``{user}_{agent}_{hex8}`` → (user, agent), matching agent against the
    known ids (longest first — both segments may contain '_')."""
    m = _SUFFIX_RE.match(thread_id)
    if not m:
        return None
    base = m.group("base")
    for aid in sorted(agent_ids, key=len, reverse=True):
        if base.endswith("_" + aid):
            user = base[: -(len(aid) + 1)]
            if user:
                return user, aid
    return None


def _migrate_legacy_index() -> None:
    """Flavour-core fresh start (Phase C): a pre-flavour-core ``threads.json``
    (any entry that literally lacks a ``flavour`` key — never written by this
    version's ``record_turn``/backfill) is renamed to
    ``threads.json.pre-flavour.bak`` — an atomic rename, never a delete — so
    the flavour-scoped index starts clean instead of silently mixing in
    unscoped legacy threads. A one-time stderr notice explains it.

    Idempotent: once the ``.bak`` exists, later calls return immediately
    without inspecting entries again — so a still-flavour-less thread created
    AFTER the migration (e.g. ``flavour=None``, which explicitly sets the key)
    is never mistaken for legacy data and re-migrated."""
    path = index_path()
    if not path.is_file():
        return
    bak = path.with_suffix(".json.pre-flavour.bak")
    if bak.exists():
        return
    idx = load_json(path)
    if not any(isinstance(e, dict) and "flavour" not in e for e in idx.values()):
        return  # every entry is already flavour-core-aware — nothing legacy here
    os.replace(path, bak)
    print(
        f"[ziro] found a pre-flavour thread index, archived it to {bak.name}; "
        "starting a fresh, flavour-scoped index.",
        file=sys.stderr,
    )


def backfill_if_missing() -> None:
    """One-time: no ``threads.json`` yet but a checkpoint DB exists → seed
    untitled entries from its distinct thread ids. Best-effort on both
    backends; any failure leaves the index absent (index-forward from there).

    Runs the legacy-index fresh-start migration FIRST, so a pre-flavour-core
    index is archived (never silently mixed into the flavour-scoped world)
    even when there is no checkpoint DB to reseed from."""
    _migrate_legacy_index()
    if index_path().is_file():
        return
    thread_ids: list[str] = []
    from ziro.core.paths import resolve_workspace_data_dir

    db = resolve_workspace_data_dir() / "checkpoints.db"
    if db.is_file():
        try:
            con = sqlite3.connect(db)
            try:
                thread_ids = [r[0] for r in con.execute(
                    "SELECT DISTINCT thread_id FROM checkpoints"
                )]
            finally:
                con.close()
        except sqlite3.Error:
            return
    elif os.getenv("DATABASE_URL"):
        try:  # prod: best-effort, never fatal, no hard psycopg dependency here
            import psycopg

            with psycopg.connect(os.environ["DATABASE_URL"]) as pg_con:
                thread_ids = [r[0] for r in pg_con.execute(
                    "SELECT DISTINCT thread_id FROM checkpoints"
                )]
        except Exception:  # noqa: BLE001
            return
    if not thread_ids:
        return
    try:  # never raise: a failure here leaves the index absent (index-forward)
        from ziro.core.agent_profiles import all_agent_profiles

        agent_ids = [p.agent_id for p in all_agent_profiles()]
        idx: dict[str, dict] = {}
        stamp = monotonic_now()
        for tid in thread_ids:
            if "::" in tid:
                continue
            parsed = _parse_thread_id(tid, agent_ids)
            if parsed is None:
                continue
            user, agent = parsed
            idx[tid] = {"user": user, "agent": agent, "title": "",
                        "created_at": stamp, "last_at": stamp,
                        "title_source": "fallback", "flavour": None}
        with file_lock(index_path()):
            if not index_path().is_file():  # another process indexed a turn meanwhile: keep it
                atomic_write_json(index_path(), idx)
    except Exception:  # noqa: BLE001
        return
