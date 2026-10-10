"""F28 — users registry lifecycle."""
from __future__ import annotations

import pytest


@pytest.fixture()
def user_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    return tmp_path


def test_empty_registry(user_home):
    from ziro_cli.onboarding import users

    assert users.list_users() == []
    assert users.last_user() is None


def test_touch_creates_stamps_and_sets_last(user_home):
    from ziro_cli.onboarding import users

    users.touch_user("ribhu")
    users.touch_user("alex")
    assert users.last_user() == "alex"
    assert users.list_users() == ["alex", "ribhu"]  # MRU first
    reg = users.load_registry()
    assert reg["users"]["ribhu"]["created_at"] <= reg["users"]["ribhu"]["last_used_at"]


def test_touch_rejects_invalid_id(user_home):
    from ziro_cli.onboarding import users

    for bad in ("", "a b", "x" * 65, "sp/ash", "dot.dot", "ribhu\n", "a\n"):
        with pytest.raises(ValueError):
            users.touch_user(bad)


def test_validate_and_suggest(user_home, monkeypatch):
    from ziro_cli.onboarding import users

    assert users.validate_user_id("A-b_9")
    assert not users.validate_user_id("no way")
    monkeypatch.setattr("getpass.getuser", lambda: "Weird Name!")
    assert users.validate_user_id(users.suggest_user_id())


def test_corrupt_registry_treated_as_empty(user_home):
    from ziro_cli.onboarding import users

    users.users_path().parent.mkdir(parents=True, exist_ok=True)
    users.users_path().write_text("[]", encoding="utf-8")  # wrong shape
    assert users.list_users() == []
    users.touch_user("ok")  # rewrites cleanly
    assert users.last_user() == "ok"


def test_last_flavour_roundtrip(user_home):
    from ziro_cli.onboarding import users

    users.touch_user("u")
    assert users.last_flavour("u") is None
    users.set_last_flavour("u", "research")
    assert users.last_flavour("u") == "research"
    assert users.last_flavour("missing") is None
