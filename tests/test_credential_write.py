"""F61: the write path of sign-in and sign-out, which reports store errors and keeps exported keys."""
from __future__ import annotations

import io
import os
import stat
import sys
from pathlib import Path

import keyring
import pytest
from keyring.backends import fail
from keyring.errors import KeyringLocked
from ziro.llm.registry import credentials_generation
from ziro.secrets import SecretStoreError, get_secret
from ziro.state.env_store import load_env_layers, read_env_file, user_env_path
from ziro_cli import secrets_store as cs
from ziro_cli.cli import secrets as cli
from ziro_cli.commands.builtins import store_secret
from ziro_cli.secrets_store import default_store, delete_credential, save_credential, sign_in_blocker

NAME = "OPENROUTER_API_KEY"


@pytest.fixture(autouse=True)
def _clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(NAME, "")
    monkeypatch.delenv(NAME)


def _home_env(text: str) -> None:
    user_env_path().parent.mkdir(parents=True, exist_ok=True)
    user_env_path().write_text(text, encoding="utf-8")


def _vault(monkeypatch: pytest.MonkeyPatch, values: dict[str, str], sources: str) -> None:
    class Vault:
        def get(self, name: str) -> str | None:
            return values.get(name)

        def names(self) -> list[str]:
            return sorted(values)

    monkeypatch.setenv(cs.STORES_ENV, sources)
    cs._SOURCES[("vault", default_store().home)] = Vault()


def _lock_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object) -> None:
        raise KeyringLocked("made-up-detail")

    monkeypatch.setattr(keyring, "get_password", refuse)
    monkeypatch.setattr(keyring, "set_password", refuse)
    cs._STORES.clear()  # a new process: the data key is not in memory


def test_sign_in_and_out_brings_the_exported_key_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(NAME, "made-up-exported")
    before = credentials_generation()
    assert get_secret(NAME) == "made-up-exported"
    assert save_credential(NAME, "made-up-stored") == "store"
    assert get_secret(NAME) == "made-up-stored" and credentials_generation() == before + 1
    assert delete_credential(NAME) is True
    assert get_secret(NAME) == os.environ[NAME] == "made-up-exported" and credentials_generation() == before + 2
    assert delete_credential(NAME) is False and os.environ[NAME] == "made-up-exported"


def test_home_env_value_leaves_the_environment_with_the_key() -> None:
    _home_env(f"{NAME}=made-up-home\nOPENROUTER_MODEL=m\n")
    load_env_layers()
    assert os.environ[NAME] == "made-up-home"
    assert save_credential(NAME, "made-up-stored") == "store"
    assert NAME not in os.environ and read_env_file() == {"OPENROUTER_MODEL": "m"}
    _home_env(f"{NAME}=made-up-home\n")
    load_env_layers()
    assert delete_credential(NAME) is True  # the stored one and the copy in .env
    assert get_secret(NAME) == "" and NAME not in os.environ and read_env_file() == {}


def test_a_project_key_stays_after_sign_out() -> None:
    Path(".env").write_text(f"{NAME}=made-up-project\n")
    load_env_layers()
    save_credential(NAME, "made-up-stored")
    delete_credential(NAME)
    assert get_secret(NAME) == "made-up-project"


def test_locked_store_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    default_store().set(NAME, "made-up-old")
    _home_env("OPENROUTER_MODEL=m\n")
    monkeypatch.setenv(NAME, "made-up-exported")
    files = {p: p.read_bytes() for p in (default_store().path, user_env_path())}
    _lock_keyring(monkeypatch)
    with pytest.raises(SecretStoreError, match="refused to read the secrets key"):
        save_credential(NAME, "made-up-new")
    with pytest.raises(SecretStoreError):
        delete_credential(NAME)
    assert {p: p.read_bytes() for p in files} == files and os.environ[NAME] == "made-up-exported"


def test_locked_keyring_without_a_store_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _lock_keyring(monkeypatch)
    with pytest.raises(SecretStoreError, match="credential store refused"):
        save_credential(NAME, "made-up-new")
    assert not user_env_path().exists() and not default_store().path.exists()


def test_no_credential_store_uses_env_file(monkeypatch: pytest.MonkeyPatch) -> None:
    keyring.set_keyring(fail.Keyring())
    monkeypatch.setenv(NAME, "made-up-exported")
    assert save_credential(NAME, "made-up-plain") == "env"
    assert read_env_file() == {NAME: "made-up-plain"} and not default_store().path.exists()
    if sys.platform != "win32":
        assert stat.S_IMODE(user_env_path().stat().st_mode) == 0o600
    assert get_secret(NAME) == "made-up-plain" and os.environ[NAME] == "made-up-exported"
    assert delete_credential(NAME) is True and get_secret(NAME) == "made-up-exported"


def test_a_refused_env_file_keeps_the_old_key(monkeypatch: pytest.MonkeyPatch) -> None:
    keyring.set_keyring(fail.Keyring())
    _home_env(f"{NAME}=made-up-old\n")
    load_env_layers()

    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError("made-up")

    monkeypatch.setattr("ziro.state.env_store.atomic_write_text", refuse)
    with pytest.raises(SecretStoreError, match="PermissionError"):
        save_credential(NAME, "made-up-new")
    assert read_env_file() == {NAME: "made-up-old"} and get_secret(NAME) == os.environ[NAME] == "made-up-old"


@pytest.mark.parametrize("value", ["", "a\nZIRO_LLM_PROVIDER=openai", "a #b", "${HOME}"])
def test_env_file_refuses_a_value_it_cannot_hold(value: str) -> None:
    keyring.set_keyring(fail.Keyring())
    with pytest.raises(SecretStoreError):
        save_credential(NAME, value)
    assert not user_env_path().exists()


def test_existing_store_without_keyring_is_not_bypassed() -> None:
    default_store().set(NAME, "made-up-old")
    cs._STORES.clear()
    keyring.set_keyring(fail.Keyring())
    with pytest.raises(SecretStoreError, match="no OS credential store"):
        save_credential(NAME, "made-up-new")
    assert not user_env_path().exists()


def test_env_key_source_without_a_key_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cs.KEY_SOURCE_ENV, "env")
    with pytest.raises(SecretStoreError, match="is not set"):
        save_credential(NAME, "made-up-new")
    assert not user_env_path().exists()


def test_a_store_file_that_cannot_be_written_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*args: object, **kwargs: object) -> None:
        raise OSError("made-up-disk-full")

    monkeypatch.setattr(default_store(), "_save", full)
    with pytest.raises(SecretStoreError, match="OSError"):
        save_credential(NAME, "made-up-new")
    assert not user_env_path().exists()


def test_blockers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert sign_in_blocker(NAME) is None
    _vault(monkeypatch, {NAME: "made-up-vault"}, "vault")
    only = ("Ziro is set to read keys from `vault` only. Add `file` to `ZIRO_SECRET_STORES`, "
            "or put the key there.")
    assert sign_in_blocker(NAME) == only
    with pytest.raises(SecretStoreError) as error:
        save_credential(NAME, "made-up-new")
    assert str(error.value) == only and not default_store().path.exists()
    monkeypatch.setenv(cs.STORES_ENV, "vault,file")
    assert sign_in_blocker(NAME) == "`vault` already gives ziro this key. Change it there."
    assert sign_in_blocker("OPENAI_API_KEY") is None
    monkeypatch.setenv(cs.STORES_ENV, "file,vault")
    assert sign_in_blocker(NAME) is None
    monkeypatch.setenv(cs.KEY_SOURCE_ENV, "passphrase")
    assert sign_in_blocker(NAME) is None
    assert sign_in_blocker(NAME, can_prompt=False) == "Run `ziro login openrouter` in a terminal."
    monkeypatch.setattr(cs, "_passphrase", "made-up-phrase")
    assert sign_in_blocker(NAME, can_prompt=False) is None


def test_secrets_delete_keeps_an_exported_key(monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv(NAME, "made-up-exported")
    for delete in (lambda: store_secret(NAME, ""), lambda: cli.main(["delete", NAME])):
        default_store().set(NAME, "made-up-stored")
        _home_env(f"{NAME}=made-up-home\n")
        delete()
        assert get_secret(NAME) == os.environ[NAME] == "made-up-exported" and read_env_file() == {}
    for write in (lambda: store_secret(NAME, "made-up-new"), lambda: cli.main(["set", NAME])):
        monkeypatch.setattr("sys.stdin", io.StringIO("made-up-new\n"))
        _home_env(f"{NAME}=made-up-home\n")
        write()
        assert os.environ[NAME] == "made-up-exported" and get_secret(NAME) == "made-up-new"
    _home_env(f"{NAME}=made-up-home\n")
    assert store_secret(NAME, "") == f"Deleted {NAME} (and removed its plaintext copy from .env)."
    _home_env(f"{NAME}=made-up-home\n")  # nothing in the store, only the copy
    assert store_secret(NAME, "") == f"Deleted {NAME} (and removed its plaintext copy from .env)."


def test_migrate_keeps_an_exported_key_and_the_stored_login(monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv(NAME, "made-up-exported")
    default_store().set(NAME, "made-up-stored")
    _home_env(f"{NAME}=made-up-home\nANTHROPIC_API_KEY=made-up-moved\n")
    assert cli.main(["migrate"]) == 0
    assert read_env_file() == {} and os.environ[NAME] == "made-up-exported"
    assert default_store().get("ANTHROPIC_API_KEY") == "made-up-moved"
    # the stored login is the one in use: the older plaintext copy must not replace it
    assert get_secret(NAME) == "made-up-stored"
    out = capsys.readouterr().out
    assert "Moved ANTHROPIC_API_KEY " in out and f"Kept the stored {NAME}" in out


def test_marker_key_is_in_no_log_or_error(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    from loguru import logger

    marker = "made-up-marker-key-123"
    logged: list[str] = []
    sink = logger.add(lambda m: logged.append(str(m)), level="TRACE")
    texts = []
    try:
        save_credential(NAME, marker)
        delete_credential(NAME)
        default_store().set(NAME, "made-up-old")
        _lock_keyring(monkeypatch)
        for attempt in (lambda: save_credential(NAME, marker), lambda: delete_credential(NAME)):
            with pytest.raises(SecretStoreError) as error:
                attempt()
            texts.append(repr(error.value))
        monkeypatch.setenv(NAME, marker)
        assert get_secret(NAME) == marker
        texts += cs.take_fallback_notices()
    finally:
        logger.remove(sink)
    out, err = capfd.readouterr()
    assert len(texts) == 3 and marker not in "".join([*logged, *texts, out, err])
