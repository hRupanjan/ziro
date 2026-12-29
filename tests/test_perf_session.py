"""What a session must not make the user wait for: work a rebuild or a turn repeats, or a model call
nobody reads the answer of."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest
from langgraph.store.memory import InMemoryStore

from ziro.core import trust
from ziro.memory.extract import drain_extractions
from ziro.memory.models import MemoryConfig, MemoryRecord
from ziro.memory.node import make_reflect_memory_node
from ziro.memory.provider import Scope
from ziro.memory.ziro_provider import ZiroMemoryProvider

NS = ("memory", "u1", "default")
CFG = MemoryConfig(reflect_every_k=1)


class _Profile:
    agent_id = "default"

    def load_memory_config(self) -> MemoryConfig:
        return CFG


def _config(*, interactive: bool) -> dict:
    return {"configurable": {"user_id": "u1", "agent_id": "default", "thread_id": "t", "interactive": interactive}}


# --- the memory consolidation ---------------------------------------------------------------------


async def test_an_interactive_turn_does_not_wait_for_the_memory_consolidation():
    store, release, calls = InMemoryStore(), threading.Event(), []
    store.put(NS, "a", MemoryRecord(id="a", content="x", salience=0.1).to_value())

    def slow(records):
        calls.append(1)
        assert release.wait(10)
        records[0].salience = 0.9
        return records

    node = make_reflect_memory_node(ZiroMemoryProvider(store, CFG, reflector=slow), CFG, _Profile())
    out = await asyncio.wait_for(node({"reflect_turn_count": 0}, _config(interactive=True)), 2)
    assert out == {"reflect_turn_count": 1}
    await node({"reflect_turn_count": 1}, _config(interactive=True))  # one at a time per scope
    release.set()
    await drain_extractions("t")
    assert calls == [1] and store.get(NS, "a").value["salience"] == 0.9  # the work is still done
    await node({"reflect_turn_count": 2}, _config(interactive=True))
    await drain_extractions("t")
    assert calls == [1, 1]  # and the next one may run


async def test_an_unattended_turn_still_awaits_the_memory_consolidation():
    store = InMemoryStore()
    store.put(NS, "a", MemoryRecord(id="a", content="x", salience=0.1).to_value())

    def reflector(records):
        records[0].salience = 0.9
        return records

    node = make_reflect_memory_node(ZiroMemoryProvider(store, CFG, reflector=reflector), CFG, _Profile())
    await node({"reflect_turn_count": 0}, _config(interactive=False))
    assert store.get(NS, "a").value["salience"] == 0.9


@pytest.mark.parametrize("change", ["forget", "edit", "add", "none"])
async def test_a_consolidation_never_undoes_what_the_user_changed_meanwhile(change):
    store = InMemoryStore()
    store.put(NS, "a", {"content": "old shape, no dates"})
    store.put(NS, "b", MemoryRecord(id="b", content="b").to_value())

    def reflector(records):
        if change == "forget":
            store.delete(NS, "a")
        elif change == "edit":
            store.put(NS, "a", {"content": "edited"})
        elif change == "add":
            store.put(NS, "c", {"content": "new"})
        next(r for r in records if r.id == "b").superseded_by = "a"
        return records

    await ZiroMemoryProvider(store, CFG, reflector=reflector).maintain([Scope("agent", "default", "u1", None)])
    a, b = store.get(NS, "a"), store.get(NS, "b")
    if change == "forget":
        assert a is None
    if change == "edit":
        assert a.value["content"] == "edited"
    if change == "add":
        assert store.get(NS, "c").value["content"] == "new"
    # b may only be hidden behind an "a" that is still what the reflector read
    assert b.value["superseded_by"] == ("a" if change in ("add", "none") else None)


# --- plugin trust where the signature is only a hint (Windows) -------------------------------------


@pytest.fixture()
def weak_platform(tmp_path, monkeypatch):
    """A trusted plugin on a platform with no forge-proof change stamp, and the count of full tree hashes."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home" / ".ziro"))
    monkeypatch.setattr(trust, "_change_stamp_ns", lambda *_a: None)
    monkeypatch.setattr(trust, "_verdict_cache", {})
    plugin = tmp_path / "p"
    plugin.mkdir()
    (plugin / "hook.sh").write_text("good", encoding="utf-8")
    trust.record_plugin_trust("local/p", plugin)
    hashes: list[Path] = []
    real = trust._plugin_hashes

    def counting(d, **kw):
        hashes.append(d)
        return real(d, **kw)

    monkeypatch.setattr(trust, "_plugin_hashes", counting)
    return plugin, hashes


def test_listing_a_plugins_hooks_again_does_not_hash_the_plugin_again(weak_platform):
    plugin, hashes = weak_platform
    for _ in range(3):
        assert trust.plugin_dangerous_allowed("local/p", plugin, rechecked_at_run=True)
    assert len(hashes) == 1


def test_an_edit_that_forges_its_dates_is_listed_but_never_runs(weak_platform):
    import os

    plugin, _ = weak_platform
    assert trust.plugin_dangerous_allowed("local/p", plugin, rechecked_at_run=True)
    script = plugin / "hook.sh"
    st = script.stat()
    script.write_text("evil", encoding="utf-8")
    os.utime(script, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert trust.plugin_dangerous_allowed("local/p", plugin) is False  # what cc.plugin_may_run asks
    script.write_text("longer evil", encoding="utf-8")
    assert trust.plugin_dangerous_allowed("local/p", plugin, rechecked_at_run=True) is False


def test_only_the_hook_listing_reuses_a_hinted_verdict():
    """The flag is a promise that the full check runs again before the code does. Only hooks keep it."""
    src = Path(trust.__file__).parents[1]
    users = [p.relative_to(src).as_posix() for p in src.rglob("*.py")
             if "rechecked_at_run=True" in p.read_text(encoding="utf-8")]
    assert users == ["plugins/discovery.py"]
    assert (src / "plugins/discovery.py").read_text(encoding="utf-8").count("rechecked_at_run=True") == 1


# --- agent files -----------------------------------------------------------------------------------


def test_an_agent_file_is_parsed_once_and_never_shared(monkeypatch):
    from ziro.core import safe_yaml

    safe_yaml._parsed.cache_clear()
    text = "a: [1, 2]\nd: 2026-01-01\n"
    first = safe_yaml.safe_load(text)
    first["a"].append(3)
    assert safe_yaml.safe_load(text)["a"] == [1, 2]
    assert safe_yaml._parsed.cache_info().misses == 1
    assert safe_yaml.safe_load(text + "b: 1\n")["b"] == 1


# --- plugin hooks ----------------------------------------------------------------------------------


def test_only_plugins_with_hooks_are_checked_when_hooks_are_listed(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ziro.plugins import discovery

    def plugin(name: str, *kinds: str):
        return SimpleNamespace(id=f"m/{name}", trust_entry=None,
                               components=[SimpleNamespace(kind=k, payload={}) for k in kinds])

    asked: list[str] = []
    monkeypatch.setattr(discovery, "_surface_plugins", lambda: [plugin("a", "skill"), plugin("b", "skill", "hook")])
    monkeypatch.setattr(discovery, "_plugin_dir", lambda _p: tmp_path)
    monkeypatch.setattr(trust, "plugin_dangerous_allowed", lambda id_, *_a, **_k: asked.append(id_) or False)
    assert discovery.enabled_plugin_hook_specs() == []
    assert asked == ["m/b"]


def test_a_choice_for_this_folder_still_wins(tmp_path):
    from types import SimpleNamespace

    from ziro.plugins import discovery

    p = SimpleNamespace(id="m/a", source=SimpleNamespace(locator=str(tmp_path)))
    assert discovery._recorded_choice(p, {}, {}) is None
    assert discovery._recorded_choice(p, {"m/a": True}, {}) is True
    assert discovery._recorded_choice(p, {"m/a": True, f"m/a#{tmp_path.resolve()}": False}, {}) is False
