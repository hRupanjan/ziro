from types import SimpleNamespace

import pytest
from langchain_core.tools import tool

from ziro.graph.interrupts import InterruptResponse
from ziro.permissions.models import PermissionPolicy
from ziro.plugins import shell_blocks as sb
from ziro.tools.registry import ToolRegistry


def _session(policy: PermissionPolicy, result: str = "exit_code=0\nstdout:\nhello @x\n"):
    reg = ToolRegistry()
    ran: list[str] = []

    @tool
    async def run_shell(command: str) -> str:
        """Run."""
        ran.append(command)
        return result

    reg.register(run_shell, "shell")
    prof = SimpleNamespace(load_permissions=lambda: policy)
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

    assert await sb.run_shell_blocks(["echo hi"], plugin_id="local/mp", session=s, approve=approve, submit=_inline) == ["hello @x"]
    assert ran == ["echo hi"] and asked == []


async def test_ask_shows_chip_and_deny_aborts():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*"]))
    seen: list = []

    async def approve(req):
        seen.append(req)
        return InterruptResponse(action="deny", source="human")

    with pytest.raises(sb.MacroAborted, match="was not approved"):
        await sb.run_shell_blocks(["echo hi"], plugin_id="local/mp", session=s, approve=approve, submit=_inline)
    assert ran == [] and seen[0].payload["chip"] == "plugin command" and seen[0].options == ["allow", "deny"]


async def test_ask_allow_runs_once_and_never_remembers():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*"]))
    n = 0

    async def approve(req):
        nonlocal n
        n += 1
        return InterruptResponse(action="allow_always", source="human")  # not an offered option

    with pytest.raises(sb.MacroAborted, match="was not approved"):
        await sb.run_shell_blocks(["a"], plugin_id="p", session=s, approve=approve, submit=_inline)
    assert ran == [] and n == 1


async def test_deny_aborts_without_running():
    s, ran = _session(PermissionPolicy())  # shell:* dangerous default deny

    async def approve(req):
        raise AssertionError("must not ask")

    with pytest.raises(sb.MacroAborted, match="not permitted by policy"):
        await sb.run_shell_blocks(["echo hi"], plugin_id="local/mp", session=s, approve=approve, submit=_inline)
    assert ran == []


async def test_second_block_not_run_after_first_denied():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*"]))

    async def approve(req):
        return InterruptResponse(action="deny", source="human")

    with pytest.raises(sb.MacroAborted, match="shell step 1 was not approved"):
        await sb.run_shell_blocks(["a", "b"], plugin_id="p", session=s, approve=approve, submit=_inline)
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


def test_shell_request_sanitizes_plugin_text():
    req = sb.shell_request("ev\x1bil/mp‮", "echo a\x1b[31m\nb")
    assert "\x1b" not in req.reason and "‮" not in req.reason
    assert req.payload["plugin_id"] == "evil/mp\\u202e"
    cmd = req.payload["args"]["command"]
    assert "\x1b" not in cmd and "\n" in cmd and cmd.startswith("echo a")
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
        await sb.run_shell_blocks(["x"], plugin_id="p", session=s, approve=approve, submit=_inline)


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
