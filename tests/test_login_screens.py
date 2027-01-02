"""F61 provider screens, with real saves and no network."""
from __future__ import annotations

import asyncio
import os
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
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from ziro_cli.tui import theme

    monkeypatch.setattr(theme, "_ACTIVE", theme.BUILTIN_CARBON)
    monkeypatch.setattr("ziro.core.ui_prefs.PREFS_PATH", tmp_path / "prefs.json")
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY",
                 "OPENCODE_API_KEY", "OPENROUTER_MODEL", "ZIRO_LLM_PROVIDER", "DEEPSEEK_MODEL", "OLLAMA_MODEL"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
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
    import webbrowser

    pages: list[str] = []
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.delenv("MCP_OAUTH_FORCE_HEADLESS", raising=False)
    browser = webbrowser.BackgroundBrowser("firefox")

    def record(url: str) -> bool:
        pages.append(url)
        return True

    monkeypatch.setattr(browser, "open", record)
    monkeypatch.setattr(webbrowser, "get", lambda: browser)
    app = Host(ProviderListScreen(start="deepseek"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        await pilot.press("o")
        await until(pilot, lambda: pages)
        assert pages == ["https://platform.deepseek.com/api_keys"]
        assert app.screen.query_one(Input).value == ""
        await pilot.press("escape")


async def test_login_during_a_turn_waits_to_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_tui import _FakeRunner, _transcript_text
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.widgets import ChatInput

    runner = _FakeRunner(active_provider="openai")
    saved: list[tuple[str, str]] = []

    def save(provider: str, model: str) -> None:
        assert (runner.active_provider, runner.active_model) == (provider, model)
        saved.append((provider, model))

    monkeypatch.setattr(login, "save_default_pair", save)
    app = ZiroTUI(runner)  # type: ignore[arg-type]
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True
        box = app.query_one(ChatInput)
        box.value = "/connect deepseek"
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        app.screen.query_one(Input).post_message(Paste(MARKER))
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal))
        assert provider_ready("deepseek")
        app.screen.query_one(Input).post_message(Paste(MARKER))
        await pilot.press("enter")
        await until(pilot, lambda: app._deferred_actions)
        assert not saved and not runner.switches and not box.value and MARKER not in _transcript_text(app)
        app._busy = False
        await app._drain_deferred_actions()
        assert saved == [("deepseek", "deepseek-flash")]


async def test_sign_out_of_the_open_chat_keeps_the_typed_text() -> None:
    from tests.test_tui import _FakeRunner, _transcript_text
    from ziro_cli.secrets_store import save_credential
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.widgets import ChatInput

    class Runner(_FakeRunner):
        def hold_pair(self) -> None:
            self.switches.append(("hold", self.active_model))

        async def rebind(self) -> None:
            self.switches.append(("rebind", self.active_model))

    save_credential("OPENAI_API_KEY", MARKER)
    runner = Runner(active_provider="openai")
    app = ZiroTUI(runner)  # type: ignore[arg-type]
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True
        box = app.query_one(ChatInput)
        box.value = "/logout openai"
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, SignOutScreen))
        await pilot.press("enter", "enter")
        await until(pilot, lambda: app._deferred_actions)
        # run_test can unmount the suggestions popup while the last caret message is still bubbling.
        caret_handled = asyncio.Event()

        def watch_caret(message: object) -> None:
            if (isinstance(message, ChatInput.SelectionChanged) and message.text_area is box
                    and message.selection == box.selection):
                caret_handled.set()

        app.message_signal.subscribe(app, watch_caret, immediate=True)
        box.value = "still typing"
        assert provider_ready("openai") and not runner.switches
        app._busy = False
        await app._drain_deferred_actions()
        await until(pilot, caret_handled.is_set)
        assert not provider_ready("openai") and box.value == "still typing"
        assert runner.switches == [("hold", "fake-model"), ("rebind", "fake-model")]
        assert "Signed out of OpenAI" in _transcript_text(app)


@pytest.mark.parametrize("leave", [True, False])
async def test_first_run(leave: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.state.env_store import read_env_file
    from ziro_cli.onboarding.flow import FlowState, Step, build_initial_state, compute_steps
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.screens.wizard import WizardScreen

    state = FlowState(None, None, None, user_id="test", agent_id="default")
    complete: list[object] = []
    app = ZiroTUI(flow_state=state, on_flow_complete=lambda *args: complete.append(args))
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: isinstance(app.screen, ProviderListScreen) and app.screen.query_one(OptionList).option_count)
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        app.screen.query_one(Input).value = MARKER
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal))
        assert provider_ready("openrouter") and "ZIRO_LLM_PROVIDER" not in read_env_file()
        if leave:
            await pilot.press("escape")
            await app.workers.wait_for_complete()
            assert isinstance(app.screen, ProviderListScreen) and "Connected" in app.export_screenshot()
            await pilot.press("escape")
        else:
            await until(pilot, lambda: app.screen.query_one(OptionList).option_count)
            await pilot.press("enter")
            await until(pilot, lambda: isinstance(app.screen, WizardScreen) and app.screen.query_one(OptionList).option_count)
            assert isinstance(app.screen, WizardScreen)
            assert app.screen._section() == "theme" and "ZIRO_LLM_PROVIDER" not in read_env_file()
            await pilot.press("enter", "escape")
            await until(pilot, lambda: complete)
            assert read_env_file()["ZIRO_LLM_PROVIDER"] == "openrouter"
            assert read_env_file()["OPENROUTER_MODEL"] == "one"
    next_start = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    assert (Step.WIZARD in compute_steps(next_start)) is leave
    assert login.provider_rows()[0].status == "signed in"


@pytest.mark.parametrize("theme", ["ziro", "carbon", "nord", "gruvbox"])
async def test_narrow_provider_list_keeps_the_last_row_and_hint_visible(theme: str) -> None:
    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI(_FakeRunner(), initial_theme=theme)  # type: ignore[arg-type]
    async with app.run_test(size=(52, 18)) as pilot:
        await app._handle_command("/login")
        await pilot.pause()
        await until(pilot, lambda: isinstance(app.screen, ProviderListScreen) and app.screen.query_one(OptionList).option_count)
        await pilot.press("up")
        options = app.screen.query_one(OptionList)
        assert options.highlighted == options.option_count - 1
        assert options.scroll_y == options.max_scroll_y
        hint = app.screen.query_one(".login-hint", Static)
        assert hint.region.bottom < app.size.height
        await pilot.press("escape")


@pytest.mark.parametrize("refuse", [False, True])
async def test_a_new_settings_key_does_not_pin_the_chat(refuse: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_tui import _FakeRunner, _transcript_text
    from ziro.hooks.model_switch import ModelSwitchRefused
    from ziro_cli.tui.app import ZiroTUI

    class Runner(_FakeRunner):
        async def switch_model(self, model: str, provider: str | None = None, *, source: str | None = None,
                               approve: object = None) -> None:
            assert refuse and source == "picker" and (provider, model) == ("openai", "two")
            raise ModelSwitchRefused("declined")

    monkeypatch.setenv("OPENAI_API_KEY", "exported")
    runner = Runner(active_provider="openai", active_model="two")
    app = ZiroTUI(runner)  # type: ignore[arg-type]
    async with app.run_test() as pilot:
        await app._handle_command("/settings")
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ProviderListScreen) and app.screen.query_one(OptionList).option_count)
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ProviderMenuScreen))
        await pilot.press("down", "enter")
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        app.screen.query_one(Input).value = MARKER
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal) and app.screen.query_one(OptionList).option_count)
        await pilot.press("enter" if refuse else "escape")
        await until(pilot, lambda: runner.switches)
        await app.workers.wait_for_complete()
        assert runner.switches == [("rebind", "two")]
        assert stored_login("OPENAI_API_KEY") == MARKER
        from ziro.state.env_store import read_env_file

        assert "ZIRO_LLM_PROVIDER" not in read_env_file()
        assert ("declined" in _transcript_text(app)) is refuse


async def test_mouse_sign_out_needs_two_clicks() -> None:
    from ziro_cli.secrets_store import save_credential

    save_credential("OPENAI_API_KEY", MARKER)
    app = Host(ProviderListScreen(mode="logout"))
    async with app.run_test() as pilot:
        options = app.screen.query_one(OptionList)
        # The list recentres as it fills. Wait until the click hits OpenAI below the group heading.
        target = options.content_offset + (2, 1)
        await until(pilot, lambda: options.get_style_at(*target).meta.get("option") == 1)
        assert await pilot.click(options, offset=target)
        await until(pilot, lambda: isinstance(app.screen, SignOutScreen))
        await pilot.click("#sign-out")
        assert provider_ready("openai") and isinstance(app.screen, SignOutScreen)
        await pilot.click("#sign-out")
        await until(pilot, lambda: app.results)
        assert not provider_ready("openai")


async def test_escape_while_loading_models(monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    release = threading.Event()
    returned = threading.Event()

    def slow(provider: str) -> list[str]:
        started.set()
        try:
            release.wait(6)
            return ["late"]
        finally:
            returned.set()

    monkeypatch.setattr("ziro.llm.capabilities.list_models", slow)
    app = Host(ProviderListScreen(start="deepseek"))
    async with app.run_test() as pilot:
        try:
            await until(pilot, lambda: isinstance(app.screen, KeyScreen))
            app.screen.query_one(Input).value = MARKER
            await pilot.press("enter")
            await until(pilot, started.is_set)
            await pilot.press("escape")
            await until(pilot, lambda: app.results)
            assert app.results == [None] and provider_ready("deepseek") and not returned.is_set()
        finally:
            release.set()
            await until(pilot, returned.is_set)
        assert len(app.screen_stack) == 1


async def test_header_only_entry_has_no_key_to_remove() -> None:
    from ziro.llm.custom import save_custom_provider

    save_custom_provider("corp", style="anthropic", base_url="https://corp.example",
                         headers={"authorization": f"Bearer {MARKER}"}, models=["one"])
    app = Host(ProviderListScreen(mode="logout", start="corp"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: "no key to remove" in status(app))
        assert app.screen is app.providers and provider_ready("corp")
        assert MARKER not in app.export_screenshot()


async def test_model_list_validation_runs_off_the_ui_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    checked: list[threading.Thread] = []

    def validate(name: str) -> bool:
        checked.append(threading.current_thread())
        return True

    monkeypatch.setattr(login, "usable_model", validate)
    monkeypatch.setenv("OPENAI_API_KEY", MARKER)
    app = Host(ProviderListScreen(start="openai"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, ProviderMenuScreen))
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal) and app.screen.query_one(OptionList).option_count)
        await pilot.press("o", "n", "e")
        assert checked and threading.main_thread() not in checked
        await pilot.press("escape")


async def test_key_hint_back_click_never_submits_the_key() -> None:
    app = Host(ProviderListScreen(start="deepseek"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        key = app.screen.query_one(Input)
        key.value = MARKER
        await pilot.click(".login-hint", offset=(26, 0))
        await pilot.pause()
        assert app.screen is app.providers and not key.value
        assert not provider_ready("deepseek")


@pytest.mark.parametrize("signing_in", [False, True])
@pytest.mark.parametrize(("typed", "keys", "expected"), [
    ("gpt", ["down", "enter"], "gpt-5"),
    ("gpt-5", ["enter"], "gpt-5"),
    ("gpt-5", ["down", "enter"], "gpt-5"),
    ("custom", ["enter"], "custom"),
    ("gpt", ["ctrl+y"], "gpt"),
])
async def test_picker_enter(signing_in: bool, typed: str, keys: list[str], expected: str) -> None:
    app = App[None]()
    result: list[str | None] = []
    async with app.run_test() as pilot:
        await app.push_screen(ModelPickerModal(provider="openai", models=["gpt-5-mini", "gpt-5", "gpt-4"],
                                              login=signing_in), result.append)
        await pilot.press(*typed, *keys)
        assert result == [expected]


@pytest.mark.parametrize("signing_in", [False, True])
async def test_ollama_picker_requires_an_installed_model(signing_in: bool) -> None:
    app = App[None]()
    result: list[str | None] = []
    async with app.run_test() as pilot:
        modal = ModelPickerModal(provider="ollama", models=["qwen"], notes={} if signing_in else None, login=signing_in)
        await app.push_screen(modal, result.append)
        await pilot.press(*"unknown", "ctrl+y", "enter")
        assert result == []
        await pilot.press("ctrl+u", *"qw", "enter")
        assert result == ["qwen"]


async def test_ollama_setup_escape_keeps_the_address_and_returns_to_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core.ui_prefs import setup_pending

    def answer(request: httpx.Request) -> httpx.Response:
        body = {"models": [{"name": "qwen"}]} if request.url.path == "/api/tags" else {"capabilities": ["completion"]}
        return httpx.Response(200, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "_transport_for_url", lambda *_: httpx.MockTransport(answer))
    app = Host(ProviderListScreen(mode="setup", start="ollama"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, OllamaScreen))
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal))
        await pilot.press("escape")
        await app.workers.wait_for_complete()
        assert app.screen is app.providers and "Connected" in app.export_screenshot()
        assert provider_ready("ollama") and setup_pending()
        await pilot.press("escape")


async def test_setup_sign_out_reloads_the_list() -> None:
    from ziro_cli.secrets_store import save_credential

    save_credential("OPENAI_API_KEY", MARKER)
    app = Host(ProviderListScreen(mode="setup"))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ProviderMenuScreen))
        await pilot.press("down", "down", "enter")
        await until(pilot, lambda: isinstance(app.screen, SignOutScreen))
        await pilot.press("enter", "enter")
        await app.workers.wait_for_complete()
        assert app.screen is app.providers and not app.results
        assert not provider_ready("openai") and "Connected" not in app.export_screenshot()
        assert "Esc quits" in str(app.screen.query_one(".login-hint", Static).content)
        await pilot.press("escape")
        assert app.results == [None]


async def test_exit_setup_with_an_existing_default_does_not_force_setup_again() -> None:
    from ziro.llm.catalog import catalog_entry
    from ziro_cli.onboarding.flow import Step, build_initial_state, compute_steps

    entry = catalog_entry("deepseek")
    assert entry
    login.save_sign_in(entry, key=MARKER)
    login.save_default_pair("deepseek", "one")
    app = Host(ProviderListScreen(mode="setup"))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.press(*"openr", "enter")
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        app.screen.query_one(Input).value = MARKER
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ModelPickerModal))
        await pilot.press("escape")
        await app.workers.wait_for_complete()
        assert app.screen is app.providers
        await pilot.press("escape")
    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    assert Step.WIZARD not in compute_steps(state)
    assert provider_ready("openrouter") and provider_ready("deepseek")


@pytest.mark.parametrize("display", [False, True])
async def test_key_page_never_opens_a_console_browser(display: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    import webbrowser

    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("DISPLAY", ":1" if display else "")
    calls: list[str] = []
    monkeypatch.setattr(webbrowser, "open", calls.append)
    monkeypatch.delenv("MCP_OAUTH_FORCE_HEADLESS", raising=False)
    browser = webbrowser.GenericBrowser("lynx") if display else webbrowser.BackgroundBrowser("firefox")
    if not display and os.name == "nt":
        monkeypatch.setenv("MCP_OAUTH_FORCE_HEADLESS", "1")
    monkeypatch.setattr(browser, "open", calls.append)
    monkeypatch.setattr(webbrowser, "get", lambda: browser)
    app = Host(ProviderListScreen(start="deepseek"))
    async with app.run_test() as pilot:
        await until(pilot, lambda: isinstance(app.screen, KeyScreen))
        await pilot.press("o")
        await until(pilot, lambda: "another computer" in status(app))
        assert not calls
        await pilot.press("escape")


async def test_chat_switch_succeeds_but_default_save_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_tui import _FakeRunner, _transcript_text
    from ziro_cli.tui.app import ZiroTUI

    def fail(provider: str, model: str) -> None:
        raise login.SignInError("Cannot write settings.")

    monkeypatch.setattr(login, "save_default_pair", fail)
    runner = _FakeRunner(active_provider="openai")
    app = ZiroTUI(runner)  # type: ignore[arg-type]
    async with app.run_test(size=(110, 24)) as pilot:
        await pilot.pause()
        app._apply_login(("deepseek", "one"), None)
        await app.workers.wait_for_complete()
        assert (runner.active_provider, runner.active_model) == ("deepseek", "one")
        assert "This chat uses DeepSeek with one. It is not the default: Cannot write settings." in _transcript_text(app)
