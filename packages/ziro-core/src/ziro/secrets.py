"""F57 secret store: provider API keys out of plaintext ``.env`` and out of ``os.environ``.

Each ziro home (``ZIRO_HOME``) keeps its secrets in ``<home>/secrets.enc``, AES-GCM encrypted with
one data key per home. The key lives in the OS keyring (service ``ziro``, account
``data-key:<home-id>``), or comes from ``ZIRO_SECRETS_KEY`` (urlsafe base64 of 32 bytes) on a box
with no credential store, such as CI or a container. ``<home-id>`` is a random id written once into
``<home>/home.json``, so moving the directory keeps the key.

Values are read at the call site through ``get_secret`` and handed to the client object; they are
never exported to ``os.environ``, so child processes (MCP servers, shells) do not inherit them.
A real process env var still wins over the store (CI, Kubernetes secrets, a shell ``export``), and
a key still in a ``.env`` layer keeps working as a deprecated fallback that ``config doctor`` flags.

Honest limit: any process running as the same OS user can ask the keyring for the data key. The
encryption makes a copied file useless; F53's sandbox is what keeps agent commands away from the
keyring. Embedders that need another backend implement ``SecretStore`` and pass it in.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets as _random
import threading
from pathlib import Path
from typing import Protocol

from loguru import logger

from ziro.state.fileio import atomic_write_text, file_lock

KEYRING_SERVICE = "ziro"
KEY_ENV = "ZIRO_SECRETS_KEY"
SECRETS_FILE = "secrets.enc"
HOME_FILE = "home.json"
_FORMAT = 1
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")


class SecretStoreError(Exception):
    """The store cannot be read or written. Messages never carry a secret value."""


class SecretStore(Protocol):
    """What core reads secrets through. Writing is a front-end job, so it is not part of this protocol."""

    def get(self, name: str) -> str | None: ...

    def names(self) -> list[str]: ...


def is_secret_name(name: str) -> bool:
    """The env names that belong in the store: the provider API keys ziro resolves itself.

    shortcut: other credentials (LANGFUSE_SECRET_KEY, DATABASE_URL) stay in ``.env`` because a
    third-party SDK reads them from ``os.environ``; move them once each read site goes through here.
    """
    return name.endswith("_API_KEY")


def _check_name(name: str) -> None:
    if not _NAME_RE.match(name):
        raise SecretStoreError(f"invalid secret name {name!r}: use UPPER_SNAKE_CASE, like OPENROUTER_API_KEY")


def _keyring_backend_ok() -> bool:
    from ziro.plugins.user_config import keyring_available

    return keyring_available()


class EncryptedFileStore:
    """``<home>/secrets.enc``, encrypted with the home's data key. Thread-safe and process-safe
    (atomic write under a file lock). Reads never touch the keyring while the file does not exist."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.path = home / SECRETS_FILE
        self._lock = threading.Lock()
        self._key: bytes | None = None
        self._cache: tuple[tuple[int, int], dict[str, str]] | None = None

    # -- key ---------------------------------------------------------------------------------
    def home_id(self, *, create: bool) -> str | None:
        p = self.home / HOME_FILE
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            hid = data.get("id") if isinstance(data, dict) else None
            if isinstance(hid, str) and hid:
                return hid
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            raise SecretStoreError(f"{p} is unreadable ({type(exc).__name__}); the home id is lost") from None
        if not create:
            return None
        with file_lock(p):
            if p.is_file():  # another process won the race
                return self.home_id(create=False)
            hid = _random.token_hex(16)
            atomic_write_text(p, json.dumps({"id": hid}) + "\n")
            return hid

    def _data_key(self, *, create: bool) -> bytes:
        if self._key is not None:
            return self._key
        raw = os.environ.get(KEY_ENV, "").strip()
        if raw:
            try:
                key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
            except (binascii.Error, ValueError):
                key = b""
            if len(key) != 32:
                raise SecretStoreError(f"{KEY_ENV} must be urlsafe base64 of 32 bytes (see `ziro secrets keygen`)")
            self._key = key
            return key
        if not _keyring_backend_ok():
            raise SecretStoreError(
                f"no OS credential store is available to hold the secrets key; set {KEY_ENV} "
                "(generate one with `ziro secrets keygen`)")
        import keyring

        hid = self.home_id(create=create)
        if hid is None:
            raise SecretStoreError(f"{self.home / HOME_FILE} is missing, so this home's secrets key cannot be found")
        account = f"data-key:{hid}"
        try:
            stored = keyring.get_password(KEYRING_SERVICE, account)
        except Exception as exc:  # noqa: BLE001, a locked or broken keyring is the user's to fix
            raise SecretStoreError(f"the OS credential store refused to read the secrets key ({type(exc).__name__})") from None
        if stored:
            try:
                key = base64.urlsafe_b64decode(stored)
            except (binascii.Error, ValueError):
                key = b""
            if len(key) != 32:
                raise SecretStoreError(f"the secrets key for {self.home} in the OS credential store is damaged")
        elif create:
            key = _random.token_bytes(32)
            try:
                keyring.set_password(KEYRING_SERVICE, account, base64.urlsafe_b64encode(key).decode())
            except Exception as exc:  # noqa: BLE001
                raise SecretStoreError(f"the OS credential store refused to save the secrets key ({type(exc).__name__})") from None
        else:
            raise SecretStoreError(
                f"the secrets key for {self.home} is not in the OS credential store; "
                f"{self.path} cannot be decrypted without it")
        self._key = key
        return key

    # -- file --------------------------------------------------------------------------------
    def _stat(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _load(self) -> dict[str, str]:
        stat = self._stat()
        if stat is None:
            return {}
        if self._cache is not None and self._cache[0] == stat:
            return self._cache[1]
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        try:
            blob = json.loads(self.path.read_text(encoding="utf-8"))
            if blob.get("v") != _FORMAT:
                raise SecretStoreError(f"{self.path} has an unknown format version {blob.get('v')!r}")
            nonce = base64.b64decode(blob["nonce"])
            ct = base64.b64decode(blob["ct"])
        except SecretStoreError:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError, binascii.Error):
            raise SecretStoreError(f"{self.path} is corrupt") from None
        hid = self.home_id(create=False) or ""
        try:
            plain = AESGCM(self._data_key(create=False)).decrypt(nonce, ct, hid.encode())
        except (InvalidTag, ValueError):  # ValueError: a nonce of the wrong length
            raise SecretStoreError(f"{self.path} does not decrypt with this home's secrets key") from None
        try:
            data = json.loads(plain)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise SecretStoreError(f"{self.path} is corrupt")
        values = {str(k): str(v) for k, v in data.items()}
        self._cache = (stat, values)
        return values

    def _save(self, values: dict[str, str]) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = self._data_key(create=True)
        hid = self.home_id(create=True) or ""
        nonce = _random.token_bytes(12)
        ct = AESGCM(key).encrypt(nonce, json.dumps(values, sort_keys=True).encode(), hid.encode())
        blob = {"v": _FORMAT, "nonce": base64.b64encode(nonce).decode(), "ct": base64.b64encode(ct).decode()}
        atomic_write_text(self.path, json.dumps(blob) + "\n", secret=True)
        self._cache = None

    # -- API ---------------------------------------------------------------------------------
    def get(self, name: str) -> str | None:
        with self._lock:
            return self._load().get(name)

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._load())

    def set(self, name: str, value: str) -> None:
        _check_name(name)
        if not value:
            raise SecretStoreError("an empty value is not stored; use delete")
        with self._lock, file_lock(self.path):
            values = dict(self._load())
            values[name] = value
            self._save(values)
            if self._load().get(name) != value:  # read back before anyone deletes the old copy
                raise SecretStoreError(f"{self.path} did not read back the value just written")

    def delete(self, name: str) -> bool:
        with self._lock, file_lock(self.path):
            values = dict(self._load())
            if values.pop(name, None) is None:
                return False
            self._save(values)
            return True


_STORES: dict[Path, EncryptedFileStore] = {}
_STORES_GUARD = threading.Lock()


def default_store() -> EncryptedFileStore:
    """The store of the current home (``ZIRO_HOME`` is read on every call)."""
    from ziro.core.paths import resolve_user_root

    home = resolve_user_root()
    with _STORES_GUARD:
        return _STORES.setdefault(home, EncryptedFileStore(home))


def get_secret(name: str, store: SecretStore | None = None) -> str:
    """The value of secret ``name``: the process env first, then the home's store. Empty when unset.
    An unreadable store is logged and reads as unset (``ziro config doctor`` names the cause)."""
    value = os.environ.get(name)
    if value:
        return value
    try:
        return (store or default_store()).get(name) or ""
    except SecretStoreError as exc:
        logger.warning("secret {} unreadable: {}", name, exc)
        return ""
