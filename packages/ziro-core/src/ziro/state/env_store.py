"""The user env layer: ``~/.ziro/.env`` (F28).

Owns the full layered env load (dev repo ``.env`` / trusted project ``.env`` /
user ``~/.ziro/.env``) so both onboarding and ``ziro.core.config._load_env``
resolve identically. Precedence: real env vars > project > user — enforced by
load order, because ``load_dotenv`` never overrides an existing variable.

MUST NOT import ``ziro.core.config`` (it freezes env at import; the wizard has
to be able to run before config is ever imported)."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import dotenv_values, find_dotenv, load_dotenv
from loguru import logger

from ziro.state.fileio import atomic_write_text

if TYPE_CHECKING:
    from ziro.llm.models import ProviderSpec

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
    ``PROVIDER_ENV``). Use this instead of indexing ``PROVIDER_ENV`` directly
    wherever a provider string might be a custom label."""
    if provider in PROVIDER_ENV:
        return PROVIDER_ENV[provider]
    stem = _env_stem(provider)
    return {"key": f"{stem}_API_KEY", "model": f"{stem}_MODEL"}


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


def default_provider() -> str:
    """The global default provider from env; unknown → openrouter (never crash).
    A label registered as a custom provider (Task 4) counts as known."""
    p = os.environ.get(DEFAULT_PROVIDER_ENV, "openrouter")
    return p if p in _known_providers() else "openrouter"


def user_env_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / ".env"


def read_env_file(path: Path | None = None) -> dict[str, str]:
    p = path or user_env_path()
    if not p.is_file():
        return {}
    return {k: v for k, v in dotenv_values(p).items() if v is not None}


def persist_env(updates: dict[str, str], *, path: Path | None = None) -> Path:
    """Merge ``updates`` into the user env file (atomic) AND apply them to
    ``os.environ`` so the current process sees them immediately (the engine
    build imports config later and reads correct values). An empty-string
    value clears the key from both.

    F57: a provider API key (``provider_key_names``) goes to the home's
    encrypted secret store instead, and leaves both the file and ``os.environ``.
    With no credential store and no ``ZIRO_SECRETS_KEY`` it is written to the
    file, as before; front-ends then show ``plaintext_key_notice()``."""
    from ziro.secrets import SecretStoreError, default_store

    p = path or user_env_path()
    data = read_env_file(p)
    secret_names = provider_key_names() if path is None else set()
    for key, value in updates.items():
        if key in secret_names:
            try:
                if value:
                    default_store().set(key, value)
                else:
                    default_store().delete(key)
            except SecretStoreError as exc:
                logger.warning("{} kept in {}: {}", key, p, exc)
            else:
                data.pop(key, None)
                os.environ.pop(key, None)
                continue
        if value:
            data[key] = value
            os.environ[key] = value
        else:
            data.pop(key, None)
            os.environ.pop(key, None)
    lines = "".join(f"{k}={v}\n" for k, v in data.items())
    atomic_write_text(p, lines, secret=True)
    return p


def provider_key_names() -> set[str]:
    """The env names of the provider API keys ziro resolves itself: each built-in
    provider's and each custom provider's (``custom_providers.json``). These are
    what the secret store holds (F57); any other ``*_API_KEY``, such as one an MCP
    server inherits, stays in ``.env`` and in the environment."""
    from ziro.llm.custom import load_custom_providers

    return {provider_env(p)["key"] for p in (*PROVIDER_ENV, *load_custom_providers())}


def plaintext_key_notice() -> str | None:
    """The warning front-ends show while provider keys sit in plaintext in the
    home's ``.env`` (saved with no credential store, or before F57), with the
    command that fixes it. None when there are none."""
    from ziro.secrets import KEY_ENV, store_available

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


# Only the real process env may set these, never a file layer: ZIRO_PLUGIN_DIRS
# and ZIRO_SECRET_STORES name code to load (a project .env could point them into
# the repo), and ZIRO_SECRETS_KEY decides what key the user's secrets get.
_PROCESS_ONLY_ENV = ("ZIRO_PLUGIN_DIRS", "ZIRO_SECRET_STORES", "ZIRO_SECRETS_KEY")


def load_env_layers() -> None:
    """The single layered env load (F19b trust rules + the F28 user layer).

    Dev checkout → the nearest ``.env`` walking up from the CWD (so dev runs
    from repo subdirectories still find the repo ``.env``; a chdir'd tmp dir
    with no ``.env`` up its tree loads nothing — test isolation); installed →
    the trusted project's ``.env`` if any; then ALWAYS the user ``~/.ziro/.env``
    as the lowest file layer. Real env vars beat every file (no-override)."""
    from ziro.secrets import capture_env_key

    saved = {name: os.environ.get(name) for name in _PROCESS_ONLY_ENV}
    try:
        _load_env_files()
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        capture_env_key()  # after the restore: the key leaves os.environ, children never inherit it


def _load_env_files() -> None:
    from ziro.core.paths import _is_dev_checkout, find_project_root

    if _is_dev_checkout():
        # Walk up from the CWD (not the module location) so tests that chdir
        # into a tmp dir stay isolated while repo-subdir runs still find .env.
        found = find_dotenv(usecwd=True)
        if found:
            load_dotenv(found)
    else:
        proj = find_project_root()
        if proj is not None:
            from ziro.core import trust

            if trust.is_trusted(proj):
                load_dotenv(proj / ".env")
    user_env = user_env_path()
    if user_env.is_file():
        load_dotenv(user_env)


def resolve_api_key(provider: str | None = None) -> str:
    """The API key for ``provider`` (default: the global default provider) resolved
    from ANY env layer (project ``.env``, exported vars, ``~/.ziro/.env``) — not just
    the user file ``read_env_file`` sees. Empty string when unset. Use THIS (not
    ``read_env_file``) to detect an already-configured key, so a dev-mode key living
    in the repo ``.env`` / the process env is honoured instead of re-prompted."""
    from ziro.secrets import get_secret

    load_env_layers()
    prov = provider if provider in _known_providers() else default_provider()
    return get_secret(provider_env(prov)["key"])


def api_key_present(provider: str | None = None) -> bool:
    """True when the API key for ``provider`` (default: the global default
    provider) is resolvable from any env layer."""
    return bool(resolve_api_key(provider))
