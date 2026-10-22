"""A file-backed keyring backend for the hermetic e2e child (selected with
PYTHON_KEYRING_BACKEND=hermetic_keyring.Keyring, the file with HERMETIC_KEYRING_FILE).

It is deliberately NOT under `keyrings.alt` and has priority 5, so the product accepts it as an OS
credential store. The test reads the JSON file to see what the product stored and deleted."""
from __future__ import annotations

import json
import os
from pathlib import Path

from keyring.backend import KeyringBackend


def _path() -> Path:
    return Path(os.environ["HERMETIC_KEYRING_FILE"])


def _load() -> dict[str, str]:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class Keyring(KeyringBackend):
    priority = 5  # type: ignore[assignment]

    def get_password(self, service: str, username: str) -> str | None:
        return _load().get(f"{service}\x00{username}")

    def set_password(self, service: str, username: str, password: str) -> None:
        data = _load()
        data[f"{service}\x00{username}"] = password
        _path().write_text(json.dumps(data), encoding="utf-8")

    def delete_password(self, service: str, username: str) -> None:
        data = _load()
        data.pop(f"{service}\x00{username}", None)
        _path().write_text(json.dumps(data), encoding="utf-8")
