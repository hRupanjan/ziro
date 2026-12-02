"""F57 secret store: encrypted per-home file, data key in the keyring or ZIRO_SECRETS_KEY."""
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path

import keyring
import pytest
from keyring.backends import fail
from ziro.secrets import (
    KEY_ENV,
    KEYRING_SERVICE,
    EncryptedFileStore,
    SecretStoreError,
    default_store,
    get_secret,
)


def _home() -> Path:
    return Path(os.environ["ZIRO_HOME"])


def test_round_trip_never_writes_plaintext() -> None:
    store = default_store()
    store.set("OPENROUTER_API_KEY", "sk-or-very-secret")
    assert store.get("OPENROUTER_API_KEY") == "sk-or-very-secret"
    assert store.names() == ["OPENROUTER_API_KEY"]
    raw = store.path.read_bytes()
    assert b"sk-or-very-secret" not in raw and b"OPENROUTER_API_KEY" not in raw
    hid = json.loads((_home() / "home.json").read_text())["id"]
    assert keyring.get_password(KEYRING_SERVICE, f"data-key:{hid}")
    # a fresh instance (a new process) reads it back through the keyring
    assert EncryptedFileStore(_home()).get("OPENROUTER_API_KEY") == "sk-or-very-secret"
    assert store.delete("OPENROUTER_API_KEY") and store.names() == []
    assert not store.delete("OPENROUTER_API_KEY")


def test_reads_do_not_touch_keyring_without_a_file() -> None:
    keyring.set_keyring(fail.Keyring())
    store = EncryptedFileStore(_home())
    assert store.get("X_API_KEY") is None and store.names() == []
    assert not (_home() / "home.json").exists()


def test_no_credential_store_refuses_then_env_key_works(monkeypatch: pytest.MonkeyPatch) -> None:
    keyring.set_keyring(fail.Keyring())
    with pytest.raises(SecretStoreError, match=KEY_ENV):
        EncryptedFileStore(_home()).set("X_API_KEY", "v")
    monkeypatch.setenv(KEY_ENV, base64.urlsafe_b64encode(b"k" * 32).decode().rstrip("="))
    store = EncryptedFileStore(_home())
    store.set("X_API_KEY", "v")
    assert EncryptedFileStore(_home()).get("X_API_KEY") == "v"


def test_bad_env_key_and_wrong_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "short")
    with pytest.raises(SecretStoreError, match="32 bytes"):
        EncryptedFileStore(_home()).set("X_API_KEY", "v")
    monkeypatch.setenv(KEY_ENV, base64.urlsafe_b64encode(b"a" * 32).decode())
    EncryptedFileStore(_home()).set("X_API_KEY", "v")
    monkeypatch.setenv(KEY_ENV, base64.urlsafe_b64encode(b"b" * 32).decode())
    with pytest.raises(SecretStoreError, match="does not decrypt"):
        EncryptedFileStore(_home()).get("X_API_KEY")


def test_file_from_another_home_does_not_decrypt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, base64.urlsafe_b64encode(b"a" * 32).decode())
    a, b = tmp_path / "a", tmp_path / "b"
    EncryptedFileStore(a).set("X_API_KEY", "v")
    EncryptedFileStore(b).set("Y_API_KEY", "w")
    (b / "secrets.enc").write_bytes((a / "secrets.enc").read_bytes())  # same key, other home id
    with pytest.raises(SecretStoreError):
        EncryptedFileStore(b).get("X_API_KEY")


def test_corrupt_file_and_bad_name() -> None:
    store = default_store()
    with pytest.raises(SecretStoreError, match="invalid secret name"):
        store.set("lower", "v")
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text("not json")
    with pytest.raises(SecretStoreError, match="corrupt"):
        EncryptedFileStore(_home()).names()


def test_get_secret_env_wins_and_unreadable_reads_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    default_store().set("OPENAI_API_KEY", "from-store")
    assert get_secret("OPENAI_API_KEY") == "from-store"
    monkeypatch.setenv("OPENAI_API_KEY", "from-env")
    assert get_secret("OPENAI_API_KEY") == "from-env"
    monkeypatch.delenv("OPENAI_API_KEY")
    default_store().path.write_text("garbage")
    assert get_secret("OPENAI_API_KEY") == ""


def test_persist_env_routes_api_keys_to_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core.config import provider_api_key
    from ziro.state.env_store import persist_env, read_env_file

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    persist_env({"OPENROUTER_API_KEY": "sk-1", "OPENROUTER_MODEL": "m"})
    env = read_env_file()
    assert "OPENROUTER_API_KEY" not in env and env["OPENROUTER_MODEL"] == "m"
    assert "OPENROUTER_API_KEY" not in os.environ
    assert provider_api_key("openrouter") == "sk-1"
    persist_env({"OPENROUTER_API_KEY": ""})
    assert provider_api_key("openrouter") == ""


def test_persist_env_falls_back_to_file_without_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.state.env_store import persist_env, read_env_file

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    keyring.set_keyring(fail.Keyring())
    persist_env({"OPENROUTER_API_KEY": "sk-plain"})
    assert read_env_file()["OPENROUTER_API_KEY"] == "sk-plain"
    monkeypatch.delenv("OPENROUTER_API_KEY")


def test_cli_set_list_delete_migrate(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from ziro.state.env_store import read_env_file, user_env_path
    from ziro_cli.cli import secrets as cli

    monkeypatch.setattr("sys.stdin", io.StringIO("sk-typed\n"))
    assert cli.main(["set", "ANTHROPIC_API_KEY"]) == 0
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY" in out and "sk-typed" not in out
    assert cli.main(["delete", "ANTHROPIC_API_KEY"]) == 0
    assert cli.main(["delete", "ANTHROPIC_API_KEY"]) == 1
    assert cli.main([]) == 2

    p = user_env_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("OPENAI_API_KEY=sk-old\nOPENAI_MODEL=gpt\n")
    assert cli.main(["migrate"]) == 0
    assert read_env_file() == {"OPENAI_MODEL": "gpt"}
    assert default_store().get("OPENAI_API_KEY") == "sk-old"
    capsys.readouterr()
    assert cli.main(["keygen"]) == 0
    assert len(base64.urlsafe_b64decode(capsys.readouterr().out.strip())) == 32


def test_doctor_flags_plaintext_and_unreadable_store() -> None:
    from ziro.config_doctor.checks import check_secrets
    from ziro.state.env_store import user_env_path

    p = user_env_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("OPENROUTER_API_KEY=sk\n")
    default_store().path.write_text("garbage")
    issues = check_secrets()
    assert [(i.severity, i.path) for i in issues] == [("warning", "OPENROUTER_API_KEY"), ("error", "")]


def test_damaged_keyring_entry_and_bad_nonce_raise_store_error() -> None:
    store = default_store()
    store.set("X_API_KEY", "v")
    hid = json.loads((_home() / "home.json").read_text())["id"]
    blob = json.loads(store.path.read_text())
    blob["nonce"] = base64.b64encode(b"short").decode()
    store.path.write_text(json.dumps(blob))
    with pytest.raises(SecretStoreError, match="does not decrypt"):
        EncryptedFileStore(_home()).get("X_API_KEY")
    keyring.set_password(KEYRING_SERVICE, f"data-key:{hid}", "!!not base64!!")
    with pytest.raises(SecretStoreError, match="damaged"):
        EncryptedFileStore(_home()).get("X_API_KEY")
