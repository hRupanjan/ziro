"""Interactions between the PR 4/5 audit fixes (out-of-tree link hashing, staging) and the PR 6 ones (bundles)."""

from __future__ import annotations

import os

import pytest

from tests.plugin_fx import plugin_env, plugin_tree  # noqa: F401
from ziro.core import trust

pytestmark = pytest.mark.skipif(os.name == "nt", reason="symlinks")


def test_an_algorithm_4_record_from_before_the_link_hashing_fails_closed(plugin_env):
    """The PR 6 tip skipped an out-of-tree link in its algorithm-4 hash: that record must not vouch for the tree now."""
    d = plugin_tree(plugin_env, "p")
    (d / "run.sh").symlink_to("../outside.sh")
    tip_hash = trust._plugin_hashes(d, read_all=False)[0]
    (d / "run.sh").unlink()
    old = trust.plugin_content_hash(d)  # the tip hashed the tree as if the link were absent
    (d / "run.sh").symlink_to("../outside.sh")
    assert old != tip_hash
    trust._update(lambda data: data.setdefault("plugins", {}).__setitem__("local/p", {"hash": old, "algo": trust.TRUST_HASH_ALGO}))
    assert trust.is_plugin_trusted("local/p", d) is False


def test_a_consent_to_a_tree_without_a_link_does_not_survive_a_planted_cache_link(plugin_env, tmp_path):
    d = plugin_tree(plugin_env, "p")
    trust.record_plugin_trust("local/p", d)
    assert trust.is_plugin_trusted("local/p", d) is True
    (tmp_path / "elsewhere").mkdir()
    (d / ".mcpb-cache").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert trust.is_plugin_trusted("local/p", d) is False
