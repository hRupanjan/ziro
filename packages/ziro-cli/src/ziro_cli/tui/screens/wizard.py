"""F28 — the first-run setup wizard as a full-screen Textual screen.

Sections: provider → key (mandatory) → model → theme → advanced. Esc skips the
current OPTIONAL section; Ctrl+A finishes early once the key is saved ("skip
all"). Edits are STAGED, not written per-section: each section's Enter/select
only stages its value (applying live, reversible effects like the theme preview
and the provider that drives the model list) and nothing is written to disk until
the wizard COMPLETES (_commit, from the two dismiss(True) sites). Abandoning the
flow — double-Esc quit on the mandatory key, or Ctrl+B back off section one —
never reaches _commit, so a half-finished run leaves the on-disk config
untouched (no provider/model desync from an Enter'd-then-abandoned section)."""
from __future__ import annotations

import os
from typing import TYPE_CHECKING, ClassVar, NamedTuple

if TYPE_CHECKING:
    from ziro_cli.tui.theme import Palette

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from ziro.state.env_store import MODEL_TIERS, persist_env, provider_env, resolve_api_key, tier_env_var
from ziro_cli.onboarding.flow import BACK
from ziro_cli.onboarding.validate import check_provider_key

WIZARD_SECTIONS: tuple[str, ...] = ("provider", "key", "model", "theme", "advanced")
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

_CUSTOM_PROVIDER_OPTION = "+ Add custom…"
_DOT_LABELS = {"custom_style": "custom style", "custom_form": "connection"}

_TITLES = {
    "provider": "LLM provider  ·  Esc to skip",
    "key": "API key  ·  required",
    "model": "Default model  ·  Esc to skip",
    **{
        f"{tier}_model": f"{tier.replace('_', ' ').title()} Model  ·  Esc to skip"
        for tier in MODEL_TIERS
    },
    "theme": "Theme  ·  Esc to skip",
    "footer_thread_id": "Show thread id in footer  ·  Esc to skip",
    "advanced": "Langfuse & database  ·  Esc to skip",
    "custom_style": "Custom provider style  ·  Esc to cancel",
    "custom_form": "Custom provider connection  ·  Esc to cancel",
}


class WizardScreen(ModalScreen[bool | str]):
    """Dismisses ``True`` when the flow may proceed (key saved or was present),
    or the B2 ``BACK`` sentinel (see ``ziro_cli/onboarding/flow.py``) when Ctrl+B is
    pressed on the very first section — the flow controller decides what
    precedes the wizard.

    A ``ModalScreen`` (Batch P1, instant-popups): floats centered over the
    still-visible, dimmed chat (Textual's stock ``ModalScreen`` backdrop)
    instead of replacing it outright — same family as ``ApprovalModal`` /
    ``McpPanel``. Centering is unchanged (the ``align: center middle`` rule
    below on the screen itself); only the base class + implicit dim backdrop
    are new."""

    BINDINGS = [
        Binding("escape", "skip_section", "Skip", show=True),
        # priority=True: the advanced section default-focuses an Input, whose own
        # ctrl+a (home) binding would otherwise swallow "skip all" exactly where
        # it is most wanted (same fix as ZiroTUI's ctrl+s stop binding).
        Binding("ctrl+a", "skip_all", "Skip all & start", show=True, priority=True),
        # B2: same priority rationale — the key section default-focuses an Input,
        # and no Input binding in this Textual version claims ctrl+b (verified
        # against textual==8.2.7's Input.BINDINGS), so priority is belt-and-braces.
        Binding("ctrl+b", "back", "◀ Back", show=True, priority=True),
    ]

    DEFAULT_CSS = """
    WizardScreen { align: center middle; }
    #wizard-box { width: 76; max-width: 96%; height: auto; padding: 1 3;
                  border: round $primary; }
    #wizard-wordmark { text-style: bold; color: $primary; }
    #wizard-dots { color: $text-muted; margin-bottom: 1; }
    #wizard-title { text-style: bold; margin-bottom: 1; }
    #wizard-status { height: 2; color: $text-muted; }
    WizardScreen Input { margin-bottom: 1; }
    WizardScreen OptionList { max-height: 8; margin-bottom: 1; }
    """

    def __init__(
        self, sections: tuple[str, ...] = WIZARD_SECTIONS, *, settings_mode: bool = False,
        initial_provider: str | None = None, initial_model: str | None = None,
    ) -> None:
        super().__init__()
        self._sections = list(sections)
        # settings_mode flips Esc from "skip this section forward" (the first-run
        # flow, where skipping optional tail sections still finishes and commits the
        # mandatory key) to "cancel the whole edit" (the /settings flow, where Esc is
        # the standard modal-dismiss and must persist NOTHING — even a section already
        # Enter'd this run). Set by SettingsScreen; first-run leaves it False.
        self._settings_mode = settings_mode
        self._idx = 0
        from ziro.core.config import get_default_provider

        # Seed from the live session when given (the /settings path passes the
        # thread's active provider/model); first-run passes neither → global default.
        self._initial_provider = initial_provider
        self._initial_model = initial_model
        self._provider = initial_provider or get_default_provider()
        # Detect an already-configured key across ALL env layers (repo .env /
        # exported vars / ~/.ziro/.env), not just the user file — so a dev-mode key
        # already in the env isn't re-prompted when switching provider.
        self._key_saved = bool(resolve_api_key(self._provider))
        self._network_soft_fail = False  # validation unreachable → allow save-anyway
        self._theme_before: str | None = None  # palette to restore on theme-skip
        # The palettes the theme section listed (resolved once, so the live
        # preview never re-discovers them on every arrow key).
        self._theme_palettes: dict[str, Palette] = {}
        # Sections that REALLY persisted something this run — populated only at the
        # actual persist points, never on a visit/Esc-skip. SettingsScreen reads it
        # to decide whether an edit warrants a live rebind (a mere look must not
        # trigger a spurious llm rebuild / langfuse reset).
        self.sections_changed: set[str] = set()
        # Staged edits — nothing is written to ~/.ziro/.env (or os.environ, or the
        # theme pref file) until the wizard genuinely COMPLETES (_commit, called
        # from the two dismiss(True) sites). A section's Enter/select stages here
        # and applies only LIVE, reversible effects (the theme preview, self._provider
        # driving the model list). Abandoning the flow — double-Esc quit on the
        # mandatory key, or Ctrl+B BACK off the first section — never reaches _commit,
        # so a half-finished run leaves the on-disk config untouched (fixes the
        # provider/model desync where an Enter'd-then-abandoned provider used to
        # persist without its key/model). Live catalog reads for a freshly-picked
        # provider whose key is only staged (not yet in env) degrade to the
        # custom-id input — an accepted first-run tradeoff of "nothing until submit".
        self._staged: dict[str, str] = {}
        self._staged_theme: str | None = None
        self._staged_footer_thread: bool | None = None
        self._all_models: list[str] = []  # live model list for the model section's filter
        self._custom_style: str = "openai"  # style picked in the "custom_style" section
        # Bug fix: the key section (mandatory, no key saved yet) has no other way
        # out — Esc there used to be a dead-end no-op. First Esc arms this flag and
        # shows a hint instead; a SECOND CONSECUTIVE Esc quits the app outright. ANY
        # other interaction (typing, picking an option, …) disarms it again.
        self._esc_quit_armed = False
        self._dropped_key = False  # a saved custom form removed "key"; Esc back out of it restores it

    # ---- layout -----------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Vertical(id="wizard-box"):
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
            ("●" if i == self._idx else "○") + " " + _DOT_LABELS.get(name, name).replace("_", " ")
            for i, name in enumerate(self._sections)
        )
        self.query_one("#wizard-dots", Static).update(dots)
        # /settings: Esc cancels the edit, it does not "skip" a section — say so.
        title = _TITLES[sec].replace("Esc to skip", "Esc to cancel") if self._settings_mode else _TITLES[sec]
        self.query_one("#wizard-title", Static).update(title)
        self.query_one("#wizard-status", Static).update("")
        if sec == "provider":
            from ziro.llm.registry import available_providers

            names = available_providers()
            ol = OptionList(
                *[Option(p, id=p) for p in names],
                Option(_CUSTOM_PROVIDER_OPTION, id="__custom__"),
                id="wizard-provider-list",
            )
            hint = (
                "Choose your LLM provider (Esc cancels, nothing changes):"
                if self._settings_mode
                else "Choose your LLM provider (Esc keeps the current default):"
            )
            body.mount(Static(hint))
            body.mount(ol)
            # highlight the current default
            if self._provider in names:
                ol.highlighted = names.index(self._provider)
            ol.focus()
        elif sec == "key":
            # a key staged earlier this run (then backed into) wins over the on-disk one
            current = self._staged.get(provider_env(self._provider)["key"]) or resolve_api_key(self._provider)
            hint = (
                f"{self._provider} key, current: ····{current[-4:]}  (Enter keeps it)"
                if current
                else f"{self._provider} API key. Pasted input is hidden."
            )
            body.mount(Static(hint))
            body.mount(Input(password=True, placeholder="sk-…",
                              id="wizard-key-input"))
        elif sec == "model" or sec in TIER_SECTIONS:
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
            from ziro_cli.tui.theme import active, discover_palettes, theme_choices

            # Captured BEFORE any highlight fires, so Esc can honor "Esc reverts".
            self._theme_before = active().name
            # D91: the ONE theme list (the same one /theme prints). The
            # palettes are held here, so the live preview applies the palette
            # it already resolved instead of discovering it again on every
            # arrow key (a discovery walks the plugin trees).
            self._theme_palettes = dict(discover_palettes())
            names = [name for name, _ in theme_choices(self._theme_palettes)]
            # markup=False: a theme name is external data (a plugin theme's
            # name), not markup.
            ol = OptionList(*[Option(n, id=n) for n in names], id="wizard-theme-list", markup=False)
            body.mount(Static("Highlight previews live; Enter keeps it, Esc reverts:"))
            body.mount(ol)
            ol.focus()
        elif sec == "footer_thread_id":
            from ziro.core.ui_prefs import get_show_thread_in_footer

            shown_now = get_show_thread_in_footer()
            ol = OptionList(Option("on", id="on"), Option("off", id="off"),
                             id="wizard-footer-thread-list")
            body.mount(Static("Show the thread id segment in the footer:"))
            body.mount(ol)
            ol.highlighted = 0 if shown_now else 1
            ol.focus()
        elif sec == "custom_style":
            ol = OptionList(Option("openai", id="openai"), Option("anthropic", id="anthropic"),
                             id="wizard-custom-style-list")
            body.mount(Static(
                "Which API shape does this endpoint speak? "
                "(openai-compatible, or anthropic-compatible)"
            ))
            body.mount(ol)
            ol.focus()
        elif sec == "custom_form":
            body.mount(Static("All fields but headers are required."))
            body.mount(Input(placeholder="label (e.g. acme)", id="wizard-custom-label"))
            body.mount(Input(placeholder="base_url (e.g. https://api.acme.com/v1)",
                              id="wizard-custom-base-url"))
            body.mount(Input(password=True, placeholder="api_key",
                              id="wizard-custom-api-key"))
            body.mount(Input(placeholder='extra_headers JSON (optional, e.g. {"X-Org":"foo"})',
                              id="wizard-custom-headers"))
            body.mount(Input(placeholder="models (comma-separated, first is default)",
                              id="wizard-custom-models"))
            body.mount(Button("Save & continue", id="wizard-custom-save",
                               variant="primary"))
            self.query_one("#wizard-custom-label", Input).focus()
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
        if sec == "key":
            self.query_one("#wizard-key-input", Input).focus()

    def _commit(self) -> None:
        """Write everything staged this run to disk — the SINGLE persistence point,
        reached only when the wizard completes normally (advancing past the last
        section, or Ctrl+A skip-all after the key is set). Abandoning the flow never
        calls this, so nothing is persisted."""
        if self._staged:
            persist_env(self._staged)
        if self._staged_theme is not None:
            from ziro.core.ui_prefs import set_theme_pref

            set_theme_pref(self._staged_theme)
        if self._staged_footer_thread is not None:
            from ziro.core.ui_prefs import set_show_thread_in_footer

            set_show_thread_in_footer(self._staged_footer_thread)

    def _advance(self) -> None:
        self._idx += 1
        if self._idx >= len(self._sections):
            self._commit()
            self.dismiss(True)
            return
        self._show_section()

    @work(thread=True, group="wizard-models")
    def _fetch_models(self, provider: str, sec: str) -> None:
        """The catalog off the UI thread (a first fetch is a network call, 5 s at worst offline)."""
        self.app.call_from_thread(self._models_loaded, provider, sec, _load_model_ids(provider))

    def _models_loaded(self, provider: str, sec: str, models: list[str]) -> None:
        # the user moved on before the catalog arrived (a finished wizard leaves _idx past the end)
        if self._idx >= len(self._sections) or self._section() != sec or self._provider != provider:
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
        # /settings: Esc is a plain modal-cancel — revert any live preview and close
        # WITHOUT committing, even a section Enter'd earlier this run. Nothing the
        # sub-flow staged reaches disk (fixes "escaped the modal but it still changed
        # the provider"). To APPLY a change in settings, complete the flow (Enter
        # through its sections) or Ctrl+A.
        if self._settings_mode:
            self._esc_quit_armed = False
            self._revert_theme_preview()
            self.dismiss(False)
            return
        if self._section() == "key" and not self._key_saved:
            if self._esc_quit_armed:
                self.app.exit()
                return
            self._esc_quit_armed = True
            self.query_one("#wizard-status", Static).update(
                "API key required: press Esc again to quit ziro"
            )
            return
        self._esc_quit_armed = False
        if self._section() in ("custom_style", "custom_form"):  # "Esc to cancel": back to the provider list
            self._sections = [s for s in self._sections if s not in ("custom_style", "custom_form")]
            self._idx = self._sections.index("provider")
            if self._dropped_key:  # a saved form dropped the key step; the provider picked next needs it back
                self._sections.insert(self._idx + 1, "key")
                self._dropped_key = False
            self._show_section()
            return
        self._revert_theme_preview()
        self._advance()

    def action_skip_all(self) -> None:
        self._esc_quit_armed = False
        if not self._key_saved:
            self.query_one("#wizard-status", Static).update(
                "Enter the API key first, then you can skip the rest."
            )
            return
        self._revert_theme_preview()  # ctrl+a from theme must not strand a preview
        self._commit()
        self.dismiss(True)

    def action_back(self) -> None:
        """B2 Ctrl+B: step back one section, or — on the FIRST section — dismiss
        the shared BACK sentinel so the flow controller decides what precedes
        the wizard (e.g. return to a launch-flow step shown before it)."""
        self._esc_quit_armed = False
        if self._idx == 0:
            self.dismiss(BACK)
            return
        if self._section() == "theme" and self._theme_before is not None:
            try:  # leaving the theme section without selecting: revert the
                # preview, mirroring the "Esc reverts" / skip-all contract above.
                from ziro_cli.tui.theme import apply_theme

                apply_theme(self.app, self._theme_before)
            except Exception:  # noqa: BLE001 — revert must never block back
                pass
        self._idx -= 1
        self._show_section()  # re-entering "theme" re-captures _theme_before

    # ---- events ---------------------------------------------------------------
    def on_input_changed(self, event: Input.Changed) -> None:
        # Typing — even a single character — is "any other interaction" and
        # disarms a pending double-Esc quit (see action_skip_section).
        self._esc_quit_armed = False
        if event.input.id == "wizard-model-input" and (
            self._section() == "model" or self._section() in TIER_SECTIONS
        ):
            self._refresh_model_options(event.value)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        self._esc_quit_armed = False
        sec = self._section()
        if event.input.id == "wizard-key-input":
            key = event.value.strip()
            if not key and resolve_api_key(self._provider):
                self._advance()  # keep the already-configured key (any env layer)
                return
            if not key:
                self.query_one("#wizard-status", Static).update("Paste a key first.")
                return
            self._validate_key(key)
        elif event.input.id == "wizard-model-input" and (sec == "model" or sec in TIER_SECTIONS):
            model = event.value.strip()
            if model:
                self._staged[_model_env_var(self._provider, sec)] = model
                self.sections_changed.add(sec)
            self._advance()

    @work(exclusive=True)
    async def _validate_key(self, key: str) -> None:
        status = self.query_one("#wizard-status", Static)
        status.update("validating…")
        verdict = await check_provider_key(self._provider, key)
        if verdict == "ok" or (verdict == "network" and self._network_soft_fail):
            self._staged[provider_env(self._provider)["key"]] = key
            self._key_saved = True
            self.sections_changed.add("key")
            note = " (saved unverified, network unreachable)" if verdict != "ok" else ""
            status.update(f"key saved{note}")
            self._advance()
        elif verdict == "network":
            self._network_soft_fail = True
            status.update("Could not reach the provider. Press Enter again to save anyway.")
        else:
            status.update("That key looks invalid. Check it and retry.")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._esc_quit_armed = False
        sec = self._section()
        if sec == "provider" and event.option_list.id == "wizard-provider-list":
            if str(event.option.id) == "__custom__":
                # Insert the two transient sections right after "provider" and
                # jump into the first of them. Drop any leftover copy from an
                # earlier Ctrl+B-then-reselect of this same option first, so
                # repeated attempts don't stack duplicate custom_* sections.
                self._sections = [s for s in self._sections
                                   if s not in ("custom_style", "custom_form")]
                self._sections[self._idx + 1:self._idx + 1] = ["custom_style", "custom_form"]
                self._advance()
                return
            self._provider = str(event.option.id)  # live: drives the model section's list
            self._staged["ZIRO_LLM_PROVIDER"] = self._provider
            self.sections_changed.add("provider")
            self._advance()
        elif sec == "custom_style" and event.option_list.id == "wizard-custom-style-list":
            self._custom_style = str(event.option.id)
            self._advance()
        elif (sec == "model" or sec in TIER_SECTIONS) and event.option_list.id == "wizard-model-list":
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
        self._esc_quit_armed = False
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
        self._esc_quit_armed = False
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
        elif event.button.id == "wizard-custom-save":
            self._submit_custom_form()

    def _submit_custom_form(self) -> None:
        from ziro.llm.custom import commit_custom_provider

        label = self.query_one("#wizard-custom-label", Input).value
        try:
            commit_custom_provider(
                label=label,
                style=self._custom_style,
                base_url=self.query_one("#wizard-custom-base-url", Input).value,
                api_key=self.query_one("#wizard-custom-api-key", Input).value,
                extra_headers_json=self.query_one("#wizard-custom-headers", Input).value,
                models_csv=self.query_one("#wizard-custom-models", Input).value,
            )
        except ValueError as exc:
            self.query_one("#wizard-status", Static).update(str(exc))
            return  # stay on the form — nothing was written
        self._provider = label.strip()
        self._staged["ZIRO_LLM_PROVIDER"] = self._provider
        self.sections_changed.add("provider")
        # The key was already collected in this form — drop the now-redundant
        # "key" section if the flow still has one ahead of us.
        if "key" in self._sections[self._idx + 1:]:
            self._sections.remove("key")
            self._dropped_key = True
        self._advance()


_SETTINGS_ROWS = [
    ("provider", "LLM provider (+ its key & model)"),
    ("key", "API key for the current provider"),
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
    # Grow the menu so all 9 rows (provider…advanced) show without a hidden scroll.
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
                *[Option(f"{name}  ·  {desc}", id=name) for name, desc in _SETTINGS_ROWS],
                id="settings-menu",
            )
            yield Static("Enter edits a section · Esc closes", id="wizard-status")

    def action_close(self) -> None:
        self.dismiss(self._edited)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        section = str(event.option.id)
        # The "provider" row opens the full provider sub-flow (provider → key →
        # model), since switching provider usually means entering a new key and
        # picking a model for it too — not just the bare provider picker.
        sections = ("provider", "key", "model") if section == "provider" else (section,)
        screen = WizardScreen(
            sections=sections, settings_mode=True,
            initial_provider=self._active_provider, initial_model=self._active_model,
        )

        def _done(_ok: bool | str | None) -> None:
            # Visited ≠ edited. Persistence now happens only when the sub-wizard
            # COMPLETES (dismiss(True)); a Ctrl+B BACK returns the BACK sentinel with
            # nothing written to disk, so it must never trigger a rebind even if a
            # section was Enter'd-then-backed-out (its edit was staged, not committed).
            # Gate on both a real completion AND the real-persist ledger.
            # `screen._provider` is the provider the sub-wizard actually operated on
            # (the seeded active provider, or a new one picked in the provider row).
            if _ok is True and screen.sections_changed:
                self._edited = SettingsResult(section, screen._provider)

        self.app.push_screen(screen, _done)
