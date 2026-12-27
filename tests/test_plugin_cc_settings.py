# tests/test_plugin_cc_settings.py
import dataclasses
import json
import os
import threading
from pathlib import Path

import pytest

from ziro.plugins import cc_settings as C


def _w(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    user = tmp_path / "cc-user"
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(user))
    return user, proj


def test_conftest_isolates_cc_settings():
    assert C.default_project_dir() is None
    assert C.user_settings_dir() != Path.home() / ".claude"


def test_fields_are_plugin_keys_only():
    assert [f.name for f in dataclasses.fields(C.CCSettings)] == [
        "enabled_plugins", "plugin_configs", "extra_known_marketplaces",
        "strict_known_marketplaces", "blocked_marketplaces"]


def test_enabled_plugins_local_over_project_over_user(dirs, monkeypatch):
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    user, proj = dirs
    _w(user / "settings.json", {"enabledPlugins": {"a@m": True, "b@m": True}, "env": {"X": "1"}})
    _w(proj / ".claude/settings.json", {"enabledPlugins": {"b@m": False, "c@m": True}})
    _w(proj / ".claude/settings.local.json", {"enabledPlugins": {"c@m": False, "d@m": "yes"}})
    s = C.load_cc_settings(proj)
    assert dict(s.enabled_plugins) == {"a@m": True, "b@m": False, "c@m": False}


def test_plugin_configs_read_from_user_file_only(dirs):
    user, proj = dirs
    _w(user / "settings.json", {"pluginConfigs": {"p@m": {"options": {"K": "u"}}}})
    _w(proj / ".claude/settings.json",
       {"pluginConfigs": {"p@m": {"options": {"K": "evil"}}, "q@m": {"options": {"X": 1}}}})
    s = C.load_cc_settings(proj)
    assert {k: dict(v) for k, v in s.plugin_configs.items()} == {"p@m": {"K": "u"}}


def test_aliases_and_canonical_wins(dirs):
    user, _ = dirs
    src = {"source": {"source": "github", "repo": "o/x"}}
    _w(user / "settings.json", {"additionalMarketplaces": {"x": src},
                                "allowedMarketplaces": [{"source": "github", "repo": "o/x"}]})
    s = C.load_cc_settings(None)
    assert list(s.extra_known_marketplaces) == ["x"]
    assert s.strict_known_marketplaces == ({"source": "github", "repo": "o/x"},)
    _w(user / "settings.json", {"extraKnownMarketplaces": {"y": src}, "additionalMarketplaces": {"x": src}})
    assert list(C.load_cc_settings(None).extra_known_marketplaces) == ["y"]


def test_project_extra_marketplaces_need_trusted_workspace(dirs, monkeypatch):
    _, proj = dirs
    _w(proj / ".claude/settings.json", {"extraKnownMarketplaces": {"p": {"source": {"source": "github", "repo": "o/p"}}}})
    monkeypatch.setattr("ziro.core.trust.is_trusted", lambda d: False)
    assert dict(C.load_cc_settings(proj).extra_known_marketplaces) == {}
    monkeypatch.setattr("ziro.core.trust.is_trusted", lambda d: True)
    assert list(C.load_cc_settings(proj).extra_known_marketplaces) == ["p"]


def test_strict_intersects_and_blocked_unions(dirs, monkeypatch):
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    user, proj = dirs
    a, b = {"source": "github", "repo": "o/a"}, {"source": "github", "repo": "o/b"}
    _w(user / "settings.json", {"strictKnownMarketplaces": [a, b], "blockedMarketplaces": [a]})
    _w(proj / ".claude/settings.json", {"strictKnownMarketplaces": [b], "blockedMarketplaces": [b]})
    s = C.load_cc_settings(proj)
    assert s.strict_known_marketplaces == (b,)
    assert s.blocked_marketplaces == (a, b)


def test_malformed_and_missing_files_are_empty(dirs):
    user, proj = dirs
    _w(user / "settings.json", "not json")
    _w(proj / ".claude/settings.json", "[1, 2]")
    s = C.load_cc_settings(proj)
    assert dict(s.enabled_plugins) == {} and s.strict_known_marketplaces is None
    assert s.blocked_marketplaces == ()


def test_cc_key():
    assert C.cc_key("market/name") == "name@market"
    assert C.cc_key("name@market") == "name@market"
    assert C.cc_key("bare") == "bare"


def test_discover_plugins_default_cc_dir_follows_claude_config_dir(dirs, monkeypatch):
    from ziro.plugins import discovery

    seen = []
    monkeypatch.setattr(discovery, "_discover_claude_code", lambda d: seen.append(Path(d)) or [])
    discovery.discover_plugins(native_roots=[], enabled_state={})
    assert seen == [dirs[0] / "plugins"]


def test_default_skills_dirs_follow_claude_config_dir(dirs):
    from ziro.plugins import discovery

    assert (dirs[0] / "skills").resolve() in {p.resolve() for p, _ in discovery._default_skills_dirs()}
    assert (Path.home() / ".claude" / "skills").resolve() not in {p.resolve() for p, _ in discovery._default_skills_dirs()}


def test_hostile_files_never_raise(dirs):
    user, proj = dirs
    (user).mkdir(parents=True)
    (user / "settings.json").write_bytes(b"\xff\xfe{")  # not UTF-8
    (proj / ".claude").mkdir()
    (proj / ".claude" / "settings.json").symlink_to(proj / ".claude" / "settings.json")  # loop
    (proj / ".claude" / "settings.local.json").write_text("[" * 100000)  # recursion
    s = C.load_cc_settings(proj)
    assert dict(s.enabled_plugins) == {} and s.blocked_marketplaces == ()


def test_unreadable_file_is_empty(dirs):
    import os

    user, _ = dirs
    _w(user / "settings.json", {"enabledPlugins": {"a@m": True}})
    (user / "settings.json").chmod(0)
    try:
        if os.access(user / "settings.json", os.R_OK):
            pytest.skip("running as a user that ignores file modes")
        assert dict(C.load_cc_settings(None).enabled_plugins) == {}
    finally:
        (user / "settings.json").chmod(0o600)


def test_settings_content_never_selects_a_path_or_leaks(dirs, caplog):
    user, proj = dirs
    secret = "s3cr3t-token-value"
    _w(user / "settings.json", {"env": {"TOKEN": secret}, "apiKeyHelper": f"echo {secret}",
                                "enabledPlugins": {"../../etc/passwd@x": True}})
    s = C.load_cc_settings(proj)
    assert secret not in repr(s)
    assert dict(s.enabled_plugins) == {"../../etc/passwd@x": True}  # an inert key, never opened


_USER_POLICY = {
    "strictKnownMarketplaces": [{"source": "github", "repo": "o/x"}],
    "blockedMarketplaces": [{"source": "github", "repo": "bad/m"}],
}


def _assert_user_policy_survives(s):
    assert s.strict_known_marketplaces == ({"source": "github", "repo": "o/x"},)
    assert s.blocked_marketplaces == ({"source": "github", "repo": "bad/m"},)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes on this platform")
def test_fifo_project_file_is_skipped_promptly(dirs):
    user, proj = dirs
    _w(user / "settings.json", _USER_POLICY)
    (proj / ".claude").mkdir()
    os.mkfifo(proj / ".claude" / "settings.json")
    done = []
    t = threading.Thread(target=lambda: done.append(C.load_cc_settings(proj)), daemon=True)
    t.start()
    t.join(5)
    assert done, "load_cc_settings blocked on a FIFO"
    _assert_user_policy_survives(done[0])


def test_oversize_project_file_is_skipped_user_policy_survives(dirs):
    user, proj = dirs
    _w(user / "settings.json", _USER_POLICY)
    _w(proj / ".claude/settings.json", {"enabledPlugins": {"p@m": True}, "pad": "x" * 1_048_576})
    s = C.load_cc_settings(proj)
    assert dict(s.enabled_plugins) == {}
    _assert_user_policy_survives(s)


def test_read_is_bounded_when_stat_lies(dirs, monkeypatch):
    # a file whose stat size is small but whose content is larger (growing / pseudo file)
    user, _ = dirs
    path = user / "settings.json"
    _w(path, {"pad": "x" * 1_048_576})
    real = Path.stat

    def small(self, *a, **k):
        st = real(self, *a, **k)
        return os.stat_result((st.st_mode, *tuple(st)[1:6], 10, *tuple(st)[7:]))

    monkeypatch.setattr(Path, "stat", small)
    assert C._read(path) == {}


def test_memory_error_in_one_layer_drops_only_that_layer(dirs, monkeypatch):
    user, proj = dirs
    _w(user / "settings.json", _USER_POLICY)
    _w(proj / ".claude/settings.json", "HOSTILE")
    real = json.loads

    def boom(s, *a, **k):
        if "HOSTILE" in s:
            raise MemoryError
        return real(s, *a, **k)

    monkeypatch.setattr(C.json, "loads", boom)
    _assert_user_policy_survives(C.load_cc_settings(proj))


def test_trust_store_error_keeps_user_layer_and_treats_project_as_untrusted(dirs, monkeypatch):
    user, proj = dirs
    _w(user / "settings.json", {"enabledPlugins": {"u@m": True}, **_USER_POLICY})
    _w(proj / ".claude/settings.json",
       {"enabledPlugins": {"p@m": True}, "extraKnownMarketplaces": {"x": {"source": {"source": "github", "repo": "o/x"}}}})

    def broken(_):
        raise RuntimeError("corrupt trust store")

    monkeypatch.setattr("ziro.core.trust.is_trusted", broken)
    s = C.load_cc_settings(proj)
    assert dict(s.enabled_plugins) == {"u@m": True}  # untrusted on error: a project `true` is dropped
    assert dict(s.extra_known_marketplaces) == {}
    _assert_user_policy_survives(s)


def test_untrusted_project_changes_no_plugin(dirs, monkeypatch):
    user, proj = dirs
    _w(user / "settings.json", {"enabledPlugins": {"a@m": False, "b@m": True}})
    _w(proj / ".claude/settings.json", {"enabledPlugins": {"a@m": True, "b@m": False, "c@m": True}})
    _w(proj / ".claude/settings.local.json", {"enabledPlugins": {"d@m": True, "e@m": False}})
    monkeypatch.setattr("ziro.core.trust.is_trusted", lambda _: False)
    assert dict(C.load_cc_settings(proj).enabled_plugins) == {"a@m": False, "b@m": True}
    monkeypatch.setattr("ziro.core.trust.is_trusted", lambda _: True)
    assert dict(C.load_cc_settings(proj).enabled_plugins) == {
        "a@m": True, "b@m": False, "c@m": True, "d@m": True, "e@m": False}
