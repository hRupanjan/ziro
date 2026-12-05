"""F57 secret store: provider API keys out of plaintext ``.env`` and out of ``os.environ``.

Each ziro home (``ZIRO_HOME``) keeps its secrets in ``<home>/secrets.enc``, AES-GCM encrypted with
one data key per home. The key lives in the OS keyring (service ``ziro``, account
``data-key:<home-id>``), or comes from ``ZIRO_SECRETS_KEY`` (urlsafe base64 of 32 bytes) on a box
with no credential store, such as CI or a container. ``<home-id>`` is a random id written once into
``<home>/ziro-home.json``, so moving the directory keeps the key. ``load_env_layers`` moves
``ZIRO_SECRETS_KEY`` out of ``os.environ`` (``capture_env_key``) so no child process inherits it.

Sources are pluggable. ``get_secret`` reads the process env, then each source named in
``ZIRO_SECRET_STORES`` (comma-separated, default ``file``). ``file`` is ``EncryptedFileStore``; any
other name is a ``ziro.secret_stores`` entry point whose value is a factory ``(home: Path) ->
SecretStore``, so an AWS Secrets Manager or Vault adapter ships as its own package. Writes always
go to the file store.

Values are read at the call site through ``get_secret`` and handed to the client object; they are
never exported to ``os.environ``, so child processes (MCP servers, shells) do not inherit them.
A real process env var still wins over the store (CI, Kubernetes secrets, a shell ``export``), and
a key still in a ``.env`` layer keeps working as a deprecated fallback that ``config doctor`` flags.

Honest limit: any process running as the same OS user can ask the keyring for the data key. The
encryption makes a copied file useless; F53's sandbox is what keeps agent commands away from the
keyring.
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
HOME_FILE = "ziro-home.json"
STORES_ENV = "ZIRO_SECRET_STORES"
ENTRY_POINT_GROUP = "ziro.secret_stores"
_FORMAT = 1
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")


class SecretStoreError(Exception):
    """The store cannot be read or written. Messages never carry a secret value."""


class SecretStore(Protocol):
    """What core reads secrets through. Writing is a front-end job, so it is not part of this protocol.

    ``get`` runs every time a client is built, so a remote source should cache. It returns None for a
    name it does not hold, and may raise; ``get_secret`` logs the exception type and moves on."""

    def get(self, name: str) -> str | None: ...

    def names(self) -> list[str]: ...


def _check_name(name: str) -> None:
    if not _NAME_RE.match(name):
        raise SecretStoreError(f"invalid secret name {name!r}: use UPPER_SNAKE_CASE, like OPENROUTER_API_KEY")


def _keyring_backend_ok() -> bool:
    from ziro.plugins.user_config import keyring_available

    return keyring_available()


_env_key = ""  # ZIRO_SECRETS_KEY once capture_env_key has moved it out of os.environ


def capture_env_key() -> None:
    """Move ``ZIRO_SECRETS_KEY`` from ``os.environ`` into this process's memory. A user MCP server or
    hook inherits the whole environment and can read ``secrets.enc``, so it must not get the key."""
    global _env_key
    value = os.environ.pop(KEY_ENV, "")
    if value:
        _env_key = value


def store_available() -> bool:
    """True when a write to the file store can get a data key (no keyring prompt, no write)."""
    return bool(os.environ.get(KEY_ENV) or _env_key) or _keyring_backend_ok()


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
        return home_id(self.home, create=create)

    def _data_key(self, *, create: bool) -> bytes:
        if self._key is not None:
            return self._key
        raw = (os.environ.get(KEY_ENV) or _env_key).strip()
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
_SOURCES: dict[tuple[str, Path], SecretStore | SecretStoreError] = {}  # a failure is cached too
_WARNED: set[tuple[str, Path]] = set()
_STORES_GUARD = threading.Lock()


def default_store() -> EncryptedFileStore:
    """The store of the current home (``ZIRO_HOME`` is read on every call)."""
    from ziro.core.paths import resolve_user_root

    home = resolve_user_root()
    with _STORES_GUARD:
        return _STORES.setdefault(home, EncryptedFileStore(home))


def source_names() -> list[str]:
    """The sources ``get_secret`` reads after the process env, in order (``ZIRO_SECRET_STORES``)."""
    names = [n.strip() for n in os.environ.get(STORES_ENV, "").split(",") if n.strip()]
    return list(dict.fromkeys(names)) or ["file"]


def load_source(name: str) -> SecretStore:
    """The source called ``name`` for the current home. Raises ``SecretStoreError`` when no
    ``ziro.secret_stores`` entry point has that name or its factory fails."""
    if name == "file":
        return default_store()
    from importlib.metadata import entry_points

    from ziro.core.paths import resolve_user_root

    home = resolve_user_root()
    with _STORES_GUARD:
        cached = _SOURCES.get((name, home))
    if cached is None:
        found = [ep for ep in entry_points(group=ENTRY_POINT_GROUP) if ep.name == name]
        if not found:
            cached = SecretStoreError(
                f"secret source {name!r} in {STORES_ENV} is not installed (no {ENTRY_POINT_GROUP} entry point)")
        else:
            try:
                cached = found[0].load()(home)
            except Exception as exc:  # noqa: BLE001, a third-party factory; its message may quote config
                cached = SecretStoreError(f"secret source {name!r} failed to start ({type(exc).__name__})")
        with _STORES_GUARD:  # a failed start is not retried on every read (a network auth would be)
            cached = _SOURCES.setdefault((name, home), cached)
    if isinstance(cached, SecretStoreError):
        raise cached
    return cached


def _read(source: str, store: SecretStore, name: str) -> str:
    try:
        return store.get(name) or ""
    except Exception as exc:  # noqa: BLE001
        # only our own store's messages are known to carry no value; a third-party one logs its type
        detail = str(exc) if isinstance(exc, SecretStoreError) and isinstance(store, EncryptedFileStore) \
            else type(exc).__name__
        logger.warning("secret {} unreadable from {}: {}", name, source, detail)
    return ""


def get_secret(name: str, store: SecretStore | None = None) -> str:
    """The value of secret ``name``: the process env, then ``store`` if given, else each configured
    source in order. Empty when unset. A source that fails is logged and skipped
    (``ziro config doctor`` names the cause)."""
    value = os.environ.get(name)
    if value:
        return value
    if store is not None:
        return _read("store", store, name)
    for source in source_names():
        try:
            loaded = load_source(source)
        except SecretStoreError as exc:  # load_source's own messages: no value in them
            from ziro.core.paths import resolve_user_root

            key = (source, resolve_user_root())
            if key not in _WARNED:  # once per source and home, not on every client build
                _WARNED.add(key)
                logger.warning("secret source {} skipped: {}", source, exc)
            continue
        value = _read(source, loaded, name)
        if value:
            return value
    return ""
