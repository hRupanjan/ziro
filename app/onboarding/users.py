"""F28 — the local users registry (``~/.ziro/users.json``).

Users are memory-scoping profiles, not accounts: a flat MRU registry so the
launcher can auto-apply the last user and the picker can list the rest."""
from __future__ import annotations

import getpass
import re
from pathlib import Path

from app.onboarding.fileio import atomic_write_json, load_json, monotonic_now

USER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def users_path() -> Path:
    from app.core.paths import resolve_user_root

    return resolve_user_root() / "users.json"


def load_registry() -> dict:
    data = load_json(users_path())
    users = data.get("users")
    last = data.get("last_user")
    return {
        "last_user": last if isinstance(last, str) else None,
        "users": users if isinstance(users, dict) else {},
    }


def validate_user_id(user_id: str) -> bool:
    # fullmatch, not match: ``$`` would accept a trailing newline.
    return bool(USER_ID_RE.fullmatch(user_id or ""))


def list_users() -> list[str]:
    """User ids, most-recently-used first."""
    users = load_registry()["users"]
    return sorted(users, key=lambda u: users[u].get("last_used_at", ""), reverse=True)


def last_user() -> str | None:
    return load_registry()["last_user"]


def touch_user(user_id: str) -> None:
    """Create-if-missing + stamp ``last_used_at`` + set ``last_user``."""
    if not validate_user_id(user_id):
        raise ValueError(
            f"Invalid user id {user_id!r} — use 1-64 chars of [A-Za-z0-9_-]."
        )
    reg = load_registry()
    entry = reg["users"].setdefault(user_id, {"created_at": monotonic_now()})
    entry["last_used_at"] = monotonic_now()
    reg["last_user"] = user_id
    atomic_write_json(users_path(), reg)


def set_last_flavour(user_id: str, flavour: str) -> None:
    """Remember the flavour ``user_id`` last selected (auto-applied by
    ``build_initial_state`` on their next launch, unless overridden by
    ``--flavour`` or a resolved thread/agent). Create-if-missing, like
    ``touch_user``."""
    reg = load_registry()
    entry = reg["users"].setdefault(user_id, {"created_at": monotonic_now()})
    entry["last_flavour"] = flavour
    atomic_write_json(users_path(), reg)


def last_flavour(user_id: str) -> str | None:
    """``user_id``'s last-selected flavour, or ``None`` if never set / unknown user."""
    entry = load_registry()["users"].get(user_id)
    if not isinstance(entry, dict):
        return None
    value = entry.get("last_flavour")
    return value if isinstance(value, str) else None


def suggest_user_id() -> str:
    """The OS username sanitized to a valid id (fallback: ``you``)."""
    try:
        raw = getpass.getuser()
    except Exception:  # noqa: BLE001 — env-dependent lookup
        raw = ""
    clean = re.sub(r"[^A-Za-z0-9_-]", "", raw)[:64]
    return clean or "you"
