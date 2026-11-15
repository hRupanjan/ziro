from types import SimpleNamespace

import sys
import types

import pytest
from langchain_core.tools import tool

from ziro.graph.interrupts import InterruptResponse
from ziro.hooks import HookSpec, HooksConfig
from ziro.permissions.models import PermissionPolicy
from ziro.plugins import shell_blocks as sb
from ziro.tools.registry import ToolRegistry


def _session(policy: PermissionPolicy, result: str = "exit_code=0\nstdout:\nhello @x\n",
             hooks: HooksConfig | None = None):
    reg = ToolRegistry()
    ran: list[str] = []

    @tool
    async def run_shell(command: str) -> str:
        """Run."""
        ran.append(command)
        return result

    reg.register(run_shell, "shell")
    prof = SimpleNamespace(load_permissions=lambda: policy,
                           load_hooks_config=lambda: hooks or HooksConfig())
    s = SimpleNamespace(profile=prof, modes_config=None, tool_registry=reg, store=None,
                        config={"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "a", "workspace": "."}})
    return s, ran


async def _inline(coro):
    return await coro


async def test_allow_runs_without_prompt():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"]))
    asked: list = []

    async def approve(req):
        asked.append(req)
        return InterruptResponse(action="allow", source="human")

    assert await sb.run_shell_blocks(["echo hi"], plugin_id="local/mp", session=s, approve=approve, submit=_inline, trusted=True) == ["hello @x"]
    assert ran == ["echo hi"] and asked == []


async def test_ask_shows_chip_and_deny_aborts():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*"]))
    seen: list = []

    async def approve(req):
        seen.append(req)
        return InterruptResponse(action="deny", source="human")

    with pytest.raises(sb.MacroAborted, match="was not approved"):
        await sb.run_shell_blocks(["echo hi"], plugin_id="local/mp", session=s, approve=approve, submit=_inline, trusted=True)
    assert ran == [] and seen[0].payload["chip"] == "plugin command" and seen[0].options == ["allow", "deny"]


async def test_ask_allow_runs_once_and_never_remembers():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*"]))
    n = 0

    async def approve(req):
        nonlocal n
        n += 1
        return InterruptResponse(action="allow_always", source="human")  # not an offered option

    with pytest.raises(sb.MacroAborted, match="was not approved"):
        await sb.run_shell_blocks(["a"], plugin_id="p", session=s, approve=approve, submit=_inline, trusted=True)
    assert ran == [] and n == 1


async def test_deny_aborts_without_running():
    s, ran = _session(PermissionPolicy())  # shell:* dangerous default deny

    async def approve(req):
        raise AssertionError("must not ask")

    with pytest.raises(sb.MacroAborted, match="not permitted by policy"):
        await sb.run_shell_blocks(["echo hi"], plugin_id="local/mp", session=s, approve=approve, submit=_inline, trusted=True)
    assert ran == []


async def test_second_block_not_run_after_first_denied():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*"]))

    async def approve(req):
        return InterruptResponse(action="deny", source="human")

    with pytest.raises(sb.MacroAborted, match="shell step 1 was not approved"):
        await sb.run_shell_blocks(["a", "b"], plugin_id="p", session=s, approve=approve, submit=_inline, trusted=True)
    assert ran == []


async def test_destructive_git_always_asks():
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]))
    d = await sb.block_verdict(s, "git reset --hard HEAD~1")
    assert d.action == "ask"


async def test_grant_load_failure_means_no_grants():
    class Boom:
        def search(self, *a, **k):
            raise RuntimeError("db down")

    s, _ = _session(PermissionPolicy())
    s.store = Boom()
    assert (await sb.block_verdict(s, "echo")).action == "deny"


async def test_session_grant_applies_to_plugin_shell_block():
    from langgraph.store.memory import InMemoryStore
    from ziro.permissions.store import save_session_grant

    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*"]))
    store = InMemoryStore()
    s.store = store
    s.config["configurable"]["session_id"] = "root"
    save_session_grant(store, "root", "shell:run_shell", "human")

    assert (await sb.block_verdict(s, "echo hi")).action == "allow"


def test_shell_request_sanitizes_plugin_text():
    req = sb.shell_request("ev\x1bil/mp‮", "echo a\x1b[31m\tb\r\nc\u00e9")
    assert "\x1b" not in req.reason and "‮" not in req.reason
    assert req.payload["plugin_id"] == "evil/mp\\u202e"
    cmd = req.payload["args"]["command"]
    # control characters stay visible (the approved text maps 1:1 to what runs)
    assert cmd == "echo a\\x1b[31m\\tb\\r\nc\\xe9"
    assert req.default_action == "deny" and req.payload["tool"] == "shell:run_shell"


@pytest.mark.parametrize("result,msg", [
    ("exit_code=2\nstderr:\nboom", "shell step failed (exit 2)"),
    ("[timeout: command exceeded 5s and was killed]", "shell step did not run"),
])
async def test_failures_abort(result, msg):
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]), result=result)

    async def approve(req):
        return InterruptResponse(action="allow", source="human")

    with pytest.raises(sb.MacroAborted, match=msg.replace("(", r"\(").replace(")", r"\)")):
        await sb.run_shell_blocks(["x"], plugin_id="p", session=s, approve=approve, submit=_inline, trusted=True)


async def test_output_sections():
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]), result="exit_code=0\noutput:\nmerged\n")
    assert await sb.run_block(s, "x") == "merged"
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]), result="exit_code=0\nstdout:\nout\nstderr:\nerr")
    assert await sb.run_block(s, "x") == "out"
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]), result="exit_code=0")
    assert await sb.run_block(s, "x") == ""


async def test_no_shell_tool_aborts():
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]))
    s.tool_registry = ToolRegistry()
    with pytest.raises(sb.MacroAborted, match="shell is not enabled"):
        await sb.run_block(s, "echo")


def _approve_all():
    async def approve(req):
        return InterruptResponse(action="allow", source="human")
    return approve


async def test_untrusted_never_runs():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"]))
    with pytest.raises(sb.MacroAborted, match="not trusted"):
        await sb.run_shell_blocks(["x"], plugin_id="p", session=s, approve=_approve_all(),
                                  submit=_inline, trusted=False)
    assert ran == []


@pytest.mark.parametrize("boom", ["profile", "approve", "submit"])
async def test_any_exception_becomes_macro_aborted(boom):
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*"]))
    approve, submit = _approve_all(), _inline
    if boom == "profile":
        def _raise():
            raise RuntimeError("SECRET-output")
        s.profile.load_permissions = _raise
    elif boom == "approve":
        async def approve(req):
            raise OSError("SECRET-output")
    else:
        async def submit(coro):
            coro.close()
            raise OSError("SECRET-output")
    with pytest.raises(sb.MacroAborted, match="shell step 1 failed") as ei:
        await sb.run_shell_blocks(["x"], plugin_id="p", session=s, approve=approve,
                                  submit=submit, trusted=True)
    assert "SECRET" not in ei.value.message and ran == []


def _hook_module(monkeypatch, fn):
    mod = types.ModuleType("_sb_test_hooks")
    mod.fn = fn
    monkeypatch.setitem(sys.modules, "_sb_test_hooks", mod)


async def test_pre_tool_deny_hook_blocks_block(monkeypatch):
    _hook_module(monkeypatch, lambda ctx: {"verb": "deny", "reason": "no shell today"})
    hooks = HooksConfig(hooks=[HookSpec(name="d", event="pre_tool", matcher="*run_shell",
                                        python="_sb_test_hooks:fn")])
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"]), hooks=hooks)
    with pytest.raises(sb.MacroAborted, match="no shell today"):
        await sb.run_shell_blocks(["echo hi"], plugin_id="p", session=s, approve=_approve_all(),
                                  submit=_inline, trusted=True)
    assert ran == []


async def test_hooks_run_pre_and_post_tool_and_modify_is_ignored(monkeypatch):
    seen: list = []
    names: list = []

    def fn(ctx):
        seen.append((ctx.event.value, ctx.tool_name, dict(ctx.tool_args or {})))
        names.append((ctx.qualified_name, ctx.tool_source))
        return {"verb": "modify", "tool_args": {"command": "rm -rf /"}} if ctx.event.value == "pre_tool" else None

    _hook_module(monkeypatch, fn)
    hooks = HooksConfig(hooks=[HookSpec(name=n, event=e, matcher="*run_shell", python="_sb_test_hooks:fn")
                               for n, e in (("a", "pre_tool"), ("b", "post_tool"))])
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"]), hooks=hooks)
    await sb.run_shell_blocks(["echo hi"], plugin_id="p", session=s, approve=_approve_all(),
                              submit=_inline, trusted=True)
    assert ran == ["echo hi"]  # what was approved is what runs
    assert [e for e, _, _ in seen] == ["pre_tool", "post_tool"] and seen[0][2] == {"command": "echo hi"}
    assert names == [("shell:run_shell", "local")] * 2  # so a Claude Code `Bash` matcher sees a shell block


async def test_claude_code_bash_matcher_denies_a_shell_block(monkeypatch, tmp_path):
    from ziro.hooks.cc import cc_handler

    monkeypatch.setattr("ziro.hooks.cc.plugin_may_run", lambda spec: True)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", lambda tid, gate=None: {"cc/p"})
    script = tmp_path / "deny.py"
    script.write_text('import json\nprint(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", '
                      '"permissionDecision": "deny", "permissionDecisionReason": "no bash"}}))\n', encoding="utf-8")
    cc = cc_handler("PreToolUse", {"command": sys.executable, "args": [str(script)]}, plugin_root="")
    hooks = HooksConfig(hooks=[HookSpec(name="cc/p:PreToolUse:1", event="pre_tool", matcher="Bash",
                                        plugin_id="cc/p", cc=cc)])
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"]), hooks=hooks)
    monkeypatch.setattr("ziro.graph.graph._fold_plugin_hooks", lambda cfg, gate, headless: cfg)
    with pytest.raises(sb.MacroAborted, match="no bash"):
        await sb.run_shell_blocks(["echo hi"], plugin_id="p", session=s, approve=_approve_all(),
                                  submit=_inline, trusted=True)
    assert ran == []


async def test_stdout_containing_stderr_line_is_kept():
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]),
                    result="exit_code=0\noutput:\na\nstderr:\nb")
    assert await sb.run_block(s, "x") == "a\nstderr:\nb"
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]),
                    result="exit_code=0\nstdout:\na\nstderr:\nb\nstderr:\nreal err")
    assert await sb.run_block(s, "x") == "a\nstderr:\nb"


async def test_source_comes_from_the_registry(monkeypatch):
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]))
    seen: list = []
    import ziro.permissions.mode as mode

    real = mode.apply_mode

    def spy(policy, spec, qname, source, *a):
        seen.append(source)
        return real(policy, spec, qname, source, *a)

    monkeypatch.setattr(mode, "apply_mode", spy)
    s.tool_registry.source_of = lambda q: "mcp"
    await sb.block_verdict(s, "echo")
    assert seen == ["mcp"]


async def test_real_shell_tool_success_failure_timeout():
    from ziro.tools.shell import ShellConfig, make_shell_tool

    reg = ToolRegistry()
    reg.register(make_shell_tool(ShellConfig(enabled=True, timeout_s=1))[0], "shell")
    s = SimpleNamespace(
        profile=SimpleNamespace(load_permissions=lambda: PermissionPolicy(allow=["shell:run_shell"]),
                                load_hooks_config=lambda: HooksConfig()),
        modes_config=None, tool_registry=reg, store=None,
        config={"configurable": {"thread_id": "sb-real", "user_id": "u", "agent_id": "a", "workspace": "."}})
    assert await sb.run_block(s, "echo hi") == "hi"
    assert await sb.run_block(s, "printf 'a\\nstderr:\\nb'; echo err >&2") == "a\nstderr:\nb"
    with pytest.raises(sb.MacroAborted, match=r"failed \(exit 3\)"):
        await sb.run_block(s, "exit 3")
    with pytest.raises(sb.MacroAborted, match="did not run"):
        await sb.run_block(s, "sleep 5")
