"""F61: the user is told when a stored login replaces an exported key, and both values are redacted."""
from __future__ import annotations

import asyncio
import io
import os
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from loguru import logger
from ziro import redact as redact_mod
from ziro.core import ui_prefs
from ziro.llm.custom import save_custom_provider
from ziro.redact import Redactor
from ziro.state.env_store import load_env_layers, user_env_path
from ziro_cli import secrets_store as cs
from ziro_cli.secrets_store import check_secrets, default_store, key_override_notice, overridden_keys

NAME = "OPENROUTER_API_KEY"
NOTICE = (f"OpenRouter: ziro now uses the login stored in this home, not the exported `{NAME}`. "
          f"To use the exported key, run `ziro logout openrouter`.")


@pytest.fixture(autouse=True)
def _clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    for name in (NAME, "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def _home_env(text: str) -> None:
    user_env_path().parent.mkdir(parents=True, exist_ok=True)
    user_env_path().write_text(text, encoding="utf-8")


def _both(monkeypatch: pytest.MonkeyPatch) -> None:
    default_store().set(NAME, "made-up-key-stored-1")
    monkeypatch.setenv(NAME, "made-up-key-exported-2")


def test_both_keys_are_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    _both(monkeypatch)
    _home_env(f"{NAME}=made-up-key-home-3\n")
    text = "made-up-key-stored-1 made-up-key-exported-2 made-up-key-home-3"
    hidden = " ".join([f"[secret:{NAME}]"] * 3)
    assert Redactor()(text) == hidden  # where a tool result becomes a message
    monkeypatch.setattr(redact_mod, "_default", Redactor())
    lines: list[str] = []
    cs.install()
    sink = logger.add(lambda m: lines.append(str(m)))
    try:
        logger.info(text)
    finally:
        logger.remove(sink)
        logger.configure(patcher=lambda record: None)
    assert hidden in lines[0]


def test_unconnected_catalog_key_is_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "made-up-deepseek")
    assert Redactor()("key=made-up-deepseek") == "key=[secret:DEEPSEEK_API_KEY]"


def test_a_log_line_during_the_first_key_read_does_not_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unreadable store logs while the redactor loads its values, and the log patcher redacts."""
    _both(monkeypatch)
    default_store().path.write_text("garbage")
    fresh = Redactor()
    monkeypatch.setattr(redact_mod, "_default", fresh)
    cs.install()  # the log patcher
    start = time.monotonic()
    try:
        assert fresh("made-up-key-exported-2") == f"[secret:{NAME}]"
    finally:
        logger.configure(patcher=lambda record: None)
    assert time.monotonic() - start < 4


def test_notice_once_per_home_and_provider(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _both(monkeypatch)
    assert overridden_keys() == [("openrouter", NAME)]
    found = key_override_notice()
    assert found == (NOTICE, ["openrouter"]) == key_override_notice()  # building it does not mark it
    ui_prefs.mark_key_notices_shown(found[1])
    assert key_override_notice() is None and ui_prefs.key_notices_shown() == {"openrouter"}
    default_store().set("ANTHROPIC_API_KEY", "made-up-a")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up-b")
    second = key_override_notice()
    assert second is not None and second[1] == ["anthropic"] and second[0].startswith("Anthropic: ")
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "other" / "ui_prefs.json")  # another home
    again = key_override_notice()
    assert again is not None and again[1] == ["openrouter", "anthropic"] and "made-up" not in again[0]


@pytest.mark.parametrize(("label", "catalog", "key", "advice"), [
    ("deepseek", "deepseek", "DEEPSEEK_API_KEY",
     "run `ziro logout deepseek`, then `ziro login deepseek --use-exported`."),
    ("opencode-go", "opencode-go", "OPENCODE_API_KEY",
     "run `ziro logout opencode-go`, then `ziro login opencode-go --use-exported`."),
    # A user's own entry can have the same label. Signing out leaves that entry in place.
    ("deepseek", "", "DEEPSEEK_API_KEY", "run `ziro logout deepseek`."),
])
def test_notice_reconnects_only_linked_entries(
    monkeypatch: pytest.MonkeyPatch, label: str, catalog: str, key: str, advice: str,
) -> None:
    save_custom_provider(label, style="anthropic", base_url="https://example.test", headers={}, models=[],
                         catalog=catalog)
    default_store().set(key, "made-up-stored")
    monkeypatch.setenv(key, "made-up-exported")
    notice = key_override_notice()
    assert notice is not None and notice[1] == [label]
    assert notice[0].endswith(f"To use the exported key, {advice}")


def test_notice_names_another_store(monkeypatch: pytest.MonkeyPatch) -> None:
    save_custom_provider("deepseek", style="anthropic", base_url="https://example.test", headers={}, models=[],
                         catalog="deepseek")
    source = MagicMock()
    source.get = {NAME: "made-up-vault", "DEEPSEEK_API_KEY": "made-up-vault-2"}.get
    monkeypatch.setenv(cs.STORES_ENV, "vault,file")
    cs._SOURCES[("vault", default_store().home)] = source
    monkeypatch.setenv(NAME, "made-up-exported")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "made-up-exported-2")
    assert key_override_notice() == (
        f"OpenRouter: ziro now uses the key from `vault`, not the exported `{NAME}`. "
        "To use the exported key, remove it there.\n"
        "DeepSeek: ziro now uses the key from `vault`, not the exported `DEEPSEEK_API_KEY`. "
        "To use the exported key, remove it there.", ["openrouter", "deepseek"])


def test_no_notice_when_the_values_are_equal_or_from_env_files(monkeypatch: pytest.MonkeyPatch) -> None:
    default_store().set(NAME, "made-up-same")
    monkeypatch.setenv(NAME, "made-up-same")
    assert key_override_notice() is None
    monkeypatch.delenv(NAME)
    Path(".env").write_text(f"{NAME}=made-up-project\n")
    default_store().set("ANTHROPIC_API_KEY", "made-up-stored")
    _home_env("ANTHROPIC_API_KEY=made-up-home\n")
    load_env_layers()
    assert os.environ[NAME] == "made-up-project" and os.environ["ANTHROPIC_API_KEY"] == "made-up-home"
    assert overridden_keys() == [] and key_override_notice() is None


def test_headless_shows_no_notice(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    from ziro_cli import main as cli

    _both(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["ziro", "-p", "hi", "--user", "u"])
    used: list[str] = []

    async def fake(**kwargs: object) -> dict[str, str]:
        from ziro.core.config import provider_api_key

        used.append(provider_api_key("openrouter"))
        return {"reply": "ok"}

    monkeypatch.setattr("ziro.runtime.runner.print_once", fake)
    monkeypatch.setattr(cli, "_route_autoupdate_logging", lambda: None)
    monkeypatch.setattr(cli, "_install_lsp_process_hooks", lambda: None)
    cli.main()
    out, err = capfd.readouterr()
    assert used == ["made-up-key-stored-1"] and "ok" in out
    assert "ziro now uses" not in out + err and ui_prefs.key_notices_shown() == set()


def test_tui_shows_the_notices_and_marks_them(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli.tui.app import ZiroTUI

    app = MagicMock()
    shown: list[str] = []
    app.notify = lambda text, **kw: shown.append(text)
    app._show_fallback_notices = lambda: ZiroTUI._show_fallback_notices(app)
    _both(monkeypatch)
    asyncio.run(ZiroTUI._key_notices(app))
    asyncio.run(ZiroTUI._key_notices(app))
    assert shown == [NOTICE]
    default_store().path.write_text("garbage")
    asyncio.run(ZiroTUI._key_notices(app))
    assert len(shown) == 2 and "could not read the stored login from `file`" in shown[1]
    ZiroTUI._show_fallback_notices(app)  # after each turn: nothing new
    assert len(shown) == 2


def test_repl_prints_the_notices(monkeypatch: pytest.MonkeyPatch) -> None:
    from rich.console import Console
    from ziro_cli.main import _print_key_notices

    _both(monkeypatch)
    out = io.StringIO()
    for _ in range(2):
        asyncio.run(_print_key_notices(Console(file=out, width=400)))
    assert out.getvalue() == NOTICE + "\n"
    default_store().path.write_text("garbage")
    asyncio.run(_print_key_notices(Console(file=out, width=400)))
    assert out.getvalue().count("could not read the stored login") == 1


def test_doctor_lists_overridden_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    _both(monkeypatch)
    Path(".env").write_text("ANTHROPIC_API_KEY=made-up-project\n")
    _home_env("ANTHROPIC_API_KEY=made-up-home\n")
    load_env_layers()
    for _ in range(2):  # every run
        issues = [i for i in check_secrets()[1] if "not used" in i.message]
        assert [(i.file, i.severity, i.path, i.message) for i in issues] == [
            ("environment", "warning", NAME,
             "OpenRouter: the exported key is not used, ziro uses the login stored in this home"),
            ("project .env", "warning", "ANTHROPIC_API_KEY",
             "Anthropic: the key in the project's .env is not used, ziro uses the login stored in this home")]
        assert "made-up" not in repr(issues)
