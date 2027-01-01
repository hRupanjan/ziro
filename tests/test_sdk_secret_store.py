"""F57 (stacked on #289): core reads keys only through the store the host passes."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import ziro.secrets as secrets_mod
from ziro.secrets import EnvSecretStore, SecretStoreError, get_secret

CORE = Path(__file__).resolve().parents[1] / "packages" / "ziro-core" / "src" / "ziro"


class DictStore:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def names(self) -> list[str]:
        return sorted(self.values)


@pytest.fixture
def sdk_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """The SDK's process default (conftest installs the CLI's)."""
    monkeypatch.setattr(secrets_mod, "_default", EnvSecretStore())


@pytest.fixture
def adapter_calls(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Record the store every ``build_adapter`` call receives."""
    seen: list[object] = []

    def fake(*args: object, secret_store: object = None, **kwargs: object) -> MagicMock:
        seen.append(secret_store)
        return MagicMock()

    monkeypatch.setattr("ziro.llm.registry.build_adapter", fake)
    return seen


def test_a_passed_store_is_the_only_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-key")
    assert get_secret("OPENROUTER_API_KEY", DictStore({})) == ""
    assert get_secret("OPENROUTER_API_KEY", DictStore({"OPENROUTER_API_KEY": "t"})) == "t"


def test_two_tenants_resolve_their_own_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core.config import provider_api_key
    from ziro.llm.providers.openrouter.connection import OpenRouterConnection

    monkeypatch.setenv("OPENROUTER_API_KEY", "env-key")
    a, b = DictStore({"OPENROUTER_API_KEY": "key-a"}), DictStore({"OPENROUTER_API_KEY": "key-b"})
    assert OpenRouterConnection().resolve(a).api_key == "key-a"
    assert OpenRouterConnection().resolve(b).api_key == "key-b"
    assert provider_api_key("openrouter", a) == "key-a" and provider_api_key("openrouter", DictStore({})) == ""


def test_routes_count_only_the_stores_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.subagents.routes import credentialed_instances

    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-key")
    monkeypatch.setenv("OPENAI_API_KEY", "env-key")
    assert credentialed_instances(DictStore({"OPENROUTER_API_KEY": "k"})) == ["openrouter"]


def test_llm_builders_pass_the_store_on(adapter_calls: list[object]) -> None:
    from ziro.compaction.models import CompactionConfig
    from ziro.core.config import get_llm, get_reflection_llm, get_summary_llm
    from ziro.hooks.cc import _prompt_llm

    store = DictStore({})
    get_llm("m", provider="openrouter", secret_store=store)
    get_summary_llm(CompactionConfig(), model="m", provider="openrouter", secret_store=store)
    get_reflection_llm(MagicMock(model=None), model="m", provider="openrouter", secret_store=store)
    _prompt_llm("openrouter", store)
    from ziro.graph.graph import _extraction_llm
    from ziro.memory.models import MemoryConfig

    _extraction_llm(MagicMock(provider="openrouter", model="m"), MemoryConfig(), None, None, store)
    assert adapter_calls and all(s is store for s in adapter_calls)


def test_thread_title_uses_the_runners_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core import thread_titles

    seen: dict[str, object] = {}

    def fake_summary_llm(*args: object, **kwargs: object) -> MagicMock:
        seen.update(kwargs)
        llm = MagicMock()

        async def ainvoke(_: object) -> MagicMock:
            return MagicMock(content="A title")

        llm.ainvoke = ainvoke
        return llm

    monkeypatch.setattr(thread_titles, "get_summary_llm", fake_summary_llm)
    monkeypatch.setattr("ziro.state.threads_index.load_index", lambda: {"t": {"title_source": "fallback"}})
    monkeypatch.setattr("ziro.state.threads_index.set_title", lambda *a: None)
    store = DictStore({})
    asyncio.run(thread_titles.maybe_title_thread(
        "t", MagicMock(model="m", provider="openrouter"), "hi", "hello", secret_store=store))
    assert seen["secret_store"] is store


def test_guardrail_llm_backend_reads_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.guardrails.backends import make_backend
    from ziro.guardrails.models import BackendConfig

    monkeypatch.setenv("GUARD_KEY", "env-key")
    built: dict[str, object] = {}
    monkeypatch.setattr("langchain_openai.ChatOpenAI", lambda **kw: built.update(kw) or MagicMock())
    make_backend(BackendConfig(model="m", api_key_env="GUARD_KEY"), DictStore({"GUARD_KEY": "tenant"}))
    assert built["api_key"].get_secret_value() == "tenant"  # type: ignore[attr-defined]


def test_create_agent_hands_its_store_to_the_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro import create_agent

    store = DictStore({})
    agent = create_agent(secret_store=store, user="alice")
    assert agent._spec is not None and agent._spec.secret_store is store
    assert agent._ensure_runner().secret_store is store


def test_the_sdk_default_never_reads_the_file_store(sdk_default: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core.config import provider_api_key
    from ziro_cli.secrets_store import default_store

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    default_store().set("OPENROUTER_API_KEY", "sk-in-the-file")
    assert provider_api_key("openrouter") == ""


def test_persist_env_writes_through_a_writable_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.state.env_store import persist_env, read_env_file
    from ziro_cli.secrets_store import default_store

    persist_env({"OPENROUTER_API_KEY": "sk"})  # conftest's default is the CLI store
    assert default_store().get("OPENROUTER_API_KEY") == "sk" and "OPENROUTER_API_KEY" not in read_env_file()


def test_persist_env_writes_dotenv_with_the_env_default(sdk_default: None) -> None:
    from ziro.state.env_store import persist_env, read_env_file

    persist_env({"OPENROUTER_API_KEY": "sk"})
    assert read_env_file()["OPENROUTER_API_KEY"] == "sk"


def test_persist_env_falls_back_to_dotenv_when_the_store_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.state.env_store import persist_env, read_env_file

    class Broken(DictStore):
        def set(self, name: str, value: str) -> None:
            raise SecretStoreError("no keyring")

        def delete(self, name: str) -> bool:
            raise SecretStoreError("no keyring")

    monkeypatch.setattr(secrets_mod, "_default", Broken({}))
    persist_env({"OPENROUTER_API_KEY": "sk"})
    assert read_env_file()["OPENROUTER_API_KEY"] == "sk"


def test_core_has_no_file_store_left() -> None:
    sources = {p: p.read_text(encoding="utf-8") for p in CORE.rglob("*.py")}
    assert not [p for p, s in sources.items() if re.search(r"^\s*(from|import) cryptography", s, re.M)]
    assert not [p for p, s in sources.items() if re.search(r"^\s*(from|import) keyring", s, re.M)]
    assert "entry_points" not in sources[CORE / "secrets.py"]


def test_every_store_less_key_read_is_reviewed() -> None:
    """A ``get_secret(name)`` with no store reads the process default. These are the reviewed
    ones (catalogs, voice, CLI-facing helpers); a new one must be added here on purpose."""
    found = set()
    for p in CORE.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        for m in re.finditer(r"(?<!def )get_secret\(", text):
            depth, i, args = 1, m.end(), ""
            while depth:  # the call's arguments, nested brackets included
                c = text[i]
                depth += c in "([{"
                depth -= c in ")]}"
                args += c if depth else ""
                i += 1
            top = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", "", args)  # drop one level of nesting
            if "," not in top:
                found.add((p.relative_to(CORE).as_posix(), args.strip()))
    assert found == {
        ("core/config.py", '"OPENROUTER_API_KEY"'),
        ("state/env_store.py", 'provider_env(prov)["key"]'),
        ("voice/backends.py", "self._cfg.stt_api_key_env"),
        ("voice/backends.py", "self._cfg.tts_api_key_env"),
        ("llm/custom.py", "self._key_env"),
        ("llm/catalog_models.py", "self._key_env"),
        ("llm/providers/openai/catalog.py", '"OPENAI_API_KEY"'),
        ("llm/providers/anthropic/catalog.py", '"ANTHROPIC_API_KEY"'),
        # F57 grants: MCP servers and run_shell are built per process, not per agent
        ("tools/mcp_client.py", "name"),
        ("tools/shell.py", "n"),
    }



# -- plugin secrets go through the host's PluginSecretStore ---------------------------------------


class DictPluginStore(DictStore):
    def __init__(self) -> None:
        super().__init__({})
        self.up = True

    def available(self) -> bool:
        return self.up

    def set(self, name: str, value: str) -> None:
        self.values[name] = value

    def delete(self, name: str) -> bool:
        return self.values.pop(name, None) is not None


@pytest.fixture
def token_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin
    from ziro.plugins.registry import PluginRegistry
    from ziro.plugins.user_config import parse_user_config

    schema, errors = parse_user_config(
        {"TOKEN": {"type": "string", "title": "T", "description": "d", "sensitive": True}})
    assert errors == []
    reg = PluginRegistry()
    reg.add(Plugin(id="mkt/lf", name="lf", user_config_schema=schema))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)


def test_plugin_secrets_use_the_hosts_store(token_plugin: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.plugins import user_config as uc

    store = DictPluginStore()
    monkeypatch.setattr(secrets_mod, "_plugin_store", store)
    uc.set_value("mkt/lf", "TOKEN", "sk-1")
    assert store.values == {"mkt/lf:TOKEN": "sk-1"}
    assert uc.get_values("mkt/lf", include_sensitive=True)["TOKEN"] == "sk-1"
    uc.unset_value("mkt/lf", "TOKEN")
    assert store.values == {}
    uc.set_value("mkt/lf", "TOKEN", "sk-2")
    uc.forget_plugin("mkt/lf")
    assert store.values == {}


def test_an_unavailable_store_refuses_like_a_missing_keyring(token_plugin: None,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.plugins import user_config as uc

    store = DictPluginStore()
    monkeypatch.setattr(secrets_mod, "_plugin_store", store)
    uc.set_value("mkt/lf", "TOKEN", "sk-1")
    store.up = False
    assert not uc.secret_store_available()
    assert "TOKEN" not in uc.get_values("mkt/lf", include_sensitive=True)
    with pytest.raises(uc.UserConfigError, match="could not be removed"):
        uc.unset_value("mkt/lf", "TOKEN")


def test_no_plugin_store_holds_no_sensitive_options(token_plugin: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.plugins import user_config as uc

    monkeypatch.setattr(secrets_mod, "_plugin_store", None)  # the SDK default
    with pytest.raises(uc.UserConfigError, match=uc.NO_CREDENTIAL_STORE):
        uc.set_value("mkt/lf", "TOKEN", "sk")
    assert "TOKEN" not in uc.get_values("mkt/lf", include_sensitive=True)
    uc.forget_plugin("mkt/lf")  # never raises
