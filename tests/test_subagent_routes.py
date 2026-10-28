"""F43 phase 3: subagent routes (``instance:tier``), validation and the menu."""

from __future__ import annotations

import pytest

import ziro.core.config  # noqa: F401  (import loads .env; must run before the fixture's delenv)
from ziro.llm.capabilities import ModelCapabilities
from ziro.llm.providers.openrouter import catalog
from ziro.llm.providers.openrouter.catalog import ModelSpec
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.routes import (
    Refusal,
    Route,
    enumerate_routes,
    legal_routes,
    refusal_text,
    render_route_menu,
    validate_route,
)

_FULL = frozenset({"tools", "reasoning", "image_url"})


@pytest.fixture(autouse=True)
def _seed(monkeypatch):
    monkeypatch.setattr(
        catalog,
        "_CATALOG",
        {
            "o/plan": ModelSpec("o/plan", 200000, 8192, _FULL),
            "o/exec": ModelSpec("o/exec", 200000, 8192, _FULL),
            "o/fast": ModelSpec("o/fast", 200000, 8192, _FULL),
            "o/blind": ModelSpec("o/blind", None, None, frozenset({"tools"})),
            "o/notools": ModelSpec("o/notools", 200000, 8192, frozenset({"reasoning"})),
        },
    )
    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "o/plan")
    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "o/exec")
    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "o/fast")
    monkeypatch.setenv("ANTHROPIC_PLANNING_MODEL", "claude-opus-4-8")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def _register_acme(monkeypatch):
    from ziro.llm import registry
    from ziro.llm.custom import CustomCapabilities, CustomConnection
    from ziro.llm.models import ProviderSpec

    monkeypatch.setitem(
        registry._PROVIDERS,
        "acme",
        ProviderSpec(
            name="acme",
            adapter_loader=lambda: object,
            capabilities=CustomCapabilities(label="acme", style="openai", base_url="", headers={}, models=["x"]),
            connection=CustomConnection("acme", "", {}),
        ),
    )


def _check(raw, effort=None, *, requires=(), policy=None, parent="openrouter", default_model=None):
    return validate_route(
        raw,
        effort,
        requires=requires,
        policy=policy or SpawnPolicy(),
        parent_provider=parent,
        default_model=default_model,
    )


def test_enumerate_routes_credentialed_times_tiers(monkeypatch):
    names = [r.name for r in enumerate_routes(SpawnPolicy())]
    assert names == [
        "openrouter:planning",
        "openrouter:execution",
        "openrouter:fast_execution",
        "anthropic:planning",
        "anthropic:execution",
        "anthropic:fast_execution",
    ]
    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "o/notools")
    assert "openrouter:execution" not in [r.name for r in enumerate_routes(SpawnPolicy())]
    assert enumerate_routes(SpawnPolicy(routing={"enabled": False})) == []
    narrow = SpawnPolicy(routing={"allowed_providers": ["anthropic"], "allowed_tiers": ["planning"]})
    assert [r.name for r in enumerate_routes(narrow)] == ["anthropic:planning"]


def test_parse_normalises_and_refuses():
    r = _check(" anthropic:Planning ")
    assert isinstance(r, Route)
    assert r.name == "anthropic:planning"
    assert r.model == "claude-opus-4-8"
    bare = _check("planning")
    assert isinstance(bare, Route) and bare.name == "openrouter:planning"
    for raw in ("anthropic:planning:x", "anthropic/claude-opus", "openrouter:o/plan", ""):
        out = _check(raw)
        assert isinstance(out, Refusal) and out.check == "parse", raw


def test_each_check_refuses(monkeypatch):
    def check_of(*a, **k):
        out = _check(*a, **k)
        assert isinstance(out, Refusal), out
        return out.check

    assert check_of("openai:planning") == "credential"
    assert check_of("openrouter:planning", policy=SpawnPolicy(routing={"enabled": False})) == "policy"
    tiers = SpawnPolicy(routing={"allowed_tiers": ["fast_execution"]})
    assert check_of("openrouter:planning", policy=tiers) == "policy"
    assert check_of("openrouter:planning", "extreme") == "effort"
    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "o/blind")
    assert check_of("openrouter:planning", requires=("vision",)) == "requires"
    assert check_of("openrouter:planning", "high") == "effort"
    assert isinstance(_check("openrouter:planning", "off"), Route)
    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "o/notools")
    assert check_of("openrouter:planning") == "tools"


def test_unknown_tools_passes_unknown_requires_fails(monkeypatch):
    _register_acme(monkeypatch)
    assert isinstance(_check("acme:planning"), Route)
    out = _check("acme:planning", requires=("reasoning",))
    assert isinstance(out, Refusal) and out.check == "requires"


def test_routing_disabled_still_accepts_effort():
    r = _check(None, "low", policy=SpawnPolicy(routing={"enabled": False}), default_model="o/exec")
    assert isinstance(r, Route)
    assert r.tier == "default"


def test_requires_vision_hides_routes(monkeypatch):
    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "o/blind")
    routes = enumerate_routes(SpawnPolicy())
    assert any(r.model == "o/blind" for r in routes)
    legal = legal_routes(routes, ("vision",))
    assert all(r.model != "o/blind" for r in legal)
    text = refusal_text("scout", Refusal("requires", "x"), legal)
    assert text.startswith("[route refused: requires] x. Legal routes for scout: ")
    assert "anthropic:planning" in text


def test_credential_removed_mid_session_fails_closed(monkeypatch):
    assert isinstance(_check("anthropic:planning"), Route)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    out = _check("anthropic:planning")
    assert isinstance(out, Refusal) and out.check == "credential"


def test_menu_cap_and_grouping():
    caps = ModelCapabilities(
        vision=None,
        reasoning=True,
        tools=True,
        long_context=True,
        context_length=200000,
        max_output=None,
        sources={},
    )
    routes = [
        Route(f"i{i}", tier, "m", caps)
        for i in range(1, 10)
        for tier in ("planning", "execution", "fast_execution")
    ]
    lines = render_route_menu(routes).splitlines()
    assert lines[0] == 'Routes (route="instance:tier"):'
    assert "  i1:planning -> m · 200k · reasoning ✓ vision ?" in lines
    assert sum(" -> " in line for line in lines) == 24
    assert lines[-1] == "  i9: +3 more"


def test_menu_renders_unknown_when_catalog_empty(monkeypatch):
    monkeypatch.setattr(catalog, "_CATALOG", {})
    menu = render_route_menu(enumerate_routes(SpawnPolicy()))
    assert "openrouter:planning -> o/plan · ? · reasoning ? vision ?" in menu
