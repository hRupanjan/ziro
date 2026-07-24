"""File-backed durable registry for background shells.

One JSON meta file per handle (``<scratch>/bg/<handle>.meta.json``), co-located
with that shell's ``.out``/``.err`` output files. Deliberately NOT the LangGraph
``BaseStore``: a background shell's PID is **host-local**, so a Postgres-shared
store would surface another host's unusable PIDs. A file registry beside the
output files is host-local by construction, needs no store injection, and
recovery is a directory glob. One file per handle ⇒ no concurrent-write race
between detached exit callbacks. See
docs/superpowers/specs/2026-07-24-durable-background-shells-design.md.
"""

from __future__ import annotations

import json
from pathlib import Path

_SUFFIX = ".meta.json"


def write_record(bg_dir: Path | str, record: dict) -> None:
    """Atomically write ``<handle>.meta.json`` (temp + rename). Never raises."""
    try:
        d = Path(bg_dir)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{record['handle']}{_SUFFIX}"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record), encoding="utf-8")
        tmp.replace(path)
    except Exception:  # noqa: BLE001 — a persistence miss must never break a turn
        pass


def read_records(bg_dir: Path | str) -> list[dict]:
    """Every readable meta record under ``bg_dir`` (a malformed file is skipped)."""
    d = Path(bg_dir)
    out: list[dict] = []
    if not d.exists():
        return out
    for p in d.glob(f"*{_SUFFIX}"):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001 — one bad file must not sink recovery
            continue
    return out


def delete_record(bg_dir: Path | str, handle: str) -> None:
    """Drop a handle's meta file. No-op if absent. Never raises."""
    try:
        (Path(bg_dir) / f"{handle}{_SUFFIX}").unlink()
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001
        pass
