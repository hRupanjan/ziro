"""Replace secret values in text with ``[secret:NAME]`` (F57 item 9).

Applied where a tool result becomes a ``ToolMessage`` (so neither the model nor the transcript
sees a key a command printed), to the CLI's logs and to Langfuse metadata. Known values come from
the agent's secret store; common key shapes are caught even when the value is not in the store.
"""
from __future__ import annotations

import os
import re
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ziro.secrets import SecretStore

_MIN_LEN = 8  # a shorter value would match ordinary text
_TTL_S = 5.0
SHAPES = re.compile(
    r"(?<![A-Za-z0-9])("
    r"sk-(?:or-v1-|ant-|proj-)?[A-Za-z0-9_\-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{40,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|xox[abprs]-[A-Za-z0-9\-]{10,}"
    r"|AIza[0-9A-Za-z_\-]{35}"
    r")"
)


_granted: set[str] = set()


def add_names(names: object) -> None:
    """Names a grant hands to a child process (``shell.secrets``, MCP ``secrets``): their values are
    redacted too, wherever they came from (env, a ZIRO_SECRET_STORES source)."""
    if isinstance(names, list | tuple | set | frozenset):
        _granted.update(n for n in names if isinstance(n, str))


def _listed_names(store: SecretStore) -> list[str]:
    """``store.names()`` without stores that list the whole environment: ``EnvSecretStore.names()``
    is every env var, and redacting HOME or PATH would mangle every tool result."""
    from ziro.secrets import ChainSecretStore, EnvSecretStore

    if isinstance(store, EnvSecretStore):
        return []
    if isinstance(store, ChainSecretStore):
        return [n for s in store.stores for n in _listed_names(s)]
    try:
        return list(store.names())
    except Exception:  # noqa: BLE001, a store that cannot list still has the provider keys
        return []


class Redactor:
    """Known values from ``store`` (None: the process default), refreshed at most every 5 s."""

    def __init__(self, store: SecretStore | None = None) -> None:
        self._store = store
        self._values: list[tuple[str, str]] = []
        self._at = -_TTL_S
        self._lock = threading.Lock()
        self._loader: int | None = None  # the thread that is reading the values now

    def _known(self) -> list[tuple[str, str]]:
        now = time.monotonic()
        if now - self._at < _TTL_S or self._loader == threading.get_ident():
            return self._values
        # Non-blocking once loaded: a store read can log, and the log patcher redacts, so a refresh
        # re-enters here; a caller racing a refresh gets the previous values. The very first load
        # blocks another thread, so nobody gets an empty list.
        if not self._lock.acquire(blocking=self._at < 0, timeout=5 if self._at < 0 else -1):
            return self._values
        try:
            self._loader = threading.get_ident()
            from ziro.llm.catalog import catalog_key_names
            from ziro.secrets import default_secret_store, get_secret
            from ziro.state.env_store import home_env_value, provider_key_names

            store = self._store if self._store is not None else default_secret_store()
            keys = provider_key_names() | catalog_key_names()
            names = keys | _granted | set(_listed_names(store))
            pairs = [(get_secret(n, store), n) for n in names]
            # a stored login can hide another key that a command can still print
            pairs += [(value, n) for n in keys for value in (os.environ.get(n, ""), home_env_value(n))]
            # longest first, so a value that contains another is replaced whole
            self._values = sorted(((v, n) for v, n in pairs if len(v) >= _MIN_LEN), key=lambda p: -len(p[0]))
            self._at = now
            return self._values
        finally:
            self._loader = None
            self._lock.release()

    def __call__(self, text: str) -> str:
        if not text:
            return text
        for value, name in self._known():
            if value in text:
                text = text.replace(value, f"[secret:{name}]")
        return SHAPES.sub("[secret:redacted]", text)


_default = Redactor()


def redact(text: str) -> str:
    """Redact with the process default store (logs, Langfuse)."""
    return _default(text)
