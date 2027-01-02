"""Theme and advanced setup after login, and the individual /settings edits."""
from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, ClassVar, NamedTuple

if TYPE_CHECKING:
    from ziro_cli.tui.theme import Palette

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from ziro.state.env_store import MODEL_TIERS, persist_env, provider_env, tier_env_var
from ziro_cli.onboarding.flow import BACK
from ziro_cli.onboarding import login

WIZARD_SECTIONS: tuple[str, ...] = ("theme", "advanced")
# Model-tier sections ("planning_model", "execution_model", "fast_execution_model")
# are Settings-only — reachable via WizardScreen(sections=(tier_section,)) from
# SettingsScreen (see _SETTINGS_ROWS below), never part of the default
# first-run sequence above (keeps first-run setup short; tier defaults are an
# advanced, later tweak).
TIER_SECTIONS: tuple[str, ...] = tuple(f"{tier}_model" for tier in MODEL_TIERS)


def _model_env_var(provider: str, sec: str) -> str:
    """The env var a model-ish wizard section writes: "model" -> <PROVIDER>_MODEL,
    "<tier>_model" -> <PROVIDER>_<TIER>_MODEL."""
    if sec == "model":
        return provider_env(provider)["model"]
    return tier_env_var(provider, sec[: -len("_model")])


def _load_model_ids(provider: str) -> list[str]:
    """The live model list for ``provider`` (disk-cached, torch-free — the
    capability facade never imports an adapter). Empty on an offline/uncached
    first run, in which case the custom-id input still lets you set any model."""
    try:
        from ziro.llm.capabilities import list_models

        return list_models(provider)
    except Exception:  # noqa: BLE001 — a catalog read must never block setup
        return []

_TITLES = {
    "model": "Default model  ·  Esc to skip",
    **{
        f"{tier}_model": f"{tier.replace('_', ' ').title()} Model  ·  Esc to skip"
        for tier in MODEL_TIERS
    },
    "theme": "Theme  ·  Esc to skip",
    "footer_thread_id": "Show thread id in footer  ·  Esc to skip",
    "advanced": "Langfuse & database  ·  Esc to skip",
}


class WizardScreen(ModalScreen[bool | str]):
    """Stage edits until the wizard finishes. A checked login is already saved."""

    BINDINGS = [
        Binding("escape", "skip_section", "Skip", show=True),
        # priority=True: the advanced section default-focuses an Input, whose own
        # ctrl+a (home) binding would otherwise swallow "skip all" exactly where
        # it is most wanted (same fix as ZiroTUI's ctrl+s stop binding).
        Binding("ctrl+a", "skip_all", "Skip all & start", show=True, priority=True),
        # Keep Back available when an input has focus,
        # and no Input binding in this Textual version claims ctrl+b (verified
        # against textual==8.2.7's Input.BINDINGS), so priority is belt-and-braces.
        Binding("ctrl+b", "back", "◀ Back", show=True, priority=True),
    ]

    DEFAULT_CSS = """
    WizardScreen { align: center middle; }
    #wizard-box { width: 76; max-width: 100%; height: auto; max-height: 100%; padding: 0 2;
                  border: round $primary; }
    #wizard-body { height: auto; }
    #wizard-wordmark { text-style: bold; color: $primary; }
    #wizard-dots { color: $text-muted; margin-bottom: 1; }
    #wizard-title { text-style: bold; margin-bottom: 1; }
    #wizard-status { height: 2; color: $text-muted; }
    WizardScreen Input { margin: 0; }
    WizardScreen OptionList { max-height: 8; margin-bottom: 1; }
    """

    def __init__(
        self, sections: tuple[str, ...] = WIZARD_SECTIONS, *, settings_mode: bool = False,
        initial_provider: str | None = None, initial_model: str | None = None,
        pair: tuple[str, str] | None = None,
    ) -> None:
        super().__init__()
        self._sections = list(sections)
        self._pair = pair
        self._saving = False
        self._settings_mode = settings_mode
        self._idx = 0
        self._initial_provider = initial_provider
        self._initial_model = initial_model
        from ziro.state.env_store import default_provider

        self._provider = pair[0] if pair else initial_provider or default_provider()
        self._theme_before: Palette | None = None  # palette to restore on theme-skip
        # The palettes the theme section listed (resolved once, so the live
        # preview never re-discovers them on every arrow key).
        self._theme_palettes: dict[str, Palette] = {}
        # Sections that REALLY persisted something this run — populated only at the
        # actual persist points, never on a visit/Esc-skip. SettingsScreen reads it
        # to decide whether an edit warrants a live rebind (a mere look must not
        # trigger a spurious llm rebuild / langfuse reset).
        self.sections_changed: set[str] = set()
        self._staged: dict[str, str] = {}
        self._staged_theme: str | None = None
        self._staged_footer_thread: bool | None = None
        self._all_models: list[str] = []  # live model list for the model section's filter

    # ---- layout -----------------------------------------------------------
    def compose(self) -> ComposeResult:
        with VerticalScroll(id="wizard-box"):
            yield Static("ZIRO setup", id="wizard-wordmark")
            yield Static("", id="wizard-dots")
            yield Static("", id="wizard-title")
            yield Vertical(id="wizard-body")
            yield Static("", id="wizard-status")

    def on_mount(self) -> None:
        self._show_section()

    # ---- section machinery --------------------------------------------------
    def _section(self) -> str:
        return self._sections[self._idx]

    def _show_section(self) -> None:
        body = self.query_one("#wizard-body", Vertical)
        body.remove_children()
        sec = self._section()
        dots = "  ".join(
            ("●" if i == self._idx else "○") + " " + name.replace("_", " ")
            for i, name in enumerate(self._sections)
        )
        self.query_one("#wizard-dots", Static).update(dots)
        # /settings: Esc cancels the edit, it does not "skip" a section — say so.
        title = _TITLES[sec].replace("Esc to skip", "Esc to cancel") if self._settings_mode else _TITLES[sec]
        self.query_one("#wizard-title", Static).update(title)
        self.query_one("#wizard-status", Static).update("")
        if sec == "model" or sec in TIER_SECTIONS:
            self._all_models = []  # filled by _fetch_models: the catalog can be a network fetch
            env_var = _model_env_var(self._provider, sec)
            # /settings pre-fills the "model" row from the thread's active model, but
            # only while still on the thread's provider (a mid-flow provider switch
            # drops it). Tier rows keep their env-based current (global per-provider).
            seed_model = (
                self._initial_model or ""
                if sec == "model" and self._provider == self._initial_provider
                else ""
            )
            current = self._staged.get(env_var) or seed_model or os.environ.get(env_var, "") or ""
            body.mount(Static(self._model_hint(sec, None), id="wizard-model-hint"))
            body.mount(Input(value=current, placeholder="filter or custom model id",
                              id="wizard-model-input"))
            # markup=False: model ids are external catalog data, not code markup.
            body.mount(OptionList(id="wizard-model-list", markup=False))
            self.query_one("#wizard-model-input", Input).focus()
            self._fetch_models(self._provider, sec)
        elif sec == "theme":
            from ziro_cli.tui.theme import active

            self._theme_before = active()
            body.mount(Static("Highlight previews live; Enter keeps it, Esc reverts:"))
            choices = OptionList(id="wizard-theme-list", markup=False)
            body.mount(choices)
            choices.focus()
            self.run_worker(self._load_themes(choices), group="themes", exclusive=True)
        elif sec == "footer_thread_id":
            from ziro.core.ui_prefs import get_show_thread_in_footer

            shown_now = get_show_thread_in_footer()
            ol = OptionList(Option("on", id="on"), Option("off", id="off"),
                             id="wizard-footer-thread-list")
            body.mount(Static("Show the thread id segment in the footer:"))
            body.mount(ol)
            ol.highlighted = 0 if shown_now else 1
            ol.focus()
        else:  # advanced
            body.mount(Static("All optional: leave blank to skip a field."))
            body.mount(Input(placeholder="LANGFUSE_PUBLIC_KEY", id="wizard-lf-pub"))
            body.mount(Input(placeholder="LANGFUSE_SECRET_KEY", password=True,
                              id="wizard-lf-sec"))
            body.mount(Input(placeholder="LANGFUSE_HOST (default cloud.langfuse.com)",
                              id="wizard-lf-host"))
            body.mount(Input(placeholder="DATABASE_URL (Postgres/pgvector, advanced)",
                              id="wizard-db-url"))
            body.mount(Button("Save & continue", id="wizard-adv-save",
                               variant="primary"))
            self.query_one("#wizard-lf-pub", Input).focus()

    async def _load_themes(self, choices: OptionList) -> None:
        from ziro_cli.tui.theme import discover_palettes, theme_choices

        palettes = await asyncio.to_thread(discover_palettes)
        if self._section() == "theme" and choices.is_mounted:
            self._theme_palettes = dict(palettes)
            names = [name for name, _ in theme_choices(palettes)]
            choices.add_options(Option(name, id=name) for name in names)
            active = self._theme_before
            choices.highlighted = names.index(active.name) if active and active.name in names else 0
            choices.scroll_to_highlight()

    def _commit(self) -> None:
        if self._pair:
            login.save_default_pair(*self._pair)
        if self._staged:
            persist_env(self._staged)
        if self._staged_theme is not None:
            from ziro.core.ui_prefs import set_theme_pref

            set_theme_pref(self._staged_theme)
        if self._staged_footer_thread is not None:
            from ziro.core.ui_prefs import set_show_thread_in_footer

            set_show_thread_in_footer(self._staged_footer_thread)

    def _advance(self) -> None:
        if self._idx + 1 == len(self._sections):
            self._finish()
        else:
            self._idx += 1
            self._show_section()

    @work
    async def _finish(self) -> None:
        if self._saving:
            return
        self._saving = True
        try:
            await asyncio.to_thread(self._commit)
        except (login.SignInError, OSError) as exc:
            self.query_one("#wizard-status", Static).update(str(exc))
            self._saving = False
            return
        self.dismiss(True)

    @work(thread=True, group="wizard-models")
    def _fetch_models(self, provider: str, sec: str) -> None:
        """The catalog off the UI thread (a first fetch is a network call, 5 s at worst offline)."""
        self.app.call_from_thread(self._models_loaded, provider, sec, _load_model_ids(provider))

    def _models_loaded(self, provider: str, sec: str, models: list[str]) -> None:
        # the user moved on before the catalog arrived (a finished wizard leaves _idx past the end)
        if self._saving or not self.is_mounted or self._section() != sec or self._provider != provider:
            return
        self._all_models = models
        try:
            self.query_one("#wizard-model-hint", Static).update(self._model_hint(sec, models))
            self._refresh_model_options(self.query_one("#wizard-model-input", Input).value)
        except Exception:  # noqa: BLE001 - the section was torn down between the check and the update
            pass

    def _model_hint(self, sec: str, models: list[str] | None) -> str:
        """``models`` is None while the catalog loads."""
        if sec != "model":
            from ziro.core.config import get_default_model

            tail = "type a model id meanwhile (the list is loading)" if models is None \
                else "Type to filter, pick, or type a custom id"
            return (f"Optional: blank uses '{get_default_model(self._provider)}' (this provider's default model) "
                    f"for this tier. {tail} (Enter):")
        if models is None:
            return "Loading the model list… type a model id meanwhile (Enter):"
        return ("Type to filter the live model list, pick one, or type a custom id (Enter):" if models
                else "Catalog unavailable: type a model id (Enter), or Esc to skip:")

    def _refresh_model_options(self, filt: str) -> None:
        """Filter-as-you-type over the live model list (mirrors the in-chat
        ModelPickerModal). Capped so a huge catalog stays responsive."""
        ol = self.query_one("#wizard-model-list", OptionList)
        ol.clear_options()
        needle = filt.strip().lower()
        shown = (
            [m for m in self._all_models if needle in m.lower()]
            if needle else self._all_models
        )
        for m in shown[:200]:
            ol.add_option(Option(m, id=m))

    # ---- actions ------------------------------------------------------------
    def _revert_theme_preview(self) -> None:
        """Undo the live theme preview if we're on the theme section (a selection
        keeps it; leaving without selecting must not strand an un-persisted palette)."""
        if self._section() == "theme" and self._theme_before is not None:
            try:
                from ziro_cli.tui.theme import apply_theme

                apply_theme(self.app, self._theme_before)
            except Exception:  # noqa: BLE001 — revert must never block the exit
                pass

    def action_skip_section(self) -> None:
        if self._saving:
            return
        self._revert_theme_preview()
        if self._settings_mode:
            self.dismiss(False)
        else:
            self._advance()

    def action_skip_all(self) -> None:
        self._revert_theme_preview()
        self._finish()

    def action_back(self) -> None:
        if self._saving:
            return
        self._revert_theme_preview()
        if self._idx == 0:
            self.dismiss(BACK)
            return
        self._idx -= 1
        self._show_section()

    # ---- events ---------------------------------------------------------------
    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "wizard-model-input" and (
            self._section() == "model" or self._section() in TIER_SECTIONS
        ):
            self._refresh_model_options(event.value)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        sec = self._section()
        if event.input.id == "wizard-model-input" and (sec == "model" or sec in TIER_SECTIONS):
            model = event.value.strip()
            if model:
                self._staged[_model_env_var(self._provider, sec)] = model
                self.sections_changed.add(sec)
            self._advance()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        sec = self._section()
        if (sec == "model" or sec in TIER_SECTIONS) and event.option_list.id == "wizard-model-list":
            self._staged[_model_env_var(self._provider, sec)] = str(event.option.id)
            self.sections_changed.add(sec)
            self._advance()
        elif sec == "theme" and event.option_list.id == "wizard-theme-list":
            # the palette is already applied LIVE (on_option_list_option_highlighted);
            # stage the pref so it persists only if the wizard completes.
            self._staged_theme = str(event.option.id)
            self.sections_changed.add("theme")
            self._advance()
        elif sec == "footer_thread_id" and event.option_list.id == "wizard-footer-thread-list":
            self._staged_footer_thread = str(event.option.id) == "on"
            self.sections_changed.add("footer_thread_id")
            self._advance()

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self._section() == "theme" and event.option_list.id == "wizard-theme-list":
            try:  # live preview — the same apply-theme helper /theme uses
                from ziro_cli.tui.theme import apply_theme

                name = str(event.option.id)
                # The palette the list already resolved: no second discovery on
                # every arrow key.
                palette = self._theme_palettes.get(name)
                if palette is not None:
                    apply_theme(self.app, palette)
                else:
                    apply_theme(self.app, name)
            except Exception:  # noqa: BLE001 — preview must never crash the wizard
                pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "wizard-adv-save":
            updates = {
                "LANGFUSE_PUBLIC_KEY": self.query_one("#wizard-lf-pub", Input).value.strip(),
                "LANGFUSE_SECRET_KEY": self.query_one("#wizard-lf-sec", Input).value.strip(),
                "LANGFUSE_HOST": self.query_one("#wizard-lf-host", Input).value.strip(),
                "DATABASE_URL": self.query_one("#wizard-db-url", Input).value.strip(),
            }
            filled = {k: v for k, v in updates.items() if v}
            self._staged.update(filled)
            if filled:
                self.sections_changed.add("advanced")
            self._advance()


_SETTINGS_ROWS = [
    ("provider", "Providers (sign in, switch, sign out)"),
    ("model", "Default model"),
    *[
        (f"{tier}_model", f"{tier.replace('_', ' ').title()}-tier model")
        for tier in MODEL_TIERS
    ],
    ("theme", "Theme (live preview)"),
    ("footer_thread_id", "Show thread id in footer"),
    ("advanced", "Langfuse & database"),
]


class SettingsResult(NamedTuple):
    """What /settings hands back: the edited section and the provider the sub-wizard
    operated on — so the caller applies the change scoped to the SELECTED provider,
    not a global-default re-read."""

    section: str
    provider: str
    model: str | None = None
    sign_out: login.SignOutPlan | None = None


class SettingsScreen(ModalScreen[SettingsResult | None]):
    """/settings — the wizard's sections as an on-demand menu. Dismisses a
    ``SettingsResult`` (the last edited section + the provider the sub-wizard
    operated on, so the caller applies the rebind scoped to that provider), or
    None if nothing was edited.

    A ``ModalScreen`` (Batch P1): floats over the dimmed chat. It in turn
    pushes single-section ``WizardScreen``s (also a ``ModalScreen``) on top of
    itself — a modal-over-modal stack, same as ``McpPanel`` pushing
    ``OAuthPromptModal`` — dismissing the inner one returns to this screen."""

    BINDINGS: ClassVar = [Binding("escape", "close", "Close", show=True)]
    DEFAULT_CSS = WizardScreen.DEFAULT_CSS.replace("WizardScreen", "SettingsScreen") + """
    SettingsScreen #settings-menu { height: auto; max-height: 14; }
    """

    def __init__(self, active_provider: str | None = None,
                 active_model: str | None = None) -> None:
        super().__init__()
        self._edited: SettingsResult | None = None
        self._active_provider = active_provider
        self._active_model = active_model

    def compose(self) -> ComposeResult:
        from textual.widgets.option_list import Option

        with Vertical(id="wizard-box"):
            yield Static("ZIRO settings", id="wizard-wordmark")
            yield OptionList(
                *[Option(desc if name == "provider" else f"{name} · {desc}", id=name)
                  for name, desc in _SETTINGS_ROWS],
                id="settings-menu",
            )
            yield Static("Enter edits a section · Esc closes", id="wizard-status")

    def action_close(self) -> None:
        self.dismiss(self._edited)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        section = str(event.option.id)
        if section == "provider":
            from ziro_cli.tui.screens.login import ProviderListScreen

            active = (self._active_provider or "", self._active_model or "")
            providers = ProviderListScreen(active=active)

            def picked(pair: tuple[str, str] | None) -> None:
                if pair:
                    self.dismiss(SettingsResult(section, *pair))
                elif providers.changed or providers.sign_out:
                    self.dismiss(SettingsResult(section, active[0], sign_out=providers.sign_out))

            self.app.push_screen(providers, picked)
            return
        screen = WizardScreen(
            sections=(section,), settings_mode=True,
            initial_provider=self._active_provider, initial_model=self._active_model,
        )

        def _done(_ok: bool | str | None) -> None:
            # Visited ≠ edited. Persistence now happens only when the sub-wizard
            # COMPLETES (dismiss(True)); a Ctrl+B BACK returns the BACK sentinel with
            # nothing written to disk, so it must never trigger a rebind even if a
            # section was Enter'd-then-backed-out (its edit was staged, not committed).
            # Gate on both a real completion AND the real-persist ledger.
            if _ok is True and screen.sections_changed:
                self._edited = SettingsResult(section, screen._provider)

        self.app.push_screen(screen, _done)
