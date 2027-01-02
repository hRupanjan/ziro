"""The user env layer: ``~/.ziro/.env`` (F28).

Owns the full layered env load (dev repo ``.env`` / trusted project ``.env`` /
user ``~/.ziro/.env``) so both onboarding and ``ziro.core.config._load_env``
resolve identically. Precedence: real env vars > project > user — enforced by
load order, because ``load_dotenv`` never overrides an existing variable.

MUST NOT import ``ziro.core.config`` (it freezes env at import; the wizard has
to be able to run before config is ever imported)."""
from __future__ import annotations

import io
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from dotenv import dotenv_values, find_dotenv, load_dotenv
from dotenv.parser import parse_stream
from loguru import logger

from ziro.state.fileio import atomic_write_text, file_lock, read_text_retry

if TYPE_CHECKING:
    from ziro.llm.models import ProviderSpec
    from ziro.secrets import SecretStore

# The global default-provider selector, and each provider's key/model env names.
# This is the config-free single source of truth the wizard AND config read.
DEFAULT_PROVIDER_ENV = "ZIRO_LLM_PROVIDER"
PROVIDER_ENV: dict[str, dict[str, str]] = {
    "openrouter": {"key": "OPENROUTER_API_KEY", "model": "OPENROUTER_MODEL"},
    "anthropic": {"key": "ANTHROPIC_API_KEY", "model": "ANTHROPIC_MODEL"},
    "openai": {"key": "OPENAI_API_KEY", "model": "OPENAI_MODEL"},
}

# Model tiers: role-based per-provider defaults. Append here to add a tier —
# the env var name (tier_env_var) and every consumer (token map, wizard
# sections) derive from this list; nothing else names a tier by string
# literal.
MODEL_TIERS: tuple[str, ...] = ("planning", "execution", "fast_execution")


def tier_env_var(provider: str, tier: str) -> str:
    """The env var a model tier reads, e.g. tier_env_var("openrouter", "planning")
    -> "OPENROUTER_PLANNING_MODEL". Pattern-derived so a new provider (already
    requires a PROVIDER_ENV entry) or a new MODEL_TIERS entry needs no other
    code change. The provider goes through ``_env_stem`` so a custom label
    like "openrouter-team" yields the settable "OPENROUTER_TEAM_PLANNING_MODEL";
    built-in names are unchanged."""
    return f"{_env_stem(provider)}_{tier.upper()}_MODEL"


def _env_stem(label: str) -> str:
    """A provider label sanitized into a valid env-var stem: uppercased,
    non-alphanumeric runs collapsed to a single underscore (e.g.
    "my-corp" -> "MY_CORP")."""
    return re.sub(r"[^A-Z0-9]+", "_", label.upper())


def provider_env(provider: str) -> dict[str, str]:
    """The ``{"key", "model"}`` env-var names for ``provider``: the static
    ``PROVIDER_ENV`` entry for a shipped built-in, else derived
    ``<UPPER>_API_KEY``/``<UPPER>_MODEL`` for a dynamic custom label (Task 4
    registers user-defined providers under arbitrary labels not in
    ``PROVIDER_ENV``). An entry linked to the catalog reads the catalog's key name,
    ``""`` for a keyless one. Use this instead of indexing ``PROVIDER_ENV`` directly
    wherever a provider string might be a custom label."""
    if provider in PROVIDER_ENV:
        return PROVIDER_ENV[provider]
    from ziro.llm.custom import linked_entry

    stem = _env_stem(provider)
    row = linked_entry(provider)
    return {"key": row.key_env if row else f"{stem}_API_KEY", "model": f"{stem}_MODEL"}


# The keys the wizard / settings screen may write. Anything else in the file
# is preserved verbatim on merge but never authored by us. Base per-provider
# key/model entries are derived from PROVIDER_ENV (not hardcoded literals) so
# every built-in provider — including future ones — is covered automatically;
# custom labels are authored explicitly by the wizard, never added here.
USER_ENV_KEYS: tuple[str, ...] = (
    "ZIRO_LLM_PROVIDER",
    "ZIRO_REASONING_EFFORT",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
    "DATABASE_URL",
) + tuple(
    entry[field]
    for entry in PROVIDER_ENV.values()
    for field in ("key", "model")
) + tuple(
    tier_env_var(provider, tier)
    for provider in PROVIDER_ENV
    for tier in MODEL_TIERS
)


def _known_providers() -> "dict[str, ProviderSpec]":
    """Built-in labels plus any custom provider registered into the live LLM
    registry (Task 4's ``~/.ziro/custom_providers.json`` labels). Function-local
    import: reading ``ziro.llm.registry`` is torch-free and config-free (every
    provider's ``connection.py`` imports ``ziro.core.config`` only inside its
    ``resolve()``, never at module load — see registry.py/providers/*/__init__.py),
    but env_store must still never import it at module scope (this module loads
    very early, before config/the registry are wanted)."""
    from ziro.llm.registry import _PROVIDERS

    return _PROVIDERS


def default_provider(secret_store: "SecretStore | None" = None) -> str:
    """The global default provider from env; unknown → openrouter (never crash).
    A label registered as a custom provider (Task 4) counts as known. Unset: the first
    built-in provider whose key ``secret_store`` (None: the process default) holds, then the
    first entry of ``custom_providers.json`` that is ready and has a model."""
    from ziro.llm.catalog import catalog_entry
    from ziro.llm.custom import entry_model, load_custom_providers, provider_ready
    from ziro.secrets import get_secret

    p = os.environ.get(DEFAULT_PROVIDER_ENV)
    if p:
        # A catalog provider that is not connected is named, never swapped in silence.
        return p if p in _known_providers() or catalog_entry(p) else "openrouter"
    for name, env in PROVIDER_ENV.items():
        if get_secret(env["key"], secret_store):
            return name
    return next((label for label in load_custom_providers()
                 if label in _known_providers() and provider_ready(label, secret_store) and entry_model(label)),
                "openrouter")


def user_env_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / ".env"


def read_env_file(path: Path | None = None) -> dict[str, str]:
    p = path or user_env_path()
    if not p.is_file():
        return {}
    return {k: v for k, v in dotenv_values(p).items() if v is not None}


_HOME_ENV: dict[Path, tuple[tuple[int, int], dict[str, str]]] = {}  # path -> (mtime and size, values)


def _home_env() -> dict[str, str]:
    """The values in this home's ``.env``, cached until the file changes."""
    path = user_env_path()
    try:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        if path not in _HOME_ENV or _HOME_ENV[path][0] != stamp:
            # python-dotenv reports a line it cannot parse on stderr, and keys are read on the graph thread
            text = "".join(b.original.string for b in parse_stream(io.StringIO(read_text_retry(path))) if not b.error)
            _HOME_ENV[path] = (stamp, {k: v for k, v in dotenv_values(stream=io.StringIO(text)).items() if v})
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:  # the values read before stay in use
        logger.warning("{} could not be read ({})", path, type(exc).__name__)
    return _HOME_ENV[path][1] if path in _HOME_ENV else {}


def home_env_value(name: str) -> str:
    """``name`` in this home's ``.env``, read from the file itself: ``os.environ`` can hold
    another layer's value for the same name."""
    return _home_env().get(name, "")


KeyOrigin = Literal["exported", "home", "project"]
_ORIGINS: dict[str, tuple[str, KeyOrigin]] = {}  # name -> (the value a .env file put in os.environ, which file)


def env_origin(name: str) -> KeyOrigin | None:
    """Where the value now in ``os.environ`` came from, None when unset. A ziro started by ziro
    inherits the home's values, so an equal value counts as the home's."""
    value = os.environ.get(name)
    if not value:
        return None
    recorded = _ORIGINS.get(name)
    if recorded is not None and recorded[0] == value:
        return recorded[1]
    return "home" if home_env_value(name) == value else "exported"


def write_env_file(updates: dict[str, str], path: Path | None = None) -> Path:
    """Merge ``updates`` into the user env file (atomic, under its lock) and nothing else:
    ``os.environ`` stays as it is. An empty value removes the name."""
    p = path or user_env_path()
    with file_lock(p):
        before = read_env_file(p)
        data = {k: v for k, v in {**before, **updates}.items() if v or k not in updates}
        if data != before:
            atomic_write_text(p, "".join(f"{k}={v}\n" for k, v in data.items()), secret=True)
    return p


def persist_env(updates: dict[str, str], *, path: Path | None = None) -> Path:
    """Merge ``updates`` into the user env file (atomic) AND apply them to
    ``os.environ`` so the current process sees them immediately (the engine
    build imports config later and reads correct values). An empty-string
    value clears the key from both.

    F57: a provider API key (``provider_key_names``) goes to the process
    default secret store instead when the host installed a writable one (the
    CLI's encrypted store), and leaves the file. With the plain env default,
    or when the store refuses (no credential store), it is written to the file,
    as before F57. With a store, ``os.environ`` never loses a key the user exported."""
    from ziro.secrets import SecretStoreError, WritableSecretStore, default_secret_store

    p = path or user_env_path()
    default = default_secret_store()
    store = default if path is None and isinstance(default, WritableSecretStore) else None
    secret_names = provider_key_names() if store is not None else set()
    in_file, in_env = dict(updates), dict(updates)
    for key, value in updates.items():
        if store is None or key not in secret_names:
            continue
        if env_origin(key) in ("exported", "project"):
            del in_env[key]
        try:
            if value:
                store.set(key, value)
            else:
                store.delete(key)
        except SecretStoreError as exc:
            logger.warning("{} kept in {}: {}", key, p, exc)
            if value and key in in_env:
                _ORIGINS[key] = (value, "home")
        else:
            in_file[key] = ""
            if key in in_env:
                in_env[key] = ""
    write_env_file(in_file, p)
    for key, value in in_env.items():
        if value:
            os.environ[key] = value
        else:
            os.environ.pop(key, None)
    return p


def provider_key_names() -> set[str]:
    """The env names of the provider API keys ziro resolves itself: each built-in
    provider's and each custom provider's (``custom_providers.json``). These are
    what the secret store holds (F57); any other ``*_API_KEY``, such as one an MCP
    server inherits, stays in ``.env`` and in the environment."""
    from ziro.llm.custom import load_custom_providers

    return {provider_env(p)["key"] for p in (*PROVIDER_ENV, *load_custom_providers())} - {""}


# Only the real process env may set these, never a file layer: ZIRO_PLUGIN_DIRS
# and ZIRO_SECRET_STORES name code to load (a project .env could point them into
# the repo), and ZIRO_SECRETS_KEY decides what key the user's secrets get.
# ZIRO_DATA_LOCATION=project makes ziro believe chats saved in the folder, which a
# clone could ship with approvals already given. The rest say which folder is the
# user's own, which one is the project, and what is trusted: a project's .env could
# name a home inside the repo, whose settings would then count as the user's.
_PROCESS_ONLY_ENV = ("ZIRO_PLUGIN_DIRS", "ZIRO_SECRET_STORES", "ZIRO_SECRETS_KEY",
                     "ZIRO_SECRETS_KEY_SOURCE", "ZIRO_SECRETS_PASSPHRASE", "ZIRO_DATA_LOCATION",
                     "ZIRO_HOME", "ZIRO_TRUST_ALL", "ZIRO_WORKSPACE", "ZIRO_PROJECT", "CLAUDE_CONFIG_DIR")


def load_env_layers() -> None:
    """The single layered env load (F19b trust rules + the F28 user layer).

    Dev checkout → the nearest ``.env`` walking up from the CWD (so dev runs
    from repo subdirectories still find the repo ``.env``; a chdir'd tmp dir
    with no ``.env`` up its tree loads nothing — test isolation); installed →
    the trusted project's ``.env`` if any; then ALWAYS the user ``~/.ziro/.env``
    as the lowest file layer. Real env vars beat every file (no-override)."""
    saved = {name: os.environ.get(name) for name in _PROCESS_ONLY_ENV}
    try:
        _load_env_files()
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _load_env_files() -> None:
    from ziro.core.paths import _is_dev_checkout, find_project_root

    user_env = user_env_path()  # before a project's .env can name another home

    def load(path: Path, origin: KeyOrigin) -> None:
        before = set(os.environ)
        load_dotenv(path)
        for name in set(os.environ) - before:
            _ORIGINS[name] = (os.environ.get(name, ""), origin)

    if _is_dev_checkout():
        # Walk up from the CWD (not the module location) so tests that chdir
        # into a tmp dir stay isolated while repo-subdir runs still find .env.
        found = find_dotenv(usecwd=True)
        if found:
            load(Path(found), "home" if Path(found).resolve() == user_env.resolve() else "project")
    else:
        proj = find_project_root()
        if proj is not None:
            from ziro.core import trust

            if trust.is_trusted(proj):
                load(proj / ".env", "project")
    if user_env.is_file():
        load(user_env, "home")
        # A value inherited from a ziro that loaded this file: record it now, the file can change
        # while this process runs.
        for name, value in _home_env().items():
            if env_origin(name) == "home":
                _ORIGINS[name] = (value, "home")


def resolve_api_key(provider: str | None = None) -> str:
    """The API key for ``provider`` (default: the global default provider) resolved
    from the secret store and any env layer (project ``.env``, exported vars, ``~/.ziro/.env``) — not just
    the user file ``read_env_file`` sees. Empty string when unset. Use THIS (not
    ``read_env_file``) to detect an already-configured key, so a dev-mode key living
    in the repo ``.env`` / the process env is honoured instead of re-prompted."""
    from ziro.secrets import get_secret

    load_env_layers()
    prov = provider if provider in _known_providers() else default_provider()
    return get_secret(provider_env(prov)["key"])


def api_key_present(provider: str | None = None) -> bool:
    """True when ``provider`` (default: the global default provider) is ready: its
    API key is resolvable from any env layer, or it needs none."""
    from ziro.llm.custom import provider_ready

    load_env_layers()
    return provider_ready(provider if provider in _known_providers() else default_provider())
