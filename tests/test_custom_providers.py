"""Dynamic custom-provider loading + registration (Task 4): user-defined
providers from ``$ZIRO_HOME/custom_providers.json`` become real ``ProviderSpec``
entries reusing the native OpenAI/Anthropic adapters."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import ziro.llm.custom as custom

# Force ziro.llm.registry's module-level `register_custom_providers(_PROVIDERS)`
# to run HERE, at collection time, before any test's monkeypatch points
# ZIRO_HOME at a fake providers file. Otherwise, if this test module is the first to
# import ziro.llm.registry (e.g. run in isolation or under -k), the import
# would happen mid-test with ZIRO_HOME already pointing at a fake
# "acme" provider, permanently baking "acme" into the real, process-global
# ziro.llm.registry._PROVIDERS dict (monkeypatch only restores the attribute
# *reference* at teardown, not in-place mutations of the original dict object).
import ziro.llm.registry as registry


def _write(tmp: Path, data: dict) -> Path:
    f = tmp / "custom_providers.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    return f


def test_load_and_register(tmp_path, monkeypatch):
    f = _write(
        tmp_path,
        {
            "acme": {
                "style": "openai",
                "base_url": "https://api.acme/v1",
                "headers": {"X-Org": "foo"},
                "models": ["acme-lg", "acme-sm"],
            },
        },
    )
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    loaded = custom.load_custom_providers()
    assert loaded["acme"]["style"] == "openai"

    providers: dict = {}
    custom.register_custom_providers(providers)
    assert "acme" in providers
    assert providers["acme"].name == "acme"
    assert providers["acme"].capabilities.list_models() == ["acme-lg", "acme-sm"]


class _Resp:
    def __init__(self, ids: list[str]) -> None:
        self._ids = ids

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return {"data": [{"id": i} for i in self._ids]}


def _register_one(tmp_path, monkeypatch, cfg: dict) -> object:
    f = _write(tmp_path, {"acme": cfg})
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    # Isolate the per-label model cache from the real ~/.ziro data dir.
    monkeypatch.setattr(custom, "resolve_user_data_dir", lambda: tmp_path)
    providers: dict = {}
    custom.register_custom_providers(providers)
    return providers["acme"].capabilities


def test_list_models_live_fetch_openai_style(tmp_path, monkeypatch):
    """A configured openai-style custom provider fetches {base_url}/models with a
    Bearer key and uses the fetched (sorted) ids, not the typed fallback."""
    monkeypatch.setenv("ACME_API_KEY", "sk-acme")
    captured: dict = {}

    def fake_get(url, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        return _Resp(["live-b", "live-a"])

    import httpx

    monkeypatch.setattr(httpx, "get", fake_get)
    caps = _register_one(
        tmp_path, monkeypatch,
        {"style": "openai", "base_url": "https://api.acme/v1", "headers": {"X-Org": "foo"},
         "models": ["typed-only"]},
    )
    assert caps.list_models() == ["live-a", "live-b"]  # fetched, sorted
    assert captured["url"] == "https://api.acme/v1/models"
    assert captured["headers"]["Authorization"] == "Bearer sk-acme"
    assert captured["headers"]["X-Org"] == "foo"  # user extra_headers merged in


def test_list_models_anthropic_style_url(tmp_path, monkeypatch):
    """Anthropic-style probes {base_url}/v1/models with x-api-key."""
    monkeypatch.setenv("ACME_API_KEY", "sk-acme")
    captured: dict = {}

    def fake_get(url, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        return _Resp(["claude-x"])

    import httpx

    monkeypatch.setattr(httpx, "get", fake_get)
    caps = _register_one(
        tmp_path, monkeypatch,
        {"style": "anthropic", "base_url": "https://api.acme", "headers": {},
         "models": ["typed"]},
    )
    assert caps.list_models() == ["claude-x"]
    assert captured["url"] == "https://api.acme/v1/models"
    assert captured["headers"]["x-api-key"] == "sk-acme"


def test_list_models_falls_back_without_key(tmp_path, monkeypatch):
    """No key -> no probe -> the typed list is used (deterministic, no network)."""
    monkeypatch.delenv("ACME_API_KEY", raising=False)
    caps = _register_one(
        tmp_path, monkeypatch,
        {"style": "openai", "base_url": "https://api.acme/v1", "headers": {},
         "models": ["acme-lg", "acme-sm"]},
    )
    assert caps.list_models() == ["acme-lg", "acme-sm"]


def test_list_models_falls_back_on_fetch_error(tmp_path, monkeypatch):
    """A key is set but the endpoint errors -> fall back to the typed list."""
    monkeypatch.setenv("ACME_API_KEY", "sk-acme")

    def boom(url, headers=None, timeout=None):
        raise RuntimeError("network down")

    import httpx

    monkeypatch.setattr(httpx, "get", boom)
    caps = _register_one(
        tmp_path, monkeypatch,
        {"style": "openai", "base_url": "https://api.acme/v1", "headers": {},
         "models": ["acme-lg"]},
    )
    assert caps.list_models() == ["acme-lg"]


def test_custom_connection_reads_env(tmp_path, monkeypatch):
    _write(
        tmp_path,
        {
            "acme": {
                "style": "openai",
                "base_url": "https://api.acme/v1",
                "headers": {},
                "models": ["acme-lg"],
            }
        },
    )
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    monkeypatch.setenv("ACME_API_KEY", "sk-acme")
    providers: dict = {}
    custom.register_custom_providers(providers)
    conn = providers["acme"].connection.resolve()
    assert conn.api_key == "sk-acme"
    assert conn.base_url == "https://api.acme/v1"


def test_malformed_file_is_empty(tmp_path, monkeypatch):
    f = tmp_path / "custom_providers.json"
    f.write_text("{ not json", encoding="utf-8")
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    assert custom.load_custom_providers() == {}


def test_collision_with_builtin_skipped(tmp_path, monkeypatch):
    _write(
        tmp_path,
        {"openrouter": {"style": "openai", "base_url": "x", "headers": {}, "models": ["m"]}},
    )
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    providers = {"openrouter": object()}  # pretend built-in present
    custom.register_custom_providers(providers)
    assert providers["openrouter"].__class__ is object  # not overwritten


def test_registry_picks_up_custom_provider(tmp_path, monkeypatch):
    """End-to-end: a custom label in custom_providers.json is visible through
    the real registry (available_providers/get_provider), not just via a bare
    ``{}`` dict passed straight to register_custom_providers."""
    _write(
        tmp_path,
        {"acme": {"style": "openai", "base_url": "https://api.acme/v1", "headers": {}, "models": ["acme-lg"]}},
    )
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))

    # Reference to the REAL dict object (imported at module load, above, before
    # any monkeypatch ran) — guaranteed clean of "acme". Defensive pop in
    # `finally` below guards against leaking into it even if that invariant is
    # ever broken (e.g. by a future edit), regardless of assertion outcome.
    real_providers = registry._PROVIDERS
    try:
        fresh: dict = {
            "openrouter": real_providers["openrouter"],
            "anthropic": real_providers["anthropic"],
            "openai": real_providers["openai"],
        }
        custom.register_custom_providers(fresh)
        monkeypatch.setattr(registry, "_PROVIDERS", fresh)
        assert "acme" in registry.available_providers()
        assert registry.get_provider("acme").name == "acme"
    finally:
        real_providers.pop("acme", None)


_PROBE = """
import json
from ziro.llm import registry
try:
    base_url = registry.get_provider("acme").connection.resolve().base_url
except ValueError:
    base_url = None
print(json.dumps({"listed": "acme" in registry.available_providers(), "base_url": base_url}))
"""


def _probe_fresh_process(user_home: Path, ziro_home: Path | None) -> dict:
    """Import the registry in a new process, as the main agent does at startup."""
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if k != "ZIRO_HOME"}
    env.update(HOME=str(user_home), USERPROFILE=str(user_home))
    if ziro_home is not None:
        env["ZIRO_HOME"] = str(ziro_home)
    out = subprocess.run(
        [sys.executable, "-c", _PROBE], env=env, capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_custom_provider_stays_in_its_own_home(tmp_path):
    """A label defined in the default home (A) is not listed, resolved or used
    by a process running under another ZIRO_HOME (B), while the default home
    keeps reading its own file."""
    user = tmp_path / "user"
    (user / ".ziro").mkdir(parents=True)
    _write(user / ".ziro", {"acme": {"style": "openai", "base_url": "https://a.example/v1",
                                    "headers": {}, "models": ["m"]}})
    home_b = tmp_path / "home-b"
    home_b.mkdir()

    assert _probe_fresh_process(user, home_b) == {"listed": False, "base_url": None}
    assert _probe_fresh_process(user, None) == {"listed": True, "base_url": "https://a.example/v1"}


_DEEPSEEK = {
    "catalog": "deepseek",
    "style": "anthropic",
    "base_url": "https://api.deepseek.com/anthropic",
    "headers": {},
    "models": ["deepseek-flash", "deepseek-v4-pro"],
}


@pytest.mark.parametrize("raw", [b"{oops", b'["a", "list"]', b"", b"\xff\xfe"])
def test_broken_file_is_refused_and_left_alone(tmp_path, monkeypatch, raw):
    f = tmp_path / "custom_providers.json"
    f.write_bytes(raw)
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    for write in (
        lambda: custom.save_custom_provider("a", style="openai", base_url="x", headers={}, models=["m"]),
        lambda: custom.remove_custom_provider("a"),
    ):
        with pytest.raises(custom.ProvidersFileError) as exc:
            write()
        assert str(f) in str(exc.value)
    assert f.read_bytes() == raw
    assert custom.load_custom_providers() == {}


def test_remove_keeps_every_other_entry(tmp_path, monkeypatch):
    data = {"a": {"models": ["m"]}, "b": {"x-unknown": 1}, "c": "not an object"}
    f = _write(tmp_path, data)
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    assert custom.remove_custom_provider("a") is True
    assert json.loads(f.read_text("utf-8")) == {"b": {"x-unknown": 1}, "c": "not an object"}
    assert custom.remove_custom_provider("a") is False
    assert list(custom.load_custom_providers()) == ["b"]


_WRITER = """
import sys
from ziro.llm.custom import save_custom_provider
me = sys.argv[1]
for i in range(20):
    save_custom_provider(f"{me}-{i}", style="openai", base_url="https://x", headers={}, models=["m"])
"""


def test_two_writers_keep_both_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    procs = [subprocess.Popen([sys.executable, "-c", _WRITER, me]) for me in ("one", "two")]
    assert [p.wait(timeout=60) for p in procs] == [0, 0]
    assert set(custom.load_custom_providers()) == {f"{me}-{i}" for me in ("one", "two") for i in range(20)}


def test_saved_entry_matches_the_spec(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    custom.save_custom_provider("deepseek", catalog="deepseek", style="anthropic",
                                base_url=_DEEPSEEK["base_url"], headers={}, models=_DEEPSEEK["models"])
    custom.save_custom_provider("ollama", catalog="ollama", style="openai", base_url="http://127.0.0.1:11434/v1",
                                headers={}, models=["qwen3"], context_length=64000)
    data = json.loads((tmp_path / "custom_providers.json").read_text("utf-8"))
    assert data == {"deepseek": _DEEPSEEK, "ollama": {
        "catalog": "ollama", "style": "openai", "base_url": "http://127.0.0.1:11434/v1", "headers": {},
        "models": ["qwen3"], "context_length": 64000}}
    row = custom.linked_entry("deepseek")
    assert row is not None and row.id == "deepseek"


def test_old_files_load_the_same(tmp_path, monkeypatch):
    """Entries without ``catalog`` stay the user's own, a catalog id as the label included."""
    data = {
        "acme": {"style": "openai", "base_url": "https://api.acme/v1", "headers": {"X-Org": "foo"}, "models": ["lg"]},
        "deepseek": {"style": "openai", "base_url": "https://api.deepseek.com/v1", "headers": {}, "models": ["v3"]},
        "ollama": {"style": "openai", "base_url": "http://localhost:11434/v1", "headers": {}, "models": ["q"],
                   "input_modalities": ["text", "image"]},
        "OpenCode": {"style": "openai", "base_url": "https://opencode.ai/zen/v1", "headers": {}, "models": ["k"]},
    }
    _write(tmp_path, data)
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    assert custom.load_custom_providers() == data
    providers: dict = {}
    custom.register_custom_providers(providers)
    for label, cfg in data.items():
        assert custom.linked_entry(label) is None
        key = f"{label.upper()}_API_KEY"
        monkeypatch.setenv(key, f"sk-{label}")
        conn = providers[label].connection.resolve()
        assert (conn.api_key, conn.base_url) == (f"sk-{label}", cfg["base_url"])
        monkeypatch.delenv(key)
        assert providers[label].connection.resolve().api_key == ""


def test_link_needs_the_same_label(tmp_path, monkeypatch):
    _write(tmp_path, {
        "x": {**_DEEPSEEK}, "deepseek": {**_DEEPSEEK, "catalog": "nope"},
        "opencode-go": {"catalog": "opencode-zen"}, "openai": {"catalog": "openai"}, "ollama": {"catalog": ["ollama"]},
    })
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    for label in ("x", "deepseek", "opencode-go", "openai", "ollama", "missing"):
        assert custom.linked_entry(label) is None, label


def test_file_is_on_the_fixed_deny_list(tmp_path):
    from ziro.core.resources import effective_fs_deny_paths
    from ziro.fs.models import FsConfig

    assert "custom_providers.json" in effective_fs_deny_paths(FsConfig(deny_paths=[]))
