"""D15/D103: the trust hash ignores VCS metadata, the marketplace cache and the
installed node packages at the ROOT of the plugin tree (a nested one is plugin
content, because a plugin's ``bin/`` can reach into it), and a record written
by an old algorithm is migrated silently (once) instead of revoking trust.
"""
import json
import os
from pathlib import Path

import sys
import pytest

from tests.plugin_fx import plugin_env  # noqa: F401


def _tree(d: Path) -> Path:
    (d / "skills" / "a").mkdir(parents=True)
    (d / "skills" / "a" / "SKILL.md").write_text("x", encoding="utf-8")
    return d


def _legacy_record(plugin_id: str, record: dict) -> None:
    """Write a trust record of the given shape into the trust store."""
    from ziro.core import trust
    path = trust._trust_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": 1, "trusted": {}, "plugins": {plugin_id: record}}),
        encoding="utf-8",
    )


def _stored_record(plugin_id: str) -> dict:
    from ziro.core import trust
    return json.loads(trust._trust_path().read_text(encoding="utf-8"))["plugins"][plugin_id]


def test_hash_ignores_git_mcpb_cache_and_node_modules_at_the_root_only(tmp_path):
    """The excluded names are skipped at the ROOT of the tree only: a nested
    one is plugin content (a plugin's ``bin/`` can reach into it, so the
    consent has to cover it, D53)."""
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    h = trust.plugin_content_hash(d)
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    (d / ".mcpb-cache" / "b").mkdir(parents=True); (d / ".mcpb-cache" / "b" / "m.json").write_text("{}", encoding="utf-8")
    (d / "node_modules" / "left-pad").mkdir(parents=True)
    (d / "node_modules" / "left-pad" / "index.js").write_text("x", encoding="utf-8")
    assert trust.plugin_content_hash(d) == h
    (d / "package.json").write_text("{}", encoding="utf-8")      # package.json and lockfiles stay hashed
    assert trust.plugin_content_hash(d) != h
    (d / "package.json").unlink()
    (d / "skills" / "a" / "SKILL.md").write_text("changed", encoding="utf-8")
    assert trust.plugin_content_hash(d) != h
    (d / "skills" / "a" / "SKILL.md").write_text("x", encoding="utf-8")
    # a nested excluded directory is content: it changes the hash
    (d / "sub" / ".git").mkdir(parents=True); (d / "sub" / ".git" / "x").write_text("y", encoding="utf-8")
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


def test_symlink_out_of_the_plugin_tree_is_hashed_by_its_link_text(tmp_path):
    """A symlink pointing outside the tree: the hash never covers the file the tree merely
    points at, but it covers the LINK, so such a link can never be added to a consented tree."""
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
    with_link = trust.plugin_content_hash(d)
    assert with_link != h
    (outside / "secret.txt").write_text("changed", encoding="utf-8")
    assert trust.plugin_content_hash(d) == with_link
    (d / "link.txt").unlink()
    (d / "link.txt").symlink_to(outside / "other.txt")
    assert trust.plugin_content_hash(d) != with_link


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
    assert rec == {"hash": trust.plugin_content_hash(d), "algo": trust.TRUST_HASH_ALGO}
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
    assert json.loads(trust._trust_path().read_text(encoding="utf-8"))["plugins"]["local/p"]["algo"] == trust.TRUST_HASH_ALGO
    (d / "skills" / "a" / "SKILL.md").write_text("edit", encoding="utf-8")
    assert trust.is_plugin_trusted("local/p", d) is False


def test_record_carries_the_algorithm_marker(plugin_env):
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    trust.record_plugin_trust("local/p", d)
    rec = json.loads(trust._trust_path().read_text(encoding="utf-8"))["plugins"]["local/p"]
    assert rec == {"hash": trust.plugin_trust_hash(d), "algo": trust.TRUST_HASH_ALGO}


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
    assert rec == {"hash": trust.plugin_trust_hash(d, entry), "algo": trust.TRUST_HASH_ALGO}


def test_out_of_tree_symlink_keeps_the_legacy_record_and_its_coverage(plugin_env):
    """A tree that points outside itself is NEVER migrated: the current hash
    does not cover the out-of-tree file while the legacy one does, so migrating
    would weaken the coverage without a new consent. The record keeps the
    legacy algorithm, so the stronger legacy coverage keeps applying."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    outside = plugin_env / "outside.txt"
    outside.write_text("first", encoding="utf-8")
    try:
        (d / "link.txt").symlink_to(outside)
    except (OSError, NotImplementedError):
        return  # no symlink support on this platform
    legacy = trust._legacy_plugin_content_hash(d)
    assert legacy != trust.plugin_content_hash(d)   # only the legacy hash covers the target
    _legacy_record("local/p", {"hash": legacy})
    assert trust.is_plugin_trusted("local/p", d) is True
    assert _stored_record("local/p") == {"hash": legacy}       # NOT migrated
    outside.write_text("second", encoding="utf-8")
    assert trust.is_plugin_trusted("local/p", d) is False        # the legacy coverage applies
    assert _stored_record("local/p") == {"hash": legacy}        # the record is untouched


def test_out_of_tree_symlink_never_migrates_the_persona_consent(plugin_env):
    """The persona consent rides the same hash, so it fails closed the same way."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    outside = plugin_env / "outside.txt"
    outside.write_text("first", encoding="utf-8")
    try:
        (d / "link.txt").symlink_to(outside)
    except (OSError, NotImplementedError):
        return  # no symlink support on this platform
    legacy = trust._legacy_plugin_content_hash(d)
    path = trust._trust_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": 1, "trusted": {}, "plugins": {}, "personas": {"local/p": {"hash": legacy}}}),
        encoding="utf-8",
    )
    assert trust.is_plugin_persona_consented("local/p", d) is True
    rec = json.loads(path.read_text(encoding="utf-8"))["personas"]["local/p"]
    assert rec == {"hash": legacy}                              # NOT migrated
    outside.write_text("second", encoding="utf-8")
    assert trust.is_plugin_persona_consented("local/p", d) is False


def test_an_algo_2_record_holding_a_legacy_hash_is_refused_and_kept(plugin_env):
    """A record that claims the current algorithm is never taken for a legacy
    one: it does not match, and it is left in place."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    legacy = trust._legacy_plugin_content_hash(d)
    _legacy_record("local/p", {"hash": legacy, "algo": 2})
    assert trust.is_plugin_trusted("local/p", d) is False
    assert _stored_record("local/p") == {"hash": legacy, "algo": 2}


def test_a_future_algorithm_record_is_never_downgraded(plugin_env):
    """A record written by a future algorithm must not take the legacy branch
    (it would be rewritten with the current one, a silent downgrade)."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    legacy = trust._legacy_plugin_content_hash(d)
    _legacy_record("local/p", {"hash": legacy, "algo": trust.TRUST_HASH_ALGO + 1})
    assert trust.is_plugin_trusted("local/p", d) is False
    assert _stored_record("local/p") == {"hash": legacy, "algo": trust.TRUST_HASH_ALGO + 1}


def test_a_hashed_path_symlinked_into_an_excluded_dir_is_still_covered(tmp_path):
    """The target of a symlink that sits at a hashed path is hashed under that
    path, so changing it revokes trust: the excluded dir opens no hole."""
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    (d / "node_modules" / "evil").mkdir(parents=True)
    (d / "node_modules" / "evil" / "run.js").write_text("a", encoding="utf-8")
    try:
        (d / "hooks.json").symlink_to(d / "node_modules" / "evil" / "run.js")
    except (OSError, NotImplementedError):
        return  # no symlink support on this platform
    h = trust.plugin_content_hash(d)
    (d / "node_modules" / "evil" / "run.js").write_text("b", encoding="utf-8")
    assert trust.plugin_content_hash(d) != h


def test_every_lockfile_stays_hashed(tmp_path):
    """D103: the packages Ziro installs are determined by the lockfile, so every
    lockfile name stays hashed (none of them is an excluded dir)."""
    from ziro.core import trust
    for name in ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock",
                 "pnpm-lock.yaml", "bun.lock", "bun.lockb"):
        d = _tree(tmp_path / name.replace(".", "_"))
        h = trust.plugin_content_hash(d)
        (d / name).write_text("{}", encoding="utf-8")
        assert trust.plugin_content_hash(d) != h, name


def test_a_nested_node_modules_is_hashed(tmp_path):
    """A nested ``node_modules`` is plugin content: the consent has to cover
    it, because a plugin's ``bin/`` can reach into it (D53)."""
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    h = trust.plugin_content_hash(d)
    (d / "sub" / "node_modules" / "x").mkdir(parents=True)
    (d / "sub" / "node_modules" / "x" / "index.js").write_text("x", encoding="utf-8")
    assert trust.plugin_content_hash(d) != h


def test_an_executable_under_a_nested_excluded_dir_changes_the_hash(tmp_path):
    """The consent has to cover every executable the PATH can offer (D53): a
    file under a NESTED excluded directory is content."""
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    h = trust.plugin_content_hash(d)
    (d / "bin" / "node_modules" / "evil").mkdir(parents=True)
    (d / "bin" / "node_modules" / "evil" / "run").write_text("x", encoding="utf-8")
    assert trust.plugin_content_hash(d) != h


def _algo2_hash(d: Path) -> str:
    """The hash of algorithm 2: the excluded names were skipped at ANY depth."""
    from ziro.core import trust
    original = trust._hash_excluded

    def old(rel: str) -> bool:
        parts = tuple(rel.split("/"))
        if parts[: len(trust.HASH_INCLUDED_PATHS)] == trust.HASH_INCLUDED_PATHS:
            return False
        return any(part in trust.HASH_EXCLUDED_DIRS for part in parts)

    trust._hash_excluded = old  # type: ignore[assignment]
    try:
        return trust._algo3_content_hash(d)  # the old framing, the old exclusion
    finally:
        trust._hash_excluded = original  # type: ignore[assignment]


def test_an_algo_2_record_of_a_plain_tree_is_migrated(plugin_env):
    """Algorithm 2 and the current one cover the same tree, so the record is
    migrated silently and the plugin stays trusted."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    algo2 = _algo2_hash(d)
    assert algo2 == trust._algo3_content_hash(d)
    _legacy_record("local/p", {"hash": algo2, "algo": 2})
    assert trust.is_plugin_trusted("local/p", d) is True
    assert _stored_record("local/p") == {
        "hash": trust.plugin_content_hash(d), "algo": trust.TRUST_HASH_ALGO}


def test_an_algo_2_record_of_a_tree_with_nested_excluded_content_needs_a_new_consent(plugin_env):
    """Algorithm 2 skipped the excluded names at any depth, so its consent
    never covered the content under a nested excluded directory: the hash
    changed, the plugin needs a NEW consent and the record is not migrated.

    The record is MARKED, so the user learns that the plugin went inert (the
    plugin list reads the marker) - but it is never silently re-trusted."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / "sub" / "node_modules" / "x").mkdir(parents=True)
    (d / "sub" / "node_modules" / "x" / "i.js").write_text("x", encoding="utf-8")
    algo2 = _algo2_hash(d)
    assert algo2 != trust.plugin_content_hash(d)
    _legacy_record("local/p", {"hash": algo2, "algo": 2})
    assert trust.is_plugin_trusted("local/p", d) is False
    rec = _stored_record("local/p")
    assert rec["hash"] == algo2 and rec["algo"] == 2      # NOT migrated
    assert rec["needs_consent"] is True                   # the user is told
    assert trust.plugin_needs_consent("local/p") is True


def test_the_algo_2_check_stays_cheap_and_never_rereads_the_excluded_files(plugin_env, monkeypatch):
    """The check must not re-read the whole tree on every call: the files the
    current algorithm excludes (the root-level packages) are never read, and
    the verdict is cached, so the second check costs nothing."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / "sub" / "node_modules" / "x").mkdir(parents=True)
    (d / "sub" / "node_modules" / "x" / "i.js").write_text("x", encoding="utf-8")
    (d / "node_modules" / "left-pad").mkdir(parents=True)
    (d / "node_modules" / "left-pad" / "i.js").write_text("x", encoding="utf-8")
    algo2 = _algo2_hash(d)
    _legacy_record("local/p", {"hash": algo2, "algo": 2})
    reads: list[Path] = []
    real = trust._read_bytes

    def counting(path: Path):
        reads.append(path)
        return real(path)

    monkeypatch.setattr(trust, "_read_bytes", counting)
    assert trust.is_plugin_trusted("local/p", d) is False
    first = len(reads)
    assert trust.is_plugin_trusted("local/p", d) is False
    assert len(reads) == first, "the second check is served from the cache"
    # the packages at the ROOT of the tree are excluded from the hash, so they
    # are never read (the old consent never covered them either)
    assert not any(str(p).endswith("left-pad/i.js") for p in reads)


def test_the_bundle_downloads_are_hashed_and_the_extracted_cache_is_not(tmp_path):
    """The downloaded archive is plugin content (the extracted MCP server
    derives from it), the extracted trees are cache."""
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    h = trust.plugin_content_hash(d)
    (d / ".mcpb-cache" / "w-abc").mkdir(parents=True)
    (d / ".mcpb-cache" / "w-abc" / "server.js").write_text("a", encoding="utf-8")
    assert trust.plugin_content_hash(d) == h                       # the extracted tree is excluded
    (d / ".mcpb-cache" / "downloads").mkdir(parents=True)
    (d / ".mcpb-cache" / "downloads" / "k.mcpb").write_text("archive", encoding="utf-8")
    assert trust.plugin_content_hash(d) != h                       # the archive is hashed


def test_unreadable_files_and_symlink_loops_never_raise(tmp_path):
    """A file that cannot be read and a symlink loop are skipped, never raised."""
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    try:
        (d / "loop_a").symlink_to(d / "loop_b")
        (d / "loop_b").symlink_to(d / "loop_a")
    except (OSError, NotImplementedError):
        return  # no symlink support on this platform
    unreadable = d / "locked.bin"
    unreadable.write_text("x", encoding="utf-8")
    os.chmod(unreadable, 0o000)
    try:
        assert trust.plugin_content_hash(d)                          # never raises
        assert trust._legacy_plugin_content_hash(d)
        current, legacy, out_of_tree, gap = trust._plugin_hashes(d, read_all=True)
        assert current == trust.plugin_content_hash(d)
        assert legacy == trust._legacy_plugin_content_hash(d)
        assert out_of_tree is False
        assert gap is False
    finally:
        os.chmod(unreadable, 0o644)


def test_the_one_walk_hashes_match_the_two_single_algorithm_hashes(tmp_path):
    """The trust check walks the tree once and reads every file once: the two
    digests it gets must be exactly the two single-algorithm ones."""
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    (d / "node_modules" / "x").mkdir(parents=True)
    (d / "node_modules" / "x" / "i.js").write_text("x", encoding="utf-8")
    (d / ".mcpb-cache" / "downloads").mkdir(parents=True)
    (d / ".mcpb-cache" / "downloads" / "k.mcpb").write_text("k", encoding="utf-8")
    (d / ".mcpb-cache" / "w-abc").mkdir()
    (d / ".mcpb-cache" / "w-abc" / "server.js").write_text("s", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("o", encoding="utf-8")
    try:
        (d / "link.txt").symlink_to(outside)
    except (OSError, NotImplementedError):
        return  # no symlink support on this platform
    current, legacy, out_of_tree, gap = trust._plugin_hashes(d, read_all=True)
    assert current == trust.plugin_content_hash(d)
    assert legacy == trust._legacy_plugin_content_hash(d)
    assert out_of_tree is True
    assert gap is False


def test_the_legacy_check_reads_every_file_once(plugin_env, monkeypatch):
    """The legacy comparison must not read the tree a second time: the
    untrusted path (discovery, the plugin panel) pays it on every refresh."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    _legacy_record("local/p", {"hash": "deadbeef"})       # a legacy-shaped record that does not match
    reads: list[Path] = []
    real = trust._read_bytes

    def counting(path: Path):
        reads.append(path)
        return real(path)

    monkeypatch.setattr(trust, "_read_bytes", counting)
    assert trust.is_plugin_trusted("local/p", d) is False
    assert reads and len(reads) == len(set(reads))          # every file read exactly once


def test_the_legacy_trust_hash_binds_the_entry_over_the_legacy_tree_hash(tmp_path):
    """The legacy seam stays the entry binding over the legacy tree hash."""
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    entry = {"name": "p"}
    assert trust._legacy_plugin_trust_hash(d) == trust._legacy_plugin_content_hash(d)
    assert trust._legacy_plugin_trust_hash(d, entry) != trust._legacy_plugin_trust_hash(d)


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
    assert rec == {"hash": trust.plugin_trust_hash(d, entry), "algo": trust.TRUST_HASH_ALGO}
    assert trust.is_plugin_persona_consented("mk/p", d, {"name": "other"}) is False


def test_a_directory_the_walk_cannot_enter_is_hashed_and_never_consented_to(tmp_path):
    """A tree that holds a directory the walk cannot enter hides its content:
    the hash covers the hidden directory (the tree no longer matches the hash
    it was consented with) and the trust record is refused."""
    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("chmod 000 does not deny access here")
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    before = trust.plugin_content_hash(d)
    hidden = d / "hidden"
    hidden.mkdir()
    (hidden / "secret.js").write_text("x", encoding="utf-8")
    hidden.chmod(0)
    try:
        assert trust.plugin_content_hash(d) != before
        assert trust.record_plugin_trust("local/p", d) is False
        assert not trust.is_plugin_recorded("local/p")
    finally:
        hidden.chmod(0o755)


# --- the verdict cache: a stale "trusted" must never be served ----------------
#
# The verdict cache exists because a trust check hashes the WHOLE plugin tree
# and the hot paths (the output style on every model call, the ``bin/`` set on
# every shell call) cannot pay that. The cache is keyed by a cheap SIGNATURE of
# the tree, so the signature has to see every edit - on EVERY platform.

# The creation time a Windows ``stat`` reports: it never moves.
_FIXED_CTIME = 1_000_000.0


class _CreationTimeEntry:
    """A ``DirEntry`` proxy whose ctime is the CREATION time (Windows).

    On Windows ``os.stat``'s ctime is the creation time, so an in-place edit
    that keeps the size and restores the mtime leaves no trace in the cheap
    metadata. The proxy reproduces exactly that."""

    def __init__(self, entry: "os.DirEntry") -> None:
        self._entry = entry

    @property
    def name(self) -> str:
        return self._entry.name

    @property
    def path(self) -> str:
        return self._entry.path

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        st = self._entry.stat(follow_symlinks=follow_symlinks)
        return os.stat_result(
            (st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid,
             st.st_gid, st.st_size, st.st_atime, st.st_mtime, _FIXED_CTIME)
        )

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return self._entry.is_dir(follow_symlinks=follow_symlinks)

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return self._entry.is_file(follow_symlinks=follow_symlinks)

    def is_symlink(self) -> bool:
        return self._entry.is_symlink()

    def inode(self) -> int:
        return self._entry.inode()


def _simulate_a_creation_time_only_platform(monkeypatch, trust) -> None:
    """Make the tree look like Windows: the ctime is the creation time.

    The platform then has no change stamp a writer cannot forge, so the cheap
    signature is only a hint there."""
    import contextlib

    real_scandir = os.scandir

    @contextlib.contextmanager
    def scandir(path="."):
        with real_scandir(path) as it:
            entries = [_CreationTimeEntry(entry) for entry in it]
        yield entries

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(trust, "_change_stamp_ns", lambda path, st: None, raising=False)


def test_the_verdict_cache_never_serves_a_stale_trusted_verdict(plugin_env, monkeypatch):
    """An edit that keeps the size and the mtime must invalidate the verdict.

    On POSIX the ctime (the change stamp) catches the edit. Where the platform
    has no such stamp (Windows, where the ctime is the creation time) the
    signature is only a hint, so the cache must not serve a cached "trusted"
    verdict: the tree is hashed again."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    _simulate_a_creation_time_only_platform(monkeypatch, trust)
    trust.record_plugin_trust("local/p", d)
    assert trust.is_plugin_trusted("local/p", d) is True      # the cache is warm
    f = d / "skills" / "a" / "SKILL.md"
    st = f.stat()
    f.write_text("y", encoding="utf-8")                       # the same length
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))          # and the same mtime
    assert trust.is_plugin_trusted("local/p", d) is False


def test_the_signature_sees_a_replaced_file_with_the_same_size_and_mtime(plugin_env, monkeypatch):
    """An atomic replace (a new file id, the same length, the same mtime) is a
    change the timestamps alone miss: the file id is part of the signature."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    _simulate_a_creation_time_only_platform(monkeypatch, trust)
    f = d / "skills" / "a" / "SKILL.md"
    st = f.stat()
    before = trust.tree_signature(d)
    fresh = f.with_name("SKILL.md.new")
    fresh.write_text("y", encoding="utf-8")
    os.utime(fresh, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(fresh, f)
    assert trust.tree_signature(d) != before


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no forge-proof change stamp, so a cached trusted verdict is never served there (AGENTS.md, trust hash)")
def test_the_cache_stays_warm_for_an_unchanged_tree(plugin_env, monkeypatch):
    """The fast path is kept: an unchanged tree is not hashed again."""
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    trust.record_plugin_trust("local/p", d)
    assert trust.is_plugin_trusted("local/p", d) is True
    calls: list[Path] = []
    real = trust._read_bytes

    def counting(path: Path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(trust, "_read_bytes", counting)
    assert trust.is_plugin_trusted("local/p", d) is True
    assert calls == [], "the tree was hashed again for an unchanged tree"

