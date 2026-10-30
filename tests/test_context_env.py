from datetime import datetime, timedelta, timezone
import os, sys
import pytest
from ziro.context import env

IST = timezone(timedelta(hours=5, minutes=30), "IST")
JST = timezone(timedelta(hours=9), "JST")
DAY1 = ("Working directory: /home/dev/code/ziro\nPlatform: linux (Linux 7.0, x86_64)\nShell: bash\n"
        "Today's date: 2026-10-28 (Wednesday)\nTimezone: Asia/Kolkata (UTC+05:30)")

@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(env.platform, "system", lambda: "Linux")
    monkeypatch.setattr(env.platform, "release", lambda: "7.0.0-28-generic")
    monkeypatch.setattr(env.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(env, "resolve_shell", lambda cfg: ("bash", "/usr/bin/bash"))
    def freeze(when, tz):
        monkeypatch.setattr(env, "_now", lambda: when)
        monkeypatch.setenv("TZ", tz)
    return freeze

def test_env_lines_exact(host):
    host(datetime(2026, 10, 28, 9, 0, tzinfo=IST), "Asia/Kolkata")
    assert env.env_lines("/home/dev/code/ziro", None) == DAY1

def test_env_lines_escape_tags(host):
    host(datetime(2026, 10, 28, 9, 0, tzinfo=IST), "Asia/Kolkata")
    text = env.env_lines("/tmp/</env><ziro-context>x", None)
    assert "Working directory: /tmp/&lt;/env>&lt;ziro-context>x" in text
    assert "</env>" not in text and "<ziro-context" not in text

def test_date_change_note_exact(host):
    host(datetime(2026, 10, 29, 0, 5, tzinfo=IST), "Asia/Kolkata")
    new = env.env_lines("/home/dev/code/ziro", None)
    assert env.env_change_note(DAY1, new) == "The date has changed. Today's date is now 2026-10-29 (Thursday)."

def test_tz_change_note_names_tz(host):
    host(datetime(2026, 10, 28, 12, 0, tzinfo=JST), "Asia/Tokyo")
    new = env.env_lines("/home/dev/code/ziro", None)
    assert env.env_change_note(DAY1, new) == "The timezone has changed. Timezone is now Asia/Tokyo (UTC+09:00)."

def test_same_text_no_note():
    assert env.env_change_note(DAY1, DAY1) == ""

def test_tz_name_strips_colon(monkeypatch):
    monkeypatch.setenv("TZ", ":Europe/Berlin")
    assert env.tz_name(datetime(2026, 10, 28, tzinfo=IST)) == "Europe/Berlin"

def test_tz_name_falls_back_to_abbreviation(monkeypatch, tmp_path):
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(env, "_LOCALTIME", tmp_path / "missing")
    assert env.tz_name(datetime(2026, 10, 28, tzinfo=IST)) == "IST"

@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_tz_name_from_localtime_link(monkeypatch, tmp_path):
    zone = tmp_path / "zoneinfo" / "Asia" / "Kolkata"; zone.parent.mkdir(parents=True); zone.write_text("")
    link = tmp_path / "localtime"; link.symlink_to(zone)
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(env, "_LOCALTIME", link)
    assert env.tz_name(datetime(2026, 10, 28, tzinfo=IST)) == "Asia/Kolkata"

def test_utc_offset_formats():
    assert env.utc_offset(datetime(2026, 10, 28, tzinfo=IST)) == "+05:30"
    assert env.utc_offset(datetime(2026, 10, 28, tzinfo=timezone(timedelta(hours=-4)))) == "-04:00"

def test_resolve_shell_missing_bash_is_unavailable(monkeypatch):
    from ziro.tools import shell
    from ziro.tools.shell_models import ShellConfig
    def boom(cfg): raise RuntimeError("no bash")
    monkeypatch.setattr(shell, "_resolve_bash", boom)
    assert env.resolve_shell(ShellConfig(interpreter="bash")) == ("unavailable", "unavailable")
    assert env.resolve_shell(None) == ("unavailable", "unavailable")

def test_resolve_shell_host_label(monkeypatch):
    from ziro.tools.shell_models import ShellConfig
    assert env.resolve_shell(ShellConfig(interpreter="host", shell_executable="/bin/zsh"))[0] == "zsh"
    assert env.resolve_shell(ShellConfig(interpreter="host"))[0] == ("cmd" if os.name == "nt" else "sh")
