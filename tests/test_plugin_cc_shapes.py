# tests/test_plugin_cc_shapes.py
"""Discovery over a tmp Claude Code install whose plugins copy the shapes of real ones."""
import json
from pathlib import Path

import pytest


def _write(root: Path, files: dict[str, object]) -> None:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")


LSP = {"pyright": {"command": "pyright-langserver", "args": ["--stdio"], "extensionToLanguage": {".py": "python"}}}
SKILL = "---\nname: {n}\ndescription: d\n---\nbody\n"

PLUGINS: dict[str, tuple[str, dict[str, object]]] = {
    "scientific-skills@claude-scientific-skills": ("plugins/sci", {
        ".claude-plugin/marketplace.json": {"name": "claude-scientific-skills", "plugins": []},
        "scientific-skills/adaptyv/SKILL.md": SKILL.format(n="adaptyv"),
        "scientific-skills/aeon/SKILL.md": SKILL.format(n="aeon"),
        "scientific-skills/undeclared/SKILL.md": SKILL.format(n="undeclared")}),
    "dotnet@dotnet-agent-skills": ("plugins/dotnet", {
        "plugin.json": {"name": "dotnet", "skills": "./nowhere"}, "skills/csharp/SKILL.md": SKILL.format(n="csharp")}),
    "mattpocock-skills@claude-plugins-official": ("plugins/matt", {
        ".claude-plugin/plugin.json": {"name": "mattpocock-skills", "author": {"name": "Matt", "url": "https://m"},
                                       "skills": ["./skills/engineering/tdd", "./skills/productivity/grill-me"]},
        "skills/engineering/tdd/SKILL.md": SKILL.format(n="tdd"), "skills/engineering/README.md": "x",
        "skills/productivity/grill-me/SKILL.md": SKILL.format(n="grill-me"),
        "skills/deprecated/old/SKILL.md": SKILL.format(n="old")}),
    "caveman@caveman": ("plugins/caveman", {
        ".claude-plugin/plugin.json": {"name": "caveman", "hooks": {
            "SessionStart": [{"hooks": [{"type": "command", "command": "node \"${CLAUDE_PLUGIN_ROOT}/hooks/a.js\"", "timeout": 5}]}],
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "node b.js"}]}]}},
        "skills/caveman/SKILL.md": SKILL.format(n="caveman")}),
    "ponytail@ponytail": ("plugins/ponytail", {
        ".claude-plugin/plugin.json": {"name": "ponytail", "hooks": "./hooks/claude-codex-hooks.json"},
        "hooks/claude-codex-hooks.json": {"hooks": {"SessionStart": [{"matcher": "startup|resume|clear|compact",
                                                                       "hooks": [{"type": "command", "command": "node p.js"}]}]}}}),
    "playwright@claude-plugins-official": ("plugins/playwright", {
        ".claude-plugin/plugin.json": {"name": "playwright"},
        ".mcp.json": {"playwright": {"command": "npx", "args": ["@playwright/mcp@latest"]}}}),
    "telegram@claude-plugins-official": ("plugins/telegram", {
        ".claude-plugin/plugin.json": {"name": "telegram"},
        ".mcp.json": {"mcpServers": {"telegram": {"command": "bun", "args": ["run", "--cwd", "${CLAUDE_PLUGIN_ROOT}", "start"]}}}}),
    "desktop-commander@claude-plugins-official": ("plugins/dc", {
        ".claude-plugin/plugin.json": {"name": "desktop-commander", "displayName": "Desktop Commander", "skills": "./skills/",
                                       "mcpServers": {"desktop-commander": {"command": "npx", "args": ["-y", "dc@latest"]}}},
        "skills/a/SKILL.md": SKILL.format(n="a"), "skills/b/SKILL.md": SKILL.format(n="b")}),
    "pyright-lsp@claude-plugins-official": ("plugins/pyright", {
        ".claude-plugin/plugin.json": {"name": "pyright-lsp", "strict": False, "source": "./plugins/pyright-lsp",
                                       "category": "development", "lspServers": LSP}}),
    "open-code-review@open-code-review": ("plugins/ocr", {
        ".claude-plugin/plugin.json": {"name": "open-code-review", "commands": "./commands"},
        "commands/review.md": "R", "commands/delegate-review.md": "D"}),
}

MARKETS = {
    "claude-scientific-skills": [{"name": "scientific-skills", "strict": False, "source": "./",
                                  "skills": ["./scientific-skills/adaptyv", "./scientific-skills/aeon"]}],
    "claude-plugins-official": [{"name": "pyright-lsp", "strict": False, "source": "./plugins/pyright-lsp", "lspServers": LSP},
                                {"name": "desktop-commander", "source": "./plugins/dc"}],
}


@pytest.fixture()
def plugins(tmp_path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    installed: dict[str, list[dict[str, str]]] = {}
    for key, (rel, files) in PLUGINS.items():
        _write(cc / rel, files)
        installed[key] = [{"scope": "user", "installPath": str(cc / rel)}]
    _write(cc, {"installed_plugins.json": {"version": 2, "plugins": installed}})
    for market, entries in MARKETS.items():
        _write(cc, {f"marketplaces/{market}/.claude-plugin/marketplace.json": {"name": market, "plugins": entries}})
    found = discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={}, skills_dirs=[])
    return {p.id: p for p in found}


def _ids(p, kind="skill"):
    return sorted(c.payload["skill_id"] if kind == "skill" else c.name for c in p.components if c.kind == kind)


def test_every_shape_discovered(plugins):
    assert len(plugins) == len(PLUGINS)
    assert all(n.isascii() for p in plugins.values() for n in p.import_errors)


def test_scientific_skills_from_entry(plugins):
    p = plugins["claude-scientific-skills/scientific-skills"]
    assert _ids(p) == ["adaptyv", "aeon"] and p.import_errors == []


def test_dotnet_root_plugin_json(plugins):
    p = plugins["dotnet-agent-skills/dotnet"]
    assert _ids(p) == ["csharp"]
    assert p.import_errors == ["plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json"]


def test_mattpocock_single_dirs_and_author(plugins):
    p = plugins["claude-plugins-official/mattpocock-skills"]
    assert _ids(p) == ["grill-me", "tdd"] and (p.author, p.author_url) == ("Matt", "https://m")


def test_hook_shapes(plugins):
    hooks = [c.payload["cc_event"] for c in plugins["caveman/caveman"].components if c.kind == "hook"]
    assert sorted(hooks) == ["SessionStart", "UserPromptSubmit"]
    (h,) = [c for c in plugins["ponytail/ponytail"].components if c.kind == "hook"]
    assert h.payload["matcher"] == "startup|resume|clear|compact" and h.payload["origin"] == "hooks/claude-codex-hooks.json"


def test_mcp_shapes(plugins):
    from ziro.plugins import discovery

    assert _ids(plugins["claude-plugins-official/playwright"], "mcp_server") == ["playwright"]
    tg = plugins["claude-plugins-official/telegram"]
    (comp,) = [c for c in tg.components if c.kind == "mcp_server"]
    root = Path(tg.source.locator)
    server = discovery._cc_mcp_to_server(comp.payload["config"], name=comp.name, plugin_root=root, plugin_id=tg.id)
    assert server["args"] == ["run", "--cwd", root.as_posix(), "start"]
    dc = plugins["claude-plugins-official/desktop-commander"]
    assert _ids(dc) == ["a", "b"] and _ids(dc, "mcp_server") == ["desktop-commander"]
    assert dc.display_name == "Desktop Commander"


def test_lsp_copy_is_not_a_conflict(plugins):
    p = plugins["claude-plugins-official/pyright-lsp"]
    assert _ids(p, "lsp_server") == ["pyright"] and p.import_errors == []


def test_manifest_commands_dir(plugins):
    p = plugins["open-code-review/open-code-review"]
    assert _ids(p, "command") == ["delegate-review", "review"] and p.import_errors == []
