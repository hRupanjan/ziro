"""The ziro CLI's secret store (F57): how the CLI, as a host, fetches the values core asks for.

Core (``ziro.secrets``) only knows env names and the ``SecretStore`` protocol. This module is the
CLI's answer to "where do values come from": ``CliSecretStore`` reads each source named in
``ZIRO_SECRET_STORES`` (comma-separated, default ``file``), then the home's ``.env``, then the process
env for a provider key (F61), and the process env first for any other name. ``file`` is the home's
``EncryptedFileStore``; any other name is a ``ziro.secret_stores`` entry point whose value is a
factory ``(home: Path) -> SecretStore``, so an AWS Secrets Manager or Vault adapter ships as its
own package. Writes go to the file store. ``install()`` makes it the process default, and
``ziro_cli.main.main`` calls it first.

The file store: each ziro home keeps its secrets in ``<home>/secrets.enc``, AES-GCM encrypted with
one data key per home, bound to the home id in ``<home>/ziro-home.json``. The key lives in the OS
keyring (service ``ziro``, account ``data-key:<home-id>``), or comes from ``ZIRO_SECRETS_KEY``
(urlsafe base64 of 32 bytes) on a box with no credential store. ``install()`` moves
``ZIRO_SECRETS_KEY`` out of ``os.environ`` (``capture_env_key``) so no child process inherits it.

Honest limit: any process running as the same OS user can ask the keyring for the data key. The
encryption makes a copied file useless; F53's sandbox is what keeps agent commands away from the
keyring.
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import os
import re
import secrets as _random
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from loguru import logger

if TYPE_CHECKING:
    from loguru import Record

from ziro.secrets import (
    HOME_FILE,
    SecretStore,
    SecretStoreError,
    home_id,
    set_default_secret_store,
    set_plugin_secret_store,
)
from ziro.state.fileio import atomic_write_text, file_lock

if TYPE_CHECKING:
    from ziro.config_doctor import Issue

KEYRING_SERVICE = "ziro"
KEY_ENV = "ZIRO_SECRETS_KEY"
SECRETS_FILE = "secrets.enc"
STORES_ENV = "ZIRO_SECRET_STORES"
ENTRY_POINT_GROUP = "ziro.secret_stores"
_FORMAT = 1
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")


def _check_name(name: str) -> None:
    if not _NAME_RE.match(name):
        raise SecretStoreError(f"invalid secret name {name!r}: use UPPER_SNAKE_CASE, like OPENROUTER_API_KEY")


_env_key = ""  # ZIRO_SECRETS_KEY once capture_env_key has moved it out of os.environ


KEY_SOURCE_ENV = "ZIRO_SECRETS_KEY_SOURCE"  # keyring (default) | passphrase | env | a ziro.key_sources entry point
PASSPHRASE_ENV = "ZIRO_SECRETS_PASSPHRASE"
SALT_FILE = "secrets.salt"
_passphrase = ""  # moved here from PASSPHRASE_ENV, or typed once
_passphrase_asked = False


def key_source() -> str:
    return (os.environ.get(KEY_SOURCE_ENV) or "keyring").strip().lower()


def _passphrase_key(home: Path, *, create: bool) -> bytes:
    """scrypt over a per-home salt. The passphrase comes from ``ZIRO_SECRETS_PASSPHRASE`` (moved out of
    the environment at startup) or a hidden prompt, asked once per process. Only a read on the main
    thread before a front-end runs may ask: later, the prompt would freeze the TUI."""
    global _passphrase, _passphrase_asked
    import asyncio
    import getpass
    import hashlib

    salt_path = home / SALT_FILE
    try:
        salt = salt_path.read_bytes()
    except FileNotFoundError:
        if not create:
            raise SecretStoreError(f"{salt_path} is missing, so the passphrase key cannot be derived") from None
        salt = _random.token_bytes(16)
        home.mkdir(parents=True, exist_ok=True)
        atomic_write_text(salt_path, base64.urlsafe_b64encode(salt).decode())
    else:
        salt = base64.urlsafe_b64decode(salt)
    if not _passphrase:
        if not sys.stdin.isatty():
            raise SecretStoreError(f"{KEY_SOURCE_ENV}=passphrase needs {PASSPHRASE_ENV} or a terminal to ask on")
        if not create:
            if (_passphrase_asked or threading.current_thread() is not threading.main_thread()
                    or asyncio._get_running_loop() is not None):
                raise SecretStoreError("the passphrase for this home was not entered")
            _passphrase_asked = True
        _passphrase = getpass.getpass(f"Passphrase for the ziro secrets in {home}: ")
        if not _passphrase:
            raise SecretStoreError("no passphrase given")
    return hashlib.scrypt(_passphrase.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 2**20, dklen=32)


def _entry_point_key(name: str, home: Path, *, create: bool) -> bytes:
    """A ``ziro.key_sources`` entry point: a factory ``(home) -> object`` whose
    ``data_key(create: bool) -> bytes`` returns the 32-byte key (a KMS or Vault transit unwrap)."""
    from importlib.metadata import entry_points

    found = [ep for ep in entry_points(group="ziro.key_sources") if ep.name == name]
    if not found:
        raise SecretStoreError(f"{KEY_SOURCE_ENV}={name!r} is not keyring, passphrase, env or an installed key source")
    try:
        key = found[0].load()(home).data_key(create)
    except SecretStoreError:
        raise
    except Exception as exc:  # noqa: BLE001, a third-party source: its type only, the message may quote data
        raise SecretStoreError(f"key source {name} failed ({type(exc).__name__})") from None
    if not isinstance(key, bytes) or len(key) != 32:
        raise SecretStoreError(f"key source {name} did not return a 32-byte key")
    return key


def capture_env_key() -> None:
    """Move ``ZIRO_SECRETS_KEY`` from ``os.environ`` into this process's memory. A user MCP server or
    hook inherits the whole environment and can read ``secrets.enc``, so it must not get the key."""
    global _env_key, _passphrase
    value = os.environ.pop(KEY_ENV, "")
    if value:
        _env_key = value
    phrase = os.environ.pop(PASSPHRASE_ENV, "")
    if phrase:
        _passphrase = phrase


def store_available() -> bool:
    """True when a write to the file store can get a data key (no keyring prompt, no write)."""
    if os.environ.get(KEY_ENV) or _env_key:
        return True
    source = key_source()
    if source == "passphrase":
        return bool(_passphrase) or sys.stdin.isatty()
    return keyring_available() if source == "keyring" else source != "env"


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
        source = key_source()
        if source == "env":
            raise SecretStoreError(f"{KEY_SOURCE_ENV}=env but {KEY_ENV} is not set")
        if source == "passphrase":
            self._key = _passphrase_key(self.home, create=create)
            return self._key
        if source != "keyring":
            self._key = _entry_point_key(source, self.home, create=create)
            return self._key
        if not keyring_available():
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
    """The sources ``get_secret`` reads, in order (``ZIRO_SECRET_STORES``)."""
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


def _warn_once(key: str, text: str, *args: object) -> None:
    """A source that fails does so on every client build: one line per home and problem."""
    from ziro.core.paths import resolve_user_root

    if (key, resolve_user_root()) not in _WARNED:
        _WARNED.add((key, resolve_user_root()))
        logger.warning(text, *args)


@dataclass(frozen=True)
class Credential:
    """Where the value of a name comes from. ``source`` is the name in ``ZIRO_SECRET_STORES``."""

    kind: Literal["stored", "home", "project", "exported"]
    source: str = ""


def _from_sources(name: str) -> tuple[str, str, str]:
    """The value of ``name``, the source that holds it, and why one before it could not be read."""
    problem = ""
    for source in source_names():
        try:
            loaded = load_source(source)
        except SecretStoreError as exc:  # load_source's own messages: no value in them
            _warn_once(source, "secret source {} skipped: {}", source, exc)
            problem = problem or f"`{source}` ({exc})"
            continue
        try:
            value = loaded.get(name) or ""
        except Exception as exc:  # noqa: BLE001
            # only our own store's messages are known to carry no value; a third-party one logs its type
            detail = str(exc) if isinstance(exc, SecretStoreError) and isinstance(loaded, EncryptedFileStore) \
                else type(exc).__name__
            _warn_once(f"{source}/{name}/{detail}", "secret {} unreadable from {}: {}", name, source, detail)
            problem = problem or f"`{source}` ({detail})"
            continue
        if value:
            return value, source, problem
    return "", "", problem


_FALLBACKS: dict[tuple[Path, str], str] = {}  # (home, key name) -> what the user must read
_FALLBACKS_SHOWN: set[tuple[Path, str]] = set()


def _providers() -> list[tuple[str, str, str]]:
    """``(label, the name the user knows, key name)`` of every provider with a key."""
    from ziro.llm.catalog import catalog_entry
    from ziro.llm.custom import linked_entry, load_custom_providers
    from ziro.state.env_store import PROVIDER_ENV, provider_env

    out = []
    for label in (*PROVIDER_ENV, *load_custom_providers()):
        row = catalog_entry(label) if label in PROVIDER_ENV else linked_entry(label)
        if key := provider_env(label)["key"]:
            out.append((label, row.name if row else label, key))
    return out


def _note_fallback(name: str, problem: str, kind: str) -> None:
    """Another account may pay now: log it, and keep the text for the front-end to show
    (``take_fallback_notices``). Never printed here, keys are read on the graph thread."""
    who = " and ".join(shown for _, shown, key in _providers() if key == name)
    used = f"the exported `{name}`" if kind == "exported" else f"`{name}` from the project's `.env`"
    text = f"{who}: ziro could not read the stored login from {problem}, so it uses {used}."
    key = (default_store().home, name)
    if _FALLBACKS.get(key) != text:
        _FALLBACKS_SHOWN.discard(key)
        _FALLBACKS[key] = text  # before the log line: the log patcher reads the keys again
        logger.warning("{}", text)


def take_fallback_notices() -> list[str]:
    """The stored logins that could not be read while another key was used, each one once."""
    home = default_store().home
    new = [(key, text) for key, text in list(_FALLBACKS.items()) if key[0] == home and key not in _FALLBACKS_SHOWN]
    _FALLBACKS_SHOWN.update(key for key, _ in new)
    return [text for _, text in new]


def _find(name: str) -> tuple[str, Credential | None]:
    from ziro.state.env_store import env_origin, home_env_value, provider_key_names

    in_env = os.environ.get(name) or ""
    is_provider_key = name in provider_key_names()
    if in_env and not is_provider_key:
        return in_env, Credential(env_origin(name) or "exported")
    value, source, problem = _from_sources(name)
    found = Credential("stored", source) if value else None
    if not value and is_provider_key and (value := home_env_value(name)):
        found = Credential("home")
    if not value and in_env:
        value, found = in_env, Credential(env_origin(name) or "exported")
        if problem and found.kind != "home":
            _note_fallback(name, problem, found.kind)
            return value, found
    _FALLBACKS.pop((default_store().home, name), None)
    return value, found


def credential_source(name: str) -> Credential | None:
    """Which place gives ziro the value of ``name`` now, None when nothing does."""
    return _find(name)[1]


def stored_login(name: str) -> str:
    """The value this home or one of its sources holds for ``name``, whatever the environment exports.
    Also for a provider that is not connected yet, whose key ``get_secret`` reads from the environment first."""
    from ziro.state.env_store import home_env_value

    return _from_sources(name)[0] or home_env_value(name)


class CliSecretStore:
    """What the CLI hands core. A provider key: each ``ZIRO_SECRET_STORES`` source in order, then the
    home's ``.env``, then the process env, so a login stored in this home wins over an exported key
    (F61). Any other name: the process env, then the sources. The home is read on every call
    (``ZIRO_HOME`` can change in tests). Writes go to the home's encrypted file store."""

    def get(self, name: str) -> str | None:
        return _find(name)[0] or None

    def names(self) -> list[str]:
        return default_store().names()

    def set(self, name: str, value: str) -> None:
        default_store().set(name, value)

    def delete(self, name: str) -> bool:
        return default_store().delete(name)


def sign_in_blocker(name: str, *, can_prompt: bool = True) -> str | None:
    """Why a key saved here would not be the one ziro uses, or cannot be saved without a terminal
    (``can_prompt=False``, the TUI). None when sign-in can go on."""
    sources = source_names()
    if "file" not in sources:
        return (f"Ziro is set to read keys from `{', '.join(sources)}` only. Add `file` to `{STORES_ENV}`, "
                "or put the key there.")
    for source in sources[:sources.index("file")]:
        try:
            held = load_source(source).get(name)
        except Exception as exc:  # noqa: BLE001, a source that gives nothing now blocks nothing
            _warn_once(f"{source}/{name}", "secret {} unreadable from {}: {}", name, source, type(exc).__name__)
            continue
        if held:
            return f"`{source}` already gives ziro this key. Change it there."
    if not can_prompt and key_source() == "passphrase" and not (_passphrase or _env_key or os.environ.get(KEY_ENV)):
        from ziro.llm.catalog import CATALOG

        label = next((row.id for row in CATALOG if row.key_env == name), None) or next(
            (label for label, _, key in _providers() if key == name), "<provider>")
        return f"Run `ziro login {label}` in a terminal."
    return None


def drop_env_copy(name: str) -> bool:
    """Remove ``name`` from the home's ``.env``, and from ``os.environ`` only when its value came from
    there: an exported key is the user's own. True when the file had it."""
    from ziro.state.env_store import env_origin, read_env_file, write_env_file

    from_home = env_origin(name) == "home"  # asked before the file changes
    found = name in read_env_file()
    if found:
        write_env_file({name: ""})
    if from_home:
        os.environ.pop(name, None)
    return found


def save_credential(name: str, value: str) -> Literal["store", "env"]:
    """Save a login. Plaintext ``.env`` is used only on a machine with no credential store at all.
    Any other failure raises ``SecretStoreError`` and nothing is written."""
    from dotenv import dotenv_values
    from ziro.llm.registry import note_credentials_changed
    from ziro.state.env_store import env_origin, write_env_file

    if blocker := sign_in_blocker(name):
        raise SecretStoreError(blocker)
    store = default_store()
    where: Literal["store", "env"] = "store"
    try:
        if key_source() == "keyring" and not store_available() and not store.path.exists():
            _check_name(name)
            if not value or dotenv_values(stream=io.StringIO(f"{name}={value}\n")) != {name: value}:
                raise SecretStoreError("this value cannot be saved in .env")
            from_home = env_origin(name) == "home"
            write_env_file({name: value})
            if from_home:  # the old value; keys are read from the file itself
                os.environ.pop(name, None)
            where = "env"
        else:
            store.set(name, value)
    except OSError as exc:
        raise SecretStoreError(f"the key could not be saved in {store.home} ({type(exc).__name__})") from None
    if where == "store":
        try:
            drop_env_copy(name)
        except OSError as exc:  # the stored login wins over the copy, and the launch notice names it
            logger.warning("{} could not be removed from .env ({})", name, type(exc).__name__)
    note_credentials_changed()
    return where


def delete_credential(name: str) -> bool:
    """Delete a login from the file store and the home's ``.env``. An exported key stays and is used
    again. True when something was deleted."""
    from ziro.llm.registry import note_credentials_changed

    store = default_store()
    try:
        deleted = store.delete(name)
        dropped = drop_env_copy(name)
    except OSError as exc:
        raise SecretStoreError(f"the key could not be deleted in {store.home} ({type(exc).__name__})") from None
    note_credentials_changed()
    return deleted or dropped


PLUGIN_KEYRING_SERVICE = "ziro-plugins"


def keyring_available() -> bool:
    """True only for a real OS credential store. A plaintext or file backend (``keyrings.alt``, or one an
    environment variable selects) does not count: "never plaintext" must hold on a headless box too."""
    try:
        import keyring
        from keyring.backends import chainer, fail, null

        backend = keyring.get_keyring()
        if isinstance(backend, fail.Keyring | null.Keyring):
            return False
        if isinstance(backend, chainer.ChainerBackend):
            # set_password goes to the first child that accepts it
            children = list(backend.backends)
            if not children:
                return False
            backend = children[0]
        return not (type(backend).__module__.startswith("keyrings.alt") or backend.priority < 1)
    except Exception:  # noqa: BLE001, no usable backend is the answer, not an error
        return False


class KeyringPluginSecrets:
    """Sensitive plugin ``userConfig`` values in the OS keyring, one entry per option. The account is
    the home id plus the name (D7), so two homes with the same plugin keep separate secrets; the
    shared pre-F57 account (the bare name) is still read, copied, and deleted."""

    @staticmethod
    def _account(name: str) -> str:
        from ziro.core.paths import resolve_user_root

        return f"{home_id(resolve_user_root(), create=True)}:{name}"

    def available(self) -> bool:
        return keyring_available()

    def get(self, name: str) -> str | None:
        import keyring

        account = self._account(name)
        value = keyring.get_password(PLUGIN_KEYRING_SERVICE, account)
        if value is None:
            value = keyring.get_password(PLUGIN_KEYRING_SERVICE, name)
            if value is not None:
                try:
                    keyring.set_password(PLUGIN_KEYRING_SERVICE, account, value)
                except Exception:  # noqa: BLE001, the value was read: a refused copy must not lose it
                    logger.warning("a plugin option could not be copied to this home's name")
        return value

    def names(self) -> list[str]:
        return []  # a keyring cannot be listed

    def set(self, name: str, value: str) -> None:
        import keyring

        keyring.set_password(PLUGIN_KEYRING_SERVICE, self._account(name), value)

    def delete(self, name: str) -> bool:
        import keyring

        deleted, failure = False, None
        # the legacy name too: unset removed it before F57. Each account is tried on its own, so a
        # broken home id or a refusal on one still removes the other; the first failure is raised after.
        for account in (lambda: self._account(name), lambda: name):
            try:
                acct = account()
                if keyring.get_password(PLUGIN_KEYRING_SERVICE, acct) is not None:
                    keyring.delete_password(PLUGIN_KEYRING_SERVICE, acct)
                    deleted = True
            except Exception as exc:  # noqa: BLE001
                failure = failure or exc
        if failure is not None:
            raise failure
        return deleted


def install() -> None:
    """Make ``CliSecretStore`` the process default, the keyring the plugin secret store, and keep
    ``ZIRO_SECRETS_KEY`` out of children."""
    capture_env_key()
    set_default_secret_store(CliSecretStore())
    set_plugin_secret_store(KeyringPluginSecrets())
    from ziro.redact import redact

    def _patch(record: Record) -> None:
        record["message"] = redact(record["message"])

    logger.configure(patcher=_patch)
    from ziro_cli.homes import record_home

    record_home()


def plaintext_key_notice() -> str | None:
    """The warning the TUI and REPL show while provider keys sit in plaintext in the home's ``.env``
    (saved with no credential store, or before F57), with the command that fixes it."""
    from ziro.state.env_store import provider_key_names, read_env_file, user_env_path

    p = user_env_path()
    names = sorted(provider_key_names() & {k for k, v in read_env_file(p).items() if v})
    if not names:
        return None
    one = len(names) == 1
    what = f"{', '.join(names)} {'is' if one else 'are'} stored in plaintext in {p}."
    if store_available():
        return f"{what} Run `ziro secrets migrate` to encrypt {'it' if one else 'them'}."
    return (f"{what} This machine has no OS credential store. To encrypt {'it' if one else 'them'}, "
            f"set {KEY_ENV} to the output of `ziro secrets keygen` in the environment ziro runs in "
            "(your shell profile, for example), then run `ziro secrets migrate`.")


def _overridden(origin: Literal["exported", "project"]) -> list[tuple[str, str, str, Credential]]:
    """``(label, shown name, key name, winner)`` where the value in the environment came from
    ``origin`` and a different stored or home key is used in its place."""
    from ziro.state.env_store import env_origin

    out = []
    for label, shown, key in _providers():
        value, used = _find(key)
        if used is not None and used.kind in ("stored", "home") and env_origin(key) == origin \
                and value != os.environ.get(key):
            out.append((label, shown, key, used))
    return out


def _login_text(used: Credential) -> str:
    return f"the key from `{used.source}`" if used.source not in ("", "file") else "the login stored in this home"


def overridden_keys() -> list[tuple[str, str]]:
    """``(label, key name)`` where a login in this home wins over a different exported key."""
    return [(label, key) for label, _, key, _ in _overridden("exported")]


def exported_key_advice(label: str, *, retry: bool = False) -> str:
    """Signing out removes a linked entry, so the exported key alone cannot reconnect it."""
    from ziro.llm.custom import linked_entry

    logout = f"`ziro logout {label}`"
    if linked_entry(label):
        return f"To use the exported key, run {logout}, then `ziro login {label} --use-exported`."
    return f"Run {logout} first." if retry else f"To use the exported key, run {logout}."


def key_override_notice() -> tuple[str, list[str]] | None:
    """The one-time text of the TUI and the REPL for the providers in ``overridden_keys`` that were
    not shown yet, and their labels (``ui_prefs.mark_key_notices_shown`` once it is on screen)."""
    from ziro.core.ui_prefs import key_notices_shown

    shown = key_notices_shown()
    lines, labels = [], []
    for label, name, key, used in _overridden("exported"):
        if label in shown:
            continue
        advice = (exported_key_advice(label) if used.source in ("", "file")
                  else "To use the exported key, remove it there.")
        lines.append(f"{name}: ziro now uses {_login_text(used)}, not the exported `{key}`. {advice}")
        labels.append(label)
    return ("\n".join(lines), labels) if lines else None


def check_secrets() -> tuple[int, list[Issue]]:
    """F57 doctor check (``run_doctor(extra_checks=...)``): provider keys still in the home's
    plaintext ``.env``, a key in the environment that a stored login replaces (F61), a source in ``ZIRO_SECRET_STORES`` that does not load, and a
    ``secrets.enc`` that cannot be read."""
    from ziro.config_doctor import Issue
    from ziro.config_doctor import effects as E
    from ziro.state.env_store import provider_key_names, read_env_file, user_env_path

    out: list[Issue] = []
    env_path = user_env_path()
    fix = ("run `ziro secrets migrate` to encrypt it" if store_available()
           else "no OS credential store here: set ZIRO_SECRETS_KEY (`ziro secrets keygen`), then `ziro secrets migrate`")
    plain = {k for k, v in read_env_file(env_path).items() if v}
    for name in sorted(provider_key_names() & plain):
        out.append(Issue(str(env_path), None, "user", "warning", name,
                         f"API key stored in plaintext; {fix}", E.SECRET_PLAINTEXT))
    for file, where_from, overridden in (
            ("environment", "the exported key", _overridden("exported")),
            ("project .env", "the key in the project's .env", _overridden("project"))):
        for _, shown, name, used in overridden:
            out.append(Issue(file, None, "user", "warning", name,
                             f"{shown}: {where_from} is not used, ziro uses {_login_text(used)}", E.KEY_OVERRIDDEN))
    for source in source_names():
        try:
            store = load_source(source)  # a third-party source only has to start: listing may need more rights
            if source == "file" and default_store().path.is_file():
                store.names()
        except SecretStoreError as exc:
            where = str(default_store().path) if source == "file" else STORES_ENV
            out.append(Issue(where, None, "user", "error", source, str(exc), E.SECRETS_UNREADABLE))
        except Exception as exc:  # noqa: BLE001, a third-party source: the type only, its message may quote data
            out.append(Issue(STORES_ENV, None, "user", "error", source,
                             f"secret source {source!r} failed ({type(exc).__name__})", E.SECRETS_UNREADABLE))
    return (0, out)
