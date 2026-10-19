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


def _render(body, tmp_path, args="", **kw):
    fm = {k: kw.pop(k) for k in ("shell",) if k in kw}
    return render_invocable(_inv(body, tmp_path, **fm), args, thread_id="t", effort="", project_dir=kw.pop("project_dir", None), trusted=True)


def test_powershell_typographic_quotes_stay_inside_one_string(tmp_path):
    r = _render("!`Get-Item $ARGUMENTS`", tmp_path, "a\u2019; calc; \u2018b", shell="powershell")
    inner = shlex.split(r.commands[0])[-1]
    assert inner == "Get-Item 'a\u2019\u2019; calc; \u2018\u2018b'"


def test_plugin_strings_are_printable_ascii(tmp_path, monkeypatch):
    from ziro.plugins import discovery
    from ziro.plugins.frontmatter import apply_frontmatter
    from ziro.plugins.invocables import component_detail_lines

    d = tmp_path / "plugins" / "mp"
    _write(d / ".claude-plugin" / "plugin.json", '{"name": "mp"}')
    _write(d / "skills" / "s" / "SKILL.md",
           '---\nname: "\\e[31m[bold]evil"\nallowed-tools: "Bash\\e]0;pwn\\a"\ndescription: "d\\e[2Jx"\nargument-hint: "<a\\ab>"\n---\nb\n')
    _write(d / "skills" / "ok" / "SKILL.md", '---\nname: ok\ndescription: "d\\e[2Jx"\nargument-hint: "<a\\ab>"\n---\nb\n')
    _write(d / "skills" / "sp" / "SKILL.md", "---\nname: has space\n---\nb\n")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    plugin = discovery.get_registry().plugins()[0]
    apply_frontmatter(plugin, d)
    invs = {i.name: i for i in plugin_invocables()}
    assert set(invs) == {"mp:ok"}  # control characters and spaces cannot be typed after #
    assert invs["mp:ok"].description == "d[2Jx" and invs["mp:ok"].argument_hint == "<ab>"
    for line in component_detail_lines(plugin):
        assert all(32 <= ord(c) < 127 for c in line), line


def test_variables_in_blocks_are_shell_quoted(tmp_path):
    root = tmp_path / "a b;id"
    inv = PluginInvocable(name="mp:x", kind="skill", plugin_id="local/mp", plugin_root=root, body="!`ls ${CLAUDE_PLUGIN_ROOT} ${CLAUDE_PROJECT_DIR}` ${CLAUDE_PLUGIN_ROOT}",
                          frontmatter=SkillFrontmatter(), description="", argument_hint="", skill_dir=None)
    r = render_invocable(inv, "", thread_id="t", effort="", project_dir=tmp_path / "p`q", trusted=True)
    assert r.commands == (f"ls {shlex.quote(root.as_posix())} {shlex.quote((tmp_path / 'p`q').as_posix())}",)
    assert r.text == f"{shell_marker(0)} {root.as_posix()}"  # plain text keeps the raw path
    assert shlex.split(r.commands[0]) == ["ls", root.as_posix(), (tmp_path / "p`q").as_posix()]


def test_quoted_placeholder_in_block_is_rejected(tmp_path):
    evil = 'x" ; touch pwn ; "'
    r = _render("!`grep \"$ARGUMENTS\" f '$0' $1`", tmp_path, evil)
    assert r.commands == ("grep \"$ARGUMENTS\" f '$0' ''",)  # no argument text reaches the quoted positions
    assert r.notes == ("$ARGUMENTS inside quotes in a shell block was not substituted; use it unquoted",
                       "$0 inside quotes in a shell block was not substituted; use it unquoted")
    bare = _render("!`grep $ARGUMENTS f`", tmp_path, evil)
    assert bare.notes == () and shlex.split(bare.commands[0]) == ["grep", evil, "f"]


def test_placeholder_anywhere_inside_open_quotes_is_rejected(tmp_path):
    evil = 'x"; touch /tmp/pwned; echo "'
    for body in ('!`echo "Branch: $ARGUMENTS"`', '!`echo "x $0 y"`', "!`echo 'a $ARGUMENTS b'`",
                 '!`echo "a\\" $ARGUMENTS"`', '!`echo "${CLAUDE_SESSION_ID}-$ARGUMENTS[0]"`'):
        r = _render(body, tmp_path, evil)
        assert "pwned" not in r.commands[0] and r.notes, body
    # an escaped quote does not open one, so the bare placeholder after it still substitutes
    ok = _render('!`echo \\" $ARGUMENTS`', tmp_path, evil)
    assert ok.notes == () and "pwned" in ok.commands[0]
    # powershell: a backslash does not escape a quote
    ps = _render('!`echo \\"$ARGUMENTS`', tmp_path, evil, shell="powershell")
    assert ps.notes and "pwned" not in ps.commands[0]


def test_fill_does_not_expand_markers_inside_outputs(tmp_path):
    r = _render("!`a` | !`b`", tmp_path)
    assert fill_shell_outputs(r, [shell_marker(1), "B"]) == f"{shell_marker(1)} | B"
