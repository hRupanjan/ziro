"""Secrets as core sees them (F57): env names in, values out, through a store the host supplies.

Core knows which env names it needs (``OPENROUTER_API_KEY``, ``<LABEL>_API_KEY``, ...) and asks a
``SecretStore`` for their values. It does not know where values live. The host decides:

- an SDK host passes ``create_agent(..., secret_store=...)``, and every key that agent reads
  (its models, subagents, guardrails, hook prompts) comes from that store, and only from it;
- with no store passed, core uses the process default: ``EnvSecretStore`` (``os.environ``), unless
  the host installed another with ``set_default_secret_store`` (the ziro CLI installs its
  encrypted-file store, see ``ziro_cli.secrets_store``).

Values are read where a client is built and handed to it; core never exports them to
``os.environ``. ``home_id`` lives here because core owns ``ZIRO_HOME``.
"""
from __future__ import annotations

import json
import os
import secrets as _random
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Protocol, runtime_checkable

from loguru import logger

from ziro.state.fileio import atomic_write_text, file_lock

HOME_FILE = "ziro-home.json"


class SecretStoreError(Exception):
    """The store cannot be read or written. Messages never carry a secret value."""


@runtime_checkable
class SecretStore(Protocol):
    """Where core gets secret values. ``get`` runs every time a client is built, so a remote store
    should cache. It returns None for a name it does not hold, and may raise; core logs the
    exception type (never its message) and treats the name as unset."""

    def get(self, name: str) -> str | None: ...

    def names(self) -> list[str]: ...


@runtime_checkable
class WritableSecretStore(SecretStore, Protocol):
    """A store ``persist_env`` may write provider keys to (the setup wizard, ``/settings``)."""

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> bool: ...


class EnvSecretStore:
    """``os.environ``, read at call time: the default when the host supplies nothing."""

    def get(self, name: str) -> str | None:
        return os.environ.get(name) or None

    def names(self) -> list[str]:
        return sorted(os.environ)


class ChainSecretStore:
    """The first store holding a value wins. A store that raises is logged (type only) and skipped."""

    def __init__(self, stores: Iterable[SecretStore]) -> None:
        self.stores = tuple(stores)

    def get(self, name: str) -> str | None:
        for store in self.stores:
            value = _read(store, name)
            if value:
                return value
        return None

    def names(self) -> list[str]:
        out: set[str] = set()
        for store in self.stores:
            try:
                out.update(store.names())
            except Exception as exc:  # noqa: BLE001
                logger.warning("secret store {} could not list names ({})", type(store).__name__, type(exc).__name__)
        return sorted(out)


_default: SecretStore = EnvSecretStore()
_default_guard = threading.Lock()


def default_secret_store() -> SecretStore:
    """The store used wherever no agent-specific store was passed."""
    return _default


def set_default_secret_store(store: SecretStore) -> None:
    """Replace the process default. For a host that runs one tenant per process (the CLI); a host
    serving several tenants passes ``secret_store=`` per agent instead."""
    global _default
    with _default_guard:
        _default = store


class PluginSecretStore(WritableSecretStore, Protocol):
    """Where sensitive plugin ``userConfig`` values live. Names are ``<plugin_id>:<key>``; scoping
    them to a home is the store's job. Plugin options belong to the home, not to an agent, so this
    is a process setting (``set_plugin_secret_store``), not a ``create_agent`` argument."""

    def available(self) -> bool:
        """False: sensitive options can be neither saved nor read right now. Asked on every use."""
        ...


_plugin_store: PluginSecretStore | None = None


def plugin_secret_store() -> PluginSecretStore | None:
    """The host's plugin secret store; None (the SDK default) holds no sensitive plugin options."""
    return _plugin_store


def set_plugin_secret_store(store: PluginSecretStore | None) -> None:
    global _plugin_store
    with _default_guard:
        _plugin_store = store


def _read(store: SecretStore, name: str) -> str:
    try:
        return store.get(name) or ""
    except Exception as exc:  # noqa: BLE001, a host store: log the type only, its message may quote data
        logger.warning("secret {} unreadable from {} ({})", name, type(store).__name__, type(exc).__name__)
        return ""


def get_secret(name: str, store: SecretStore | None = None) -> str:
    """The value of env name ``name`` from ``store``, else from the process default. Empty when
    unset, or when ``name`` is empty (a keyless provider): no store is asked. A passed store is the
    only place looked: the process env does not override it."""
    if not name:
        return ""
    return _read(store if store is not None else _default, name)


def home_id(home: Path, *, create: bool) -> str | None:
    """The stable id of ``home`` (``<home>/ziro-home.json``), written once. It names the home's
    keyring entries and binds ``secrets.enc`` to the home; deleting the file loses both."""
    p = home / HOME_FILE
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        hid = data.get("id") if isinstance(data, dict) else None
        if isinstance(hid, str) and hid:
            return hid
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        raise SecretStoreError(f"{p} is unreadable ({type(exc).__name__}); the home id is lost") from None
    else:
        raise SecretStoreError(f"{p} holds no home id; this home's secrets key cannot be found")
    if not create:
        return None
    with file_lock(p):
        if p.is_file():  # another process won the race
            return home_id(home, create=False)
        hid = _random.token_hex(16)
        atomic_write_text(p, json.dumps({"id": hid}) + "\n")
        return hid
