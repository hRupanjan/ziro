"""Tiny persisted UI preferences (the chosen theme, the output style, ...).

A single JSON file under the per-user data dir (~/.ziro); tolerant of a missing
or corrupt file so a bad write can never crash startup. Every write is atomic
(temp file + ``os.replace``) and every read-modify-write runs under the file
lock, so two terminals never lose a record or read a half-written file."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from loguru import logger

from ziro.core.paths import resolve_user_data_dir, workspace_key
from ziro.state.fileio import atomic_write_text, file_lock

# UI prefs follow the user, not the project.
PREFS_PATH = resolve_user_data_dir() / "ui_prefs.json"

# The per-workspace output style selection: {<workspace key>: <style id>}.
OUTPUT_STYLES_KEY = "output_styles"

# The providers whose "stored login wins over the exported key" notice was shown.
KEY_NOTICES_KEY = "key_override_notices"


def load_prefs() -> dict[str, Any]:
    try:
        data = json.loads(PREFS_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing / corrupt → empty
        return {}
    return data if isinstance(data, dict) else {}


def save_prefs(d: dict[str, Any]) -> None:
    PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(PREFS_PATH, json.dumps(d, ensure_ascii=False, indent=2))


def _update_prefs(change: Callable[[dict[str, Any]], bool | None]) -> bool:
    """Read-modify-write the prefs file under its lock, written atomically.

    ``change`` mutates the dict and returns False when there is nothing to
    write. A prefs file that cannot be written is not fatal: the caller gets
    False and a note in the log."""
    try:
        with file_lock(PREFS_PATH):
            data = load_prefs()
            if change(data) is False:
                return False
            save_prefs(data)
            return True
    except Exception as exc:  # noqa: BLE001 - a read-only data dir or a value
        # that cannot be serialized must not break a session
        logger.warning("the UI preferences could not be written: {}", exc)
        return False


def setup_pending() -> bool:
    """A first-run login is usable before the user finishes choosing a default pair."""
    return load_prefs().get("setup_pending") is True


def set_setup_pending(value: bool) -> None:
    _update_prefs(lambda d: d.__setitem__("setup_pending", value))


def get_theme_pref() -> str | None:
    v = load_prefs().get("theme")
    return v if isinstance(v, str) else None


def set_theme_pref(name: str) -> None:
    _update_prefs(lambda d: d.__setitem__("theme", name))


def get_show_thread_in_footer() -> bool:
    return bool(load_prefs().get("show_thread_in_footer", False))


def set_show_thread_in_footer(value: bool) -> None:
    _update_prefs(lambda d: d.__setitem__("show_thread_in_footer", bool(value)))


def key_notices_shown() -> set[str]:
    shown = load_prefs().get(KEY_NOTICES_KEY)
    return {label for label in shown if isinstance(label, str)} if isinstance(shown, list) else set()


def mark_key_notices_shown(labels: list[str]) -> None:
    _update_prefs(lambda d: d.__setitem__(KEY_NOTICES_KEY, sorted(key_notices_shown().union(labels))))


def get_output_style_pref(workspace: Path) -> str | None:
    """The output style selected for ``workspace`` (None when none is).

    A missing or corrupt prefs file reads as "no selection"."""
    styles = load_prefs().get(OUTPUT_STYLES_KEY)
    if not isinstance(styles, dict):
        return None
    value = styles.get(workspace_key(workspace))
    return value if isinstance(value, str) and value else None


def set_output_style_pref(workspace: Path, name: str | None) -> None:
    """Select the output style for ``workspace`` (``None`` clears it).

    The selection is per workspace (the key is the workspace key) and the other
    workspaces' selections are kept. Written atomically under the prefs lock."""
    key = workspace_key(workspace)

    def change(data: dict[str, Any]) -> bool | None:
        raw = data.get(OUTPUT_STYLES_KEY)
        styles = dict(raw) if isinstance(raw, dict) else {}
        if name is None:
            if key not in styles:
                return False
            styles.pop(key, None)
        else:
            styles[key] = name
        if styles:
            data[OUTPUT_STYLES_KEY] = styles
        else:
            data.pop(OUTPUT_STYLES_KEY, None)
        return None

    _update_prefs(change)
