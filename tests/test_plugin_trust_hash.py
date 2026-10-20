"""D15/D103: the trust hash ignores VCS metadata, the marketplace cache and the
installed node packages, and a record written by the old algorithm is migrated
silently (once) instead of revoking trust.
"""
import json
from pathlib import Path

from tests.plugin_fx import plugin_env  # noqa: F401


def _tree(d: Path) -> Path:
    (d / "skills" / "a").mkdir(parents=True)
    (d / "skills" / "a" / "SKILL.md").write_text("x", encoding="utf-8")
    return d


def test_hash_ignores_git_mcpb_cache_and_node_modules_anywhere(tmp_path):
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    h = trust.plugin_content_hash(d)
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    (d / ".mcpb-cache" / "b").mkdir(parents=True); (d / ".mcpb-cache" / "b" / "m.json").write_text("{}", encoding="utf-8")
    (d / "sub" / ".git").mkdir(parents=True); (d / "sub" / ".git" / "x").write_text("y", encoding="utf-8")
    (d / "node_modules" / "left-pad").mkdir(parents=True)
    (d / "node_modules" / "left-pad" / "index.js").write_text("x", encoding="utf-8")
    assert trust.plugin_content_hash(d) == h
    (d / "package.json").write_text("{}", encoding="utf-8")      # package.json and lockfiles stay hashed
    assert trust.plugin_content_hash(d) != h
    (d / "package.json").unlink()
    (d / "skills" / "a" / "SKILL.md").write_text("changed", encoding="utf-8")
    assert trust.plugin_content_hash(d) != h


def test_lockfile_stays_hashed_next_to_the_excluded_packages(tmp_path):
    """The excluded ``node_modules`` is only safe because the lockfile that
    determines it stays hashed (D103)."""
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    (d / "package.json").write_text('{"dependencies": {"left-pad": "1.0.0"}}', encoding="utf-8")
    h = trust.plugin_content_hash(d)
    (d / "node_modules" / "left-pad").mkdir(parents=True)
    (d / "node_modules" / "left-pad" / "index.js").write_text("x", encoding="utf-8")
    assert trust.plugin_content_hash(d) == h
    (d / "package-lock.json").write_text('{"lockfileVersion": 3}', encoding="utf-8")
    assert trust.plugin_content_hash(d) != h


def test_symlink_out_of_the_plugin_tree_is_not_hashed(tmp_path):
    """A symlink pointing outside the tree is skipped: the hash covers plugin
    content only, never a file the tree merely points at."""
    from ziro.core import trust
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    d = _tree(tmp_path / "p")
    h = trust.plugin_content_hash(d)
    try:
        (d / "link.txt").symlink_to(outside / "secret.txt")
    except (OSError, NotImplementedError):
        return  # no symlink support on this platform
    assert trust.plugin_content_hash(d) == h
    (outside / "secret.txt").write_text("changed", encoding="utf-8")
    assert trust.plugin_content_hash(d) == h


def test_legacy_record_migrates_silently(plugin_env):
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    legacy = trust._legacy_plugin_content_hash(d)
    assert legacy != trust.plugin_content_hash(d)
    path = trust._trust_path(); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "trusted": {}, "plugins": {"local/p": {"hash": legacy}}}), encoding="utf-8")
    assert trust.is_plugin_trusted("local/p", d) is True
    rec = json.loads(path.read_text(encoding="utf-8"))["plugins"]["local/p"]
    assert rec == {"hash": trust.plugin_content_hash(d), "algo": 2}
    (d / ".git" / "HEAD").write_text("moved", encoding="utf-8")       # VCS churn: still trusted
    assert trust.is_plugin_trusted("local/p", d) is True


def test_legacy_mismatch_stays_untrusted_and_record_kept(plugin_env):
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    path = trust._trust_path(); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "trusted": {}, "plugins": {"local/p": {"hash": "deadbeef"}}}), encoding="utf-8")
    assert trust.is_plugin_trusted("local/p", d) is False
    assert json.loads(path.read_text(encoding="utf-8"))["plugins"]["local/p"] == {"hash": "deadbeef"}


def test_migrated_record_never_falls_back_to_legacy(plugin_env):
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    trust.record_plugin_trust("local/p", d)
    assert json.loads(trust._trust_path().read_text(encoding="utf-8"))["plugins"]["local/p"]["algo"] == 2
    (d / "skills" / "a" / "SKILL.md").write_text("edit", encoding="utf-8")
    assert trust.is_plugin_trusted("local/p", d) is False


def test_record_carries_the_algorithm_marker(plugin_env):
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    trust.record_plugin_trust("local/p", d)
    rec = json.loads(trust._trust_path().read_text(encoding="utf-8"))["plugins"]["local/p"]
    assert rec == {"hash": trust.plugin_trust_hash(d), "algo": 2}


def test_entry_binding_survives_the_new_algorithm(plugin_env):
    """PR 2 binds a Claude Code marketplace entry into the trust hash: the
    entry is hashed with the tree, so a changed entry still revokes trust."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    entry = {"name": "p", "mcpServers": {"g": {"command": "uvx"}}}
    trust.record_plugin_trust("mk/p", d, entry)
    assert trust.is_plugin_trusted("mk/p", d, entry) is True
    assert trust.plugin_dangerous_allowed("mk/p", d, entry=entry) is True
    changed = {**entry, "mcpServers": {"g": {"command": "sh"}}}
    assert trust.is_plugin_trusted("mk/p", d, changed) is False
    # the tree alone does not match an entry-bound record
    assert trust.is_plugin_trusted("mk/p", d) is False


def test_unwritable_trust_store_does_not_break_the_check(plugin_env, monkeypatch):
    """The silent migration must never turn a trust check into an error."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    legacy = trust._legacy_plugin_content_hash(d)
    path = trust._trust_path(); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "trusted": {}, "plugins": {"local/p": {"hash": legacy}}}), encoding="utf-8")

    def boom(*_a, **_k):
        raise OSError("read-only file system")

    monkeypatch.setattr(trust, "_save", boom)
    assert trust.is_plugin_trusted("local/p", d) is True


def test_legacy_entry_bound_record_migrates(plugin_env):
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    entry = {"name": "p"}
    legacy = trust._legacy_plugin_content_hash(d)
    import hashlib
    canon = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    legacy_bound = hashlib.sha256(f"{legacy}\0entry\0{canon}".encode()).hexdigest()
    path = trust._trust_path(); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "trusted": {}, "plugins": {"mk/p": {"hash": legacy_bound}}}), encoding="utf-8")
    assert trust.is_plugin_trusted("mk/p", d, entry) is True
    rec = json.loads(path.read_text(encoding="utf-8"))["plugins"]["mk/p"]
    assert rec == {"hash": trust.plugin_trust_hash(d, entry), "algo": 2}


def test_persona_consent_migrates_and_stays_bound_to_the_entry(plugin_env):
    """PR 4's persona consent rides the same hash, so it migrates the same way."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    entry = {"name": "p"}
    legacy = trust._legacy_plugin_content_hash(d)
    import hashlib
    canon = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    legacy_bound = hashlib.sha256(f"{legacy}\0entry\0{canon}".encode()).hexdigest()
    path = trust._trust_path(); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "trusted": {}, "personas": {"mk/p": {"hash": legacy_bound}}}), encoding="utf-8")
    assert trust.is_plugin_persona_consented("mk/p", d, entry) is True
    rec = json.loads(path.read_text(encoding="utf-8"))["personas"]["mk/p"]
    assert rec == {"hash": trust.plugin_trust_hash(d, entry), "algo": 2}
    assert trust.is_plugin_persona_consented("mk/p", d, {"name": "other"}) is False
