from ziro.plugins.vars import expand_plugin_vars, plugin_data_dir, sanitize_plugin_id


def _x(text, root, **kw):
    return expand_plugin_vars(text, plugin_root=root, plugin_id="mk/demo", project_dir=kw.pop("project", None), **kw)


def test_sanitize_like_claude_code():
    assert sanitize_plugin_id("claude-plugins-official/telegram") == "claude-plugins-official-telegram"
    assert sanitize_plugin_id("a b@c_d") == "a-b-c_d"


def test_sanitize_never_empty_or_escaping(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    assert sanitize_plugin_id("") == "_"
    data_root = (tmp_path / "home" / "plugins" / "data").resolve()
    for pid in ("", "../../etc", "a/../b", "..", "."):
        d = plugin_data_dir(pid).resolve()
        assert d != data_root and d.parent == data_root


def test_root_data_project_expand_with_forward_slashes(tmp_path):
    root, proj = tmp_path / "p r", tmp_path / "proj"
    out = _x("${CLAUDE_PLUGIN_ROOT}/s.sh ${CLAUDE_PLUGIN_DATA} ${CLAUDE_PROJECT_DIR}", root, project=proj)
    data = plugin_data_dir("mk/demo")
    assert out == f"{root.as_posix()}/s.sh {data.as_posix()} {proj.as_posix()}"
    assert "\\" not in out


def test_data_dir_lazy_and_under_user_root(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    d = (tmp_path / "home" / "plugins" / "data" / "mk-demo").resolve()
    assert _x("no vars here", tmp_path) == "no vars here" and not d.exists()
    _x("${CLAUDE_PLUGIN_DATA}", tmp_path)
    assert d.is_dir()


def test_unknown_and_unset_left_untouched(tmp_path):
    assert _x("${HOME} ${CLAUDE_PROJECT_DIR} ${user_config.K}", tmp_path) == "${HOME} ${CLAUDE_PROJECT_DIR} ${user_config.K}"


def test_user_config_and_extra(tmp_path):
    assert _x("${user_config.K}-${CLAUDE_SKILL_DIR}", tmp_path, user_config={"K": "v"}, extra={"CLAUDE_SKILL_DIR": "/s"}) == "v-/s"


def test_remove_deletes_data_unless_kept(tmp_path, monkeypatch):
    from ziro.plugins import installer
    from ziro.plugins.vars import _data_dir_path

    led = {"mk/demo": {"path": str(tmp_path / "tree")}, "mk/keep": {"path": str(tmp_path / "tree2")}}
    monkeypatch.setattr(installer, "_load_ledger", lambda: dict(led))
    monkeypatch.setattr(installer, "_save_ledger", lambda l: None)
    monkeypatch.setattr(installer.discovery, "reload_registry", lambda **kw: None)
    plugin_data_dir("mk/demo"); plugin_data_dir("mk/keep")
    assert installer.remove("mk/demo") and not _data_dir_path("mk/demo").exists()
    assert installer.remove("mk/keep", keep_data=True) and _data_dir_path("mk/keep").is_dir()


def test_cli_remove_keep_data_flag():
    from ziro_cli.cli.plugin import build_parser

    assert build_parser().parse_args(["remove", "mk/x", "--keep-data"]).keep_data is True
    assert build_parser().parse_args(["remove", "mk/x"]).keep_data is False


def test_long_plugin_id_is_bounded_distinct_and_never_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    a, b = "mk/" + "a" * 300, "mk/" + "a" * 299 + "b"
    assert len(sanitize_plugin_id(a)) < 120 and sanitize_plugin_id(a) != sanitize_plugin_id(b)
    assert plugin_data_dir(a).is_dir()


def test_two_plugin_ids_never_share_a_data_dir(tmp_path, monkeypatch):
    """Two ids that sanitize to the same name get their own data dir.

    ``m/a/b`` and ``m/a-b`` sanitize to the same name, so they would share
    one data dir (and one bundle cache and one bundle record key).
    """
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    a = plugin_data_dir("m/a/b")
    b = plugin_data_dir("m/a-b")
    assert a != b
    assert a.is_dir() and b.is_dir()


def test_plugin_data_dir_swallows_oserror(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))

    def boom(self, *a, **k):
        raise OSError(36, "File name too long")

    monkeypatch.setattr(Path, "mkdir", boom)
    assert plugin_data_dir("mk/x").name == "mk-x"


def test_the_quote_hook_quotes_the_paths_only(tmp_path):
    """A caller that puts the expansion into a shell command quotes the paths.

    The path values are transformed; the other values (a user_config value, an
    ``extra`` value) are not paths and stay as they are."""
    import shlex

    root = tmp_path / "p r"
    proj = tmp_path / "proj; rm -rf /"
    out = _x(
        "${CLAUDE_PLUGIN_ROOT}/s.sh ${CLAUDE_PROJECT_DIR} ${user_config.K}",
        root,
        project=proj,
        user_config={"K": "v"},
        quote=shlex.quote,
    )
    assert out.startswith(shlex.quote(root.as_posix()))
    assert shlex.quote(proj.as_posix()) in out
    assert out.endswith("v")
