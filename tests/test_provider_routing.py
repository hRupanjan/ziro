"""Provider routing: a side call (thread title, summary, reflection) and the headless key check use
the provider the agent runs on, never the OpenRouter default. No network: the adapter factory is
recorded, never built."""
import asyncio
import sys
import types

import pytest

import ziro.llm.custom as custom
import ziro.llm.registry as registry

_KEYS = ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ACME_API_KEY", "ZIRO_LLM_PROVIDER",
         "OPENAI_BASE_URL", "OPENAI_MODEL", "OPENROUTER_MODEL")


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    for k in _KEYS:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


class _Adapter:
    async def ainvoke(self, _prompt):
        from langchain_core.messages import AIMessage

        return AIMessage(content="Launch Week Plan")


@pytest.fixture
def built(env):
    """Every ``build_adapter`` call as (provider, base_url, api_key, model); the real connection
    resolver runs, so the URL and key are the ones a real request would carry."""
    seen: list[tuple[str, str | None, str, str]] = []

    def fake(provider, *, model, **_kw):
        spec = registry.get_provider(provider)
        conn = spec.connection.resolve()
        seen.append((spec.name, conn.base_url, conn.api_key, model))
        return _Adapter()

    env.setattr(registry, "build_adapter", fake)
    return seen


class _Profile:
    def __init__(self, provider=None, model=None):
        self.provider, self.model = provider, model

    def load_compaction_config(self):
        from ziro.compaction.models import CompactionConfig

        return CompactionConfig()


def _title(profile, **kw):
    from ziro.core.thread_titles import maybe_title_thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("t1", "u", "default", "plan my launch week")
    asyncio.run(maybe_title_thread("t1", profile, "plan my launch week", "sure", **kw))
    return ti.load_index()["t1"]


def test_title_goes_to_the_agents_provider_not_openrouter(env, built):
    env.setenv("OPENAI_API_KEY", "sk-openai")
    env.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    entry = _title(_Profile(provider="openai", model="gpt-4o-mini"))
    assert entry["title"] == "Launch Week Plan"
    assert built == [("openai", "http://127.0.0.1:9/v1", "sk-openai", "gpt-4o-mini")]
    assert all("openrouter" not in (b[1] or "") and b[0] != "openrouter" for b in built)


def test_title_uses_the_sessions_live_pair_over_the_agent_pin(env, built):
    env.setenv("OPENAI_API_KEY", "sk-openai")
    env.setenv("ANTHROPIC_API_KEY", "sk-ant")
    _title(_Profile(provider="anthropic", model="claude-x"), provider="openai", model="gpt-4o-mini")
    assert [b[0] for b in built] == ["openai"] and built[0][2] == "sk-openai"


def test_title_on_a_custom_provider(env, built, tmp_path):
    f = tmp_path / "home" / "custom_providers.json"
    f.parent.mkdir()
    f.write_text('{"acme": {"style": "openai", "base_url": "http://127.0.0.1:9/acme", '
                 '"headers": {}, "models": ["acme-sm"]}}', encoding="utf-8")
    env.setenv("ACME_API_KEY", "sk-acme")
    providers: dict = {}
    custom.register_custom_providers(providers)
    env.setitem(registry._PROVIDERS, "acme", providers["acme"])
    _title(_Profile(provider="acme", model="acme-sm"))
    assert built == [("acme", "http://127.0.0.1:9/acme", "sk-acme", "acme-sm")]


def test_unresolved_provider_resolves_to_the_default_pair(env, built):
    from ziro.core.config import get_default_model

    env.setenv("OPENROUTER_API_KEY", "sk-or")
    _title(_Profile())
    assert built == [("openrouter", "https://openrouter.ai/api/v1", "sk-or", get_default_model("openrouter"))]


def test_unresolved_provider_follows_the_global_default_with_its_own_model(env, built):
    env.setenv("ZIRO_LLM_PROVIDER", "openai")
    env.setenv("OPENAI_API_KEY", "sk-openai")
    env.setenv("OPENAI_MODEL", "gpt-4o-mini")
    _title(_Profile())
    assert [(b[0], b[3]) for b in built] == [("openai", "gpt-4o-mini")]


def test_a_model_pinned_for_another_provider_is_not_sent_to_this_one(env, built):
    env.setenv("OPENAI_API_KEY", "sk-openai")
    env.setenv("OPENAI_MODEL", "gpt-4o-mini")
    _title(_Profile(provider="openai", model="claude-sonnet-4-5"))
    assert built[0][0] == "openai" and built[0][3] == "gpt-4o-mini"


def test_reflection_llm_uses_the_agents_provider(env, built):
    from ziro.core.config import get_reflection_llm
    from ziro.memory.models import MemoryConfig

    env.setenv("ANTHROPIC_API_KEY", "sk-ant")
    env.setenv("ZIRO_LLM_PROVIDER", "anthropic")
    get_reflection_llm(MemoryConfig(), None)  # agent pins no provider: the global default, not OpenRouter
    assert [b[0] for b in built] == ["anthropic"]


# --- the headless key -------------------------------------------------------------------------


@pytest.mark.parametrize(("provider", "var"), [("openai", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY"),
                                               ("openrouter", "OPENROUTER_API_KEY")])
def test_headless_problem_names_the_resolved_providers_variable(env, provider, var):
    from ziro.core import agent_profiles
    from ziro.core.config import headless_problem

    env.setattr(agent_profiles, "get_agent_profile", lambda agent: types.SimpleNamespace(provider=provider, model=None))
    assert headless_problem().startswith(f"{var} is not set.")
    env.setenv(var, "k")
    assert headless_problem() is None


def test_headless_problem_follows_the_global_default_when_the_agent_pins_none(env):
    from ziro.core import agent_profiles
    from ziro.core.config import headless_problem

    env.setattr(agent_profiles, "get_agent_profile", lambda agent: types.SimpleNamespace(provider=None, model=None))
    env.setenv("ZIRO_LLM_PROVIDER", "openai")
    env.setenv("OPENROUTER_API_KEY", "a-key-for-another-provider")
    assert headless_problem().startswith("OPENAI_API_KEY is not set.")


def _run_p(env, monkeypatch_provider, capsys, calls):
    from ziro.core import agent_profiles
    import ziro.runtime.runner as runner_mod
    from ziro_cli import main as cli_main

    async def fake_print_once(**kw):
        calls.append(kw)
        return {"reply": "the reply", "thread_id": "t", "agent_id": "default"}

    env.setattr(agent_profiles, "get_agent_profile",
                lambda agent: types.SimpleNamespace(provider=monkeypatch_provider, model=None))
    env.setattr(runner_mod, "print_once", fake_print_once)
    env.setattr(sys, "argv", ["ziro", "--user", "u", "-p", "hi"])
    try:
        cli_main.main()
    except SystemExit as e:
        return e.code, capsys.readouterr()
    return 0, capsys.readouterr()


def test_p_with_only_the_openai_key_reaches_the_model_call(env, capsys):
    env.setenv("OPENAI_API_KEY", "sk-openai")
    calls: list = []
    code, out = _run_p(env, "openai", capsys, calls)
    assert code == 0 and len(calls) == 1 and "the reply" in out.out


def test_p_with_no_key_names_the_resolved_providers_variable(env, capsys):
    calls: list = []
    code, out = _run_p(env, "openai", capsys, calls)
    assert code == 1 and calls == []
    assert "OPENAI_API_KEY is not set" in out.err and "OPENROUTER" not in out.err


def test_p_on_openrouter_is_unchanged(env, capsys):
    calls: list = []
    code, out = _run_p(env, "openrouter", capsys, calls)
    assert code == 1 and "OPENROUTER_API_KEY is not set" in out.err
    env.setenv("OPENROUTER_API_KEY", "sk-or")
    code, _ = _run_p(env, "openrouter", capsys, calls)
    assert code == 0 and len(calls) == 1
