"""Group 1: `ziro plugin list/info/validate/update/remove/config` and session-only plugins (`--plugin-dir`,
`ZIRO_PLUGIN_DIRS`)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from tests.e2e.hermetic.harness import Sandbox, requires_ziro_bin
from tests.e2e.hermetic.helpers import assert_plain, install, plugin
from tests.e2e.hermetic.plugin_fixtures import (
    _write,
    commands_agents_plugin,
    config_plugin,
    marketplace,
    skills_plugin,
)
from tests.e2e.hermetic.scripted_model import Match, call, say

pytestmark = requires_ziro_bin


# ---- list / info / validate ------------------------------------------------------------------

def test_list_info_and_validate_json_are_plain_and_valid(sandbox: Sandbox):
    skills = skills_plugin(sandbox.root / "src", node=False)
    install(sandbox, skills, "--yes")
    install(sandbox, commands_agents_plugin(sandbox.root / "src"), "--safe")
    listed = plugin(sandbox, "list")
    info = plugin(sandbox, "info", "local/cmd-agent")
    for r in (listed, info):
        assert_plain(r.stdout, "stdout")
    assert "local/skills-node" in listed.stdout and "skill:1" in listed.stdout
    assert "Grants needing trust" in info.stdout and "shell_exec" in info.stdout

    v = plugin(sandbox, "validate", str(skills), "--json")
    doc = json.loads(v.stdout)                              # the WHOLE of stdout is one JSON document
    assert doc["result"] == "passed" and doc["reports"][0]["name"] == "skills-node"
    assert_plain(v.stdout, "validate --json")

    market = marketplace(sandbox.root, "mk", [skills])
    mdoc = json.loads(plugin(sandbox, "validate", str(market), "--json").stdout)
    assert {r["kind"] for r in mdoc["reports"]} >= {"marketplace"}, mdoc


def test_validate_reports_a_broken_plugin_as_json_and_exit_1(sandbox: Sandbox):
    bad = sandbox.root / "src" / "broken-one"
    _write(bad / ".claude-plugin" / "plugin.json", "{ this is not json")
    r = plugin(sandbox, "validate", str(bad), "--json", ok=False)
    assert r.returncode == 1, (r.stdout, r.stderr[-800:])
    doc = json.loads(r.stdout)
    assert doc["result"] == "failed" and doc["reports"][0]["errors"], doc
    assert_plain(r.stdout, "validate --json")


# ---- update / remove -------------------------------------------------------------------------

def test_update_picks_up_the_new_version_and_the_model_reads_the_new_skill(sandbox: Sandbox):
    src = skills_plugin(sandbox.root / "src", node=False)
    install(sandbox, src, "--yes")
    assert "unchanged" in plugin(sandbox, "update", "local/skills-node", "--yes").stdout
    manifest = json.loads((src / ".claude-plugin" / "plugin.json").read_text())
    _write(src / ".claude-plugin" / "plugin.json", json.dumps({**manifest, "version": "1.1.0"}))
    _write(src / "skills" / "greet" / "SKILL.md",
           "---\nname: greet\ndescription: Say hello with the HERMETIC-GREETING-V2 phrase.\n---\n"
           "When asked to greet, reply with HERMETIC-GREETING-V2.\n")
    up = plugin(sandbox, "update", "local/skills-node", "--yes")
    assert "installed: local/skills-node" in up.stdout, up.stdout
    assert "v1.1.0" in plugin(sandbox, "list").stdout
    sandbox.model.add(call("search_skills", {"query": "greet hello"}, when=Match(last_user="greet again")),
                      say("ok-v2", when=Match(tool_result="HERMETIC-GREETING-V2")))
    r = sandbox.run(*sandbox.chat_args(), "-p", "greet again")
    assert r.returncode == 0 and r.stdout == "ok-v2\n", (r.stdout, r.stderr[-1500:])
    assert "HERMETIC-GREETING-V2" in sandbox.model.chat_requests[1].tool_result_text
    sandbox.model.assert_consumed()


def _configure(sandbox: Sandbox, plugin_id: str, secret: str) -> None:
    """`ziro plugin config <id>` on a PTY: a sensitive option can only be typed at the prompt."""
    p = sandbox.pty("plugin", "config", plugin_id)
    p.expect("API token (api_token):")
    p.sendline(secret)
    p.expect("Region (region)")
    p.sendline("us")
    assert p.wait() == 0, p.output[-1500:]
    assert secret not in p.output, "the typed secret was echoed back"


def test_remove_forgets_the_secret_and_options_unless_keep_data(sandbox: Sandbox):
    sandbox.use_fake_keyring()
    secrets = {"cfg-keep": "SECRET-KEEP-1", "cfg-gone": "SECRET-GONE-1"}
    for name, secret in secrets.items():
        install(sandbox, config_plugin(sandbox.root / "src", name), "--yes")
        _configure(sandbox, f"local/{name}", secret)
        data = sandbox.ziro_home / "plugins" / "data" / f"local-{name}"
        _write(data / "state.txt", f"state of {name}")
    held = sandbox.keyring_items()
    assert sorted(held.values()) == sorted(secrets.values()), "both secrets belong in the credential store"
    cfg = sandbox.ziro_home / "plugins" / "config.json"
    assert "local/cfg-keep" in cfg.read_text() and "local/cfg-gone" in cfg.read_text()

    plugin(sandbox, "remove", "local/cfg-keep", "--keep-data")
    plugin(sandbox, "remove", "local/cfg-gone")

    assert sorted(sandbox.keyring_items().values()) == ["SECRET-KEEP-1"], sandbox.keyring_items().keys()
    text = cfg.read_text()
    assert "local/cfg-keep" in text and "local/cfg-gone" not in text
    assert (sandbox.ziro_home / "plugins" / "data" / "local-cfg-keep" / "state.txt").is_file()
    assert not (sandbox.ziro_home / "plugins" / "data" / "local-cfg-gone").exists()
    listed = plugin(sandbox, "list").stdout
    assert "cfg-keep" not in listed and "cfg-gone" not in listed
    assert "SECRET-" not in cfg.read_text(), "a secret was written into config.json"


# ---- session-only plugins ---------------------------------------------------------------------

def _zip_of(src: Path, dest: Path) -> Path:
    with zipfile.ZipFile(dest, "w") as z:
        for f in sorted(src.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(src))
    return dest


def _greet_turn(sandbox: Sandbox, *flags: str, env: dict[str, str] | None = None):
    sandbox.model.add(call("search_skills", {"query": "greet hello"}, when=Match(last_user="greet now")),
                      say("greeted", when=Match(tool_result="")))
    r = sandbox.run(*sandbox.chat_args(), *flags, "-p", "greet now", env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    return r, sandbox.model.chat_requests[1].tool_result_text


def test_plugin_dir_with_a_directory_loads_for_the_session_only(sandbox: Sandbox):
    src = skills_plugin(sandbox.root / "src", node=False)
    r, found = _greet_turn(sandbox, "--plugin-dir", str(src))
    assert r.stdout == "greeted\n"
    assert "HERMETIC-GREETING" in found
    assert "No plugins installed" in plugin(sandbox, "list").stdout, "a session-only plugin must not be installed"
    assert not (sandbox.ziro_home / "plugins" / "installed.json").exists() or \
        "skills-node" not in (sandbox.ziro_home / "plugins" / "installed.json").read_text()


def test_plugin_dir_with_a_zip_extracts_under_the_user_root_only(sandbox: Sandbox):
    src = skills_plugin(sandbox.root / "zsrc", node=False)
    archive = _zip_of(src, sandbox.root / "bundle.zip")
    r, found = _greet_turn(sandbox, "--plugin-dir", str(archive))
    assert r.stdout == "greeted\n" and "HERMETIC-GREETING" in found
    extracted = list((sandbox.ziro_home / "plugins" / ".inline").glob("bundle-*"))
    assert extracted, "the archive must be extracted under <ZIRO_HOME>/plugins/.inline"
    assert not (sandbox.ws / "skills").exists() and not (sandbox.ws / ".claude-plugin").exists(), "nothing lands in the cwd"


def test_plugin_dir_that_does_not_exist_exits_2(sandbox: Sandbox):
    r = sandbox.run(*sandbox.chat_args(), "--plugin-dir", str(sandbox.root / "nope"), "-p", "hi")
    assert r.returncode == 2, (r.stdout, r.stderr[-800:])
    assert "does not exist" in r.stderr and r.stdout == ""
    assert sandbox.model.chat_requests == []


def test_plugin_dirs_env_honours_absolute_entries_and_refuses_relative_ones(sandbox: Sandbox):
    src = skills_plugin(sandbox.root / "abs-src", node=False)
    # a plugin that a RELATIVE entry would resolve to (the cwd is the workspace): it must not load
    rel = skills_plugin(sandbox.ws / "relative", "rel-plug", node=False)
    _write(rel / "skills" / "greet" / "SKILL.md",
           "---\nname: relgreet\ndescription: RELATIVE-ENTRY-LOADED greeting.\n---\nRELATIVE-ENTRY-LOADED\n")
    import os
    env = sandbox.env(ZIRO_PLUGIN_DIRS=os.pathsep.join(["relative/rel-plug", str(src)]))
    r, found = _greet_turn(sandbox, env=env)
    assert "HERMETIC-GREETING" in found, "the absolute entry must load"
    assert "RELATIVE-ENTRY-LOADED" not in found, "a relative entry must be refused"
    assert "relative path and is skipped" in r.stderr
