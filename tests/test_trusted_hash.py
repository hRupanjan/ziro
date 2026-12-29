"""#228: the subagent graph-cache key hashes the project's ``.ziro`` once, not twice."""
from __future__ import annotations

from pathlib import Path

import pytest

from ziro.core import trust
from ziro.subagents import orchestrator


@pytest.fixture()
def project(tmp_path, monkeypatch):
    (tmp_path / "proj" / ".ziro").mkdir(parents=True)
    (tmp_path / "proj" / ".ziro" / "settings.yaml").write_text("a: 1\n")
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "proj"))
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    trust.record_trust(tmp_path / "proj")
    return tmp_path / "proj"


@pytest.fixture()
def hashes(monkeypatch) -> list[object]:
    calls: list[object] = []
    real = trust.config_hash

    def counted(folder: Path) -> str:
        calls.append(folder)
        return real(folder)

    monkeypatch.setattr(trust, "config_hash", counted)
    return calls


def test_trust_key_hashes_once(project, hashes):
    expected = trust.config_hash(project)
    hashes.clear()
    assert orchestrator._project_trust_key() == expected
    assert len(hashes) == 1
    hashes.clear()
    with trust.one_trust_pass():  # as in get_child_graph: the pass already proved the folder
        assert trust.is_trusted(project)
        assert orchestrator._project_trust_key() == expected
    assert len(hashes) == 1


def test_trust_key_empty_after_revoke(project):
    with trust.one_trust_pass():
        assert orchestrator._project_trust_key()
        trust.revoke_trust(project)
        assert orchestrator._project_trust_key() == ""
    assert orchestrator._project_trust_key() == ""


def test_trust_key_empty_after_an_edit(project):
    (project / ".ziro" / "settings.yaml").write_text("a: 2\n")
    assert orchestrator._project_trust_key() == ""


def test_trusted_hash_under_the_override_is_the_current_hash(project, monkeypatch):
    (project / ".ziro" / "settings.yaml").write_text("a: 3\n")  # the record is stale
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    assert trust.trusted_hash(project) == trust.config_hash(project)
