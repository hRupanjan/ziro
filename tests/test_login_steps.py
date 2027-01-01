"""F61: the steps of a provider sign-in without a screen: the list, the checks, saving and signing out."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import keyring
import pytest
from keyring.errors import KeyringLocked
from loguru import logger

from ziro.llm.catalog import CATALOG, CatalogEntry, catalog_entry
from ziro.llm.custom import load_custom_providers, provider_ready, save_custom_provider
from ziro.state.env_store import read_env_file
from ziro_cli import secrets_store as cs
from ziro_cli.onboarding import login
from ziro_cli.onboarding.login import check_sign_in, clean_key, ollama_address, provider_rows
from ziro_cli.secrets_store import default_store

MARKER = "made-up-key-MARKER-42"
ADDRESS = "http://127.0.0.1:11434"


@pytest.fixture(autouse=True)
def _clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY",
                 "OPENROUTER_MODEL", "DEEPSEEK_MODEL", "OPENCODE_ZEN_MODEL", "OPENCODE_GO_MODEL", "OLLAMA_MODEL"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(login, "_REFUSED", set())


def _row(provider: str) -> CatalogEntry:
    row = catalog_entry(provider)
    assert row is not None
    return row


def _answer(status: int = 200, body: object = None) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _: httpx.Response(status, json={} if body is None else body))


def _fails(error: Exception) -> httpx.MockTransport:
    def handler(_: httpx.Request) -> httpx.Response:
        raise error

    return httpx.MockTransport(handler)


def _ollama(models: dict[str, list[str]]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": name} for name in models]})
        assert request.url.path == "/api/show"
        return httpx.Response(200, json={"capabilities": models[json.loads(request.content)["model"]]})

    return handler


def _link(provider: str, *models: str) -> None:
    row = _row(provider)
    save_custom_provider(provider, style=row.style, base_url=row.base_url, headers={}, models=list(models),
                         catalog=provider)


# -- the check (7.8) --------------------------------------------------------------------------------


@pytest.mark.parametrize(("provider", "transport", "message", "save"), [
    ("deepseek", _answer(200, {"is_available": True}), "", "yes"),
    ("openrouter", _answer(204), "", "yes"),
    ("deepseek", _answer(401), "DeepSeek refused this key. Copy it again from `https://platform.deepseek.com/api_keys`.",
     "no"),
    ("openai", _answer(403), "OpenAI refused this key. Copy it again from `https://platform.openai.com/api-keys`.", "no"),
    ("deepseek", _answer(200, {"is_available": False}), "The key works, but the account has no balance. "
     "Top up at `https://platform.deepseek.com/top_up`.", "yes"),
    ("deepseek", _answer(503), "DeepSeek has a problem right now (503). Enter again saves the key without a check.",
     "on_repeat"),
    ("opencode-go", _answer(429), "OpenCode Go has a problem right now (429). Enter again saves the key without a check.",
     "on_repeat"),
    ("deepseek", _fails(httpx.ConnectError(MARKER)), "Could not reach DeepSeek. Check your connection. "
     "Enter again saves the key without a check.", "on_repeat"),
    ("deepseek", _answer(404), "DeepSeek answered 404. Ziro may need an update.", "no"),
    ("deepseek", _answer(302), "DeepSeek answered 302. Ziro may need an update.", "no"),
    ("ollama", _fails(httpx.ConnectError("down")), f"Nothing answers at `{ADDRESS}`. Start Ollama, or change the address.",
     "no"),
    ("ollama", _answer(200, {"models": []}), "Ollama has no models yet. Run `ollama pull <model>`, then try again.", "no"),
    ("ollama", httpx.MockTransport(_ollama({"embed": ["embedding"]})),
     "Ollama has no models yet. Run `ollama pull <model>`, then try again.", "no"),
    ("ollama", _answer(404), "Ollama answered 404. Ziro may need an update.", "no"),
    ("ollama", httpx.MockTransport(lambda _: httpx.Response(200, text="<html>")),
     f"What answers at `{ADDRESS}` is not Ollama. Check the address.", "no"),
    ("ollama", httpx.MockTransport(_ollama({"qwen3": ["completion", "tools"]})), "", "yes"),
])
def test_check_results(provider: str, transport: httpx.MockTransport, message: str, save: str) -> None:
    row = _row(provider)
    result = asyncio.run(check_sign_in(row, key=MARKER if row.key_env else "",
                                       base_url=ADDRESS if row.ask_address else "", transport=transport))
    assert (result.message, result.save, result.ok) == (message, save, save == "yes")


@pytest.mark.parametrize("row", CATALOG, ids=lambda row: row.id)
def test_the_key_goes_only_to_the_check_address_in_its_own_header(
        row: CatalogEntry, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "made-up-gateway-token")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"Location": "https://elsewhere.example/"})

    asyncio.run(check_sign_in(row, key=MARKER, transport=httpx.MockTransport(handler)))
    [request] = seen
    assert str(request.url) == (f"{ADDRESS}/api/tags" if row.id == "ollama" else row.check)
    sent = {name: value for name, value in request.headers.items() if MARKER in value}
    assert sent == ({} if row.id == "ollama" else {"x-api-key": MARKER} if row.id == "anthropic"
                    else {"authorization": f"Bearer {MARKER}"})
    assert ("anthropic-version" in request.headers) is (row.id == "anthropic")
    assert "made-up-gateway-token" not in str(request.headers.raw)


@pytest.mark.parametrize(("provider", "save"), [("deepseek", "on_repeat"), ("ollama", "no")])
def test_check_stops_after_8_seconds(provider: str, save: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert login._CHECK_TIMEOUT_S == 8.0
    monkeypatch.setattr(login, "_CHECK_TIMEOUT_S", 0.05)

    async def never(_: httpx.Request) -> httpx.Response:  # httpx's own timeouts start again with every byte
        await asyncio.Event().wait()
        raise AssertionError

    started = time.monotonic()
    result = asyncio.run(check_sign_in(_row(provider), key="k", transport=httpx.MockTransport(never)))
    assert result.save == save and time.monotonic() - started < 5


def test_a_slow_ollama_model_does_not_hide_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login, "_CHECK_TIMEOUT_S", 0.3)
    answer = _ollama({"fast": ["completion", "tools"], "slow": ["completion"]})

    async def handler(request: httpx.Request) -> httpx.Response:
        if b"slow" in request.content:
            await asyncio.Event().wait()
        return answer(request)

    result = asyncio.run(check_sign_in(_row("ollama"), base_url=ADDRESS, transport=httpx.MockTransport(handler)))
    assert result.ok and [m.id for m in result.models] == ["fast", "slow"]


@pytest.mark.parametrize(("pasted", "key"), [
    (" k\n", "k"), ("\r\nk\r\n", "k"), ('"k"', "k"), ("' k '", "k"), ('"k', '"k'),
    ("a b", None), ("a\nb", None), ("k\u00e9y", None), ("k\x00", None), ("", None), (" \n", None), ('""', None),
])
def test_odd_pasted_keys(pasted: str, key: str | None) -> None:
    assert clean_key(pasted) == key
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers["Authorization"])
        return httpx.Response(200, json={})

    result = asyncio.run(check_sign_in(_row("deepseek"), key=pasted, transport=httpx.MockTransport(handler)))
    assert sent == ([f"Bearer {key}"] if key else [])
    assert result.save == ("yes" if key else "no") and (key or result.message == login.ODD_KEY)


@pytest.mark.parametrize("status", [200, 401, 404, 503])
def test_body_is_never_in_the_message(status: int, caplog: pytest.LogCaptureFixture) -> None:
    lines: list[str] = []
    sink = logger.add(lines.append, level="TRACE")
    try:
        with caplog.at_level(logging.DEBUG):
            result = asyncio.run(check_sign_in(_row("deepseek"), key=MARKER, transport=_answer(status, {"error": MARKER})))
    finally:
        logger.remove(sink)
    assert MARKER not in repr(result) + "".join(lines) + caplog.text


@pytest.mark.parametrize(("typed", "root"), [
    (ADDRESS, ADDRESS), (f" {ADDRESS}/ ", ADDRESS), (f"{ADDRESS}/v1", ADDRESS), (f"{ADDRESS}/api/", ADDRESS),
    ("HTTPS://Box.example/ollama/v1", "https://Box.example/ollama"), ("http://[::1]:11434/v1", "http://[::1]:11434"),
])
def test_ollama_address(typed: str, root: str) -> None:
    assert ollama_address(typed) == root


@pytest.mark.parametrize("typed", [
    "", "ftp://box", "127.0.0.1:11434", "http://", "http://user:made-up-pass@box", "http://box:port", "http://[::1",
    "http://box/?a=b", "http://box/#a", "http://a b",
])
def test_refused_ollama_address(typed: str) -> None:
    with pytest.raises(ValueError) as refused:
        ollama_address(typed)
    assert "made-up-pass" not in str(refused.value) and "http://" in str(refused.value)


@pytest.mark.parametrize(("address", "warns"), [
    (ADDRESS, False), ("http://localhost:11434", False), ("http://[::1]:11434", False), ("https://box", False),
    ("http://192.168.1.5:11434", True), ("http://box", True), ("http://127.0.0.1.evil.example", True),
])
def test_address_warning(address: str, warns: bool) -> None:
    assert login.address_warning(address) == (
        "Your chats will travel to this address without encryption." if warns else "")


def test_ollama_models_without_tools_are_last() -> None:
    models = {"a-plain": ["completion"], "embed": ["embedding"], "b-tools": ["completion", "tools"]}
    result = asyncio.run(check_sign_in(_row("ollama"), base_url=f"{ADDRESS}/v1",
                                       transport=httpx.MockTransport(_ollama(models))))
    assert [(m.id, m.tools) for m in result.models] == [("b-tools", True), ("a-plain", False)]


# -- the list (7.1) ---------------------------------------------------------------------------------


def test_nothing_connected_shows_the_groups_in_order() -> None:
    rows = provider_rows()
    assert [(r.group, r.name) for r in rows] == [
        ("popular", "OpenRouter"), ("popular", "Anthropic"), ("popular", "OpenAI"), ("popular", "DeepSeek"),
        ("popular", "OpenCode Zen"), ("popular", "OpenCode Go"), ("local", "Ollama"), ("other", "Something else")]
    assert not any(r.status or r.this_chat or r.is_default or r.own_entry for r in rows)
    assert rows[-1].label == "" and rows[-1].note == "any OpenAI or Anthropic style address"
    assert list(login.GROUP_TITLES.values()) == ["Connected", "Popular", "On this computer", "Other"]


def test_rows_order_and_marks(monkeypatch: pytest.MonkeyPatch) -> None:
    _link("deepseek", "deepseek-flash")
    _link("ollama", "qwen3")
    save_custom_provider("my-corp", style="openai", base_url="https://llm.corp.example/v1", headers={}, models=["m"])
    default_store().set("DEEPSEEK_API_KEY", MARKER)
    default_store().set("MY_CORP_API_KEY", MARKER)
    monkeypatch.setenv("OPENROUTER_API_KEY", MARKER)
    monkeypatch.setenv("OPENCODE_API_KEY", MARKER)  # a key alone connects nothing (D4)
    rows = provider_rows("deepseek")
    assert [(r.label, r.status) for r in rows if r.group == "connected"] == [
        ("openrouter", "using OPENROUTER_API_KEY"), ("deepseek", "signed in"), ("ollama", "connected, no key"),
        ("my-corp", "signed in")]
    assert [r.group for r in rows] == sorted((r.group for r in rows), key=list(login.GROUP_TITLES).index)
    assert [r.label for r in rows if r.this_chat] == ["deepseek"]
    assert [r.label for r in rows if r.is_default] == ["openrouter"]
    assert [(r.label, r.note) for r in rows if r.own_entry] == [("my-corp", "your own entry")]
    login.mark_refused("deepseek")
    assert next(r.status for r in provider_rows() if r.label == "deepseek") == "sign in again"
    assert MARKER not in repr(rows)


def test_own_entry_with_a_catalog_label_is_shown_as_own() -> None:
    save_custom_provider("deepseek", style="openai", base_url="https://api.deepseek.com/v1", headers={}, models=["m"])
    [row] = [r for r in provider_rows() if r.label == "deepseek"]
    assert row.own_entry and row.group == "other" and row.status == ""
    default_store().set("DEEPSEEK_API_KEY", MARKER)
    [row] = [r for r in provider_rows() if r.label == "deepseek"]
    assert row.own_entry and row.group == "connected" and row.status == "signed in"
