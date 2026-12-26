# tests/test_plugin_user_config_store.py
import json
import multiprocessing
import os
import stat

import pytest

from ziro.plugins import discovery
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import (
    UserConfigError, code_values, describe_options, get_values, is_configured,
    mark_configured, markdown_values, missing_required, needs_prompt,
    option_env, parse_user_config, set_value, unset_value)
from ziro.plugins.user_config import _secret_name
from ziro_cli.secrets_store import PLUGIN_KEYRING_SERVICE, KeyringPluginSecrets, keyring_available

SCHEMA = {
    "TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True, "required": True},
    "URL": {"type": "string", "title": "URL", "description": "d", "default": "https://a.example"},
    "MAX": {"type": "number", "title": "Max", "description": "d", "default": 20000},
    "DEBUG": {"type": "boolean", "title": "Debug", "description": "d"},
    "NAME": {"type": "string", "title": "Name", "description": "d", "required": True},
}


def _register(*plugins):
    reg = PluginRegistry()
    for p in plugins:
        reg.add(p)
    discovery._REGISTRY = reg


@pytest.fixture
def plugin():
    schema, errors = parse_user_config(SCHEMA)
    assert errors == []
    p = Plugin(id="mkt/lf", name="lf", user_config_schema=schema)
    _register(p)
    return p


def _config_file():
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / "plugins" / "config.json"


def test_defaults_only(plugin):
    assert get_values("mkt/lf", include_sensitive=True) == {"URL": "https://a.example", "MAX": "20000"}


def test_non_sensitive_stored_typed(plugin):
    set_value("mkt/lf", "MAX", "5")
    set_value("mkt/lf", "DEBUG", "yes")
    assert json.loads(_config_file().read_text(encoding="utf-8"))["mkt/lf"] == {"MAX": 5, "DEBUG": True}
    assert get_values("mkt/lf", include_sensitive=False)["DEBUG"] == "true"


def test_sensitive_goes_to_keyring_never_disk(plugin, memory_keyring):
    set_value("mkt/lf", "TOKEN", "sk-123")
    assert memory_keyring.store[(PLUGIN_KEYRING_SERVICE, KeyringPluginSecrets._account(_secret_name("mkt/lf", "TOKEN")))] == "sk-123"
    assert "sk-123" not in _config_file().read_text(encoding="utf-8")
    assert "TOKEN" not in get_values("mkt/lf", include_sensitive=False)
    assert get_values("mkt/lf", include_sensitive=True)["TOKEN"] == "sk-123"


def test_refuses_sensitive_without_backend(plugin):
    import keyring
    from keyring.backends import fail

    keyring.set_keyring(fail.Keyring())
    assert keyring_available() is False
    with pytest.raises(UserConfigError, match="No OS credential store is available, so TOKEN was not saved"):
        set_value("mkt/lf", "TOKEN", "sk-123")
    path = _config_file()
    assert not path.exists() or "sk-123" not in path.read_text(encoding="utf-8")
    assert "TOKEN" not in get_values("mkt/lf", include_sensitive=True)


def test_keyring_write_error_is_a_refusal(plugin, memory_keyring, monkeypatch):
    from keyring.errors import PasswordSetError

    def boom(*args):
        raise PasswordSetError("locked")

    monkeypatch.setattr(memory_keyring, "set_password", boom)
    with pytest.raises(UserConfigError, match="The OS credential store refused TOKEN: PasswordSetError"):
        set_value("mkt/lf", "TOKEN", "sk-123")


def test_unknown_plugin_key_and_bad_value(plugin):
    with pytest.raises(UserConfigError, match="no such plugin: x/y"):
        set_value("x/y", "A", "1")
    with pytest.raises(UserConfigError, match="mkt/lf has no option NOPE"):
        set_value("mkt/lf", "NOPE", "1")
    with pytest.raises(UserConfigError, match="MAX: expected a number"):
        set_value("mkt/lf", "MAX", "abc")


def test_cc_plugin_configs_are_defaults_and_ziro_wins(plugin, tmp_path, monkeypatch):
    home = tmp_path / "cc"
    home.mkdir()
    (home / "settings.json").write_text(json.dumps({"pluginConfigs": {"lf@mkt": {"options": {
        "URL": "https://cc.example", "NAME": "cc-name", "TOKEN": "leak"}}}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    values = get_values("mkt/lf", include_sensitive=True)
    assert values["URL"] == "https://cc.example" and values["NAME"] == "cc-name"
    assert "TOKEN" not in values
    assert is_configured("mkt/lf")
    set_value("mkt/lf", "URL", "https://z.example")
    assert get_values("mkt/lf", include_sensitive=False)["URL"] == "https://z.example"


def test_bad_stored_value_falls_through(plugin):
    _config_file().parent.mkdir(parents=True, exist_ok=True)
    _config_file().write_text(json.dumps({"mkt/lf": {"MAX": "oops"}}), encoding="utf-8")
    assert get_values("mkt/lf", include_sensitive=False)["MAX"] == "20000"


def test_missing_required_and_needs_prompt(plugin):
    assert missing_required(plugin) == ["TOKEN", "NAME"] and needs_prompt(plugin)
    set_value("mkt/lf", "TOKEN", "sk-1")
    set_value("mkt/lf", "NAME", "n")
    assert missing_required(plugin) == [] and not needs_prompt(plugin)


def test_optional_only_plugin_is_asked_once():
    schema, _ = parse_user_config({"OPT": {"type": "string", "title": "t", "description": "d"}})
    p = Plugin(id="m/o", name="o", user_config_schema=schema)
    _register(p)
    assert needs_prompt(p)
    mark_configured("m/o")
    assert not needs_prompt(p)


def test_needs_prompt_tolerates_stubs():
    import types

    assert needs_prompt(types.SimpleNamespace(id="x/y")) is False


def test_unset(plugin, memory_keyring):
    set_value("mkt/lf", "TOKEN", "sk-1")
    set_value("mkt/lf", "MAX", "7")
    unset_value("mkt/lf", "TOKEN")
    unset_value("mkt/lf", "MAX")
    assert (PLUGIN_KEYRING_SERVICE, KeyringPluginSecrets._account(_secret_name("mkt/lf", "TOKEN"))) not in memory_keyring.store
    assert get_values("mkt/lf", include_sensitive=True)["MAX"] == "20000"


def test_value_views(plugin):
    set_value("mkt/lf", "TOKEN", "sk-1")
    set_value("mkt/lf", "NAME", "n")
    assert markdown_values("mkt/lf") == {"TOKEN": "<sensitive:TOKEN>", "URL": "https://a.example",
                                         "MAX": "20000", "DEBUG": "", "NAME": "n"}
    assert code_values("mkt/lf") == {"TOKEN": "sk-1", "URL": "https://a.example",
                                     "MAX": "20000", "DEBUG": "", "NAME": "n"}
    assert option_env("mkt/lf") == {"CLAUDE_PLUGIN_OPTION_TOKEN": "sk-1",
                                    "CLAUDE_PLUGIN_OPTION_URL": "https://a.example",
                                    "CLAUDE_PLUGIN_OPTION_MAX": "20000",
                                    "CLAUDE_PLUGIN_OPTION_NAME": "n"}


def test_option_env_uppercases_and_never_raises(monkeypatch):
    schema, _ = parse_user_config({"api_token": {"type": "string", "title": "t", "description": "d", "default": "x"}})
    _register(Plugin(id="m/a", name="a", user_config_schema=schema))
    assert option_env("m/a") == {"CLAUDE_PLUGIN_OPTION_API_TOKEN": "x"}
    import ziro.plugins.user_config as U

    monkeypatch.setattr(U, "get_values", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert option_env("m/a") == {}
    assert markdown_values("nope/x") == {} and code_values("nope/x") == {}


def test_describe_options_masks_sensitive(plugin):
    set_value("mkt/lf", "TOKEN", "sk-1")
    lines = describe_options(plugin)
    assert "TOKEN (string, required, sensitive): set" in lines
    assert "DEBUG (boolean): not set" in lines
    assert "URL (string): https://a.example" in lines
    assert all("sk-1" not in line for line in lines)


def test_keyring_refusal_leaks_no_secret_through_exception(plugin, memory_keyring, monkeypatch):
    def boom(*args):
        raise RuntimeError("backend saw " + args[-1])

    monkeypatch.setattr(memory_keyring, "set_password", boom)
    with pytest.raises(UserConfigError) as info:
        set_value("mkt/lf", "TOKEN", "sk-secret")
    assert "sk-secret" not in str(info.value)
    assert info.value.__context__ is None and info.value.__cause__ is None
    assert not _config_file().exists() or "sk-secret" not in _config_file().read_text(encoding="utf-8")


def test_malformed_store_is_ignored_and_rewritten(plugin):
    _config_file().parent.mkdir(parents=True, exist_ok=True)
    _config_file().write_text("{not json", encoding="utf-8")
    assert get_values("mkt/lf", include_sensitive=False)["MAX"] == "20000"
    set_value("mkt/lf", "MAX", "3")
    assert json.loads(_config_file().read_text(encoding="utf-8")) == {"mkt/lf": {"MAX": 3}}


@pytest.mark.skipif(os.name == "nt", reason="Windows has no owner-only mode bits")
def test_config_json_is_private(plugin):
    set_value("mkt/lf", "MAX", "3")
    assert stat.S_IMODE(_config_file().stat().st_mode) == 0o600


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_concurrent_writers_keep_every_plugin(plugin):
    ids = [f"mkt/p{i}" for i in range(6)]
    schema, _ = parse_user_config(SCHEMA)
    _register(*(Plugin(id=i, name=i, user_config_schema=schema) for i in ids))
    procs = [multiprocessing.get_context("fork").Process(target=_hammer, args=(i,)) for i in ids]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    stored = json.loads(_config_file().read_text(encoding="utf-8"))
    assert {i: stored[i]["MAX"] for i in ids} == {i: 39 for i in ids}


def _hammer(plugin_id):
    for n in range(40):
        set_value(plugin_id, "MAX", str(n))


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_unreadable_store_raises_and_is_not_overwritten(plugin):
    set_value("mkt/lf", "MAX", "3")
    path = _config_file()
    path.chmod(0)
    try:
        with pytest.raises(UserConfigError):
            set_value("mkt/lf", "NAME", "n")
        with pytest.raises(UserConfigError):
            get_values("mkt/lf", include_sensitive=False)
    finally:
        path.chmod(0o600)
    assert json.loads(path.read_text(encoding="utf-8")) == {"mkt/lf": {"MAX": 3}}


def test_unset_sensitive_surfaces_keyring_refusal(plugin, memory_keyring, monkeypatch):
    set_value("mkt/lf", "TOKEN", "sk-secret")

    def boom(*args):
        raise RuntimeError("keyring locked sk-secret")

    monkeypatch.setattr(memory_keyring, "delete_password", boom)
    with pytest.raises(UserConfigError, match="refused to remove TOKEN: RuntimeError") as info:
        unset_value("mkt/lf", "TOKEN")
    assert "sk-secret" not in str(info.value)
    assert info.value.__context__ is None


def test_unset_sensitive_when_absent_is_quiet(plugin, memory_keyring):
    unset_value("mkt/lf", "TOKEN")
    set_value("mkt/lf", "TOKEN", "sk-1")
    unset_value("mkt/lf", "TOKEN")
    unset_value("mkt/lf", "TOKEN")
    assert (PLUGIN_KEYRING_SERVICE, KeyringPluginSecrets._account(_secret_name("mkt/lf", "TOKEN"))) not in memory_keyring.store
    assert "TOKEN" in missing_required(plugin)


def test_presence_checks_do_not_read_secrets(plugin, memory_keyring, monkeypatch):
    set_value("mkt/lf", "TOKEN", "sk-1")
    set_value("mkt/lf", "NAME", "n")

    def no_read(*args):
        raise AssertionError("secret read")

    monkeypatch.setattr(memory_keyring, "get_password", no_read)
    assert missing_required(plugin) == []
    assert needs_prompt(plugin) is False
    assert "TOKEN (string, required, sensitive): set" in describe_options(plugin)
