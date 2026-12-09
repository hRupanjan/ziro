"""F57 completion: redaction, child-process grants, --home, key sources, migration offer, /secrets."""
from __future__ import annotations

import pytest
import ziro.secrets as secrets_mod
from ziro.secrets import EnvSecretStore


class DictStore:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def names(self) -> list[str]:
        return sorted(self.values)


# -- 1. redaction -----------------------------------------------------------------------------------


def test_known_values_and_key_shapes_are_redacted() -> None:
    from ziro.redact import Redactor

    r = Redactor(DictStore({"OPENROUTER_API_KEY": "tenant-key-123456", "MY_TOKEN": "short"}))
    out = r("key=tenant-key-123456 gh=ghp_" + "a" * 36 + " tiny=short")
    assert out == "key=[secret:OPENROUTER_API_KEY] gh=[secret:redacted] tiny=short"


def test_the_longer_value_wins_when_one_contains_another() -> None:
    from ziro.redact import Redactor

    r = Redactor(DictStore({"A_API_KEY": "abcdefgh", "B_API_KEY": "abcdefgh-longer"}))
    assert r("x abcdefgh-longer y") == "x [secret:B_API_KEY] y"


def test_langfuse_mask_walks_nested_data(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core.config import _langfuse_mask

    monkeypatch.setattr(secrets_mod, "_default", EnvSecretStore())
    data = {"a": ["sk-or-v1-" + "x" * 40, 3], "b": "plain"}
    assert _langfuse_mask(data=data) == {"a": ["[secret:redacted]", 3], "b": "plain"}


def test_the_tool_node_redacts_before_the_cap() -> None:
    import inspect

    from ziro.graph import nodes

    src = inspect.getsource(nodes.make_dynamic_tool_node)
    assert "redactor(text) if redactor is not None else text" in src


# -- 2. child processes get secrets only by grant --------------------------------------------------


def test_a_user_mcp_server_gets_only_granted_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.tools.mcp_client import _child_env

    monkeypatch.setattr(secrets_mod, "_default", DictStore({"GH_TOKEN": "gh-value-123"}))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-in-shell")
    monkeypatch.setenv("NPM_CONFIG_REGISTRY", "https://r.example")
    env = _child_env({"command": "npx", "secrets": ["GH_TOKEN", "MISSING"], "env": {"X": "1"}})
    assert env["GH_TOKEN"] == "gh-value-123" and env["X"] == "1"
    assert env["NPM_CONFIG_REGISTRY"] == "https://r.example"
    assert "OPENROUTER_API_KEY" not in env and "MISSING" not in env and "PATH" in env


def test_a_plugin_server_cannot_grant_itself_store_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.tools.mcp_client import _child_env

    monkeypatch.setattr(secrets_mod, "_default", DictStore({"GH_TOKEN": "gh-value-123"}))
    env = _child_env({"command": "x", "plugin_id": "mkt/p", "secrets": ["GH_TOKEN"]})
    assert "GH_TOKEN" not in env


def test_shell_secret_grants_are_a_protected_key() -> None:
    from ziro.core.trust import DANGEROUS_KEYS
    from ziro.tools.shell_models import ShellConfig

    assert "secrets" in DANGEROUS_KEYS["shell"] and ShellConfig().secrets == []


# -- 3. --home and the homes index ------------------------------------------------------------------


def test_home_flag_sets_ziro_home_and_is_stripped(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import os
    from pathlib import Path

    from ziro_cli.homes import apply_home

    assert apply_home(["--home", "work", "-p", "hi"]) == ["-p", "hi"]
    assert os.environ["ZIRO_HOME"] == str(Path.home() / ".ziro-work")
    assert apply_home([f"--home={tmp_path}", "secrets", "list"]) == ["secrets", "list"]
    assert os.environ["ZIRO_HOME"] == str(tmp_path.resolve())
    assert apply_home(["-p", "--", "--home", "x"]) == ["-p", "--", "--home", "x"]


def test_index_records_names_never_values(tmp_path, capsys: pytest.CaptureFixture[str]) -> None:
    from ziro_cli.homes import homes_main, index_path, record_home
    from ziro_cli.secrets_store import default_store

    store = default_store()
    store.set("OPENROUTER_API_KEY", "sk-value-not-to-leak")
    record_home(store.names())
    text = index_path().read_text()
    assert "OPENROUTER_API_KEY" in text and "sk-value-not-to-leak" not in text
    assert homes_main() == 0 and "OPENROUTER_API_KEY" in capsys.readouterr().out


# -- 4. key sources ---------------------------------------------------------------------------------


def test_passphrase_source_round_trips_without_a_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    import keyring
    from keyring.backends import fail
    from ziro_cli import secrets_store as cs

    keyring.set_keyring(fail.Keyring())
    monkeypatch.setenv(cs.KEY_SOURCE_ENV, "passphrase")
    monkeypatch.setenv(cs.PASSPHRASE_ENV, "correct horse")
    cs.capture_env_key()
    assert cs.PASSPHRASE_ENV not in __import__("os").environ and cs.store_available()
    store = cs.EncryptedFileStore(cs.default_store().home)
    store.set("OPENROUTER_API_KEY", "sk-1")
    assert cs.EncryptedFileStore(store.home).get("OPENROUTER_API_KEY") == "sk-1"
    monkeypatch.setattr(cs, "_passphrase", "wrong")
    with pytest.raises(secrets_mod.SecretStoreError):
        cs.EncryptedFileStore(store.home).get("OPENROUTER_API_KEY")


def test_entry_point_key_source(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli import secrets_store as cs

    class Source:
        def __init__(self, home) -> None:
            pass

        def data_key(self, create: bool) -> bytes:
            return b"k" * 32

    class EP:
        name = "kms"

        def load(self):
            return Source

    monkeypatch.setattr("importlib.metadata.entry_points", lambda group: [EP()] if group == "ziro.key_sources" else [])
    monkeypatch.setenv(cs.KEY_SOURCE_ENV, "kms")
    store = cs.EncryptedFileStore(cs.default_store().home)
    store.set("X_API_KEY", "v")
    assert cs.EncryptedFileStore(store.home).get("X_API_KEY") == "v"
    monkeypatch.setenv(cs.KEY_SOURCE_ENV, "nope")
    with pytest.raises(secrets_mod.SecretStoreError, match="not keyring, passphrase"):
        cs.EncryptedFileStore(store.home).get("X_API_KEY")


# -- 5. migration offer -----------------------------------------------------------------------------


def _plaintext_key() -> None:
    from ziro.state.env_store import user_env_path

    p = user_env_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("OPENROUTER_API_KEY=sk-plain\nOPENROUTER_MODEL=m\n")


def test_accepting_the_offer_moves_the_keys_and_keeps_a_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.state.env_store import read_env_file, user_env_path
    from ziro_cli.cli import secrets as cli
    from ziro_cli.secrets_store import default_store

    _plaintext_key()
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    lines = cli.offer_migration(lambda _: "")
    assert any("Moved OPENROUTER_API_KEY" in line for line in lines)
    assert read_env_file() == {"OPENROUTER_MODEL": "m"} and default_store().get("OPENROUTER_API_KEY") == "sk-plain"
    assert "sk-plain" in user_env_path().with_name(".env.bak").read_text()


def test_declining_is_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli.cli import secrets as cli

    _plaintext_key()
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert "Not moved" in cli.offer_migration(lambda _: "n")[0]
    assert cli.offer_migration(lambda _: pytest.fail("asked twice")) == []


# -- 6. /secrets ------------------------------------------------------------------------------------


def test_secrets_command_lists_names_and_never_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli.commands.builtins import secrets_lines, store_secret

    assert store_secret("OPENROUTER_API_KEY", "sk-hidden-value") == "Stored OPENROUTER_API_KEY."
    lines = secrets_lines()
    assert "OPENROUTER_API_KEY  set" in lines and not any("sk-hidden-value" in x for x in lines)
    assert store_secret("OPENROUTER_API_KEY", "") == "Deleted OPENROUTER_API_KEY."
    assert store_secret("OPENROUTER_API_KEY", "") == "OPENROUTER_API_KEY is not stored."


async def test_secret_modal_returns_the_typed_value() -> None:
    from textual.app import App
    from ziro_cli.tui.screens.secret_input import SecretInputScreen

    got: list[str | None] = []

    class Host(App[None]):
        def on_mount(self) -> None:
            self.push_screen(SecretInputScreen("X_API_KEY"), got.append)

    async with Host().run_test() as pilot:
        await pilot.press(*"abc", "enter")
    assert got == ["abc"]
