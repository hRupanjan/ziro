"""F28 — user env layer: atomic writes, precedence, key detection."""
from __future__ import annotations

import os
import stat
import sys

import pytest


@pytest.fixture()
def user_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    # isolate from any real project layer / repo .env — the dev-checkout branch
    # of load_env_layers() finds .env from CWD, so chdir into the tmp dir too.
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)
    for key in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    return tmp_path / "home"


def test_persist_env_creates_file_and_sets_environ(user_home, monkeypatch):
    from ziro.state.env_store import persist_env, read_env_file, user_env_path

    # a provider API key goes to the secret store (F57); other values still go to the file
    path = persist_env({"LANGFUSE_SECRET_KEY": "sk-lf-test123"})
    assert path == user_env_path()
    assert read_env_file()["LANGFUSE_SECRET_KEY"] == "sk-lf-test123"
    assert os.environ["LANGFUSE_SECRET_KEY"] == "sk-lf-test123"


def test_persist_env_merges_and_clears(user_home):
    from ziro.state.env_store import persist_env, read_env_file

    persist_env({"LANGFUSE_SECRET_KEY": "k1", "OPENROUTER_MODEL": "m1"})
    persist_env({"OPENROUTER_MODEL": "m2"})
    data = read_env_file()
    assert data == {"LANGFUSE_SECRET_KEY": "k1", "OPENROUTER_MODEL": "m2"}
    persist_env({"OPENROUTER_MODEL": ""})  # empty ⇒ clear
    assert "OPENROUTER_MODEL" not in read_env_file()
    assert "OPENROUTER_MODEL" not in os.environ


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX perms only")
def test_persist_env_is_0600(user_home):
    from ziro.state.env_store import persist_env

    path = persist_env({"LANGFUSE_SECRET_KEY": "secret"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_load_env_layers_user_layer_never_overrides(user_home, monkeypatch):
    from ziro.state.env_store import load_env_layers, persist_env

    persist_env({"OPENROUTER_API_KEY": "from-file"})
    monkeypatch.setenv("OPENROUTER_API_KEY", "from-env")
    load_env_layers()
    assert os.environ["OPENROUTER_API_KEY"] == "from-env"  # real env wins


def test_api_key_present(user_home, monkeypatch):
    from ziro_cli.onboarding import env_store

    assert env_store.api_key_present() is False
    env_store.persist_env({"OPENROUTER_API_KEY": "sk-x"})
    assert env_store.api_key_present() is True


def test_load_json_tolerates_corrupt(tmp_path):
    from ziro.state.fileio import atomic_write_json, load_json

    p = tmp_path / "x.json"
    assert load_json(p) == {}
    p.write_text("{not json", encoding="utf-8")
    assert load_json(p) == {}
    atomic_write_json(p, {"a": 1})
    assert load_json(p) == {"a": 1}


def test_config_get_api_key_reads_environ_dynamically(monkeypatch):
    from ziro.core import config

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-live-rotated")
    assert config.get_api_key() == "sk-live-rotated"
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    # falls back to the home's secret store (F57), empty when that has none
    assert config.get_api_key() == ""
