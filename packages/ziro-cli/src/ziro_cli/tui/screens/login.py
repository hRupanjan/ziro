"""Provider login for chat and setup. Only the caller applies a picked pair."""
from __future__ import annotations

import asyncio
import os
import webbrowser
from typing import Literal, TypeVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Click, DescendantBlur, Key, Paste
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Select, Static
from textual.widgets.option_list import Option

from ziro.core.paths import resolve_user_root
from ziro.core.ui_prefs import set_setup_pending
from ziro.llm import catalog_models
from ziro.llm.catalog import CatalogEntry, catalog_entry
from ziro.llm.custom import entry_model, load_custom_providers
from ziro.state.env_store import PROVIDER_ENV, provider_env
from ziro_cli import secrets_store
from ziro_cli.onboarding import login
from ziro_cli.tui.screens.info_modals import FilterInput, ModelPickerModal

Pair = tuple[str, str]


Result = TypeVar("Result")


class LoginModal(ModalScreen[Result]):
    DEFAULT_CSS = """
    LoginModal {
        align: center middle;
    }
    .login-box {
        width: 76; max-width: 100%; height: auto; max-height: 100%;
        border: round $primary; padding: 0 2; background: $surface;
    }
    .login-box OptionList { height: auto; max-height: 58vh; border: none; padding: 0; }
    .login-box OptionList > .option-list--option-disabled { color: $text-muted; }
    .login-box Input { margin: 0; }
    .login-box .login-title { text-style: bold; color: $primary; }
    .login-box .login-hint { color: $text-muted; }
    .login-box #login-status { color: $warning; height: auto; }
    .login-box Horizontal { height: auto; }
    .login-box Button { margin-right: 1; min-width: 10; width: auto; }
    .login-box #key-url { color: $accent; }
    """


class ProviderListScreen(LoginModal[Pair | None]):
    BINDINGS = [("escape", "dismiss", "Close")]

    def __init__(self, *, active: Pair | None = None, start: str | None = None,
                 mode: Literal["login", "logout", "setup"] = "login") -> None:
        super().__init__()
        self.active = active
        self.start = start
        self.mode = mode
        self.changed = False
        self.sign_out: login.SignOutPlan | None = None
        self._rows: list[login.ProviderRow] = []
        self._opening = False

    def compose(self) -> ComposeResult:
        title = "Sign out" if self.mode == "logout" else "Connect a provider"
        with Vertical(classes="login-box"):
            yield Static(title, classes="login-title", markup=False)
            yield FilterInput(placeholder="Type to search", classes="login-filter")
            yield OptionList(markup=False)
            yield Static("Reading providers…", id="login-status", markup=False)
            escape = "Esc quits Ziro" if self.mode == "setup" else "Esc closes"
            yield Static(f"↑↓ move · Enter opens · {escape}", classes="login-hint")

    def on_mount(self) -> None:
        self.query_one(Input).focus()
        self.run_worker(self._load())

    async def _load(self) -> None:
        home = await asyncio.to_thread(resolve_user_root)
        title = self.query_one(".login-title", Static)
        title.update(f"{title.content}     home: {home.name.removeprefix('.ziro-').lstrip('.')}")
        await self._refresh_rows()
        if self.start:
            start = self.start.lower() if catalog_entry(self.start.lower()) else self.start
            row = next((r for r in self._rows if r.label == start), None)
            if row:
                await self._open(row)
            else:
                self._status("That provider is not connected." if self.mode == "logout" else "Unknown provider.")

    async def _refresh_rows(self) -> None:
        rows = await asyncio.to_thread(login.provider_rows, self.active[0] if self.active else None)
        if self.mode == "logout":
            rows = [r for r in rows if r.status]
        self._rows = rows
        self._filter()

    async def _finish(self, pair: Pair | None) -> None:
        if self.mode == "setup" and not pair:
            self.changed = False
            self.query_one(Input).value = ""
            await self._refresh_rows()
            self.query_one(Input).focus()
        else:
            self.dismiss(pair)

    def _status(self, message: str) -> None:
        status = self.query_one("#login-status", Static)
        status.update(message)
        status.display = bool(message)

    def on_input_changed(self) -> None:
        self._filter()

    def _filter(self) -> None:
        needle = self.query_one(Input).value.casefold().strip()
        options = self.query_one(OptionList)
        options.clear_options()
        group = ""
        for i, row in enumerate(self._rows):
            if needle not in row.name.casefold() and needle not in row.label.casefold():
                continue
            if row.group != group:
                group = row.group
                options.add_option(Option(Text(login.GROUP_TITLES[group], style="bold"), disabled=True))
            detail = row.status or row.note
            if row.own_entry and row.status:
                detail += ", " + row.note
            line = Text(f"{row.name:<15} {detail}")
            if row.this_chat:
                line.append("  ● this chat", style="bold")
            if row.is_default:
                line.append(("\n" + " " * 16 if row.this_chat else "  ") + "default for new chats")
            options.add_option(Option(line, id=str(i)))
        if options.option_count:
            options.highlighted = 1
        self._status("" if group else "No providers found." if needle else "No providers connected.")

    def on_input_submitted(self) -> None:
        self.query_one(OptionList).action_select()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if not self._opening:
            self.run_worker(self._open(self._rows[int(str(event.option.id))]))

    async def _open(self, row: login.ProviderRow) -> None:
        if self._opening:
            return
        self._opening = True
        self._status("")
        try:
            await self._choose(row)
        except login.SignInError as exc:
            self._status(str(exc))
        finally:
            self._opening = False

    async def _choose(self, row: login.ProviderRow) -> None:
        label = row.label
        entry = catalog_entry(label) if label and not row.own_entry else None
        action: str | None = "new"
        if row.status:
            plan = await asyncio.to_thread(login.plan_sign_out, label)
            action = "out" if self.mode == "logout" else await self.app.push_screen_wait(
                ProviderMenuScreen(row, entry, plan))
            if not action:
                return
            if action == "out":
                if plan.refusal:
                    self._status(plan.refusal)
                elif await self.app.push_screen_wait(SignOutScreen(plan)):
                    if self.active:
                        self.sign_out = plan  # the chat must wait for the running turn
                    else:
                        self.notify(await asyncio.to_thread(login.sign_out, plan), markup=False)
                    await self._finish(None)
                return
        resume_setup = self.mode == "setup" and not await asyncio.to_thread(_has_default_pair, self._rows)
        if not label:
            custom = await self.app.push_screen_wait(CustomProviderScreen())
            if not custom:
                return
            label = custom
            self.changed = True
        elif action == "new":
            problem = (await asyncio.to_thread(login.blocked, entry, can_prompt=False) if entry else
                       await asyncio.to_thread(_own_blocker, label))
            if problem:
                self._status(problem)
                return
        current = (self.active[1] if self.active and self.active[0] == label else
                   await asyncio.to_thread(_current_model, label, entry))
        if entry and entry.ask_address:
            address = await asyncio.to_thread(_address, entry)
            ollama = OllamaScreen(entry, address, current, auto=action == "use", resume_setup=resume_setup)
            model = await self.app.push_screen_wait(ollama)
            if ollama.saved:
                self.changed = True
                await self._finish((label, model) if model else None)
            return
        if row.label and action == "new":
            offer = await asyncio.to_thread(login.offered_key, entry) if entry and not row.status else None
            if not await self.app.push_screen_wait(KeyScreen(row, entry, offer)):
                return
            self.changed = True
        if resume_setup and self.changed:
            await asyncio.to_thread(set_setup_pending, True)
        if self.changed and (notice := await asyncio.to_thread(secrets_store.plaintext_key_notice)):
            self.notify(notice, severity="warning", timeout=20, markup=False)
        model = await self.app.push_screen_wait(ModelPickerModal(current, label, login=True))
        await self._finish((label, model) if model else None)


def _has_default_pair(rows: list[login.ProviderRow]) -> bool:
    # Rows mark only connected defaults. The three native providers ship a model.
    return any(row.is_default and (row.label in PROVIDER_ENV or entry_model(row.label)) for row in rows)


def _own_blocker(label: str) -> str | None:
    return secrets_store.sign_in_blocker(provider_env(label)["key"], can_prompt=False)


def _current_model(label: str, entry: CatalogEntry | None) -> str:
    return os.environ.get(provider_env(label)["model"]) or entry_model(label) or (entry.suggested_model if entry else "")


def _address(entry: CatalogEntry) -> str:
    return catalog_models.ollama_root(load_custom_providers().get(entry.id, {}).get("base_url") or entry.base_url)


class ProviderMenuScreen(LoginModal[str | None]):
    BINDINGS = [("escape", "dismiss", "Back")]

    def __init__(self, row: login.ProviderRow, entry: CatalogEntry | None, plan: login.SignOutPlan) -> None:
        super().__init__()
        self.row = row
        self.new = ("Change the address" if entry and entry.ask_address else
                    "Sign in with a key" if entry and entry.builtin and plan.refusal else "New key")
        self.can_remove = not plan.refusal

    def compose(self) -> ComposeResult:
        with Vertical(classes="login-box"):
            yield Static(f"{self.row.name}  ·  {self.row.status}", classes="login-title", markup=False)
            options = [Option("Use it     pick a model", id="use"), Option(self.new, id="new")]
            if self.can_remove:
                options.append(Option("Sign out", id="out"))
            yield OptionList(*options)
            yield Static("Enter opens · Esc goes back", classes="login-hint")

    def on_mount(self) -> None:
        if self.row.status == "sign in again":
            self.query_one(OptionList).highlighted = 1

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class SignOutScreen(LoginModal[bool]):
    BINDINGS = [("escape", "cancel", "Cancel"), ("left,right,up,down", "move", "Move")]

    def __init__(self, plan: login.SignOutPlan) -> None:
        super().__init__()
        self.plan = plan
        self.confirm = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="login-box"):
            yield Static(self.plan.question, classes="login-title", markup=False)
            with Horizontal():
                yield Button("Sign out", id="sign-out")
                yield Button("Cancel", id="cancel")
            yield Static("Enter twice to sign out · Esc goes back", classes="login-hint")

    def on_mount(self) -> None:
        self.query_one(Button).active_effect_duration = 0

    def action_move(self) -> None:
        self.focus_next()

    def action_cancel(self) -> None:
        self.dismiss(False)

    @on(DescendantBlur, "#sign-out")
    def reset_confirmation(self) -> None:
        self.confirm = False
        self.query_one("#sign-out", Button).label = "Sign out"

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.dismiss(False)
        elif self.confirm:
            self.dismiss(True)
        else:
            self.confirm = True
            event.button.label = "Confirm"


class _Secret(Input):
    """Keep the secret out of Textual's Changed and Submitted messages and clipboard."""

    def __init__(self, *, id: str, placeholder: str = "") -> None:
        super().__init__(password=True, id=id, placeholder=placeholder)

    def on_key(self, event: Key) -> None:
        if event.key == "o" and not self.value and isinstance(self.screen, KeyScreen) and self.screen.entry:
            event.stop()
            event.prevent_default()
            self.screen.action_open_page()

    def _watch_value(self, value: str) -> None:
        with self.prevent(Input.Changed):
            super()._watch_value(value)

    async def action_submit(self) -> None:
        self.post_message(Input.Submitted(self, ""))

    def action_cut(self) -> None:
        self.delete_selection()

    def action_copy(self) -> None:
        pass

    def on_paste(self, event: Paste) -> None:
        event.stop()
        event.prevent_default()
        self.replace(event.text.strip(), *self.selection)

    def on_unmount(self) -> None:
        self.value = ""


def _open_key_page(url: str) -> bool:
    from ziro.tools.oauth import _can_open_browser

    if not _can_open_browser():
        return False
    try:
        # webbrowser.open falls back to other controllers, including terminal browsers.
        browser = webbrowser.get()
        if type(browser) is webbrowser.GenericBrowser or isinstance(browser, webbrowser.Elinks):
            return False
        if getattr(browser, "basename", "") in {"www-browser", "links", "links2", "elinks", "lynx", "w3m"}:
            return False
        return browser.open(url)
    except (OSError, webbrowser.Error):
        return False


class KeyScreen(LoginModal[bool]):
    BINDINGS = [("escape", "back", "Back")]

    def __init__(self, row: login.ProviderRow, entry: CatalogEntry | None, offer: str | None) -> None:
        super().__init__()
        self.row = row
        self.entry = entry
        self.offer = offer
        self._checking = self._saving = self._cancelled = False
        self._retry: str | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="login-box"):
            yield Static(self.row.name, classes="login-title", markup=False)
            if self.entry:
                yield Static(f"1. Make a key:  {self.entry.key_url}", id="key-url")
                if self.entry.id == "opencode-go":
                    yield Static(login.GO_NOTE)
                if self.offer:
                    yield Static("Use saved key" if self.offer == "saved" else f"Use exported {self.entry.key_env}")
                yield Static("2. Paste it here:")
            else:
                yield Static("Paste a key for your own entry. Ziro cannot check it here.")
            yield _Secret(id="login-key")
            yield Static("", id="login-status", markup=False)
            hint = "Enter checks and saves" if self.entry else "Enter saves"
            link = " · [@click=screen.open_page]o opens it[/]" if self.entry else ""
            yield Static(f"[@click=screen.submit]{hint}[/] · [@click=screen.back]Esc goes back[/]{link}",
                         classes="login-hint")

    @on(Click, "#key-url")
    def action_open_page(self) -> None:
        if self.entry:
            self.run_worker(self._open_page(self.entry.key_url))

    async def _open_page(self, url: str) -> None:
        if not await asyncio.to_thread(_open_key_page, url) and self.is_current:
            self.query_one("#login-status", Static).update("Open this address on another computer.")

    def on_unmount(self) -> None:
        self._cancelled = True
        self._retry = None

    def action_back(self) -> None:
        if not self._saving:
            self._cancelled = True
            self.query_one(Input).value = ""
            self._retry = None
            self.dismiss(False)

    def action_submit(self) -> None:
        self.on_input_submitted()

    def on_input_submitted(self) -> None:
        if not self._checking:
            self._checking = True
            self.run_worker(self._check())

    async def _check(self) -> None:
        field = self.query_one(Input)
        status = self.query_one("#login-status", Static)
        raw = field.value
        key = login.clean_key(raw)
        entry = self.entry
        try:
            if entry:
                keep = not raw and self.offer
                if keep:
                    key = (await asyncio.to_thread(secrets_store.stored_login, entry.key_env)
                           if keep == "saved" else os.environ.get(entry.key_env))
                if self._cancelled:
                    return
                if not key or self._retry != key:
                    status.update("Checking…")
                    result = await login.check_sign_in(entry, key=key or "")
                    if self._cancelled or not self.is_current:
                        return
                    if field.value != raw:
                        status.update("")
                        return
                    if not result.ok:
                        self._retry = key if result.save == "on_repeat" else None
                        status.update(result.message)
                        return
                    if result.message:
                        self.notify(result.message)
                if keep:
                    key = None
            self._saving = True
            status.update("Saving…")
            if entry:
                await asyncio.to_thread(login.save_sign_in, entry, key=key)
            else:
                await asyncio.to_thread(login.save_own_key, self.row.label, raw)
            field.value = ""
            self._retry = None
            self.dismiss(True)
        except login.SignInError as exc:
            status.update(str(exc))
        finally:
            self._checking = self._saving = False


class OllamaScreen(LoginModal[str | None]):
    BINDINGS = [("escape", "back", "Back")]

    def __init__(self, entry: CatalogEntry, address: str, current: str, *, auto: bool = False, resume_setup: bool = False) -> None:
        super().__init__()
        self.entry = entry
        self.address = address
        self.current = current
        self.auto = auto
        self.resume_setup = resume_setup
        self.saved = False
        self._phase = "address"
        self._model = ""

    def compose(self) -> ComposeResult:
        with Vertical(classes="login-box"):
            yield Static("Ollama", classes="login-title")
            yield Static("Server address")
            yield Input(self.address)
            yield Static("", id="login-status", markup=False)
            yield Static("[@click=screen.submit]Enter connects[/] · [@click=screen.back]Esc goes back[/]",
                         classes="login-hint")

    def on_mount(self) -> None:
        if self.auto:
            self.on_input_submitted()

    def _status(self, message: str) -> None:
        self.query_one("#login-status", Static).update(message)

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._phase == "address":
            try:
                self._status(login.address_warning(login.ollama_address(event.value)))
            except ValueError:
                self._status("")

    def action_back(self) -> None:
        if self._phase == "loading":
            self._phase = "saving"
            self.run_worker(self._finish(None))
        elif self._phase != "saving":
            self._phase = "closed"
            self.dismiss(None)

    def action_submit(self) -> None:
        self.on_input_submitted()

    def on_input_submitted(self) -> None:
        if self._phase == "continue":
            self.dismiss(self._model)
        elif self._phase == "address":
            try:
                self.address = login.ollama_address(self.query_one(Input).value)
            except ValueError as exc:
                self._status(str(exc))
                return
            self._phase = "checking"
            self._status("Checking…")
            self.run_worker(self._connect())

    async def _connect(self) -> None:
        typed = self.query_one(Input).value
        result = await login.check_sign_in(self.entry, base_url=self.address)
        if self._phase != "checking" or not self.is_current:
            return
        if not result.ok or self.query_one(Input).value != typed:
            self._phase = "address"
            self._status(result.message)
            return
        self._phase = "saving"
        try:
            await asyncio.to_thread(login.save_sign_in, self.entry, key=None, base_url=self.address)
        except login.SignInError as exc:
            self._phase = "address"
            self._status(str(exc))
            return
        self.saved = True
        if self.resume_setup:
            await asyncio.to_thread(set_setup_pending, True)
        names = [m.id for m in result.models]
        notes = {m.id: " (no tools)" for m in result.models if m.tools is False}
        model = await self.app.push_screen_wait(ModelPickerModal(
            self.current, self.entry.id, models=names, notes=notes, login=True))
        if not model:
            self.dismiss(None)
            return
        self._model = model
        self._phase = "loading"
        self.query_one(".login-hint", Static).update("[@click=screen.back]Esc skips loading[/]")
        self._status(f"Checking {model} in Ollama…")
        length = await asyncio.to_thread(catalog_models.ollama_running_context, self.address, model)
        if length is None and self._phase == "loading":
            self._status(f"Loading {model} in Ollama…")
            if await asyncio.to_thread(catalog_models.ollama_load, self.address, model) and self._phase == "loading":
                length = await asyncio.to_thread(catalog_models.ollama_running_context, self.address, model)
        if self._phase == "loading":
            await self._finish(length)

    async def _finish(self, length: int | None) -> None:
        self._phase = "saving"
        try:
            await asyncio.to_thread(login.save_sign_in, self.entry, key=None, base_url=self.address,
                                    models=[self._model], context_length=length)
        except login.SignInError as exc:
            self._phase = "address"
            self._status(str(exc))
            return
        if warning := login.ollama_window_note(length):
            self._phase = "continue"
            self._status(warning)
            self.query_one(".login-hint", Static).update(
                "[@click=screen.submit]Enter continues[/] · [@click=screen.back]Esc cancels[/]")
        else:
            self.dismiss(self._model)


class CustomProviderScreen(LoginModal[str | None]):
    BINDINGS = [("escape", "back", "Back")]

    def __init__(self) -> None:
        super().__init__()
        self._saving = False

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="login-box"):
            yield Static("Something else", classes="login-title")
            yield Select([("OpenAI style", "openai"), ("Anthropic style", "anthropic")],
                         value="openai", allow_blank=False)
            yield Input(placeholder="Short name (e.g. acme)", id="custom-label")
            yield Input(placeholder="Address (e.g. https://api.acme.com/v1)", id="custom-address")
            yield _Secret(placeholder="Key", id="custom-key")
            yield _Secret(placeholder="Extra headers as JSON (optional)", id="custom-headers")
            yield Input(placeholder="Models (comma-separated, first is default)", id="custom-models")
            yield Static("", id="login-status", markup=False)
            yield Button("Save & continue", variant="primary")
            yield Static("Tab moves · Esc goes back", classes="login-hint")

    def action_back(self) -> None:
        if not self._saving:
            self.dismiss(None)

    def on_input_submitted(self) -> None:
        self.focus_next()

    def on_button_pressed(self) -> None:
        if not self._saving:
            self._saving = True
            self.run_worker(self._save())

    async def _save(self) -> None:
        def value(name: str) -> str:
            return self.query_one("#custom-" + name, Input).value.strip()

        label = value("label")
        try:
            problem = await asyncio.to_thread(_own_blocker, label)
            if problem:
                raise login.SignInError(problem)
            await asyncio.to_thread(login.save_own_provider, label=label, style=str(self.query_one(Select).value),
                                    base_url=value("address"), api_key=value("key"),
                                    extra_headers_json=value("headers"), models_csv=value("models"))
        except login.SignInError as exc:
            self.query_one("#login-status", Static).update(str(exc))
            self.query_one(Button).scroll_visible()
            self._saving = False
            return
        self.dismiss(label)
