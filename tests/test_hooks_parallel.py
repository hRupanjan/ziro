"""D100: hooks marked parallel run as one concurrent group; unmarked hooks keep the sequential chain."""
import sys
import threading
import time

from ziro.hooks import Hook, HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec, hook_context
from ziro.hooks.runner import merge_parallel, parallel_plan

MOD = sys.modules[__name__]


def _py(name, fn, *, event=HookEvent.pre_tool, parallel=False):
    setattr(MOD, f"_fn_{name}", fn)
    return HookSpec(name=name, event=event, python=f"{__name__}:_fn_{name}", parallel=parallel)


def _run(specs, event=HookEvent.pre_tool, code_hooks=(), **kw):
    ctx = hook_context(event, {"configurable": {"thread_id": "t"}}, tool_name="run_shell",
                       qualified_name="shell:run_shell", tool_args={"command": "ls"}, **kw)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)), code_hooks=code_hooks)
    return runner.run(event, ctx)


def _meet_ctx(text, barrier):
    """Returns `text` only once the other hook is inside too: the barrier opens when both run at the same time.
    A serial run never opens it, so the first hook fails after the ceiling (the wait is only a failure's cost)."""
    def fn(ctx):
        barrier.wait(10)
        return HookDecision(context=text)
    return fn


def test_parallel_plan_puts_group_at_first_marked_position():
    items = ["s1", "p1", "s2", "p2", "s3"]
    assert parallel_plan(items, lambda x: x.startswith("p")) == [["s1"], ["p1", "p2"], ["s2"], ["s3"]]
    assert parallel_plan(["a", "b"], lambda x: False) == [["a"], ["b"]]


def test_merge_parallel_rules():
    m = merge_parallel([
        HookDecision(verb="modify", payload={"tool_args": {"a": 1}}, context="one"),
        HookDecision(verb="modify", payload={"tool_args": {"b": 2}}, context="two"),
    ])
    assert (m.verb, m.payload, m.context) == ("modify", {"tool_args": {"b": 2}}, "one\n\ntwo")
    d = merge_parallel([HookDecision(verb="interrupt", reason="i"), HookDecision(verb="deny", reason="x"),
                        HookDecision(verb="deny", reason="y")])
    assert (d.verb, d.reason) == ("deny", "x")
    assert merge_parallel([HookDecision(), HookDecision()]).verb == "allow"


def test_parallel_native_hooks_run_concurrently_and_contexts_concat():
    both = threading.Barrier(2)
    out = _run([_py("a", _meet_ctx("A", both), parallel=True), _py("b", _meet_ctx("B", both), parallel=True)])
    assert out.context_text == "A\n\nB"


def test_parallel_group_any_deny_wins_and_stops_chain():
    ran: list[str] = []
    specs = [
        _py("m", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "x"}}), parallel=True),
        _py("d", lambda ctx: HookDecision(verb="deny", reason="no"), parallel=True),
        _py("after", lambda ctx: ran.append("after")),
    ]
    out = _run(specs)
    assert (out.verb, out.reason, out.decided_by) == ("deny", "no", "native") and ran == []


def test_parallel_group_last_modify_wins_not_folded():
    second_done = threading.Event()

    def slow_first(ctx):
        second_done.wait(10)   # the first hook finishes AFTER the second one, whatever the scheduling
        return HookDecision(verb="modify", payload={"tool_args": {"a": 1}})

    def second(ctx):
        second_done.set()
        return HookDecision(verb="modify", payload={"tool_args": {"b": 2}})

    specs = [_py("first", slow_first, parallel=True), _py("second", second, parallel=True)]
    args = _run(specs).context.tool_args
    assert args == {"command": "ls", "b": 2}


def test_group_runs_at_first_marked_position_and_sees_earlier_modify():
    seen: list[tuple[str, str]] = []

    def rec(name):
        def fn(ctx):
            seen.append((name, ctx.tool_args["command"]))
            return HookDecision()
        return fn

    specs = [
        _py("s1", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "s1"}})),
        _py("p1", rec("p1"), parallel=True),
        _py("s2", rec("s2")),
        _py("p2", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "p2"}}), parallel=True),
    ]
    _run(specs)
    assert seen[0] == ("p1", "s1") and seen[-1] == ("s2", "p2")


def test_unmarked_hooks_keep_sequential_folding_and_first_deny():
    ran: list[str] = []
    specs = [
        _py("a", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"a": 1}})),
        _py("b", lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"b": 2}})),
    ]
    assert _run(specs).context.tool_args == {"command": "ls", "a": 1, "b": 2}
    specs = [_py("d", lambda ctx: HookDecision(verb="deny", reason="first")),
             _py("x", lambda ctx: ran.append("x"))]
    out = _run(specs)
    assert (out.verb, out.reason) == ("deny", "first") and ran == []


def test_parallel_code_hooks_merge():
    both = threading.Barrier(2)
    hooks = (Hook(HookEvent.pre_tool, fn=_meet_ctx("C1", both), parallel=True),
             Hook(HookEvent.pre_tool, fn=_meet_ctx("C2", both), parallel=True))
    out = _run([], code_hooks=hooks)
    assert out.context_text == "C1\n\nC2"


def test_parallel_is_in_the_hooks_schema_and_yaml():
    assert "parallel" in HookSpec.model_json_schema()["properties"]
    cfg = HooksConfig(**{"hooks": [{"name": "n", "event": "pre_tool", "python": "x:y", "parallel": True}]})
    assert cfg.hooks[0].parallel is True and HookSpec(name="m", event="pre_tool", python="x:y").parallel is False


def test_parallel_hook_that_raises_follows_its_on_error_and_deny_still_wins():
    def boom(ctx):
        raise RuntimeError("x")

    out = _run([_py("a", boom, parallel=True),
                _py("b", lambda ctx: HookDecision(verb="deny", reason="no"), parallel=True)])
    assert (out.verb, out.reason) == ("deny", "no")
    h = Hook(HookEvent.pre_tool, fn=boom, on_error="deny", parallel=True)
    out = _run([_py("ok", lambda ctx: HookDecision(), parallel=True)], code_hooks=(h, Hook(HookEvent.pre_tool, fn=lambda c: None, parallel=True)))
    assert out.verb == "deny" and out.decided_by == "code"


def test_parallel_hooks_get_isolated_tool_args():
    mutated = threading.Event()

    def mutate(ctx):
        ctx.tool_args["command"] = "mutated"
        mutated.set()
        return HookDecision()

    seen: list[str] = []

    def peek(ctx):
        mutated.wait(10)   # look only after the other hook changed ITS copy
        seen.append(ctx.tool_args["command"])
        return HookDecision()

    _run([_py("m", mutate, parallel=True), _py("p", peek, parallel=True)])
    assert seen == ["ls"]


def test_parallel_step_has_one_bounded_deadline_for_a_hung_hook(monkeypatch):
    monkeypatch.setattr("ziro.hooks.runner._GRACE_S", 0.2)
    monkeypatch.setattr("ziro.hooks.runner._DEFAULT_HOOK_S", 0.2)  # a hook with no timeout of its own
    ran: list[str] = []
    hung = Hook(HookEvent.pre_tool, fn=lambda c: time.sleep(5), timeout_s=None, on_error="deny", parallel=True)
    fine = Hook(HookEvent.pre_tool, fn=lambda c: ran.append("fine"), timeout_s=0.2, parallel=True)
    t0 = time.monotonic()
    out = _run([], code_hooks=(fine, hung))
    assert time.monotonic() - t0 < 2 and (out.verb, out.decided_by) == ("deny", "code") and ran == ["fine"]


def _shell_spec(name, pidfile):
    # this interpreter instead of `sh`: a Windows worker's PATH need not hold a POSIX shell
    import shlex

    code = f"import os, time; open({pidfile.as_posix()!r}, 'w').write(str(os.getpid())); time.sleep(30)"
    return HookSpec(name=name, event=HookEvent.pre_tool, shell=f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}",
                    interpolate=False, timeout_s=60.0, parallel=True)


def _alive(pid):
    import os
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


async def test_cancelling_a_parallel_step_kills_native_shell_hooks(tmp_path):
    import asyncio
    pids = [tmp_path / "a", tmp_path / "b"]
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[_shell_spec(p.name, p) for p in pids])))
    ctx = hook_context(HookEvent.pre_tool, {"configurable": {"thread_id": "t"}}, tool_name="run_shell",
                       qualified_name="shell:run_shell", tool_args={"command": "ls"})
    task = asyncio.create_task(runner.arun(HookEvent.pre_tool, ctx))
    for _ in range(400):  # Git Bash takes a few seconds to start under a loaded machine
        if all(p.exists() and p.read_text().strip() for p in pids):
            break
        await asyncio.sleep(0.05)
    live = [int(p.read_text()) for p in pids]
    t0 = time.monotonic()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    for _ in range(40):
        if not any(_alive(pid) for pid in live):
            break
        await asyncio.sleep(0.1)
    assert not any(_alive(pid) for pid in live) and time.monotonic() - t0 < 4


def test_a_cancelled_chain_starts_no_further_step():
    import threading
    ran: list[str] = []
    specs = [_py("a", lambda c: ran.append("a")), _py("b", lambda c: ran.append("b"), parallel=True),
             _py("c", lambda c: ran.append("c"), parallel=True)]
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)))
    ctx = hook_context(HookEvent.pre_tool, {"configurable": {"thread_id": "t"}}, tool_name="run_shell",
                       qualified_name="shell:run_shell", tool_args={"command": "ls"})
    plan = runner._plan(HookEvent.pre_tool, ctx)
    cancel = threading.Event()
    cancel.set()
    runner._execute(HookEvent.pre_tool, ctx, plan, None, None, cancel)
    assert ran == []
