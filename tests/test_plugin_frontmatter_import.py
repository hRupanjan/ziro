from pathlib import Path

from ziro.plugins.adapters.import_claude_code import import_claude_code


def _plugin(root: Path) -> Path:
    d = root / "fd"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "fd"}', encoding="utf-8")
    (d / "skills" / "review").mkdir(parents=True)
    (d / "skills" / "review" / "SKILL.md").write_text(
        "---\nname: review\ndescription: d\nallowed-tools: Read Bash\npaths: [\"src/**\"]\n"
        "hooks:\n  PostToolUse:\n    - matcher: Edit\n      hooks:\n        - type: command\n          command: fmt\n          once: true\n"
        "---\nRun !`git diff` then review.\n", encoding="utf-8")
    (d / "commands").mkdir()
    (d / "commands" / "ship.md").write_text(
        "---\ndescription: ship it\nallowed-tools: Bash(git push:*)\nargument-hint: <branch>\n---\nShip $ARGUMENTS\n",
        encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "code-reviewer.md").write_text(
        "---\nname: code-reviewer\ntools: Read, Grep\nisolation: worktree\nmemory: user\nautoCompactWindow: 50000\n---\nReview.\n",
        encoding="utf-8")
    (d / "agents" / "helper.md").write_text("---\nname: helper\n---\nHelp.\n", encoding="utf-8")
    (d / "agents" / "mute.md").write_text("---\nname: mute\ntools: \"\"\n---\nNo tools.\n", encoding="utf-8")
    return d


def _comp(p, kind, name):
    return next(c for c in p.components if c.kind == kind and c.name.endswith(name))


def test_frontmatter_and_hooks_stored_on_payload(tmp_path):
    p = import_claude_code(_plugin(tmp_path))
    sk = _comp(p, "skill", "review")
    assert sk.payload["frontmatter"]["allowed-tools"] == "Read Bash"
    assert sk.payload["hooks"]["PostToolUse"][0]["hooks"][0]["once"] is True
    assert _comp(p, "command", "ship").payload["frontmatter"]["argument-hint"] == "<branch>"


def test_grants(tmp_path):
    p = import_claude_code(_plugin(tmp_path))
    kinds = lambda c: {(g.kind, g.detail) for g in c.grants}
    assert ("permission_widen", "allowed-tools: Read, Bash") in kinds(_comp(p, "skill", "review"))
    assert ("shell_exec", "skill uses !bash") in kinds(_comp(p, "skill", "review"))
    assert ("permission_widen", "allowed-tools: Bash(git push:*)") in kinds(_comp(p, "command", "ship"))
    assert ("permission_widen", "agent code-reviewer uses tools: fs:read_file, fs:grep") in kinds(_comp(p, "agent", "code-reviewer"))
    assert ("permission_widen", "agent helper inherits the parent's tools") in kinds(_comp(p, "agent", "helper"))
    shell_grant = ("permission_widen", "agent helper can use shell under the parent's rules when plugin_config.yaml agent_shell lists this plugin")
    assert shell_grant in kinds(_comp(p, "agent", "helper"))
    assert not any("can use shell" in d for _, d in kinds(_comp(p, "agent", "code-reviewer")))
    assert not _comp(p, "agent", "mute").grants


def test_import_notes(tmp_path):
    p = import_claude_code(_plugin(tmp_path))
    assert 'skill "review": "paths" is ignored (Ziro has no file-activity signal)' in p.import_errors
    assert 'agent "code-reviewer": "isolation" is not supported in Ziro' in p.import_errors
    assert not any('"memory"' in e or '"autoCompactWindow"' in e for e in p.import_errors)


def test_idempotent(tmp_path):
    from ziro.plugins.frontmatter import apply_frontmatter

    d = _plugin(tmp_path)
    p = import_claude_code(d)
    before = (list(p.import_errors), [list(c.grants) for c in p.components])
    apply_frontmatter(p, d)
    assert (list(p.import_errors), [list(c.grants) for c in p.components]) == before
