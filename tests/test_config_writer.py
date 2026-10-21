"""dump_config / schema_for: the single writer for config YAML."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ziro.core.settings_io import (
    MODELINE_PREFIX,
    SECTION_MAP,
    dump_config,
    fold_agent_dir,
    schema_for,
    write_section,
)
from ziro.schemas.finalize import schema_url

PUBLISHED = Path(__file__).resolve().parents[1] / "apps" / "web" / "public" / "schemas" / "v1"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("proj/.ziro/agents/coder/settings.yaml", "agent-settings"),
        ("pkg/ziro/agents/default/settings.yaml", "agent-settings"),
        ("proj/.ziro/settings.yaml", "layer-settings"),
        ("proj/.ziro/agents/registry.yaml", "registry"),
        ("pkg/ziro/flavours/chat/flavour.yaml", "flavour"),
        ("proj/.ziro/agents/coder/shell_policy.yaml", "sections/shell"),
        ("proj/.ziro/guardrails_policy.yaml", "sections/guardrails"),
        ("proj/.ziro/agents/coder/meta.yaml", "sections/meta"),
        ("proj/.ziro/agents/coder/notes.yaml", None),
    ],
)
def test_schema_for(path: str, expected: str | None) -> None:
    assert schema_for(Path(path)) == expected


def test_every_mapped_schema_is_published() -> None:
    names = {"agent-settings", "layer-settings", "registry", "flavour"}
    names |= {f"sections/{s}" for s in SECTION_MAP.values()}
    missing = [n for n in sorted(names) if not (PUBLISHED / f"{n}.schema.json").is_file()]
    assert missing == []


def test_dump_config_modeline_first() -> None:
    text = dump_config({"enabled": True}, "sections/shell")
    first, rest = text.split("\n", 1)
    assert first == MODELINE_PREFIX + schema_url("sections/shell")
    assert first == "# yaml-language-server: $schema=https://ziro-agent.com/schemas/v1/sections/shell.schema.json"
    assert yaml.safe_load(text) == {"enabled": True}
    assert not rest.startswith("#")


def test_dump_config_note_follows_modeline() -> None:
    lines = dump_config({"a": 1}, "sections/fs", note="Managed by X.").splitlines()
    assert lines[0].startswith(MODELINE_PREFIX)
    assert lines[1] == "# Managed by X."


def test_dump_config_without_schema() -> None:
    text = dump_config({"a": 1}, None)
    assert not text.startswith("#")
    assert yaml.safe_load(text) == {"a": 1}


def test_dump_config_ascii_mode() -> None:
    text = dump_config({"name": "Café"}, "sections/meta", allow_unicode=False)
    assert text.isascii()
    assert yaml.safe_load(text) == {"name": "Café"}
    assert "Café" in dump_config({"name": "Café"}, "sections/meta")


def test_dump_config_keeps_block_literals() -> None:
    text = dump_config({"prompt": "line one\nline two\n"}, None)
    assert "prompt: |" in text


def test_write_section_keeps_one_modeline(tmp_path: Path) -> None:
    agent = tmp_path / "agents" / "a"
    write_section(agent, "shell", {"enabled": True})
    write_section(agent, "tools", {"search_k": 9})
    lines = (agent / "settings.yaml").read_text(encoding="utf-8").splitlines()
    assert lines[0] == MODELINE_PREFIX + schema_url("agent-settings")
    assert sum(1 for line in lines if line.startswith(MODELINE_PREFIX)) == 1


def test_fold_writes_modeline(tmp_path: Path) -> None:
    agent = tmp_path / "agents" / "a"
    agent.mkdir(parents=True)
    (agent / "shell_policy.yaml").write_text("enabled: true\n", encoding="utf-8")
    assert fold_agent_dir(agent) == ["shell"]
    first = (agent / "settings.yaml").read_text(encoding="utf-8").splitlines()[0]
    assert first == MODELINE_PREFIX + schema_url("agent-settings")


def test_a_config_write_never_lands_a_lock_file_in_a_hashed_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lock file of a settings write lives OUTSIDE the tree it protects.

    A project's ``.ziro`` tree is hashed (the trust record): a lock file
    written into it is not config, but it would change the hash and silently
    revoke the project's trust - with it the dangerous config layers
    (permissions, mcp, hooks, plugins)."""
    from ziro.core import settings_io, trust

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    agent = project / ".ziro" / "agents" / "a"
    agent.mkdir(parents=True)
    write_section(agent, "plugins", {"enabled": True})
    # A project the user trusted holds no lock file (a lock file is not config).
    for lock in agent.glob("*.lock"):
        lock.unlink()
    trust.record_trust(project)
    assert trust.is_trusted(project)

    write_section(agent, "plugins", {"enabled": True})  # the same content

    assert trust.is_trusted(project), "a config write revoked the project's trust"
    assert sorted(p.name for p in agent.iterdir()) == ["settings.yaml"]
    # The lock is still taken - it just does not live in the hashed tree.
    locks = list((tmp_path / "home" / "locks").glob("*.lock"))
    assert locks, "the settings write is no longer locked"


def test_a_symlinked_lock_path_is_never_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lock file is opened with ``O_NOFOLLOW``: a symlink planted in the
    lock dir never makes the lock act on the file it points at.

    The write is REFUSED too: a lock that acts on an arbitrary file is a
    lock that does not lock, and running the write unlocked is exactly what
    the lock is there to prevent."""
    import os

    from ziro.core import settings_io

    if os.name == "nt":
        pytest.skip("the O_NOFOLLOW guard is POSIX-only")
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    agent = tmp_path / "agents" / "a"
    agent.mkdir(parents=True)
    target = tmp_path / "target.txt"
    target.write_bytes(b"")
    lock = settings_io.settings_lock_path(agent / "settings.yaml")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.symlink_to(target)
    with pytest.raises(OSError):
        write_section(agent, "plugins", {"enabled": True})
    # the symlink was not followed: the file it points at is untouched
    assert target.read_bytes() == b""
    # the write was refused as well (it never ran unlocked)
    assert not (agent / "settings.yaml").exists()


def test_two_writers_never_lose_a_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read, the merge and the write happen UNDER the lock.

    Two writers that both read the old document would lose one section: the
    second write would carry only its own section."""
    import threading

    from ziro.core import settings_io

    agent = tmp_path / "agents" / "a"
    agent.mkdir(parents=True)
    barrier = threading.Barrier(2, timeout=2.0)
    real_read = settings_io.read_settings

    def _slow_read(agent_dir: Path) -> dict:
        doc = real_read(agent_dir)
        try:
            barrier.wait()  # both writers read the same document
        except threading.BrokenBarrierError:
            pass
        return doc

    monkeypatch.setattr(settings_io, "read_settings", _slow_read)

    errors: list[BaseException] = []

    def _write(section: str) -> None:
        try:
            settings_io.write_section(agent, section, {"ok": True})
        except BaseException as exc:  # noqa: BLE001 - the test asserts on it
            errors.append(exc)

    threads = [threading.Thread(target=_write, args=(s,)) for s in ("plugins", "meta")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not errors
    doc = settings_io.read_settings(agent)
    assert set(doc) == {"plugins", "meta"}
