"""F28 — wizard + picker screens (Textual Pilot)."""
from __future__ import annotations

from ziro_cli.secrets_store import default_store

from datetime import datetime, timedelta, timezone

import pytest
from textual.app import App


class _Host(App):
    """Minimal host app: pushes one screen, records its dismissal result."""

    def __init__(self, screen_factory):
        super().__init__()
        self._factory = screen_factory
        self.result = "UNSET"

    def on_mount(self) -> None:
        def _done(res) -> None:
            self.result = res

        self.push_screen(self._factory(), _done)


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)  # dev-checkout load_dotenv() reads .env from CWD
    # persist_env() writes os.environ directly (not via monkeypatch), so a wizard
    # completed in ANY earlier test leaks its keys process-wide and bleeds into
    # section prefills here (a leaked *_MODEL makes a "blank" model submit re-persist
    # the leaked value). Clear every wizard-owned key so each test starts from a
    # genuinely-unset env; monkeypatch.delenv restores it after the test.
    from ziro.state.env_store import USER_ENV_KEYS

    for _key in USER_ENV_KEYS:
        monkeypatch.delenv(_key, raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def _offline_model_catalog(monkeypatch):
    """The wizard's model section now reads the live model catalog; stub it so
    every test here stays offline + fast (a test may still override)."""
    from ziro_cli.tui.screens import wizard as wz

    monkeypatch.setattr(wz, "_load_model_ids", lambda provider=None: ["a/model-1", "b/model-2"])


def test_wizard_detects_key_present_in_process_env(iso, monkeypatch):
    """Dev mode: the provider's API key is in the PROCESS env (repo .env / exported),
    NOT in ~/.ziro/.env. Switching provider must NOT re-ask for it — the wizard must
    detect it across ALL env layers, not only via read_env_file() (the ~/.ziro/.env
    file). Regression for 'it still asks for the api key even though it's in env'."""
    from ziro_cli.onboarding import env_store
    from ziro_cli.tui.screens import wizard as wz

    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-in-process-env")
    # the key is NOT in the user file — only in the process env (as in dev mode)
    assert "OPENROUTER_API_KEY" not in env_store.read_env_file()

    ws = wz.WizardScreen(sections=("key",))
    assert ws._provider == "openrouter"
    assert ws._key_saved is True  # detected across env layers, not just the user file


async def test_wizard_provider_section_stages_then_persists_on_completion(iso, monkeypatch):
    """The provider section is first and LEADS the key section to that provider's
    key env — but nothing is written to disk until the wizard COMPLETES. Picking
    a provider only stages it (drives the flow live); the file is written once,
    on completion. Regression for the 'provider persisted mid-flow then desynced
    when the run was abandoned' bug."""
    import os

    from ziro_cli.onboarding import env_store
    from ziro_cli.tui.screens import wizard as wz

    # persist_env() applies to os.environ directly (not just the env FILE) so the
    # current process sees it immediately — monkeypatch.setenv/delenv can't track
    # that mutation, so it must be popped explicitly or ZIRO_LLM_PROVIDER leaks
    # into every later test in this session (get_default_provider() would then
    # return "anthropic" instead of the expected "openrouter").
    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    try:
        async def _ok(provider, key, *, transport=None):
            return "ok"
        monkeypatch.setattr(wz, "check_provider_key", _ok)

        app = _Host(lambda: wz.WizardScreen())
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            assert app.screen._section() == "provider"
            # pick "anthropic" (down to it, enter). available_providers() is sorted →
            # ["anthropic", "openai", "openrouter"], then a trailing "+ Add custom…"
            # row — so the OptionList has 4 entries. It opens highlighting the CURRENT
            # default ("openrouter", 2nd-to-last) per the "Esc keeps the current
            # default" hint; one "down" reaches "+ Add custom…", a second wraps to
            # anthropic (the first real provider).
            await pilot.press("down", "down")      # openrouter → +custom → wraps → anthropic
            await pilot.press("enter")             # select anthropic
            await pilot.pause()
            assert app.screen._section() == "key"
            assert app.screen._provider == "anthropic"       # leads the flow live
            assert app.screen._staged["ZIRO_LLM_PROVIDER"] == "anthropic"  # staged…
            assert "ZIRO_LLM_PROVIDER" not in env_store.read_env_file()    # …NOT yet on disk
            # finish the flow: enter a key, then Ctrl+A skip-all → completion → commit
            app.screen.query_one("#wizard-key-input").focus()
            for ch in "sk-x":
                await pilot.press(ch)
            await pilot.press("enter")             # key validated + staged → model section
            await pilot.pause()
            await pilot.press("ctrl+a")            # skip-all after key → completes the wizard
            await pilot.pause()
        assert app.result is True
        assert env_store.read_env_file()["ZIRO_LLM_PROVIDER"] == "anthropic"   # persisted on completion
    finally:
        os.environ.pop("ZIRO_LLM_PROVIDER", None)


async def test_wizard_abandoned_flow_persists_nothing(iso, monkeypatch):
    """The reported bug: pick a provider, then abandon the wizard before finishing
    its key/model. Nothing must reach disk — an Enter'd-but-abandoned provider used
    to persist without its key/model, desyncing the global provider from its model."""
    import os

    from ziro_cli.onboarding import env_store
    from ziro_cli.tui.screens import wizard as wz

    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    try:
        app = _Host(lambda: wz.WizardScreen())
        # stub app.exit so the double-Esc abandon doesn't tear down the test runner
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            app.exit = lambda *a, **k: None  # type: ignore[method-assign]
            assert app.screen._section() == "provider"
            await pilot.press("down", "down", "enter")  # +custom, wraps → anthropic
            await pilot.pause()
            assert app.screen._section() == "key"
            assert app.screen._staged["ZIRO_LLM_PROVIDER"] == "anthropic"
            await pilot.press("escape")            # 1st Esc on mandatory key: arms quit
            await pilot.press("escape")            # 2nd Esc: abandons (app.exit stubbed)
            await pilot.pause()
        # nothing committed — the staged provider never reached disk or the env file
        assert "ZIRO_LLM_PROVIDER" not in env_store.read_env_file()
    finally:
        os.environ.pop("ZIRO_LLM_PROVIDER", None)


async def test_settings_provider_escape_cancels_without_persisting(iso, monkeypatch):
    """/settings provider row: pick a provider, then Esc out through the remaining
    key/model steps. Esc in settings is a plain modal-cancel — the provider must NOT
    be persisted and SettingsScreen must report no edit (no live rebind). Regression
    for 'pressed Enter once on provider, escaped the rest, but it still switched'."""
    import os

    from ziro_cli.onboarding import env_store
    from ziro_cli.tui.screens import wizard as wz

    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    try:
        app = _Host(lambda: wz.SettingsScreen())
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            await pilot.press("enter")             # open the "provider" row → sub-wizard
            await pilot.pause()
            assert isinstance(app.screen, wz.WizardScreen)
            assert app.screen._settings_mode is True
            await pilot.press("down", "down", "enter")  # +custom, wraps → anthropic
            await pilot.pause()
            assert app.screen._section() == "key"
            await pilot.press("escape")            # settings Esc = cancel the whole edit
            await pilot.pause()
            assert isinstance(app.screen, wz.SettingsScreen)  # back to the menu, not committed
            await pilot.press("escape")            # close the settings menu
            await pilot.pause()
        assert app.result is None                  # no section edited → no live rebind
        assert "ZIRO_LLM_PROVIDER" not in env_store.read_env_file()
    finally:
        os.environ.pop("ZIRO_LLM_PROVIDER", None)


async def test_wizard_key_validated_then_skip_all(iso, monkeypatch):
    from ziro_cli.onboarding import env_store
    from ziro_cli.tui.screens import wizard as wz

    async def fake_check(provider, key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_provider_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (keeps default: openrouter)
        await pilot.pause()
        key_input = app.screen.query_one("#wizard-key-input")
        key_input.focus()
        await pilot.pause()
        for ch in "sk-or-abc":
            await pilot.press(ch)
        await pilot.press("enter")          # validate + save + advance to model
        await pilot.pause()
        await pilot.press("ctrl+a")         # "skip all & start"
        await pilot.pause()
    assert app.result is True
    assert default_store().get("OPENROUTER_API_KEY") == "sk-or-abc"


async def test_wizard_invalid_key_blocks(iso, monkeypatch):
    from ziro_cli.tui.screens import wizard as wz

    async def fake_check(provider, key, *, transport=None):
        return "invalid"

    monkeypatch.setattr(wz, "check_provider_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (keeps default)
        await pilot.pause()
        app.screen.query_one("#wizard-key-input").focus()
        await pilot.pause()
        for ch in "bad":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()
        status = app.screen.query_one("#wizard-status")
        assert "invalid" in str(status.render()).lower()
    assert app.result == "UNSET"  # never dismissed


async def test_wizard_ctrl_a_works_while_input_focused(iso, monkeypatch):
    """Regression: the Advanced section default-focuses an Input, whose own
    ``ctrl+a`` (home) binding would swallow the screen's "skip all" without
    ``priority=True`` — exactly where skip-all is most wanted."""
    from ziro_cli.tui.screens import wizard as wz

    async def fake_check(provider, key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_provider_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (keeps default)
        await pilot.pause()
        app.screen.query_one("#wizard-key-input").focus()
        await pilot.pause()
        for ch in "sk-x":
            await pilot.press(ch)
        await pilot.press("enter")          # key saved → model section
        await pilot.pause()
        await pilot.press("escape")         # model → theme
        await pilot.press("escape")         # theme → advanced
        await pilot.pause()
        assert app.screen.query_one("#wizard-lf-pub").has_focus
        await pilot.press("ctrl+a")         # must reach skip_all, not Input.home
        await pilot.pause()
    assert app.result is True


async def test_wizard_theme_esc_reverts_preview(iso, monkeypatch):
    """The theme section's copy promises "Esc reverts": arrowing through
    palettes live-previews them, but skipping the section must restore the
    palette that was active before the preview."""
    from ziro_cli.tui.screens import wizard as wz
    from ziro_cli.tui.theme import active, set_active

    async def fake_check(provider, key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_provider_key", fake_check)
    set_active("carbon")  # pin the global singleton — deterministic across the suite
    before = active().name
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (keeps default)
        await pilot.pause()
        app.screen.query_one("#wizard-key-input").focus()
        await pilot.pause()
        for ch in "sk-x":
            await pilot.press(ch)
        await pilot.press("enter")          # key saved → model section
        await pilot.pause()
        await pilot.press("escape")         # model → theme
        await pilot.pause()
        await pilot.press("down")           # highlight another palette → previews it
        await pilot.pause()
        assert active().name != before      # the preview really did switch
        await pilot.press("escape")         # Esc skips theme AND reverts the preview
        await pilot.pause()
        assert active().name == before


async def test_wizard_skip_all_from_theme_reverts_preview(iso, monkeypatch):
    """Regression: Ctrl+A ("skip all") from the theme section used to keep
    whatever palette was last highlight-previewed instead of reverting it like
    Esc does — an un-persisted preview would then leak into the live session."""
    from ziro_cli.tui.screens import wizard as wz
    from ziro_cli.tui.theme import active, set_active

    async def fake_check(provider, key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_provider_key", fake_check)
    set_active("carbon")  # pin the global singleton — deterministic across the suite
    before = active().name
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (keeps default)
        await pilot.pause()
        app.screen.query_one("#wizard-key-input").focus()
        await pilot.pause()
        for ch in "sk-x":
            await pilot.press(ch)
        await pilot.press("enter")          # key saved → model section
        await pilot.pause()
        await pilot.press("escape")         # model → theme
        await pilot.pause()
        await pilot.press("down")           # highlight another palette → previews it
        await pilot.pause()
        assert active().name != before      # the preview really did switch
        await pilot.press("ctrl+a")         # "skip all" from the theme section
        await pilot.pause()
    assert active().name == before          # reverted, same as Esc
    assert app.result is True


async def test_wizard_esc_skips_optional_not_key(iso, monkeypatch):
    from ziro_cli.tui.screens import wizard as wz

    async def fake_check(provider, key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_provider_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (optional) → key
        await pilot.pause()
        assert app.screen._section() == "key"
        await pilot.press("escape")         # on the KEY section: no-op (armed hint)
        await pilot.pause()
        assert app.result == "UNSET"
        app.screen.query_one("#wizard-key-input").focus()
        for ch in "sk-x":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()
        # now on model / theme / advanced — Esc walks through each remaining one
        await pilot.press("escape")
        await pilot.press("escape")
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is True


async def test_wizard_esc_hint_then_second_esc_quits(iso, monkeypatch):
    """Bug fix: the mandatory API-key section previously had NO exit — Esc was
    a dead-end no-op. First Esc now shows a hint instead of blocking silently;
    a SECOND CONSECUTIVE Esc quits ziro outright."""
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (optional) → key
        await pilot.pause()
        assert app.screen._section() == "key"
        await pilot.press("escape")
        await pilot.pause()
        status = app.screen.query_one("#wizard-status")
        assert "press esc again" in str(status.render()).lower()
        assert app.is_running  # not exited yet — only armed

        await pilot.press("escape")
        await pilot.pause()
        assert not app.is_running


async def test_wizard_esc_disarm_resets_on_other_keypress(iso, monkeypatch):
    """Any other interaction between the two Escs must disarm the quit — typing
    a character (still no key saved) resets the armed state, so a THIRD Esc is
    needed again rather than the second one quitting."""
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (optional) → key
        await pilot.pause()
        app.screen.query_one("#wizard-key-input").focus()
        await pilot.pause()

        await pilot.press("escape")
        await pilot.pause()
        status = app.screen.query_one("#wizard-status")
        assert "press esc again" in str(status.render()).lower()

        await pilot.press("x")  # any other interaction disarms
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.is_running  # NOT exited — the armed state was reset


async def test_wizard_ctrl_b_goes_back_one_section(iso, monkeypatch):
    """B2: Ctrl+B on section N>0 steps back one section (re-shows it) instead
    of dismissing."""
    from ziro_cli.tui.screens import wizard as wz

    async def fake_check(provider, key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_provider_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (idx 0) → key (idx=1)
        await pilot.pause()
        app.screen.query_one("#wizard-key-input").focus()
        await pilot.pause()
        for ch in "sk-x":
            await pilot.press(ch)
        await pilot.press("enter")          # key saved → model section (idx=2)
        await pilot.pause()
        assert app.screen._section() == "model"
        await pilot.press("escape")         # model → theme (idx=3)
        await pilot.pause()
        assert app.screen._section() == "theme"
        await pilot.press("ctrl+b")         # back to model (idx=2)
        await pilot.pause()
        assert app.screen._section() == "model"
    assert app.result == "UNSET"            # never dismissed


async def test_wizard_ctrl_b_on_first_section_dismisses_back(iso, monkeypatch):
    """B2: Ctrl+B on the FIRST section (key) dismisses the BACK sentinel — the
    flow controller (not the wizard) decides what precedes it."""
    from ziro_cli.onboarding.flow import BACK
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+b")
        await pilot.pause()
    assert app.result == BACK


async def test_user_picker_ctrl_b_dismisses_back(iso):
    from ziro_cli.onboarding.flow import BACK
    from ziro_cli.tui.screens.pickers import UserPickerScreen

    app = _Host(lambda: UserPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+b")
        await pilot.pause()
    assert app.result == BACK


async def test_thread_picker_ctrl_b_dismisses_back(iso):
    from ziro_cli.onboarding.flow import BACK
    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    rows = [("u_default_aaaa0001", {"title": "Plan week", "agent": "default",
                                    "last_at": "2026-07-04T10:00:00+00:00"})]
    app = _Host(lambda: ThreadPickerScreen(rows))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+b")
        await pilot.pause()
    assert app.result == BACK


async def test_agent_picker_ctrl_b_dismisses_back(iso):
    from ziro_cli.onboarding.flow import BACK
    from ziro_cli.tui.screens.pickers import AgentPickerScreen

    app = _Host(lambda: AgentPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+b")
        await pilot.pause()
    assert app.result == BACK


async def test_user_picker_create_and_pick(iso):
    from ziro_cli.onboarding import users
    from ziro_cli.tui.screens.pickers import UserPickerScreen

    users.touch_user("existing")
    app = _Host(lambda: UserPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("enter")  # first option = suggested/new-user input flow
        await pilot.pause()
        # the create-input is prefilled with the OS suggestion; Enter accepts
        await pilot.press("enter")
        await pilot.pause()
    assert isinstance(app.result, str) and users.validate_user_id(app.result)


async def test_user_picker_esc_cancels(iso):
    """Regression: UserPickerScreen had no Esc binding at all — dead end for a
    user who opened /user or the launch picker by mistake."""
    from ziro_cli.tui.screens.pickers import UserPickerScreen

    app = _Host(lambda: UserPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is None


async def test_thread_picker_new_default_and_resume(iso):
    from ziro_cli.onboarding.flow import NEW
    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    rows = [("u_default_aaaa0001", {"title": "Plan week", "agent": "default",
                                    "last_at": "2026-07-04T10:00:00+00:00"})]
    app = _Host(lambda: ThreadPickerScreen(rows))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("enter")  # highlighted default = "+ New thread"
        await pilot.pause()
    assert app.result == NEW

    app2 = _Host(lambda: ThreadPickerScreen(rows))
    async with app2.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
    assert app2.result == "u_default_aaaa0001"


async def test_thread_picker_esc_cancels_when_new_not_allowed(iso):
    """Regression: allow_new=False (the in-chat /threads browser) made Esc a
    no-op with no way out of the picker; it must now dismiss None (cancel)."""
    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    rows = [("u_default_aaaa0001", {"title": "Plan week", "agent": "default",
                                    "last_at": "2026-07-04T10:00:00+00:00"})]
    app = _Host(lambda: ThreadPickerScreen(rows, allow_new=False))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is None


async def test_agent_picker_lists_enabled_agents(iso):
    from ziro_cli.tui.screens.pickers import AgentPickerScreen

    app = _Host(lambda: AgentPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    assert isinstance(app.result, str) and app.result  # a real agent id


async def test_agent_picker_filters_to_active_flavour(iso):
    """flavour-core invariant: with a flavour active, the agent picker lists ONLY
    that flavour's member agents — an out-of-flavour agent is never selectable."""
    from textual.widgets import OptionList

    from ziro.core.agent_profiles import get_flavour
    from ziro.core.flavour_runtime import set_active_flavour
    from ziro_cli.tui.screens.pickers import AgentPickerScreen

    set_active_flavour(get_flavour("research"))
    app = _Host(lambda: AgentPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        ol = app.screen.query_one("#agent-list", OptionList)
        ids = {ol.get_option_at_index(i).id for i in range(ol.option_count)}
    assert ids == {"researcher", "analyst", "writer"}


async def test_agent_picker_chat_flavour_lists_its_members(iso):
    """The chat flavour ships [default]; the picker lists exactly that one —
    never an out-of-flavour agent (researcher/analyst)."""
    from textual.widgets import OptionList

    from ziro.core.agent_profiles import get_flavour
    from ziro.core.flavour_runtime import set_active_flavour
    from ziro_cli.tui.screens.pickers import AgentPickerScreen

    set_active_flavour(get_flavour("chat"))
    app = _Host(lambda: AgentPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        ol = app.screen.query_one("#agent-list", OptionList)
        ids = {ol.get_option_at_index(i).id for i in range(ol.option_count)}
    assert ids == {"default"}


async def test_flavour_picker_ctrl_b_dismisses_back(iso):
    from ziro_cli.onboarding.flow import BACK
    from ziro_cli.tui.screens.pickers import FlavourPickerScreen

    app = _Host(lambda: FlavourPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+b")
        await pilot.pause()
    assert app.result == BACK


async def test_flavour_picker_esc_cancels(iso):
    from ziro_cli.tui.screens.pickers import FlavourPickerScreen

    app = _Host(lambda: FlavourPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is None


async def test_flavour_picker_lists_bundled_flavours(iso):
    """The bundled flavours (chat/development/engineering/research/safe) all show up, and
    Enter dismisses the highlighted one's name."""
    from textual.widgets import OptionList

    from ziro_cli.tui.screens.pickers import FlavourPickerScreen

    app = _Host(lambda: FlavourPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        ol = app.screen.query_one("#flavour-list", OptionList)
        ids = {ol.get_option_at_index(i).id for i in range(ol.option_count)}
        assert ids == {"chat", "development", "engineering", "research", "safe"}
        await pilot.press("enter")  # highlighted default = first row
        await pilot.pause()
    assert app.result in ids


@pytest.mark.parametrize("make_ts, want", [
    # aware ISO stamp → a real relative age
    (lambda: (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(), "3h ago"),
    # NAIVE ISO stamp → treated as UTC, must not crash (regression: the
    # aware-minus-naive subtraction used to raise TypeError out of compose())
    (lambda: (datetime.now(timezone.utc) - timedelta(hours=3))
     .replace(tzinfo=None).isoformat(), "3h ago"),
    (lambda: "", ""),
    (lambda: "garbage", ""),
])
def test_age_relative_formatting(make_ts, want):
    from ziro_cli.tui.screens.pickers import _age

    assert _age(make_ts()) == want


async def test_settings_screen_menu_opens_section(iso, monkeypatch):
    """Opening a section and Esc-backing out of it is a VISIT, not an edit —
    the settings screen must dismiss None so the caller runs no rebind."""
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.SettingsScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "down", "enter")  # 3rd row = "model"
        await pilot.pause()
        assert isinstance(app.screen, wz.WizardScreen)
        await pilot.press("escape")          # skip the section (no edit) → back to menu
        await pilot.pause()
        await pilot.press("escape")          # close settings
        await pilot.pause()
    assert app.result is None  # visited-but-not-edited → no spurious rebind


async def test_settings_screen_edit_dismisses_section_name(iso):
    """A REAL edit (a model set via the wizard's model input) must dismiss the
    edited section's name so the caller applies the matching live rebind."""
    from textual.widgets import Input

    from ziro_cli.onboarding import env_store
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.SettingsScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "down", "enter")   # open the "model" section (3rd row)
        await pilot.pause()
        assert isinstance(app.screen, wz.WizardScreen)
        # The model input is focused; set a custom id and submit → persists + closes.
        app.screen.query_one("#wizard-model-input", Input).value = "my/custom-model"
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("escape")          # close settings
        await pilot.pause()
    assert app.result.section == "model"
    assert app.result.provider  # carries the provider the sub-wizard operated on
    assert env_store.read_env_file()["OPENROUTER_MODEL"] == "my/custom-model"


def test_settings_result_shape():
    from ziro_cli.tui.screens.wizard import SettingsResult

    r = SettingsResult(section="model", provider="anthropic")
    assert r.section == "model" and r.provider == "anthropic"


async def test_settings_screen_seeds_wizard_with_active_provider(iso):
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.SettingsScreen(
        active_provider="anthropic", active_model="anthropic/claude-x"))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "down", "enter")   # open the "model" section (3rd row)
        await pilot.pause()
        assert isinstance(app.screen, wz.WizardScreen)
        assert app.screen._provider == "anthropic"   # seeded from the active provider


async def test_settings_menu_shows_all_rows(iso):
    from textual.widgets import OptionList

    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.SettingsScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        menu = app.screen.query_one("#settings-menu", OptionList)
        ids = {menu.get_option_at_index(i).id for i in range(menu.option_count)}
        assert {"provider", "key", "model", "planning_model", "execution_model",
                "fast_execution_model", "theme", "advanced"} <= ids


async def test_settings_theme_section_lists_theme_choices(iso, monkeypatch):
    """D91: the /settings theme picker shows exactly /theme's list."""
    from textual.widgets import OptionList

    from ziro_cli.tui import theme
    from ziro_cli.tui.screens import wizard as wz

    monkeypatch.setattr(theme, "theme_choices", lambda palettes=None: [("carbon", "Carbon"), ("tp:ocean", "Ocean")])
    app = _Host(lambda: wz.WizardScreen(sections=("theme",), settings_mode=True))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        ol = app.screen.query_one("#wizard-theme-list", OptionList)
        assert [ol.get_option_at_index(i).id for i in range(ol.option_count)] == ["carbon", "tp:ocean"]


async def test_thread_picker_handles_markup_like_titles(iso):
    """Regression: thread titles are user-authored first-message text; a title
    containing Rich-markup brackets must render literally, not raise
    MarkupError / silently eat text under OptionList's default markup=True."""
    from textual.widgets import OptionList

    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    rows = [("t1", {"title": "[bug] fix [login]", "agent": "default",
                    "last_at": "2026-07-04T10:00:00+00:00"})]
    app = _Host(lambda: ThreadPickerScreen(rows))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        ol = app.screen.query_one("#thread-list", OptionList)
        rendered = "\n".join(
            "".join(seg.text for seg in ol.render_line(y))
            for y in range(ol.size.height)
        )
        assert "[bug] fix [login]" in rendered  # brackets survive verbatim
        await pilot.press("down", "enter")  # past "+ New thread" → the row
        await pilot.pause()
    assert app.result == "t1"


# --------------------------------------------------------------------------- #
# VoiceSetupScreen (B4) — same visual family, Button-driven True/False dismiss.
# --------------------------------------------------------------------------- #

async def test_voice_setup_screen_renders_missing_list(iso):
    from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

    missing = ["voice_policy.yaml disabled", "faster_whisper not installed"]
    app = _Host(lambda: VoiceSetupScreen(missing))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        rendered = "\n".join(
            str(w.render()) for w in app.screen.query("Static")
        )
        assert "voice_policy.yaml disabled" in rendered
        assert "faster_whisper not installed" in rendered


async def test_voice_setup_screen_download_button_dismisses_true(iso):
    from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

    app = _Host(lambda: VoiceSetupScreen(["x"]))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("enter")  # "Download & enable" is default-focused
        await pilot.pause()
    assert app.result is True


async def test_voice_setup_screen_not_now_button_dismisses_false(iso):
    from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

    app = _Host(lambda: VoiceSetupScreen(["x"]))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("tab")    # move focus to "Not now"
        await pilot.press("enter")
        await pilot.pause()
    assert app.result is False


async def test_voice_setup_screen_esc_dismisses_false(iso):
    from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

    app = _Host(lambda: VoiceSetupScreen(["x"]))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is False


# --------------------------------------------------------------------------- #
# Instant popups (Batch P1) — all six F28-family screens overlay the chat as
# ModalScreens (dimmed backdrop) instead of replacing it outright.
# --------------------------------------------------------------------------- #

class _HostWithContent(App):
    """A host app with VISIBLE content mounted, so pushing one of the six
    screens over it exercises the ModalScreen overlay (dimmed backdrop)
    rather than a blank canvas."""

    def compose(self):
        from textual.widgets import Static

        yield Static("chat content behind the popup", id="chat-body")


async def test_all_six_onboarding_screens_are_modal_screens(iso):
    """Batch P1: WizardScreen, SettingsScreen, UserPickerScreen,
    ThreadPickerScreen, AgentPickerScreen, VoiceSetupScreen must all be
    ModalScreen subclasses so they overlay the (still-visible, dimmed) chat
    instead of replacing it — matching the existing modal family
    (ApprovalModal/QuestionModal/McpPanel)."""
    from textual.screen import ModalScreen

    from ziro_cli.tui.screens import wizard as wz
    from ziro_cli.tui.screens.pickers import AgentPickerScreen, ThreadPickerScreen, UserPickerScreen
    from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

    rows = [("u_default_aaaa0001", {"title": "Plan week", "agent": "default",
                                    "last_at": "2026-07-04T10:00:00+00:00"})]

    factories = [
        wz.WizardScreen,
        wz.SettingsScreen,
        UserPickerScreen,
        lambda: ThreadPickerScreen(rows),
        AgentPickerScreen,
        lambda: VoiceSetupScreen(["x"]),
    ]

    for factory in factories:
        app = _HostWithContent()
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            app.push_screen(factory())
            await pilot.pause()
            assert isinstance(app.screen, ModalScreen), factory
            # The base chat screen stays mounted underneath (dimmed, not replaced).
            assert app.screen_stack[0].query_one("#chat-body")


# --------------------------------------------------------------------------- #
# ConfirmModal (thread deletion — Batch 1): reusable destructive-action confirm.
# --------------------------------------------------------------------------- #

async def test_confirm_modal_delete_button_dismisses_true(iso):
    from ziro_cli.tui.screens.info_modals import ConfirmModal

    app = _Host(lambda: ConfirmModal("Delete 'X' and its conversation?"))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        from textual.widgets import Button

        app.screen.query_one("#confirm-delete", Button).focus()
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    assert app.result is True


async def test_confirm_modal_cancel_button_dismisses_false(iso):
    from ziro_cli.tui.screens.info_modals import ConfirmModal

    app = _Host(lambda: ConfirmModal("Delete 'X' and its conversation?"))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        from textual.widgets import Button

        app.screen.query_one("#confirm-cancel", Button).focus()
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    assert app.result is False


async def test_confirm_modal_esc_dismisses_false(iso):
    from ziro_cli.tui.screens.info_modals import ConfirmModal

    app = _Host(lambda: ConfirmModal("Delete 'X' and its conversation?"))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is False


# --------------------------------------------------------------------------- #
# ThreadPickerScreen delete wiring (Batch 2): Del on a real row confirms via
# ConfirmModal, then runs on_delete and drops the row in place — the picker
# stays open (delete several, then pick one).
# --------------------------------------------------------------------------- #

async def test_thread_picker_delete_confirms_and_removes_row(iso):
    from textual.widgets import Button, OptionList

    from ziro_cli.tui.screens.info_modals import ConfirmModal
    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    rows = [
        ("t1", {"title": "Plan week", "agent": "default",
                "last_at": "2026-07-04T10:00:00+00:00"}),
        ("t2", {"title": "Second chat", "agent": "default",
                "last_at": "2026-07-04T09:00:00+00:00"}),
    ]
    deleted: list[str] = []

    async def on_delete(tid: str) -> bool:
        deleted.append(tid)
        return True

    app = _Host(lambda: ThreadPickerScreen(rows, on_delete=on_delete))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down")   # past "+ New thread" onto t1
        await pilot.pause()
        await pilot.press("delete")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)
        app.screen.query_one("#confirm-delete", Button).focus()
        await pilot.pause()
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert deleted == ["t1"]
        assert isinstance(app.screen, ThreadPickerScreen)  # stayed open
        ol = app.screen.query_one("#thread-list", OptionList)
        assert ol.option_count == 2  # "+ New thread" + t2
        remaining = [ol.get_option_at_index(i).id for i in range(ol.option_count)]
        assert "t1" not in remaining
        assert "t2" in remaining
    assert app.result == "UNSET"  # never dismissed


async def test_thread_picker_delete_on_new_row_is_noop(iso):
    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    rows = [("t1", {"title": "Plan week", "agent": "default",
                    "last_at": "2026-07-04T10:00:00+00:00"})]
    calls: list[str] = []

    async def on_delete(tid: str) -> bool:
        calls.append(tid)
        return True

    app = _Host(lambda: ThreadPickerScreen(rows, on_delete=on_delete))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        # highlighted default = "+ New thread"
        await pilot.press("delete")
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)  # no modal pushed
    assert calls == []


async def test_thread_picker_delete_cancel_keeps_row(iso):
    from textual.widgets import OptionList

    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    rows = [("t1", {"title": "Plan week", "agent": "default",
                    "last_at": "2026-07-04T10:00:00+00:00"})]
    calls: list[str] = []

    async def on_delete(tid: str) -> bool:
        calls.append(tid)
        return True

    app = _Host(lambda: ThreadPickerScreen(rows, on_delete=on_delete))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down")
        await pilot.pause()
        await pilot.press("delete")
        await pilot.pause()
        await pilot.press("escape")  # Esc = Cancel on ConfirmModal
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)
        ol = app.screen.query_one("#thread-list", OptionList)
        assert ol.option_count == 2  # "+ New thread" + t1 (unchanged)
    assert calls == []


async def test_thread_picker_delete_without_on_delete_is_noop(iso):
    """No ``on_delete`` wired (e.g. a bare ThreadPickerScreen(rows)) → Del is a
    silent no-op, never a crash."""
    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    rows = [("t1", {"title": "Plan week", "agent": "default",
                    "last_at": "2026-07-04T10:00:00+00:00"})]
    app = _Host(lambda: ThreadPickerScreen(rows))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down")
        await pilot.pause()
        await pilot.press("delete")
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)  # no modal, no crash


async def test_wizard_tier_section_prefills_from_env(iso, monkeypatch):
    from textual.widgets import Input

    from ziro_cli.tui.screens import wizard as wz

    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "pre/filled")
    app = _Host(lambda: wz.WizardScreen(sections=("execution_model",)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert app.screen.query_one("#wizard-model-input", Input).value == "pre/filled"


async def test_wizard_tier_section_persists_custom_id(iso):
    from textual.widgets import Input

    from ziro_cli.onboarding import env_store
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen(sections=("planning_model",)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        app.screen.query_one("#wizard-model-input", Input).value = "big/reasoner"
        await pilot.press("enter")
        await pilot.pause()
    assert app.result is True
    assert env_store.read_env_file()["OPENROUTER_PLANNING_MODEL"] == "big/reasoner"


async def test_wizard_tier_section_blank_leaves_env_unset(iso):
    from ziro_cli.onboarding import env_store
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen(sections=("fast_execution_model",)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("enter")  # blank submit
        await pilot.pause()
    assert app.result is True
    assert "OPENROUTER_FAST_EXECUTION_MODEL" not in env_store.read_env_file()


def test_wizard_seeds_provider_from_initial_provider(iso):
    from ziro_cli.tui.screens import wizard as wz

    ws = wz.WizardScreen(sections=("provider",), initial_provider="anthropic")
    assert ws._provider == "anthropic"


def test_wizard_first_run_seeds_global_default(iso):
    from ziro.core.config import get_default_provider
    from ziro_cli.tui.screens import wizard as wz

    ws = wz.WizardScreen()  # first-run: no initial params
    assert ws._provider == get_default_provider()


async def test_wizard_model_section_prefills_initial_model(iso):
    from textual.widgets import Input

    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen(
        sections=("model",), initial_provider="openrouter",
        initial_model="openrouter/my-model"))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert app.screen.query_one("#wizard-model-input", Input).value == "openrouter/my-model"


async def test_wizard_default_flow_still_ends_at_advanced(iso, monkeypatch):
    """Regression: tier sections must NOT be part of the default first-run
    sequence — Esc through model must land on theme next, exactly as before."""
    from ziro_cli.tui.screens import wizard as wz

    async def fake_check(provider, key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_provider_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (keeps default)
        await pilot.pause()
        app.screen.query_one("#wizard-key-input").focus()
        for ch in "sk-x":
            await pilot.press(ch)
        await pilot.press("enter")          # key saved → model section
        await pilot.pause()
        assert app.screen._section() == "model"
        await pilot.press("escape")         # model → theme (UNCHANGED — no tier sections in between)
        await pilot.pause()
        assert app.screen._section() == "theme"


async def test_settings_screen_opens_tier_row(iso):
    """SettingsScreen's _SETTINGS_ROWS must include tier rows (planning_model,
    execution_model, fast_execution_model) positioned between model and theme.
    Pressing down/down/down/enter from a fresh SettingsScreen() opens the
    first tier row and closes back to the menu only when an edit is made."""
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.SettingsScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        # Start at index 0 ("provider").
        # down x3 → index 3 (first tier row = "planning_model").
        await pilot.press("down", "down", "down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, wz.WizardScreen)
        # The single-section wizard should have loaded the "planning_model" section.
        assert app.screen._section() == "planning_model"
        # Esc-skip (visit without edit) must return to the settings menu.
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, wz.SettingsScreen)
        # The SettingsScreen must dismiss None (no edit).
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is None


async def test_model_section_paints_before_a_slow_catalog_and_fills_in(iso, monkeypatch):
    """The catalog is a network fetch on a first run: the model screen must not wait for it."""
    import threading

    from textual.widgets import OptionList, Static

    from ziro_cli.tui.screens import wizard as wz

    release = threading.Event()
    monkeypatch.setattr(wz, "_load_model_ids", lambda provider=None: release.wait(5) and ["slow/model"])
    app = _Host(lambda: wz.SettingsScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "down", "enter")   # the "model" section
        await pilot.pause()
        screen = app.screen
        assert "Loading the model list" in str(screen.query_one("#wizard-model-hint", Static).render())
        assert screen.query_one("#wizard-model-list", OptionList).option_count == 0
        release.set()
        for _ in range(50):
            await pilot.pause(0.02)
            if screen.query_one("#wizard-model-list", OptionList).option_count:
                break
        assert screen.query_one("#wizard-model-list", OptionList).option_count == 1
        assert "filter the live model list" in str(screen.query_one("#wizard-model-hint", Static).render())


async def test_esc_on_the_custom_provider_screens_cancels_back_to_the_provider_list(iso):
    """Their titles say "Esc to cancel"; Esc used to move forward into the custom flow."""
    from textual.widgets import OptionList, Static

    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        screen = app.screen
        providers = screen.query_one("#wizard-provider-list", OptionList)
        providers.highlighted = providers.option_count - 1  # "+ Add custom…" is last
        await pilot.press("enter")
        await pilot.pause()
        assert screen._section() == "custom_style"
        assert "custom style" in str(screen.query_one("#wizard-dots", Static).render())
        await pilot.press("escape")
        await pilot.pause()
        assert screen._section() == "provider"
        assert "custom" not in str(screen.query_one("#wizard-dots", Static).render())


async def test_esc_out_of_a_saved_custom_form_brings_the_key_step_back(iso, monkeypatch):
    """A saved form drops "key"; backing into it and pressing Esc must not skip the key for the next provider."""
    from ziro_cli.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        screen = app.screen
        screen._sections.insert(1, "custom_style")
        screen._sections.insert(2, "custom_form")
        screen._idx = 2
        screen._show_section()
        await pilot.pause()
        monkeypatch.setattr("ziro.llm.custom.commit_custom_provider", lambda **kw: None)
        screen.query_one("#wizard-custom-label", wz.Input).value = "mine"
        screen._submit_custom_form()
        await pilot.pause()
        assert "key" not in screen._sections
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert screen._section() == "custom_form"
        await pilot.press("escape")
        await pilot.pause()
        assert screen._section() == "provider"
        assert screen._sections[screen._idx + 1] == "key"


async def test_tier_section_says_blank_is_allowed_while_the_catalog_loads(iso, monkeypatch):
    import threading

    from textual.widgets import Static

    from ziro_cli.tui.screens import wizard as wz

    release = threading.Event()
    monkeypatch.setattr(wz, "_load_model_ids", lambda provider=None: release.wait(5) and [])
    app = _Host(lambda: wz.WizardScreen(sections=("planning_model",)))
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        assert "Optional: blank uses" in str(app.screen.query_one("#wizard-model-hint", Static).render())
        release.set()


async def test_a_catalog_landing_after_the_wizard_finished_is_ignored(iso, monkeypatch):
    """Type an id and press Enter before the catalog arrives (the hint invites it): the wizard finishes,
    then the late catalog must not raise IndexError (a worker error exits the app)."""
    import threading

    from ziro_cli.tui.screens import wizard as wz

    release, done = threading.Event(), threading.Event()

    def slow(provider=None):
        release.wait(5)
        done.set()
        return ["late/model"]

    monkeypatch.setattr(wz, "_load_model_ids", slow)
    app = _Host(lambda: wz.SettingsScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "down", "enter")   # the "model" row
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, wz.WizardScreen)
        screen.query_one("#wizard-model-input", wz.Input).value = "typed/model"
        await pilot.press("enter")
        await pilot.pause()
        assert screen._idx >= len(screen._sections)  # finished
        screen._models_loaded(screen._provider, "model", ["late/model"])  # the callback the worker would make
        release.set()
        done.wait(5)
        await pilot.pause()
