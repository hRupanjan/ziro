from ziro.state import threads_index as ti


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")


def test_overrides_empty_when_unset(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    assert ti.thread_plugin_overrides("u_default_abcd1234") == {}


def test_set_and_read_override_roundtrip(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    ti.set_thread_plugin("u_default_abcd1234", "cc/ralph-loop", True)
    ti.set_thread_plugin("u_default_abcd1234", "cc/caveman", False)
    assert ti.thread_plugin_overrides("u_default_abcd1234") == {
        "cc/ralph-loop": True, "cc/caveman": False,
    }


def test_overrides_are_per_thread(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    ti.set_thread_plugin("u_default_aaaaaaaa", "cc/x", True)
    assert ti.thread_plugin_overrides("u_default_bbbbbbbb") == {}


def test_namespaced_thread_never_indexed(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    ti.set_thread_plugin("run-1::sub::scout::0", "cc/x", True)
    assert ti.thread_plugin_overrides("run-1::sub::scout::0") == {}
    assert not (tmp_path / "threads.json").exists()


def test_plugins_key_does_not_trip_flavour_migration(tmp_path, monkeypatch):
    # A `plugins`-carrying entry still has the `flavour` key, so it is NOT legacy.
    _isolate(tmp_path, monkeypatch)
    ti.set_thread_plugin("u_default_cccccccc", "cc/x", True)
    ti._migrate_legacy_index()
    assert not (tmp_path / "threads.json.pre-flavour.bak").exists()
