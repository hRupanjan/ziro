"""F61 provider screens, with real saves and no network."""
from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from textual.app import App
from textual.events import Paste
from textual.pilot import Pilot
from textual.widgets import Input, OptionList, Static

from ziro.llm import registry
from ziro.llm.custom import load_custom_providers, provider_ready
from ziro_cli.onboarding import login
from ziro_cli.secrets_store import stored_login
from ziro_cli.tui.screens.info_modals import ModelPickerModal
from ziro_cli.tui.screens.login import KeyScreen, OllamaScreen, ProviderListScreen, ProviderMenuScreen, SignOutScreen

MARKER = "made-up-MARKER-9876"


@pytest.fixture(autouse=True)
def clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("ziro.core.ui_prefs.PREFS_PATH", tmp_path / "prefs.json")
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY",
                 "OPENCODE_API_KEY", "ZIRO_LLM_PROVIDER", "DEEPSEEK_MODEL", "OLLAMA_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(registry, "_PROVIDERS", registry._PROVIDERS.copy())
    monkeypatch.setattr(login, "_REFUSED", set())

    def models(provider: str) -> list[str]:
        assert threading.current_thread() is not threading.main_thread()
        return ["one", "two"]

    monkeypatch.setattr("ziro.llm.capabilities.list_models", models)
    for client in (httpx.Client, httpx.AsyncClient):
        monkeypatch.setattr(client, "_transport_for_url", lambda *_: httpx.MockTransport(lambda r: httpx.Response(200)))


async def until(pilot: Pilot, condition: Callable[[], object]) -> None:
    async with asyncio.timeout(6):
        while not condition():
            await pilot.pause()


class Host(App[None]):
    def __init__(self, screen: ProviderListScreen) -> None:
        super().__init__()
        self.providers = screen
        self.results: list[tuple[str, str] | None] = []

    def on_mount(self) -> None:
        self.push_screen(self.providers, self.results.append)


def status(app: App) -> str:
    return str(app.screen.query_one("#login-status", Static).content)


async def test_enter_enter_switches_to_a_connected_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", MARKER)
    app = Host(ProviderListScreen(active=("openai", "two")))
    async with app.run_test(size=(55, 18)) as pilot:
        await until(pilot, lambda: app.screen.query_one(OptionList).option_count)
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ProviderMenuScreen))
        assert app.screen.query_one(OptionList).option_count == 2
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal) and app.screen.query_one(OptionList).option_count)
        await pilot.press("enter")
        await until(pilot, lambda: app.results)
        assert app.results == [("openai", "two")]


@pytest.mark.parametrize("code", [200, 503, 401])
async def test_paste_check_save_then_models(code: int, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers["Authorization"])
        return httpx.Response(code, text=MARKER)

    monkeypatch.setattr(httpx.AsyncClient, "_transport_for_url", lambda *_: httpx.MockTransport(answer))
    app = Host(ProviderListScreen())
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app.screen.query_one(OptionList).option_count)
        app.screen.post_message(Paste(MARKER))
        await pilot.press(*"deep", "enter")
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        key = app.screen.query_one(Input)
        key.post_message(Paste('\n "' + MARKER + '" \n'))
        await pilot.pause()
        assert key.password and "9876" not in app.export_screenshot()
        await pilot.press("enter")
        if code != 200:
            await until(pilot, lambda: "refused" in status(app) or "503" in status(app))
            assert "9876" not in app.export_screenshot() and not provider_ready("deepseek")
            if code == 401:
                await pilot.press("escape")
                assert not key.value
                return
            await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal))
        assert calls == [f"Bearer {MARKER}"]
        assert not key.value and stored_login("DEEPSEEK_API_KEY") == MARKER
        await pilot.press("escape")
        await until(pilot, lambda: app.results)
        assert app.results == [None] and provider_ready("deepseek")


async def test_esc_during_the_check_saves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    checking = asyncio.Event()
    release = asyncio.Event()

    async def late(*args: object, **kwargs: object) -> login.CheckResult:
        checking.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            pass
        return login.CheckResult(True, "", "yes")

    monkeypatch.setattr(login, "check_sign_in", late)
    app = Host(ProviderListScreen(start="deepseek"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        key = app.screen.query_one(Input)
        key.value = MARKER
        await pilot.press("enter")
        await asyncio.wait_for(checking.wait(), 3)
        await pilot.press("escape")
        release.set()
        await until(pilot, lambda: app.screen is app.providers)
        assert key.value == "" and not provider_ready("deepseek")


async def test_locked_passphrase_home_does_not_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZIRO_SECRETS_KEY_SOURCE", "passphrase")
    app = Host(ProviderListScreen(start="openai"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: "ziro login openai" in status(app))
        assert app.screen is app.providers


@pytest.mark.parametrize("skip", [False, True])
async def test_ollama_small_window_and_loading_line(skip: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    lengths = iter([None, 4096])
    monkeypatch.setattr("ziro.llm.catalog_models.ollama_running_context", lambda *_: next(lengths))
    monkeypatch.setattr("ziro.llm.catalog_models.ollama_load", lambda *_: release.wait(6))

    def answer(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        body = {"models": [{"name": "qwen"}]} if request.url.path == "/api/tags" else {"capabilities": ["completion"]}
        return httpx.Response(200, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "_transport_for_url", lambda *_: httpx.MockTransport(answer))
    app = Host(ProviderListScreen(start="ollama"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, OllamaScreen))
        app.screen.query_one(Input).value = "http://host.example:11434/api"
        await pilot.pause()
        assert "without encryption" in status(app)
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal))
        assert "no tools" in app.export_screenshot().replace("&#160;", " ")
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, OllamaScreen) and "Loading" in status(app))
        if skip:
            await pilot.press("escape")
            release.set()
        else:
            release.set()
            await until(pilot, lambda: "4096" in status(app))
            await pilot.press("enter")
        await until(pilot, lambda: app.results)
        assert app.results == [("ollama", "qwen")]
        assert load_custom_providers()["ollama"].get("context_length") == (None if skip else 4096)


async def test_sign_out_requires_two_enters_without_moving() -> None:
    from ziro_cli.secrets_store import save_credential

    save_credential("OPENAI_API_KEY", MARKER)
    app = Host(ProviderListScreen(mode="logout", start="openai"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, SignOutScreen))
        await pilot.press("enter", "tab", "shift+tab", "enter")
        assert isinstance(app.screen, SignOutScreen) and provider_ready("openai")
        await pilot.press("enter")
        await until(pilot, lambda: app.results)
        assert not provider_ready("openai")


@pytest.mark.parametrize("saved", [True, False])
async def test_offer_checks_the_named_key(saved: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli.secrets_store import save_credential

    monkeypatch.setenv("OPENCODE_API_KEY", "exported-marker")
    if saved:
        save_credential("OPENCODE_API_KEY", MARKER)
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        return httpx.Response(200, json={})

    monkeypatch.setattr(httpx.AsyncClient, "_transport_for_url", lambda *_: httpx.MockTransport(answer))
    app = Host(ProviderListScreen(start="opencode-go"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal))
        assert seen == ["Bearer " + (MARKER if saved else "exported-marker")]
        assert bool(stored_login("OPENCODE_API_KEY")) is saved
        await pilot.press("escape")
        assert provider_ready("opencode-go")


async def test_custom_form_clears_both_secrets() -> None:
    from ziro_cli.tui.screens.login import CustomProviderScreen

    app = Host(ProviderListScreen())
    async with app.run_test(size=(60, 20)) as pilot:
        await until(pilot, lambda: app.screen.query_one(OptionList).option_count)
        await pilot.press(*"some", "enter")
        await until(pilot, lambda: isinstance(app.screen, CustomProviderScreen))
        fields = list(app.screen.query(Input))
        for field, value in zip(fields, ["corp", "https://corp.example", MARKER, '{"X-Org":"private"}', "one"]):
            field.value = value
        assert fields[2].password and fields[3].password
        from textual.widgets import Button

        app.screen.query_one(Button).focus()
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal))
        assert not fields[2].value and not fields[3].value
        assert provider_ready("corp")
        await pilot.press("escape")


async def test_key_page_opens_only_on_request(monkeypatch: pytest.MonkeyPatch) -> None:
    pages: list[str] = []
    monkeypatch.setattr("webbrowser.open", pages.append)
    app = Host(ProviderListScreen(start="deepseek"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        await pilot.press("o")
        await until(pilot, lambda: pages)
        assert pages == ["https://platform.deepseek.com/api_keys"]
        assert app.screen.query_one(Input).value == ""
        await pilot.press("escape")
