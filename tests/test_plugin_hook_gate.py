import ziro.plugins.discovery as disc
from ziro.hooks.models import HookContext, HookEvent, HookSpec
from ziro.hooks.registry import BuiltHook


def _ctx(thread_id):
    return HookContext(event=HookEvent.pre_turn, state={},
                       config={"thread_id": thread_id})


def test_plugin_hook_noops_when_inactive(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid, gate=None: set())
    calls = []
    spec = HookSpec(name="cc/x:UserPromptSubmit:0", event=HookEvent.pre_turn,
                    python="tests.test_plugin_hook_gate:_record", plugin_id="cc/x")
    globals()["_record"] = lambda ctx: calls.append(1)
    hook = BuiltHook(spec)
    out = hook.invoke(_ctx("t1"))
    assert out.verb == "allow"
    assert calls == []  # gated: the underlying callable never ran


def test_plugin_hook_runs_when_active(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid, gate=None: {"cc/x"})
    calls = []
    globals()["_record2"] = lambda ctx: calls.append(1)
    spec = HookSpec(name="cc/x:UserPromptSubmit:0", event=HookEvent.pre_turn,
                    python="tests.test_plugin_hook_gate:_record2", plugin_id="cc/x")
    BuiltHook(spec).invoke(_ctx("t1"))
    assert calls == [1]


def test_native_hook_never_gated(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid, gate=None: set())
    calls = []
    globals()["_record3"] = lambda ctx: calls.append(1)
    spec = HookSpec(name="native", event=HookEvent.pre_turn,
                    python="tests.test_plugin_hook_gate:_record3")  # no plugin_id
    BuiltHook(spec).invoke(_ctx("t1"))
    assert calls == [1]
