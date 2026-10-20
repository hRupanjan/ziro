"""PR 5 Task 8: the marketplace-root ``skills`` rule (K10), the Node dependencies
note (D60/D93) and the entry precedence checks for Ziro installs.

Offline: no network, no npm, no real ``~/.claude``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


def _skill(root: Path, name: str) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\nb\n", encoding="utf-8")
    return d


# --- the entry hooks are inline only (D62) ---------------------------------


def test_entry_hooks_must_be_inline(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "p")
    for hooks in ("./hooks/extra.json", ["./a.json"]):
        p = import_claude_code(d, entry={"name": "p", "source": "./p", "hooks": hooks})
        assert "hooks not yet supported in a marketplace entry" in p.import_errors
        assert not [c for c in p.components if c.kind == "hook"]


def test_inline_entry_hooks_load(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "p")
    hooks = {"Stop": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}
    p = import_claude_code(d, entry={"name": "p", "source": "./p", "hooks": hooks})
    assert [c.payload.get("cc_event") for c in p.components if c.kind == "hook"] == ["Stop"]


# --- the marketplace-root skills rule (K10) --------------------------------


def test_marketplace_root_skills_list_loads_only_those(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    _skill(root / "scientific-skills", "adaptyv")
    _skill(root / "scientific-skills", "aeon")
    _skill(root / "skills", "decoy")
    entry = {"name": "scientific-skills", "source": "./", "strict": False,
             "skills": ["./scientific-skills/adaptyv", "./scientific-skills/aeon"]}
    p = import_claude_code(root, entry=entry)
    assert sorted(c.name for c in p.components if c.kind == "skill") == ["adaptyv", "aeon"]


def test_non_root_entry_keeps_default_skills(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "p", manifest=False)
    _skill(d / "extra", "x")
    p = import_claude_code(d, entry={"name": "p", "source": "./p", "skills": ["./extra/x"]})
    assert {"s1", "x"} <= {c.name for c in p.components if c.kind == "skill"}


def test_root_entry_without_a_skills_list_keeps_the_default_skills(plugin_env):
    """The rule needs a ``skills`` list: a root entry without one loads the default folder."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    _skill(root / "skills", "decoy")
    p = import_claude_code(root, entry={"name": "scientific-skills", "source": "./"})
    assert [c.name for c in p.components if c.kind == "skill"] == ["decoy"]


def test_root_entry_drops_the_default_skills_only(plugin_env):
    """The rule drops the default-folder skills, never a declared one."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    _skill(root / "scientific-skills", "adaptyv")
    _skill(root / "skills", "decoy")
    entry = {"name": "scientific-skills", "source": "./", "skills": ["./scientific-skills/adaptyv"]}
    p = import_claude_code(root, entry=entry)
    kinds = {c.name: c.payload.get("origin") for c in p.components if c.kind == "skill"}
    assert kinds == {"adaptyv": "manifest-path"}


def test_root_rule_never_raises_on_a_hostile_entry(plugin_env):
    """A hostile entry is a note, never an exception."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    _skill(root / "skills", "decoy")
    for entry in (
        {"name": "x", "source": "./", "skills": "not-a-list"},
        {"name": "x", "source": "./", "skills": [None, 3, {"a": 1}]},
        {"name": "x", "source": "./", "skills": ["./nope"]},
        {"name": "x", "source": "./", "skills": ["../../escape"]},
    ):
        p = import_claude_code(root, entry=entry)
        assert p.id


def test_root_entry_skill_symlinked_out_is_skipped_with_a_note(plugin_env):
    """A declared skill that points out of the marketplace root is skipped with a note (PR 1's containment)."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    outside = plugin_env / "outside"
    _skill(outside, "evil")
    root = plugin_env / "sci"
    (root / "skills").mkdir(parents=True)
    try:
        os.symlink(outside / "evil", root / "skills" / "evil")
    except (OSError, NotImplementedError):  # pragma: no cover - a platform without symlinks
        return
    p = import_claude_code(root, entry={"name": "scientific-skills", "source": "./", "skills": ["./skills/evil"]})
    assert not [c for c in p.components if c.kind == "skill"]
    assert any("escapes plugin directory" in e for e in p.import_errors)


def test_root_entry_default_folder_skill_symlinked_out_is_skipped(plugin_env):
    """The default folder of the marketplace root is contained too (no skills list here)."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    outside = plugin_env / "outside"
    _skill(outside, "evil")
    root = plugin_env / "sci"
    (root / "skills").mkdir(parents=True)
    try:
        os.symlink(outside / "evil", root / "skills" / "evil")
    except (OSError, NotImplementedError):  # pragma: no cover - a platform without symlinks
        return
    p = import_claude_code(root, entry={"name": "scientific-skills", "source": "./"})
    assert not [c for c in p.components if c.kind == "skill"]
    assert any("escapes plugin directory" in e for e in p.import_errors)


def test_root_entry_declared_skill_outside_the_root_is_refused(plugin_env):
    """A declared skill path that leaves the marketplace root is refused with a note."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    root.mkdir(parents=True)
    p = import_claude_code(root, entry={"name": "scientific-skills", "source": "./",
                                        "skills": ["./../outside/evil"]})
    assert not [c for c in p.components if c.kind == "skill"]
    assert any("escapes plugin directory" in e for e in p.import_errors)


# --- every spelling of the marketplace root IS the root (K10) ----------------


@pytest.mark.parametrize("source", [
    "", ".", "./", "local", "./.", {"source": "local", "path": "."},
])
def test_every_root_spelling_loads_only_the_declared_skills(plugin_env, source):
    """The rule resolves the source like the marketplace parser does.

    Every spelling of the marketplace root is the root, so none of them can
    smuggle the root's default ``skills/`` folder past the declared list."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    _skill(root / "scientific-skills", "adaptyv")
    _skill(root / "skills", "decoy")
    entry = {"name": "scientific-skills", "source": source,
             "skills": ["./scientific-skills/adaptyv"]}
    p = import_claude_code(root, entry=entry)
    assert [c.name for c in p.components if c.kind == "skill"] == ["adaptyv"]


def test_a_source_that_is_not_the_root_keeps_the_default_skills(plugin_env):
    """Only the root itself is the root: a plugin inside the marketplace is not."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    _skill(root / "skills", "decoy")
    _skill(root / "pack", "x")
    entry = {"name": "scientific-skills", "source": "./pack", "skills": ["./pack/x"]}
    p = import_claude_code(root, entry=entry)
    assert "decoy" in [c.name for c in p.components if c.kind == "skill"]


def test_a_root_spelling_end_to_end_through_a_marketplace(plugin_env):
    """The whole path: a marketplace entry that spells the root another way.

    The consent manifest counts the skills the plugin really loads, so the user
    sees that the default folder did not sneak in."""
    from ziro.plugins import installer, marketplace
    m = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "sci", "source": "local", "skills": ["./scientific-skills/adaptyv"]}])
    _skill(m / "scientific-skills", "adaptyv")
    _skill(m / "skills", "decoy")
    marketplace.add_marketplace("acme", str(m))
    res = installer.install_from_arg("sci@acme", consent=lambda _m: "install")
    assert res.status == "installed"
    assert res.manifest is not None and res.manifest.component_counts == {"skill": 1}


def test_the_marketplace_stores_the_canonical_root_source(plugin_env):
    """The entry that is stored names the root in ONE spelling."""
    from ziro.plugins import marketplace
    m = marketplace_dir(plugin_env / "m", "acme", [{"name": "sci", "source": "local"}])
    marketplace.add_marketplace("acme", str(m))
    listing, _ = marketplace.find_listing("acme", "sci")
    assert listing is not None and listing.entry["source"] == "./"


# --- a declared skill is never dropped (K10) --------------------------------


def test_a_declared_skill_inside_the_default_folder_survives(plugin_env):
    """The default folder is not scanned, so the declared skill inside it wins."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    _skill(root / "skills", "declared")
    entry = {"name": "scientific-skills", "source": "./", "skills": ["./skills/declared"]}
    p = import_claude_code(root, entry=entry)
    skills = [c for c in p.components if c.kind == "skill"]
    assert [c.name for c in skills] == ["declared"]
    assert skills[0].payload.get("origin") == "manifest-path"


def test_a_declared_skill_wins_over_a_default_skill_of_the_same_id(plugin_env):
    """The declared skill is the one that loads, not the default folder's copy."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    _skill(root / "skills", "adaptyv")
    _skill(root / "scientific-skills", "adaptyv")
    entry = {"name": "scientific-skills", "source": "./", "skills": ["./scientific-skills/adaptyv"]}
    p = import_claude_code(root, entry=entry)
    skills = [c for c in p.components if c.kind == "skill"]
    assert [c.name for c in skills] == ["adaptyv"]
    assert skills[0].payload.get("origin") == "manifest-path"


def test_the_root_rule_says_the_default_folder_was_ignored(plugin_env):
    """The user can see why the root's default skills folder did not load."""
    from ziro.plugins import discovery
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.notes import ROOT_SKILLS_NOTE
    root = plugin_env / "sci"
    _skill(root / "scientific-skills", "adaptyv")
    _skill(root / "skills", "decoy")
    entry = {"name": "scientific-skills", "source": "./", "skills": ["./scientific-skills/adaptyv"]}
    p = import_claude_code(root, entry=entry)
    assert ROOT_SKILLS_NOTE in p.import_errors
    assert discovery._loaded(p)  # an informational note never switches a plugin off


def test_an_empty_skills_list_fails_closed_with_a_note(plugin_env):
    """An entry that lists no skill loads none, and says so."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.notes import NO_SKILLS_NOTE
    root = plugin_env / "sci"
    _skill(root / "skills", "decoy")
    p = import_claude_code(root, entry={"name": "scientific-skills", "source": "./", "skills": []})
    assert not [c for c in p.components if c.kind == "skill"]
    assert NO_SKILLS_NOTE in p.import_errors


# --- the entry precedence (K3, D60) ----------------------------------------


def test_precedence_entry_display_and_default_manifest_version(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "p", version="1.0.0")
    p = import_claude_code(d, entry={"name": "p", "source": "./p", "displayName": "Pretty",
                                      "defaultEnabled": False, "version": "9"})
    assert (p.display_name, p.default_enabled, p.version) == ("Pretty", False, "1.0.0")
    d2 = plugin_tree(plugin_env / "b", "q", version=None)
    assert import_claude_code(d2, entry={"name": "q", "source": "./q", "version": "0.4"}).version == "0.4"


def test_precedence_a_marketplace_copy_never_overrides_a_native_skill(plugin_env):
    """A marketplace-root plugin's skill never shadows the user's own skill of the same id."""
    from ziro.plugins import discovery, installer
    from ziro.sources.defaults import ZiroDefaults

    native = Path(os.environ["ZIRO_HOME"]) / "skills" / "shared"
    native.mkdir(parents=True)
    (native / "SKILL.md").write_text("---\nname: shared\ndescription: mine\n---\nnative\n", encoding="utf-8")

    market = plugin_env / "m" / "acme"
    (market / ".claude-plugin").mkdir(parents=True)
    (market / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
        {"name": "acme", "plugins": [{"name": "sci", "source": "./", "skills": ["./pack/shared"]}]}),
        encoding="utf-8")
    _skill(market / "pack", "shared")
    from ziro.plugins import marketplace

    marketplace.add_marketplace("acme", str(market))
    res = installer.install_from_arg("sci@acme", consent=lambda m: "install")
    assert res.status == "installed"
    discovery.reload_registry(claude_code_dir=plugin_env / "nocc")
    # the marketplace copy IS discovered (the test is not vacuous): it just never wins
    assert discovery.plugin_skill_owners().get("shared") == "acme/sci"
    assert ZiroDefaults(plugins=True)._skill_dir("shared") == native


# --- the Node dependencies note (D60, D93) ---------------------------------


def test_node_dependencies_note(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "n")
    (d / "package.json").write_text("{}")
    (d / "package-lock.json").write_text("{}")
    assert "dependencies not installed" in import_claude_code(d).import_errors
    (d / "node_modules").mkdir()
    assert "dependencies not installed" not in import_claude_code(d).import_errors
    d2 = plugin_tree(plugin_env / "x", "nolock")
    (d2 / "package.json").write_text("{}")
    assert "dependencies not installed" not in import_claude_code(d2).import_errors
    d3 = plugin_tree(plugin_env / "cc", "ccplug")
    (d3 / "package.json").write_text("{}")
    (d3 / "yarn.lock").write_text("")
    assert "dependencies not installed" not in import_claude_code(d3, origin="claude-code").import_errors


def test_node_note_counts_every_lockfile(plugin_env):
    """Any lockfile makes the plugin a Node plugin (D60's list)."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    for lock in ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
                 "bun.lock", "bun.lockb"):
        d = plugin_tree(plugin_env / "locks", lock.replace(".", "-"))
        (d / "package.json").write_text("{}")
        (d / lock).write_text("{}")
        assert "dependencies not installed" in import_claude_code(d).import_errors, lock


def test_node_note_never_creates_the_data_dir(plugin_env):
    """The note is a read: it must not create the plugin data dir."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "n")
    (d / "package.json").write_text("{}")
    (d / "package-lock.json").write_text("{}")
    import_claude_code(d)
    assert not (Path(os.environ["ZIRO_HOME"]) / "plugins" / "data").exists()


def test_node_note_is_silent_when_the_data_dir_holds_the_packages(plugin_env):
    """The packages may live in the plugin data dir (D60)."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.vars import sanitize_plugin_id
    d = plugin_tree(plugin_env, "n")
    (d / "package.json").write_text("{}")
    (d / "package-lock.json").write_text("{}")
    p = import_claude_code(d)
    data = Path(os.environ["ZIRO_HOME"]) / "plugins" / "data" / sanitize_plugin_id(p.id)
    (data / "node_modules").mkdir(parents=True)
    assert "dependencies not installed" not in import_claude_code(d).import_errors


def test_node_note_never_raises(plugin_env):
    """A hostile tree (a symlinked package.json) is a note, never an exception."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "n")
    outside = plugin_env / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    try:
        os.symlink(outside, d / "package.json")
    except (OSError, NotImplementedError):  # pragma: no cover - a platform without symlinks
        return
    p = import_claude_code(d)
    assert p.id


def test_node_note_uses_the_installed_ledger_id(plugin_env):
    """The data dir is keyed by the id the plugin is installed under.

    The runtime hands ``${CLAUDE_PLUGIN_DATA}`` to the plugin under its ledger
    id, so the note must look there and not under the import-time id."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.vars import sanitize_plugin_id
    d = plugin_tree(plugin_env, "n")
    (d / "package.json").write_text("{}")
    (d / "package-lock.json").write_text("{}")
    data = Path(os.environ["ZIRO_HOME"]) / "plugins" / "data" / sanitize_plugin_id("acme/sci")
    (data / "node_modules").mkdir(parents=True)
    p = import_claude_code(d, plugin_id="acme/sci")
    assert "dependencies not installed" not in p.import_errors
    # the import-time id is a different dir: the packages are not there
    assert "dependencies not installed" in import_claude_code(d).import_errors


def test_node_note_does_not_switch_a_component_less_plugin_off(plugin_env):
    """A plugin whose tree holds only a package.json still loads.

    The note is informational: it must not make discovery treat the plugin as
    one that loaded nothing (and switch it off)."""
    from ziro.plugins import discovery
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_env / "n"
    d.mkdir()
    (d / "package.json").write_text("{}")
    (d / "package-lock.json").write_text("{}")
    p = import_claude_code(d)
    assert "dependencies not installed" in p.import_errors
    assert not p.components
    assert discovery._loaded(p)
