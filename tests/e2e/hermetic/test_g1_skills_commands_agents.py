"""Group 1: what a plugin's skills, commands and agents do for the user and for the model, untrusted, trusted
and under ZIRO_STRICT_SECURITY (dangerous parts stay inert even when trusted)."""
from __future__ import annotations

import pytest

from tests.e2e.hermetic.harness import Sandbox, requires_tui_test, requires_ziro_bin
from tests.e2e.hermetic.helpers import ask, install, spawn_menu, trust
from tests.e2e.hermetic.plugin_fixtures import commands_agents_plugin, skills_plugin
from tests.e2e.hermetic.scripted_model import Match, call, say

pytestmark = requires_ziro_bin

STRICT = {"ZIRO_STRICT_SECURITY": "1"}
MODES = ("untrusted", "trusted", "strict")


def _prepare(sb: Sandbox, mode: str, src) -> dict[str, str]:
    """Install `src` the way the mode says and return the child env for it."""
    if mode == "untrusted":
        install(sb, src, "--safe")
        return sb.env()
    install(sb, src, "--yes")
    return sb.env(**STRICT) if mode == "strict" else sb.env()


@pytest.mark.parametrize("mode", MODES)
def test_a_plugin_skill_reaches_the_model_through_a_scripted_tool_call(sandbox: Sandbox, mode: str):
    """A skill is data, not code: it is found in every mode. The user sees the reply only; the model got the skill text."""
    env = _prepare(sandbox, mode, skills_plugin(sandbox.root / "src", node=False))
    sandbox.model.add(
        call("search_skills", {"query": "greet hello"}, when=Match(last_user="please greet")),
        say("greeted: HERMETIC-GREETING", when=Match(tool_result="HERMETIC-GREETING")))
    r = sandbox.run(*sandbox.chat_args(), "-p", "please greet", env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout == "greeted: HERMETIC-GREETING\n", f"stdout carried more than the reply: {r.stdout!r}"
    first, second = sandbox.model.chat_requests
    assert "search_skills" in first.tool_names
    assert "HERMETIC-GREETING" in second.tool_result_text and "name: greet" in second.tool_result_text
    sandbox.model.assert_consumed()


def _spawn_script(sandbox: Sandbox) -> None:
    sandbox.model.add(
        call("spawn_subagent", {"agent_id": "cmd-agent:helper", "task": "say who you are"},
             when=Match(last_user="start the helper")),
        say("CHILD-ANSWER", when=Match(system="AGENT-PERSONA-MARKER")),
        say("parent-done", when=Match(tool_result="CHILD-ANSWER")))


@pytest.mark.parametrize("mode", MODES)
def test_a_plugin_agent_is_offered_and_gets_its_tools_only_when_trusted(sandbox: Sandbox, mode: str):
    sandbox.allow_children("cmd-agent:helper")
    env = _prepare(sandbox, mode, commands_agents_plugin(sandbox.root / "src"))
    _spawn_script(sandbox)
    r = sandbox.run(*sandbox.chat_args(), "-p", "start the helper", env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout == "parent-done\n", r.stdout
    parent, child, parent2 = sandbox.model.chat_requests
    line = next((ln for ln in spawn_menu(parent).split("; ") if "cmd-agent:helper" in ln), "")
    assert "cmd-agent:helper: A helper agent for hermetic tests." in line, spawn_menu(parent)
    assert "AGENT-PERSONA-MARKER" in child.system_text and "AGENT-PERSONA-MARKER" not in parent.system_text
    if mode == "trusted":
        assert "tools: read_file" in line and "run_shell (withheld)" in line, line
        assert "read_file" in child.tool_names
    else:                                       # untrusted or strict: the agent's tool grant is inert
        assert "tools:" not in line, line
        assert "read_file" not in child.tool_names, child.tool_names
    assert "run_shell" not in child.tool_names, "a plugin child must never get the shell under the default agent"
    assert "CHILD-ANSWER" in parent2.tool_result_text
    sandbox.model.assert_consumed()


@requires_tui_test
@pytest.mark.parametrize("mode", MODES)
def test_a_plugin_command_runs_its_shell_step_only_when_trusted_and_approved(sandbox: Sandbox, mode: str):
    env = _prepare(sandbox, mode, commands_agents_plugin(sandbox.root / "src"))
    sandbox.extra_env.update({k: v for k, v in env.items() if k in STRICT})
    sandbox.model.add(say("shout-done"))
    tui = sandbox.tui()
    tui.submit("#cmd-agent:shout hi")
    if mode == "trusted":
        tui.wait_text("approve shell step")
        screen = tui.screen()
        assert "PLUGIN COMMAND" in screen and "local/cmd-agent" in screen and "echo" in screen, screen
        tui.press("Enter")                       # allow
    tui.wait_text("shout-done")
    assert tui.quit() == 0
    (req,) = sandbox.model.chat_requests
    assert "COMMAND-SHOUT hi" in req.last_user_text
    if mode == "trusted":
        assert "SHELL-LINE: SHELL-BLOCK-RAN" in req.last_user_text
    else:
        assert "SHELL-BLOCK-RAN" not in req.all_text, "the shell step ran although the plugin is not usable as trusted"
        assert "SHELL-LINE:" in req.last_user_text


@requires_tui_test
def test_denying_the_approval_keeps_the_shell_step_out_of_the_prompt(sandbox: Sandbox):
    install(sandbox, commands_agents_plugin(sandbox.root / "src"), "--yes")
    tui = sandbox.tui()
    tui.submit("#cmd-agent:shout hi")
    tui.wait_text("approve shell step")
    tui.press("Escape")                          # deny
    tui.wait_text("aborted: shell step 1 was not approved")
    assert tui.quit() == 0
    assert sandbox.model.chat_requests == [], "a denied shell step must abort the command: no model turn"
