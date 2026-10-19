# tests/test_plugin_invocables.py
import shlex
from pathlib import Path

from ziro.plugins.frontmatter import SkillFrontmatter
from ziro.plugins.invocables import (
    PluginInvocable, fill_shell_outputs, plugin_invocables, render_invocable, shell_marker,
)


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _registry(tmp_path, monkeypatch) -> Path:
    from ziro.plugins import discovery

    d = tmp_path / "plugins" / "mp"
    _write(d / ".claude-plugin" / "plugin.json", '{"name": "mp"}')
    _write(d / "skills" / "review" / "SKILL.md", "---\nname: review\ndescription: review code\nargument-hint: <path>\n---\nReview $ARGUMENTS\n")
    _write(d / "skills" / "quiet" / "SKILL.md", "---\nname: quiet\nuser-invocable: false\n---\nq\n")
    _write(d / "skills" / "manual" / "SKILL.md", "---\nname: manual\ndisable-model-invocation: true\n---\nm\n")
    _write(d / "skills" / "pre" / "SKILL.md", "---\nname: mp:already\n---\np\n")
    _write(d / "commands" / "review.md", "---\ndescription: shadowed\n---\nc\n")
    _write(d / "commands" / "db" / "migrate.md", "---\ndescription: migrate\n---\nm\n")
    _write(d / "commands" / "old.md", "---\nname: Fresh\n---\nf\n")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    return d


def test_names_visibility_and_skill_wins(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    _registry(tmp_path, monkeypatch)
    invs = {i.name: i for i in plugin_invocables()}
    assert set(invs) == {"mp:review", "mp:manual", "mp:already", "mp:db:migrate", "mp:fresh"}
    assert invs["mp:review"].kind == "skill" and invs["mp:review"].argument_hint == "<path>"
    plugin = discovery.get_registry().plugins()[0]
    assert plugin.import_errors.count('command "mp:review" is shadowed by a skill of the same name') == 1
    plugin_invocables()
    assert plugin.import_errors.count('command "mp:review" is shadowed by a skill of the same name') == 1


def _inv(body: str, tmp_path: Path, **fm) -> PluginInvocable:
    return PluginInvocable(name="mp:x", kind="skill", plugin_id="local/mp", plugin_root=tmp_path,
                           body=body, frontmatter=SkillFrontmatter(**fm), description="", argument_hint="",
                           skill_dir=tmp_path / "skills" / "x")


def test_render_variables_and_arguments(tmp_path):
    r = render_invocable(_inv("in ${CLAUDE_SKILL_DIR} s=${CLAUDE_SESSION_ID} e=${CLAUDE_EFFORT} root=${CLAUDE_PLUGIN_ROOT} $0", tmp_path),
                         "a b", thread_id="t9", effort="high", project_dir=None, trusted=False)
    assert r.commands == ()
    assert r.text == (f"in {(tmp_path / 'skills' / 'x').as_posix()} s=t9 e=high "
                      f"root={tmp_path.as_posix()} a")  # PR 1 renders plugin_root.as_posix() as given


def test_untrusted_blocks_are_stripped(tmp_path):
    r = render_invocable(_inv("A !`rm -rf $ARGUMENTS` B\n```!\nevil\n```\nC", tmp_path), "x",
                         thread_id="t", effort="", project_dir=None, trusted=False)
    assert r.commands == () and "rm" not in r.text and "evil" not in r.text and "x" in r.text


def test_trusted_blocks_quote_arguments(tmp_path):
    r = render_invocable(_inv("Diff: !`git diff $ARGUMENTS` then $ARGUMENTS", tmp_path), "a b; rm",
                         thread_id="t", effort="", project_dir=None, trusted=True)
    assert r.commands == ("git diff 'a b; rm'",)
    assert r.text == f"Diff: {shell_marker(0)} then a b; rm"


def test_powershell_block_wrapped(tmp_path):
    r = render_invocable(_inv("!`Get-Item $0`", tmp_path, shell="powershell"), "it's",
                         thread_id="t", effort="", project_dir=None, trusted=True)
    assert r.commands == ("pwsh -NoProfile -NonInteractive -Command " + shlex.quote("Get-Item 'it''s'"),)


def test_fill_escapes_at(tmp_path):
    r = render_invocable(_inv("out: !`echo`", tmp_path), "", thread_id="t", effort="", project_dir=None, trusted=True)
    assert fill_shell_outputs(r, ["see @secret.txt\n"]) == r"out: see \@secret.txt"


def test_escaped_dollar_survives(tmp_path):
    r = render_invocable(_inv(r"price \$ARGUMENTS", tmp_path), "5", thread_id="t", effort="", project_dir=None, trusted=False)
    assert r.text == "price $ARGUMENTS\n\nARGUMENTS: 5"


def test_turn_overrides_d87(tmp_path):
    from ziro.plugins.invocables import turn_overrides

    inv = _inv("b", tmp_path, model="haiku", effort="max", disallowed_tools=("Bash", "Write"))
    assert turn_overrides(inv) == {"model": "${FAST_EXECUTION_MODEL}", "effort": "max",
                                   "exclude_tools": ["shell:run_shell", "fs_write:write_file"]}
    assert turn_overrides(_inv("b", tmp_path, effort="turbo")) is None
    assert turn_overrides(_inv("b", tmp_path, model="opus", context="fork")) is None


def test_argument_text_never_creates_a_shell_block(tmp_path):
    # args that look like a shell block stay inert text, in plain text and inside a block
    evil = "!`touch pwned` ```!\nid\n```"
    for trusted in (True, False):
        r = render_invocable(_inv("run $ARGUMENTS", tmp_path), evil, thread_id="t", effort="", project_dir=None, trusted=trusted)
        assert r.commands == () and evil in r.text
    r = render_invocable(_inv("!`echo $ARGUMENTS`", tmp_path), evil, thread_id="t", effort="", project_dir=None, trusted=True)
    assert len(r.commands) == 1 and r.commands[0] == "echo " + shlex.quote(evil)
    r = render_invocable(_inv("x $ARGUMENTS", tmp_path), shell_marker(0), thread_id="t", effort="", project_dir=None, trusted=True)
    assert shell_marker(0) not in r.text


def test_component_detail_lines(tmp_path, monkeypatch):
    from ziro.plugins import discovery
    from ziro.plugins.invocables import component_detail_lines

    d = tmp_path / "plugins" / "mp"
    _write(d / ".claude-plugin" / "plugin.json", '{"name": "mp"}')
    _write(d / "skills" / "s" / "SKILL.md", "---\nname: s\nallowed-tools: Read\nmodel: haiku\ncontext: fork\n---\nb\n")
    _write(d / "commands" / "c.md", "---\neffort: high\n---\nb\n")
    _write(d / "agents" / "a.md", "---\nname: a\ntools: Bash\n---\nb\n")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    from ziro.plugins.frontmatter import apply_frontmatter

    plugin = discovery.get_registry().plugins()[0]
    apply_frontmatter(plugin, d)
    lines = component_detail_lines(plugin)
    assert "#mp:s: allowed-tools Read -> fs:read_file (recorded for consent, never auto-approved)" in lines
    assert "#mp:s: runs as a subagent (generic child, background true)" in lines
    assert "#mp:s: context: fork applies only when run from #" in lines
    assert "#mp:c: model, effort and disallowed-tools apply to the turn it starts from #" in lines
    assert "agent mp:a: tools shell:run_shell, needs trust" in lines
    assert any(line.startswith("agent mp:a: shell follows Ziro's subagent rules") for line in lines)
