"""Tiny persisted UI preferences (currently just the chosen theme).

A single JSON file under the per-user data dir (~/.ziro); tolerant of a missing
or corrupt file so a bad write can never crash startup."""

from __future__ import annotations

import json
from typing import Any

from ziro.core.paths import resolve_user_data_dir

# UI prefs follow the user, not the project.
PREFS_PATH = resolve_user_data_dir() / "ui_prefs.json"


def load_prefs() -> dict[str, Any]:
    try:
        return json.loads(PREFS_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing / corrupt → empty
        return {}


def save_prefs(d: dict[str, Any]) -> None:
    PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
    PREFS_PATH.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def get_theme_pref() -> str | None:
    v = load_prefs().get("theme")
    return v if isinstance(v, str) else None


def set_theme_pref(name: str) -> None:
    d = load_prefs()
    d["theme"] = name
    save_prefs(d)


def get_show_thread_in_footer() -> bool:
    return bool(load_prefs().get("show_thread_in_footer", False))


def set_show_thread_in_footer(value: bool) -> None:
    d = load_prefs()
    d["show_thread_in_footer"] = bool(value)
    save_prefs(d)
