"""``--home`` and the shared homes index (F57 items 4 and 5).

``ziro --home work`` runs on ``~/.ziro-work`` (a value with a path separator, ``.`` or ``~`` is a
path). It must take effect before anything reads ``ZIRO_HOME``, and ``ziro.core.config`` loads the
home's ``.env`` at import, so the console scripts enter through :func:`main` here, which sets the
variable and only then imports the real entry point.

Each home records its name, path, id and secret NAMES (never values) in a small index in the
platform's user state dir, so any instance can list the homes and pick ``--home`` for a child. It
cannot read another home's values: those need that home's key, which this process never loads.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def home_path(value: str) -> Path:
    if os.sep in value or "/" in value or value.startswith((".", "~")):
        return Path(value).expanduser().resolve()
    return Path.home() / f".ziro-{value}"


def _check_home(value: str) -> None:
    if not value.strip():
        raise SystemExit("ziro: --home is empty; give a home name (work) or a path")
    if value.startswith("-"):
        raise SystemExit(f"ziro: --home {value!r} looks like a flag; give a home name (work) or a path")


def apply_home(argv: list[str]) -> list[str]:
    """Strip ``--home X`` / ``--home=X`` from ``argv`` (up to a bare ``--``) and set ``ZIRO_HOME``."""
    out: list[str] = []
    home = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            out.extend(argv[i:])
            break
        if arg == "--home":
            if i + 1 >= len(argv):
                raise SystemExit("ziro: --home needs a home name or path")
            home, i = argv[i + 1], i + 2
            _check_home(home)
            continue
        if arg.startswith("--home="):
            home, i = arg.split("=", 1)[1], i + 1
            _check_home(home)
            continue
        out.append(arg)
        i += 1
    if home:
        os.environ["ZIRO_HOME"] = str(home_path(home))
    return out


def _state_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "ziro"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ziro"
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "ziro"


def index_path() -> Path:
    return _state_dir() / "homes.json"


def read_index() -> dict[str, dict[str, object]]:
    try:
        data = json.loads(index_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_home(secret_names: list[str] | None = None) -> None:
    """Add or refresh this home's entry. Never raises: the index is a convenience."""
    try:
        from ziro.core.paths import resolve_user_root
        from ziro.secrets import home_id
        from ziro.state.fileio import atomic_write_text, file_lock

        home = resolve_user_root()
        hid = home_id(home, create=False)
        if hid is None:  # a home that has stored nothing yet has no id to record
            return
        name = home.name[len(".ziro-"):] if home.name.startswith(".ziro-") else home.name.lstrip(".")
        path = index_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(path):
            data = read_index()
            entry = dict(data.get(hid) or {})
            entry.update(name=name, path=str(home))
            if secret_names is not None:
                entry["secrets"] = sorted(secret_names)
            if entry == data.get(hid):
                return
            data[hid] = entry
            atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True))
    except Exception:  # noqa: BLE001
        pass


def homes_main() -> int:
    data = read_index()
    if not data:
        print("No ziro homes recorded yet.")
        return 0
    for hid, entry in sorted(data.items(), key=lambda kv: str(kv[1].get("name"))):
        names = entry.get("secrets")
        shown = ", ".join(map(str, names)) if isinstance(names, list) and names else "(none recorded)"
        print(f"{entry.get('name')}  {entry.get('path')}  ({hid})")
        print(f"  secrets: {shown}")
    return 0


def main() -> None:
    sys.argv = [sys.argv[0], *apply_home(sys.argv[1:])]
    from ziro_cli.main import main as real_main

    real_main()


def once_main() -> None:
    sys.argv = [sys.argv[0], *apply_home(sys.argv[1:])]
    from ziro_cli.cli.chat_once import main as real_main

    real_main()
