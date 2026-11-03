import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _plugin_with_skill(tmp_path, pid, skill_name):
    root = tmp_path / pid.replace("/", "_")
    (root / "skills" / skill_name).mkdir(parents=True)
    (root / "skills" / skill_name / "SKILL.md").write_text("x", encoding="utf-8")
    return Plugin(id=pid, name=pid.rsplit("/", 1)[-1],
                  source=PluginSource(kind="local", locator=str(root)),
                  components=[PluginComponent(kind="skill", name=skill_name, path=f"skills/{skill_name}/SKILL.md")])


def test_plugin_skill_owners_maps_name_to_id(tmp_path, monkeypatch):
    reg = PluginRegistry()
    reg.add(_plugin_with_skill(tmp_path, "cc/ralph-loop", "ralph-loop"))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    assert disc.plugin_skill_owners() == {"ralph-loop": "cc/ralph-loop"}


def test_skill_roots_include_globally_off_plugin(tmp_path, monkeypatch):
    # union: a globally-off plugin's skill dir is still a root (gated at search time).
    p = _plugin_with_skill(tmp_path, "cc/off", "off-skill")
    p.enabled = False
    reg = PluginRegistry()
    reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    roots = [str(r) for r in disc.enabled_plugin_skill_roots()]
    assert any("off" in r for r in roots)


# --- search-time gating: _filter_plugin_skills / _skill_plugin_blocked ------
# The retriever helpers import plugin_skill_owners / active_ids_from_configurable
# function-locally from ziro.plugins.discovery, so monkeypatch on that module.


def _doc(skill_name):
    return type("Doc", (), {"metadata": {"skill_name": skill_name}})()


def test_filter_plugin_skills_drops_inactive_keeps_native_and_active(monkeypatch):
    from ziro.rag import retriever

    monkeypatch.setattr(
        disc, "plugin_skill_owners",
        lambda: {"inactive-skill": "cc/off", "active-skill": "cc/on"})
    monkeypatch.setattr(disc, "active_ids_from_configurable", lambda cfg: {"cc/on"})

    results = [_doc("inactive-skill"), _doc("native-skill"), _doc("active-skill")]
    cfg = {"configurable": {"thread_id": "t1"}}
    kept = retriever._filter_plugin_skills(results, cfg)
    names = [d.metadata["skill_name"] for d in kept]
    assert names == ["native-skill", "active-skill"]  # inactive-owned dropped


def test_filter_plugin_skills_scans_each_plugin_once(tmp_path, monkeypatch):
    # plugin_skill_config_block rescanned every plugin per search hit (the /skills freeze pattern).
    from ziro.rag import retriever

    reg = PluginRegistry()
    for i in range(10):
        reg.add(_plugin_with_skill(tmp_path, f"cc/p{i}", f"s{i}"))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.setattr(disc, "active_ids_from_configurable", lambda cfg: {f"cc/p{i}" for i in range(10)})
    real, calls = disc._skill_entries, []
    monkeypatch.setattr(disc, "_skill_entries", lambda p: calls.append(p.id) or real(p))

    results = [_doc(f"s{i}") for i in range(10)]
    kept = retriever._filter_plugin_skills(results, {"configurable": {"thread_id": "t1"}})
    assert kept == results
    # plugin_skill_owners walks each plugin twice (multi, then single dirs): 20 in
    # _plugin_active_ids outside the pass, then 10 inside it. Was 240 (grows with hits x plugins).
    assert len(calls) == 30


def test_filter_plugin_skills_fails_open_on_error(monkeypatch):
    from ziro.rag import retriever

    def _boom():
        raise RuntimeError("plugin layer down")

    monkeypatch.setattr(disc, "plugin_skill_owners", _boom)

    results = [_doc("x"), _doc("y")]
    cfg = {"configurable": {"thread_id": "t1"}}
    # never raises into a turn; degrades to no filtering.
    assert retriever._filter_plugin_skills(results, cfg) == results


def test_skill_plugin_blocked_declines_inactive_allows_native(monkeypatch):
    from ziro.rag import retriever

    monkeypatch.setattr(disc, "plugin_skill_owners", lambda: {"off-skill": "cc/off"})
    monkeypatch.setattr(disc, "active_ids_from_configurable", lambda cfg: {"cc/on"})
    cfg = {"configurable": {"thread_id": "t1"}}

    msg = retriever._skill_plugin_blocked("off-skill", cfg)
    assert msg is not None and "cc/off" in msg and "not active" in msg

    # native skill (not owned by any plugin) → allowed (None)
    assert retriever._skill_plugin_blocked("native-skill", cfg) is None


def test_skill_plugin_blocked_fails_open_on_error(monkeypatch):
    from ziro.rag import retriever

    def _boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(disc, "plugin_skill_owners", _boom)
    cfg = {"configurable": {"thread_id": "t1"}}
    assert retriever._skill_plugin_blocked("anything", cfg) is None
