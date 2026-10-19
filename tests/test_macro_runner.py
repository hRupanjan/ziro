from pathlib import Path
from types import SimpleNamespace

from ziro.plugins.frontmatter import SkillFrontmatter
from ziro.plugins.invocables import PendingMacro, PluginInvocable, RenderedInvocable, shell_marker
from ziro_cli.commands.macro_runner import finish_pending_macro


def _macro(fm=None, rendered=None):
    inv = PluginInvocable(name="mp:x", kind="skill", plugin_id="local/mp", plugin_root=Path("."),
                          body="", frontmatter=fm or SkillFrontmatter(), description="", argument_hint="", skill_dir=None)
    return PendingMacro(inv, "a", rendered or RenderedInvocable(text=f"out {shell_marker(0)}", commands=("date",)))


async def _inline(c):
    return await c


async def test_blocks_filled_into_turn(monkeypatch):
    from ziro.plugins import shell_blocks

    seen: dict = {}

    async def fake(commands, **k):
        seen.update(k)
        return ["@now"]

    monkeypatch.setattr(shell_blocks, "run_shell_blocks", fake)
    notes: list[str] = []
    human = await finish_pending_macro(SimpleNamespace(), _macro(), approve=None, submit=_inline, notify=notes.append)
    assert human.content == r"out \@now" and human.additional_kwargs["ziro_plugin_command"] == "mp:x" and notes == []
    assert seen["trusted"] is False  # a plugin nobody trusted runs nothing (the real gate also refuses)
    human = await finish_pending_macro(SimpleNamespace(), _macro(SkillFrontmatter(effort="max")), approve=None,
                                       submit=_inline, notify=notes.append)
    assert human.additional_kwargs["ziro_turn_overrides"] == {"effort": "max"}  # D87


async def test_aborted_block_starts_no_turn(monkeypatch):
    from ziro.plugins import shell_blocks

    async def fake(commands, **k):
        raise shell_blocks.MacroAborted("shell step 1 was not approved")

    monkeypatch.setattr(shell_blocks, "run_shell_blocks", fake)
    notes: list[str] = []
    assert await finish_pending_macro(SimpleNamespace(), _macro(), approve=None, submit=_inline, notify=notes.append) is None
    assert notes == ["#mp:x aborted: shell step 1 was not approved"]


async def test_fork_result_becomes_turn(monkeypatch):
    from ziro.subagents import fork
    from ziro.subagents.models import SubagentRunResult

    async def fake(inv, task, **k):
        return fork.ForkOutcome(handle=None, agent_id="fork",
                                result=SubagentRunResult(run_id="r", agent_id="fork", status="completed", summary="S"))

    monkeypatch.setattr(fork, "run_skill_fork", fake)
    session = SimpleNamespace(graph=None, config={"configurable": {}}, profile=object(), spawn_ctx=None)
    m = _macro(SkillFrontmatter(context="fork"), RenderedInvocable(text="T"))
    human = await finish_pending_macro(session, m, approve=None, submit=_inline, notify=lambda s: None)
    assert human.content.startswith("Result of #mp:x:\n") and "S" in human.content
    assert "ziro_turn_overrides" not in human.additional_kwargs


async def test_fork_handle_and_abort_notify(monkeypatch):
    from ziro.plugins import shell_blocks
    from ziro.subagents import fork

    session = SimpleNamespace(graph=None, config={"configurable": {}}, profile=object(), spawn_ctx=None)
    m = _macro(SkillFrontmatter(context="fork"), RenderedInvocable(text="T"))
    notes: list[str] = []

    async def bg(inv, task, **k):
        return fork.ForkOutcome(handle="h1", result=None, agent_id="fork")

    monkeypatch.setattr(fork, "run_skill_fork", bg)
    assert await finish_pending_macro(session, m, approve=None, submit=_inline, notify=notes.append) is None
    assert notes == ["#mp:x started in the background as h1; its result arrives as a subagent notice"]

    async def boom(inv, task, **k):
        raise shell_blocks.MacroAborted("subagents are not available")

    monkeypatch.setattr(fork, "run_skill_fork", boom)
    assert await finish_pending_macro(session, m, approve=None, submit=_inline, notify=notes.append) is None
    assert notes[-1] == "#mp:x aborted: subagents are not available"
