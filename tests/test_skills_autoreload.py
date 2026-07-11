"""F40: auto-reload-on-launch task gating.

`_skills_reindex_task` runs on the embeddings warm thread. It must fingerprint-gate
via reindex_skills(force=False) in dev, and stay opt-in in prod/PGVector (a rebuild
there is a network delete+reinsert). Reindex is faked so these stay torch-free.
"""

from __future__ import annotations


def test_skills_reindex_task_runs_gated_in_dev(monkeypatch):
    import ziro.graph.graph as g
    import skills.loader as loader
    from ziro.core import config
    from ziro.plugins import discovery

    called: dict[str, object] = {}
    monkeypatch.setattr(config, "use_production", lambda: False)
    monkeypatch.setattr(discovery, "get_registry", lambda: None)  # hermetic
    monkeypatch.setattr(
        loader, "reindex_skills",
        lambda force=False, **k: called.setdefault("force", force),
    )
    g._skills_reindex_task()
    assert called.get("force") is False  # gated (not forced), and it DID run


def test_skills_reindex_task_skips_prod_without_optin(monkeypatch):
    import ziro.graph.graph as g
    import skills.loader as loader
    from ziro.core import config

    calls: list[object] = []
    monkeypatch.setattr(config, "use_production", lambda: True)
    monkeypatch.delenv("ZIRO_SKILLS_AUTOINDEX", raising=False)
    monkeypatch.setattr(loader, "reindex_skills", lambda force=False, **k: calls.append(force))
    g._skills_reindex_task()
    assert calls == []  # prod auto-reload is opt-in — nothing ran


def test_skills_reindex_task_prod_optin_runs(monkeypatch):
    import ziro.graph.graph as g
    import skills.loader as loader
    from ziro.core import config

    calls: list[object] = []
    monkeypatch.setattr(config, "use_production", lambda: True)
    monkeypatch.setenv("ZIRO_SKILLS_AUTOINDEX", "1")
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "get_registry", lambda: None)  # hermetic
    monkeypatch.setattr(loader, "reindex_skills", lambda force=False, **k: calls.append(force))
    g._skills_reindex_task()
    assert calls == [False]  # opt-in → gated reindex runs


def test_skills_reindex_task_builds_registry_before_reindex(monkeypatch):
    """F33.1: the launch task builds the plugin registry FIRST, so plugin skills
    join the roots before the (fingerprint-gated) reindex runs."""
    import ziro.graph.graph as g
    import skills.loader as loader
    from ziro.core import config
    from ziro.plugins import discovery

    order: list = []
    monkeypatch.setattr(config, "use_production", lambda: False)
    monkeypatch.setattr(discovery, "get_registry", lambda: order.append("registry"))
    monkeypatch.setattr(loader, "reindex_skills", lambda force=False, **k: order.append(("reindex", force)))
    g._skills_reindex_task()
    assert order == ["registry", ("reindex", False)]


def test_skills_reindex_task_never_raises(monkeypatch):
    import ziro.graph.graph as g
    import skills.loader as loader
    from ziro.core import config

    from ziro.plugins import discovery

    monkeypatch.setattr(config, "use_production", lambda: False)
    monkeypatch.setattr(discovery, "get_registry", lambda: None)  # hermetic

    def boom(force=False, **k):
        raise RuntimeError("disk gone")

    monkeypatch.setattr(loader, "reindex_skills", boom)
    g._skills_reindex_task()  # must swallow — a launch must never break on reindex
