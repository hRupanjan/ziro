"""Replace secret values in text with ``[secret:NAME]`` (F57 item 9).

Applied where a tool result becomes a ``ToolMessage`` (so neither the model nor the transcript
sees a key a command printed), to the CLI's logs and to Langfuse metadata. Known values come from
the agent's secret store; common key shapes are caught even when the value is not in the store.
"""
from __future__ import annotations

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


class Redactor:
    """Known values from ``store`` (None: the process default), refreshed at most every 5 s."""

    def __init__(self, store: SecretStore | None = None) -> None:
        self._store = store
        self._values: list[tuple[str, str]] = []
        self._at = -_TTL_S
        self._lock = threading.Lock()

    def _known(self) -> list[tuple[str, str]]:
        now = time.monotonic()
        # non-blocking: a store read can log, and the log patcher redacts, so a refresh re-enters here
        if now - self._at < _TTL_S or not self._lock.acquire(blocking=False):
            return self._values
        try:
            from ziro.secrets import default_secret_store, get_secret
            from ziro.state.env_store import provider_key_names

            store = self._store if self._store is not None else default_secret_store()
            names = set(provider_key_names())
            try:
                names.update(store.names())
            except Exception:  # noqa: BLE001, a store that cannot list still has the provider keys
                pass
            pairs = [(get_secret(n, store), n) for n in names]
            # longest first, so a value that contains another is replaced whole
            self._values = sorted(((v, n) for v, n in pairs if len(v) >= _MIN_LEN), key=lambda p: -len(p[0]))
            self._at = now
            return self._values
        finally:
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
