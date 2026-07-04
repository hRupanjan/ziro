"""F28 — wizard + picker screens (Textual Pilot)."""
from __future__ import annotations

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
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path


async def test_wizard_key_validated_then_skip_all(iso, monkeypatch):
    from app.onboarding import env_store
    from app.tui.screens import wizard as wz

    async def fake_check(key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_openrouter_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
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
    assert env_store.read_env_file()["OPENROUTER_API_KEY"] == "sk-or-abc"


async def test_wizard_invalid_key_blocks(iso, monkeypatch):
    from app.tui.screens import wizard as wz

    async def fake_check(key, *, transport=None):
        return "invalid"

    monkeypatch.setattr(wz, "check_openrouter_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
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


async def test_wizard_esc_skips_optional_not_key(iso, monkeypatch):
    from app.tui.screens import wizard as wz

    async def fake_check(key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_openrouter_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # on the KEY section: no-op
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
