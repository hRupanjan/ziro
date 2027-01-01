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
from ziro.secrets import SecretStoreError, get_secret
from ziro_cli.secrets_store import KEY_ENV, KEYRING_SERVICE, EncryptedFileStore, default_store


def _home() -> Path:
    return Path(os.environ["ZIRO_HOME"])


def test_round_trip_never_writes_plaintext() -> None:
    store = default_store()
    store.set("OPENROUTER_API_KEY", "sk-or-very-secret")
    assert store.get("OPENROUTER_API_KEY") == "sk-or-very-secret"
    assert store.names() == ["OPENROUTER_API_KEY"]
    raw = store.path.read_bytes()
    assert b"sk-or-very-secret" not in raw and b"OPENROUTER_API_KEY" not in raw
    hid = json.loads((_home() / "ziro-home.json").read_text())["id"]
    assert keyring.get_password(KEYRING_SERVICE, f"data-key:{hid}")
    # a fresh instance (a new process) reads it back through the keyring
    assert EncryptedFileStore(_home()).get("OPENROUTER_API_KEY") == "sk-or-very-secret"
    assert store.delete("OPENROUTER_API_KEY") and store.names() == []
    assert not store.delete("OPENROUTER_API_KEY")


def test_reads_do_not_touch_keyring_without_a_file() -> None:
    keyring.set_keyring(fail.Keyring())
    store = EncryptedFileStore(_home())
    assert store.get("X_API_KEY") is None and store.names() == []
    assert not (_home() / "ziro-home.json").exists()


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


@pytest.mark.parametrize(("name", "winner"), [("OPENAI_API_KEY", "from-store"), ("BRAVE_API_KEY", "from-env")])
def test_get_secret_order_and_unreadable_reads_unset(name: str, winner: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(name, raising=False)
    default_store().set(name, "from-store")
    assert get_secret(name) == "from-store"
    monkeypatch.setenv(name, "from-env")
    assert get_secret(name) == winner  # a provider key: the stored login; any other name: the environment
    monkeypatch.delenv(name)
    default_store().path.write_text("garbage")
    assert get_secret(name) == ""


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

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-exported")
    persist_env({"OPENROUTER_API_KEY": "sk-2"})
    assert provider_api_key("openrouter") == "sk-2" and os.environ["OPENROUTER_API_KEY"] == "sk-exported"
    persist_env({"OPENROUTER_API_KEY": ""})
    assert provider_api_key("openrouter") == "sk-exported"
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "lf-exported")
    persist_env({"LANGFUSE_SECRET_KEY": "lf-new"})  # not a provider key: the file and the environment, as before
    assert read_env_file()["LANGFUSE_SECRET_KEY"] == os.environ["LANGFUSE_SECRET_KEY"] == "lf-new"


def test_persist_env_falls_back_to_file_without_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.state.env_store import persist_env, read_env_file

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    keyring.set_keyring(fail.Keyring())
    persist_env({"OPENROUTER_API_KEY": "sk-plain"})
    assert read_env_file()["OPENROUTER_API_KEY"] == get_secret("OPENROUTER_API_KEY") == "sk-plain"
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-exported")
    persist_env({"OPENROUTER_API_KEY": "sk-plain-2"})
    assert get_secret("OPENROUTER_API_KEY") == "sk-plain-2"
    persist_env({"OPENROUTER_API_KEY": ""})
    assert get_secret("OPENROUTER_API_KEY") == "sk-exported" and "OPENROUTER_API_KEY" not in read_env_file()
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "lf-exported")
    persist_env({"LANGFUSE_SECRET_KEY": ""})  # any other name still leaves both
    assert "LANGFUSE_SECRET_KEY" not in os.environ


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


def test_doctor_flags_plaintext_and_unreadable_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli.secrets_store import check_secrets
    from ziro.state.env_store import user_env_path

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)  # conftest exports one, a second finding of its own
    p = user_env_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("OPENROUTER_API_KEY=sk\n")
    default_store().path.write_text("garbage")
    _, issues = check_secrets()
    assert [(i.severity, i.path) for i in issues] == [("warning", "OPENROUTER_API_KEY"), ("error", "file")]


def test_damaged_keyring_entry_and_bad_nonce_raise_store_error() -> None:
    store = default_store()
    store.set("X_API_KEY", "v")
    hid = json.loads((_home() / "ziro-home.json").read_text())["id"]
    blob = json.loads(store.path.read_text())
    blob["nonce"] = base64.b64encode(b"short").decode()
    store.path.write_text(json.dumps(blob))
    with pytest.raises(SecretStoreError, match="does not decrypt"):
        EncryptedFileStore(_home()).get("X_API_KEY")
    keyring.set_password(KEYRING_SERVICE, f"data-key:{hid}", "!!not base64!!")
    with pytest.raises(SecretStoreError, match="damaged"):
        EncryptedFileStore(_home()).get("X_API_KEY")


# -- pluggable sources (ZIRO_SECRET_STORES) -----------------------------------------------------


class _DictSource:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def names(self) -> list[str]:
        return sorted(self.values)


class _Broken:
    def get(self, name: str) -> str | None:
        raise RuntimeError("sk-leaked-in-message")

    def names(self) -> list[str]:
        return []


def _entry_points(monkeypatch: pytest.MonkeyPatch, factories: dict[str, object]) -> None:
    import importlib.metadata as md

    class _EP:
        def __init__(self, name: str, factory: object) -> None:
            self.name, self._factory = name, factory

        def load(self) -> object:
            return self._factory

    def fake(*, group: str) -> list[_EP]:
        assert group == "ziro.secret_stores"
        return [_EP(n, f) for n, f in factories.items()]

    monkeypatch.setattr(md, "entry_points", fake)


def test_sources_are_read_in_order_around_env(monkeypatch: pytest.MonkeyPatch) -> None:
    homes: list[Path] = []

    def vault(home: Path) -> _DictSource:
        homes.append(home)
        return _DictSource({"OPENAI_API_KEY": "from-vault", "X_API_KEY": "vault-x"})

    _entry_points(monkeypatch, {"vault": vault})
    default_store().set("OPENAI_API_KEY", "from-file")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("ZIRO_SECRET_STORES", "vault, file")
    assert get_secret("OPENAI_API_KEY") == "from-vault"
    monkeypatch.setenv("ZIRO_SECRET_STORES", "file,vault")
    assert get_secret("OPENAI_API_KEY") == "from-file"
    assert get_secret("X_API_KEY") == "vault-x"  # the file has none, the next source does
    monkeypatch.setenv("OPENAI_API_KEY", "from-env")
    assert get_secret("OPENAI_API_KEY") == "from-file"  # a provider key: the sources before the environment
    monkeypatch.setenv("X_API_KEY", "from-env")
    assert get_secret("X_API_KEY") == "from-env"  # any other name: the environment first
    assert homes == [_home()]  # built once per home, with the home


def test_failing_and_unknown_sources_are_skipped_without_leaking(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    from loguru import logger

    _entry_points(monkeypatch, {"broken": lambda home: _Broken()})
    default_store().set("OPENAI_API_KEY", "from-file")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("ZIRO_SECRET_STORES", "missing,broken,file")
    seen: list[str] = []
    sink = logger.add(seen.append, level="WARNING")
    try:
        assert get_secret("OPENAI_API_KEY") == "from-file"
    finally:
        logger.remove(sink)
    text = "".join(seen)
    assert "missing" in text and "RuntimeError" in text and "sk-leaked-in-message" not in text


def test_doctor_reports_a_source_that_does_not_load(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli.secrets_store import check_secrets

    _entry_points(monkeypatch, {})
    monkeypatch.setenv("ZIRO_SECRET_STORES", "aws")
    _, issues = check_secrets()
    assert [(i.severity, i.path) for i in issues] == [("error", "aws")]
    assert "not installed" in issues[0].message


def test_env_files_cannot_set_the_key_or_the_sources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import ziro_cli.secrets_store as secrets_mod
    from ziro.state.env_store import load_env_layers, user_env_path

    monkeypatch.chdir(tmp_path)  # no repo .env up the tree
    monkeypatch.delenv(KEY_ENV, raising=False)
    monkeypatch.delenv("ZIRO_SECRET_STORES", raising=False)
    p = user_env_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{KEY_ENV}=planted\nZIRO_SECRET_STORES=evil\n")
    load_env_layers()
    assert KEY_ENV not in os.environ and "ZIRO_SECRET_STORES" not in os.environ
    assert secrets_mod._env_key == ""


def test_process_key_leaves_environ_but_still_unlocks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from ziro_cli.secrets_store import install

    monkeypatch.chdir(tmp_path)
    keyring.set_keyring(fail.Keyring())
    monkeypatch.setenv(KEY_ENV, base64.urlsafe_b64encode(b"k" * 32).decode())
    install()  # the CLI host moves the key out of the environment at startup
    assert KEY_ENV not in os.environ  # a child process started now does not inherit it
    store = EncryptedFileStore(_home())
    store.set("X_API_KEY", "v")
    assert EncryptedFileStore(_home()).get("X_API_KEY") == "v"


# -- which keys move, and the plaintext notice -----------------------------------------------------


def test_only_provider_keys_move(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.llm.custom import save_custom_provider
    from ziro.state.env_store import persist_env, provider_key_names, read_env_file

    save_custom_provider("acme", style="openai", base_url="https://acme.example/v1", headers={}, models=["m"])
    assert {"OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ACME_API_KEY"} <= provider_key_names()
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    persist_env({"ACME_API_KEY": "sk-acme", "BRAVE_API_KEY": "sk-brave"})
    assert default_store().get("ACME_API_KEY") == "sk-acme"
    assert read_env_file()["BRAVE_API_KEY"] == "sk-brave" and default_store().get("BRAVE_API_KEY") is None
    monkeypatch.delenv("BRAVE_API_KEY")


def test_migrate_leaves_other_api_keys(capsys: pytest.CaptureFixture[str]) -> None:
    from ziro.state.env_store import read_env_file, user_env_path
    from ziro_cli.cli import secrets as cli

    p = user_env_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("OPENROUTER_API_KEY=sk-or\nBRAVE_API_KEY=sk-brave\n")
    assert cli.main(["migrate"]) == 0
    assert read_env_file() == {"BRAVE_API_KEY": "sk-brave"}
    assert default_store().names() == ["OPENROUTER_API_KEY"]


def test_set_removes_the_shadowing_plaintext_copy(monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    from ziro.state.env_store import read_env_file, user_env_path
    from ziro_cli.cli import secrets as cli

    p = user_env_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("OPENROUTER_API_KEY=sk-old\nOPENROUTER_MODEL=m\n")
    monkeypatch.setattr("sys.stdin", io.StringIO("sk-new\n"))
    assert cli.main(["set", "OPENROUTER_API_KEY"]) == 0
    assert "removed its plaintext copy" in capsys.readouterr().out
    assert read_env_file() == {"OPENROUTER_MODEL": "m"}
    p.write_text("OPENROUTER_API_KEY=sk-old\n")
    assert cli.main(["delete", "OPENROUTER_API_KEY"]) == 0
    assert read_env_file() == {} and default_store().names() == []


def test_plaintext_notice_names_the_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.state.env_store import user_env_path
    from ziro_cli.secrets_store import plaintext_key_notice

    assert plaintext_key_notice() is None
    p = user_env_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("OPENROUTER_API_KEY=sk\nBRAVE_API_KEY=x\n")
    notice = plaintext_key_notice()
    assert notice and "OPENROUTER_API_KEY is stored in plaintext" in notice and "BRAVE" not in notice
    assert "`ziro secrets migrate`" in notice and KEY_ENV not in notice
    keyring.set_keyring(fail.Keyring())
    notice = plaintext_key_notice()
    assert notice and KEY_ENV in notice and "ziro secrets keygen" in notice


# -- D7: plugin secrets are per home -----------------------------------------------------------------


@pytest.fixture
def token_plugin():
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin
    from ziro.plugins.registry import PluginRegistry
    from ziro.plugins.user_config import parse_user_config

    schema, errors = parse_user_config(
        {"TOKEN": {"type": "string", "title": "T", "description": "d", "sensitive": True}})
    assert errors == []
    reg = PluginRegistry()
    reg.add(Plugin(id="mkt/lf", name="lf", user_config_schema=schema))
    discovery._REGISTRY = reg


def test_two_homes_keep_separate_plugin_secrets(token_plugin, memory_keyring, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.plugins.user_config import get_values, set_value, unset_value

    def in_home(name: str) -> None:
        monkeypatch.setenv("ZIRO_HOME", str(tmp_path / name))

    in_home("work")
    set_value("mkt/lf", "TOKEN", "work-token")
    in_home("personal")
    set_value("mkt/lf", "TOKEN", "personal-token")
    assert get_values("mkt/lf", include_sensitive=True)["TOKEN"] == "personal-token"
    in_home("work")
    assert get_values("mkt/lf", include_sensitive=True)["TOKEN"] == "work-token"
    unset_value("mkt/lf", "TOKEN")
    in_home("personal")
    assert get_values("mkt/lf", include_sensitive=True)["TOKEN"] == "personal-token"


def test_legacy_shared_entry_is_adopted_only_by_a_home_that_set_it(
        token_plugin, memory_keyring, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli.secrets_store import PLUGIN_KEYRING_SERVICE as PLUGINS
    from ziro.plugins.user_config import get_values, set_value, unset_value
    from ziro.secrets import home_id

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "old"))
    set_value("mkt/lf", "TOKEN", "t")  # sets this home's marker
    hid = home_id(tmp_path / "old", create=False)
    # rewrite as a pre-F57 install would have left it: only the shared account
    memory_keyring.delete_password(PLUGINS, f"{hid}:mkt/lf:TOKEN")
    memory_keyring.set_password(PLUGINS, "mkt/lf:TOKEN", "legacy")
    assert get_values("mkt/lf", include_sensitive=True)["TOKEN"] == "legacy"
    assert memory_keyring.get_password(PLUGINS, f"{hid}:mkt/lf:TOKEN") == "legacy"  # copied over
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "fresh"))
    assert "TOKEN" not in get_values("mkt/lf", include_sensitive=True)  # no marker here: never read
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "old"))
    unset_value("mkt/lf", "TOKEN")
    assert memory_keyring.get_password(PLUGINS, "mkt/lf:TOKEN") is None
    assert memory_keyring.get_password(PLUGINS, f"{hid}:mkt/lf:TOKEN") is None


# -- review round 2 ------------------------------------------------------------------------------


def test_home_id_file_without_an_id_raises_never_shares(token_plugin, memory_keyring) -> None:
    from ziro.plugins.user_config import UserConfigError, set_value
    from ziro.secrets import home_id

    (_home() / "ziro-home.json").parent.mkdir(parents=True, exist_ok=True)
    (_home() / "ziro-home.json").write_text("{}")
    with pytest.raises(SecretStoreError, match="holds no home id"):
        home_id(_home(), create=True)
    with pytest.raises(UserConfigError):  # refused, not stored under a "None:" account
        set_value("mkt/lf", "TOKEN", "t")
    assert not any(acct.startswith("None:") for _, acct in memory_keyring.store)


def test_refused_legacy_copy_still_returns_the_value(token_plugin, memory_keyring,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli.secrets_store import PLUGIN_KEYRING_SERVICE as PLUGINS
    from ziro.plugins.user_config import _secret_name, get_values, set_value
    from ziro_cli.secrets_store import KeyringPluginSecrets

    set_value("mkt/lf", "TOKEN", "t")
    memory_keyring.delete_password(PLUGINS, KeyringPluginSecrets._account(_secret_name("mkt/lf", "TOKEN")))
    memory_keyring.set_password(PLUGINS, "mkt/lf:TOKEN", "legacy")

    def refuse(service: str, user: str, password: str) -> None:
        raise RuntimeError("read-only keychain")

    monkeypatch.setattr(memory_keyring, "set_password", refuse)
    assert get_values("mkt/lf", include_sensitive=True)["TOKEN"] == "legacy"


def test_migrate_refuses_when_file_is_not_a_source(monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    from ziro.state.env_store import read_env_file, user_env_path
    from ziro_cli.cli import secrets as cli

    p = user_env_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("OPENROUTER_API_KEY=sk\n")
    monkeypatch.setenv("ZIRO_SECRET_STORES", "vault")
    assert cli.main(["migrate"]) == 1
    assert read_env_file() == {"OPENROUTER_API_KEY": "sk"}  # nothing moved, nothing lost


def test_third_party_store_error_text_and_failed_start_are_contained(monkeypatch: pytest.MonkeyPatch) -> None:
    from loguru import logger

    class _Raises:
        def get(self, name: str) -> str | None:
            raise SecretStoreError("value sk-in-message")

        def names(self) -> list[str]:
            return []

    starts: list[Path] = []

    def flaky(home: Path) -> _Raises:
        starts.append(home)
        raise ConnectionError("no network")

    _entry_points(monkeypatch, {"raises": lambda home: _Raises(), "flaky": flaky})
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("ZIRO_SECRET_STORES", "raises,flaky")
    seen: list[str] = []
    sink = logger.add(seen.append, level="WARNING")
    try:
        assert get_secret("OPENAI_API_KEY") == ""
        assert get_secret("OPENAI_API_KEY") == ""
    finally:
        logger.remove(sink)
    text = "".join(seen)
    assert "sk-in-message" not in text and "SecretStoreError" in text
    assert len(starts) == 1  # a failed start is cached, not retried per read
    assert sum("flaky skipped" in line for line in seen) == 1  # and warned about once


def test_forget_removes_the_legacy_secret_even_when_the_home_id_is_broken(token_plugin, memory_keyring) -> None:
    from ziro.plugins.user_config import forget_plugin, set_value
    from ziro_cli.secrets_store import PLUGIN_KEYRING_SERVICE as PLUGINS

    set_value("mkt/lf", "TOKEN", "t")
    memory_keyring.set_password(PLUGINS, "mkt/lf:TOKEN", "legacy")
    (_home() / "ziro-home.json").write_text("{}")  # home_id now raises
    forget_plugin("mkt/lf")
    assert memory_keyring.get_password(PLUGINS, "mkt/lf:TOKEN") is None
