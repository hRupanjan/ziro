"""The providers ziro knows by name (F61): data only.

Connecting one of them writes a small linked entry to ``custom_providers.json``
(``ziro.llm.custom``); the three ``builtin`` rows have their own adapters and are
never written there. Imports neither config nor an SDK, because ``env_store`` and
onboarding read it before config exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class CatalogEntry:
    id: str  # also the label in custom_providers.json
    name: str  # shown in the list
    group: Literal["popular", "local"]
    note: str  # one short line beside the name
    sign_in: Literal["key", "none"]
    style: Literal["openai", "anthropic"]
    base_url: str
    key_env: str = ""  # empty when sign_in is "none"
    key_url: str = ""  # the page where a user makes a key
    check: str = ""  # the free request that tests the sign-in
    models: Literal["openai", "anthropic", "deepseek", "opencode", "ollama"] = "openai"  # list shape
    models_url: str = ""
    suggested_model: str = ""  # empty: the user must pick
    ask_address: bool = False  # the user's own server: check and models_url are paths on its root
    builtin: bool = False  # a native provider: never written to the file
    bearer: bool = False  # the key goes in Authorization: Bearer, also in the anthropic style


CATALOG: tuple[CatalogEntry, ...] = (
    CatalogEntry(
        id="openrouter", name="OpenRouter", group="popular", note="many models, one key",
        sign_in="key", style="openai", base_url="https://openrouter.ai/api/v1",
        key_env="OPENROUTER_API_KEY", key_url="https://openrouter.ai/keys",
        check="https://openrouter.ai/api/v1/key", builtin=True,
    ),
    CatalogEntry(
        id="anthropic", name="Anthropic", group="popular", note="Claude models",
        sign_in="key", style="anthropic", base_url="https://api.anthropic.com",
        key_env="ANTHROPIC_API_KEY", key_url="https://platform.claude.com/keys/api-keys",
        check="https://api.anthropic.com/v1/models", models="anthropic", builtin=True,
    ),
    CatalogEntry(
        id="openai", name="OpenAI", group="popular", note="GPT models",
        sign_in="key", style="openai", base_url="https://api.openai.com/v1",
        key_env="OPENAI_API_KEY", key_url="https://platform.openai.com/api-keys",
        check="https://api.openai.com/v1/models", builtin=True,
    ),
    CatalogEntry(
        id="deepseek", name="DeepSeek", group="popular", note="DeepSeek models",
        sign_in="key", style="anthropic", base_url="https://api.deepseek.com/anthropic",
        key_env="DEEPSEEK_API_KEY", key_url="https://platform.deepseek.com/api_keys",
        check="https://api.deepseek.com/user/balance",
        models="deepseek", models_url="https://api.deepseek.com/models", suggested_model="deepseek-flash",
    ),
    CatalogEntry(
        id="opencode-zen", name="OpenCode Zen", group="popular", note="many models, pay as you go",
        sign_in="key", style="anthropic", base_url="https://opencode.ai/inference/anthropic",
        key_env="OPENCODE_API_KEY", key_url="https://opencode.ai/console",
        check="https://opencode.ai/inference/v1/models",
        models="opencode", models_url="https://opencode.ai/inference/v1/models", bearer=True,
    ),
    CatalogEntry(
        id="opencode-go", name="OpenCode Go", group="popular", note="many models, monthly plan",
        sign_in="key", style="anthropic", base_url="https://opencode.ai/inference/go/anthropic",
        key_env="OPENCODE_API_KEY", key_url="https://opencode.ai/console",
        check="https://opencode.ai/inference/go/v1/models",
        models="opencode", models_url="https://opencode.ai/inference/go/v1/models", bearer=True,
    ),
    CatalogEntry(
        id="ollama", name="Ollama", group="local", note="models on your own computer",
        sign_in="none", style="openai", base_url="http://127.0.0.1:11434/v1",
        check="/api/tags", models="ollama", models_url="/api/tags", ask_address=True,
    ),
)

_BY_ID = {row.id: row for row in CATALOG}


def catalog_entry(provider_id: str) -> CatalogEntry | None:
    return _BY_ID.get(provider_id)


def catalog_key_names() -> frozenset[str]:
    """The env names of every key a catalog provider reads."""
    return frozenset(row.key_env for row in CATALOG if row.key_env)
