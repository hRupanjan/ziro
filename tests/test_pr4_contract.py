"""Pins the PR 1 interfaces PR 4 consumes (spec section 14)."""

import inspect


def test_plugin_model_has_pr1_fields():
    from ziro.plugins.models import Plugin

    assert {"import_errors", "origin"} <= set(Plugin.model_fields)


def test_expand_plugin_vars_substitutes_user_config(tmp_path):
    from ziro.plugins.vars import expand_plugin_vars

    out = expand_plugin_vars(
        "a=${user_config.A} b=${user_config.B}",
        plugin_root=tmp_path,
        plugin_id="m/p",
        project_dir=None,
        user_config={"A": "1"},
        allow_sensitive=True,
    )
    assert out == "a=1 b=${user_config.B}"


def test_manifest_api_exists():
    from ziro.plugins import manifest

    params = inspect.signature(manifest.resolve_components).parameters
    assert {"plugin_name", "entry"} <= set(params)
    assert callable(manifest.load_manifest)


def test_memory_keyring_is_active(memory_keyring):
    import keyring

    keyring.set_password("svc", "user", "secret")
    assert memory_keyring.store[("svc", "user")] == "secret"
    assert keyring.get_password("svc", "user") == "secret"
