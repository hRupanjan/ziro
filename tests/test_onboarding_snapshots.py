"""F28 — SVG baselines for the onboarding screens (pytest-textual-snapshot).
Update deliberately: uv run pytest tests/test_onboarding_snapshots.py --snapshot-update"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from textual.app import App

# Computed relative to "now" (not a hardcoded past timestamp) so the rendered
# "Xh ago" age stays "3h ago" — and the SVG baseline stable — on every future run.
_LAST_AT = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
_ROWS = [("u_default_aaaa0001", {"title": "Plan my week", "agent": "default",
                                 "last_at": _LAST_AT})]


class _ScreenApp(App):
    def __init__(self, factory):
        super().__init__()
        self._factory = factory

    def on_mount(self) -> None:
        self.push_screen(self._factory())


@pytest.fixture(autouse=True)
def iso(tmp_path, monkeypatch):
    monkeypatch.setattr("ziro.core.ui_prefs.PREFS_PATH", tmp_path / "prefs.json")
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    # Dev-checkout `.env` discovery walks up from the CWD (ziro_cli/onboarding/env_store.py
    # load_env_layers -> find_dotenv(usecwd=True)) — chdir so it never picks up the
    # repo's real .env, keeping the wizard's key-present section deterministic.
    monkeypatch.chdir(tmp_path)
    for key in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    # The user picker's "+ New user (<id>)" row comes from suggest_user_id() →
    # getpass.getuser() — pin it so the baseline never embeds the OS username.
    monkeypatch.setattr("getpass.getuser", lambda: "you")
    # Pin the palette (as tests/test_tui_snapshots.py does via initial_theme) so
    # these stay LAYOUT baselines — changing the shipped default must not churn them.
    import ziro_cli.tui.theme as theme_mod

    monkeypatch.setattr(theme_mod, "_ACTIVE", theme_mod.BUILTIN_CARBON)


def test_wizard_snapshot(snap_compare):
    from ziro_cli.tui.screens.wizard import WizardScreen

    async def ready(pilot):
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()

    assert snap_compare(_ScreenApp(WizardScreen), terminal_size=(100, 32), run_before=ready)


def test_thread_picker_snapshot(snap_compare):
    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    assert snap_compare(_ScreenApp(lambda: ThreadPickerScreen(_ROWS)),
                        terminal_size=(100, 32))


def test_user_picker_snapshot(snap_compare):
    from ziro_cli.tui.screens.pickers import UserPickerScreen

    assert snap_compare(_ScreenApp(UserPickerScreen), terminal_size=(100, 32))


def test_agent_picker_snapshot(snap_compare):
    from ziro_cli.tui.screens.pickers import AgentPickerScreen

    assert snap_compare(_ScreenApp(AgentPickerScreen), terminal_size=(100, 32))


def test_flavour_picker_snapshot(snap_compare):
    from ziro_cli.tui.screens.pickers import FlavourPickerScreen

    assert snap_compare(_ScreenApp(FlavourPickerScreen), terminal_size=(100, 32))


def test_voice_setup_snapshot(snap_compare):
    from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

    # A fixed, deterministic missing-list — real callers pass whatever the F21
    # capability manager's describe_missing() currently reports.
    missing = [
        "voice_policy.yaml disabled",
        "faster_whisper not installed",
        "model missing: voices/en_US-amy-medium.onnx",
    ]
    assert snap_compare(_ScreenApp(lambda: VoiceSetupScreen(missing)),
                        terminal_size=(100, 32))


@pytest.mark.parametrize("connected", [False, True])
def test_provider_list_snapshot(snap_compare, monkeypatch, connected):
    from ziro_cli.tui.screens.login import ProviderListScreen

    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    if connected:
        monkeypatch.setenv("OPENROUTER_API_KEY", "made-up")
    active = ("openrouter", "one") if connected else None

    async def loaded(pilot):
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()

    assert snap_compare(_ScreenApp(lambda: ProviderListScreen(active=active, mode="login" if connected else "setup")),
                        terminal_size=(80, 24), run_before=loaded)


@pytest.mark.parametrize("provider", ["deepseek", "ollama", "openai"])
def test_login_snapshot(snap_compare, monkeypatch, provider):
    from ziro_cli.secrets_store import save_credential
    from ziro_cli.tui.screens.login import KeyScreen, OllamaScreen, ProviderListScreen, SignOutScreen

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    if provider == "openai":
        save_credential("OPENAI_API_KEY", "made-up")
    mode = "logout" if provider == "openai" else "login"

    async def opened(pilot):
        import asyncio

        async with asyncio.timeout(5):
            while not isinstance(pilot.app.screen, (KeyScreen, OllamaScreen, SignOutScreen)):
                await pilot.pause()
        if provider == "openai":
            await pilot.press("enter")
        await pilot.pause()

    assert snap_compare(_ScreenApp(lambda: ProviderListScreen(start=provider, mode=mode)),
                        terminal_size=(80, 24), run_before=opened)


def test_settings_snapshot(snap_compare):
    from ziro_cli.tui.screens.wizard import SettingsScreen

    assert snap_compare(_ScreenApp(SettingsScreen), terminal_size=(80, 24))


def test_config_help_snapshot(snap_compare):
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry
    from ziro_cli.tui.screens.info_modals import HelpModal

    registry = CommandRegistry()
    register_builtins(registry)
    commands = [c for c in registry.core_commands() if c.category == "config"]
    assert snap_compare(_ScreenApp(lambda: HelpModal(commands)), terminal_size=(100, 36))
