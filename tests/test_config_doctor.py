"""run_doctor over real config layers built in tmp dirs."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from ziro.config_doctor import Issue, run_doctor
from ziro.config_doctor import effects as E


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]) -> Path:
    root = tmp_path / "proj"
    for rel, body in files.items():
        p = root / ".ziro" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body.encode("utf-8") if isinstance(body, str) else body)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    return root


def _mine(root: Path) -> list[Issue]:
    return [i for i in run_doctor().issues if Path(i.file).is_relative_to(root)]


def _by_path(issues: list[Issue]) -> dict[str, Issue]:
    return {i.path: i for i in issues}


def test_bundled_and_repo_config_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    report = run_doctor()
    assert report.issues == [], [(i.file, i.path, i.message) for i in report.issues]
    assert report.files_checked >= 14  # 9 bundled agents, the registry, 4 flavours


def test_agent_settings_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": (
        "meta:\n  name: [x]\n  retry:\n    max_attempts: 0\n"
        "shell:\n  enabeld: true\n  timeout_s: soon\n"
        "plugins:\n  enabeld: true\n"
        "modes:\n  enabled: [1]\n"
        "shel: {}\n"
    )})
    # plugins is a dangerous section, so the untrusted tmp project also warns; errors only here.
    got = _by_path([i for i in _mine(root) if i.severity == "error"])
    assert got["meta.name"].effect == E.DEFAULT_USED and got["meta.name"].line == 2
    # RetryConfig checks max_attempts in a model validator, so the error sits on retry.
    assert got["meta.retry"].effect == E.FAILS and "max_attempts" in got["meta.retry"].message
    assert (got["shell.enabeld"].message, got["shell.enabeld"].effect, got["shell.enabeld"].line) == ("unknown key", E.IGNORED, 6)
    assert got["shell.timeout_s"].effect == E.FAILS and "'soon'" in got["shell.timeout_s"].message
    assert got["plugins.enabeld"].effect == E.PLUGINS_OFF
    assert got["modes.enabled"].effect == E.MODES_OFF
    assert (got["shel"].message, got["shel"].effect) == ("unknown section", E.IGNORED)
    assert all(i.severity == "error" and i.layer == "project" for i in got.values())


def test_yaml_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "meta:\n  name: A\nshell: [x\n"})
    (i,) = _mine(root)
    assert i.message.startswith("YAML syntax error") and i.effect == E.AGENT_YAML and i.line is not None


def test_empty_file_is_fine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "# nothing yet\n"})
    assert _mine(root) == []


def test_unreadable_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": b"meta:\n  name: \xff\xfe\n"})  # type: ignore[dict-item]
    (i,) = _mine(root)
    assert i.message.startswith("cannot read")


def test_mcp_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": (
        "mcp:\n  servers:\n"
        "    bad:\n      transport: sse\n      url: u\n      auth: {type: oauth}\n"
        "    typo:\n      transport: sse\n      ulr: u\n"
        "    fine:\n      command: npx\n      timeout_s: ${T}\n"
    )})
    got = _by_path([i for i in _mine(root) if i.severity == "error"])
    assert got["mcp.servers.bad"].effect == E.SERVER_UNUSED
    assert got["mcp.servers.typo.ulr"].effect == E.IGNORED
    assert not any(p.startswith("mcp.servers.fine") for p in got)


def test_mcp_server_named_after_a_built_in_namespace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
        "mcp:\n  servers:\n    shell:\n      command: npx\n"})
    (i,) = [i for i in _mine(root) if i.severity == "error"]
    assert (i.path, i.effect) == ("mcp.servers.shell", E.SERVER_UNUSED) and "reserved" in i.message


def test_runtime_accepted_inputs_not_flagged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": (
        "tools:\n  denylist: web:web_fetch\n"
        "mcp:\n  servers:\n    s:\n      command: npx\n      timeout_s: ${T}\n"
    )})
    # A typeless guardrails backend is covered by the two tests further down.
    assert [i for i in _mine(root) if i.severity == "error"] == []


def test_split_file_and_shadowing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "shell:\n  enabled: true\n",
        "agents/a/shell_policy.yaml": "enabeld: true\n",
        "agents/b/websearch_policy.yaml": "enabled: [1]\n",
    })
    issues = _mine(root)
    split = [i for i in issues if i.file.endswith("shell_policy.yaml")]
    assert {(i.severity, i.path) for i in split} == {("error", "enabeld"), ("warning", "")}
    assert any(i.effect == E.SHADOWED for i in split)
    ws = [i for i in issues if i.file.endswith("websearch_policy.yaml")]
    assert {(i.path, i.effect) for i in ws} == {("enabled", E.UNTRUSTED), ("", E.UNTRUSTED)}


def test_layer_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"settings.yaml": (
        "resources:\n  subagents:\n    max_parallel: x\n"
        "security:\n  fs_deny_path: [a]\n"
        "skils: {}\n"
    )})
    got = _by_path(_mine(root))
    assert got["resources.subagents.max_parallel"].effect == E.RESOURCES_FAIL
    assert got["security.fs_deny_path"].effect == E.IGNORED
    assert got["skils"].message == "unknown section"


def test_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/registry.yaml": "default: nope\n"})
    assert [(i.severity, i.path, i.effect) for i in _mine(root)] == [
        ("warning", "default", E.UNTRUSTED), ("warning", "default", E.REGISTRY_FALLBACK)]
    root2 = _project(tmp_path / "two", monkeypatch, {"agents/registry.yaml": "default: 7\n"})
    errs = [i for i in _mine(root2) if i.severity == "error"]
    assert [(i.path, i.effect) for i in errs] == [("default", E.REGISTRY_DEFAULT)]


def test_flavour(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"flavours/f/flavour.yaml": (
        "nmae: f\nagents: [default, ghost]\n"
        "shared_policies:\n  shel_policy.yaml: {enabled: true}\n  shell_policy.yaml: {timeout_s: soon}\n"
    )})
    got = _by_path(_mine(root))
    assert got["nmae"].effect == E.IGNORED
    assert got["shared_policies.shel_policy.yaml"].effect == E.OVERLAY_IGNORED
    assert got["shared_policies.shell_policy.yaml.timeout_s"].effect == E.OVERLAY_VALUE
    assert (got["agents"].severity, got["agents"].effect) == ("warning", E.FLAVOUR_AGENT)


def test_untrusted_project_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "permissions:\n  default_action: allow\n",
        "agents/a/hooks.yaml": "hooks: []\n",
    })
    warn = [i for i in _mine(root) if i.severity == "warning"]
    assert {i.effect for i in warn} == {E.UNTRUSTED} and len(warn) == 2


@pytest.mark.parametrize("rel,prefix", [("agents/a/settings.yaml", "subagents."),
                                         ("agents/a/subagent_policy.yaml", "")])
def test_untrusted_subagent_keys_warn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                      rel: str, prefix: str) -> None:
    """#222: dropped keys say they are ignored, narrow-only keys say they only tighten."""
    from ziro.core import trust

    body = ("routing: {enabled: true}\nmodel_defaults: {}\nmax_depth: 3\nmax_spawns_per_thread: 99\n"
            "allowed_children: [tester]\ndenylist: []\nenabled: true\ntimeout_s: 10\ntranscript_max_chars: 10\n")
    if prefix:
        body = "subagents:\n" + "".join(f"  {line}\n" for line in body.splitlines())
    root = _project(tmp_path, monkeypatch, {rel: body})
    got = {p.removeprefix(prefix): i.effect for p, i in _by_path(_mine(root)).items() if i.severity == "warning"}
    narrow = dict.fromkeys(["max_depth", "max_spawns_per_thread", "allowed_children", "denylist", "enabled",
                            "timeout_s"], E.narrow_only(None))
    assert got == {"routing": E.UNTRUSTED, "model_defaults": E.UNTRUSTED,
                   "transcript_max_chars": E.UNTRUSTED, **narrow}
    trust.record_trust(root)
    assert not [i for i in _mine(root) if i.severity == "warning"]


def test_untrusted_subagent_files_and_resources_warn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#222: a child replacing a bundled one is ignored, a project-only child's
    model pins are ignored, and ``resources`` limits only tighten (#223)."""
    from ziro.core import trust

    root = _project(tmp_path, monkeypatch, {
        ".subagents/scout.agent.md": "---\nname: scout\n---\nbody\n",
        ".subagents/helper.agent.md": "---\nname: helper\nmodel: ${EXECUTION_MODEL}\nreasoning_effort: high\n---\nb\n",
        "settings.yaml": "resources:\n  subagents:\n    max_parallel: 9\n    max_background: 9\n"
                         "  jobs:\n    workers: 64\n  scratch:\n    ttl_days: 0\n",
    })
    got = {(Path(i.file).name, i.path): i.effect for i in _mine(root) if i.severity == "warning"}
    assert got == {
        ("scout.agent.md", ""): E.FILE_IGNORED,
        ("helper.agent.md", "model"): E.UNTRUSTED,
        ("helper.agent.md", "reasoning_effort"): E.UNTRUSTED,
        ("settings.yaml", "resources.subagents.max_parallel"): E.narrow_only(None),
        ("settings.yaml", "resources.subagents.max_background"): E.narrow_only(None),
        ("settings.yaml", "resources.jobs.workers"): E.narrow_only(None),  # #223: every resources key
        ("settings.yaml", "resources.scratch.ttl_days"): E.UNTRUSTED,
    }
    trust.record_trust(root)
    assert not [i for i in _mine(root) if i.severity == "warning"]


def test_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "shell:\n  enabeld: true\n"})

    def tree() -> dict[str, str]:
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.rglob("*") if p.is_file()}

    before = tree()
    run_doctor()
    assert tree() == before


def test_nothing_on_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "subagents:\n  max_parallel: 9\n  max_background: 1\nmodes:\n  enabled: [1]\n",
        "settings.yaml": "resources:\n  subagents:\n    max_parallel: 9\n    max_background: 1\n",
    })
    run_doctor()
    out = capfd.readouterr()
    assert (out.out, out.err) == ("", "")


# --- review fixes -----------------------------------------------------------


def test_typeless_backend_judged_as_runtime_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # No lower layer defines `inj`, so the runtime makes it an openai backend:
    # detect_hex is not an openai field.
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
        "guardrails:\n  backends:\n    inj:\n      detect_hex: false\n"})
    got = _by_path(_mine(root))
    assert got["guardrails.backends.inj.detect_hex"].message == "unknown key"


def test_typeless_backend_inherits_lower_layer_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The bundled default agent defines regex_injection with its type; a project
    # overlay without type inherits it.
    root = _project(tmp_path, monkeypatch, {"agents/default/settings.yaml":
        "guardrails:\n  backends:\n    regex_injection:\n      detect_base64: false\n"})
    assert [i for i in _mine(root) if i.severity == "error"] == []


def test_meta_yaml_not_shadowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "meta:\n  name: U1\n",
        "agents/a/meta.yaml": "enabled: false\n",
    })
    assert not any(i.effect == E.SHADOWED for i in _mine(root))


def test_meta_yaml_syntax_error_fails_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/meta.yaml": "name: [unclosed\n"})
    (i,) = _mine(root)
    assert i.effect == E.FAILS


def test_stdio_auth_null_is_fine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
        "mcp:\n  servers:\n    s:\n      command: npx\n      auth: null\n"})
    assert [i for i in _mine(root) if i.severity == "error"] == []


def test_duplicate_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
        "shell:\n  enabled: true\nmeta:\n  name: A\nshell:\n  enabled: false\n  timeot_s: 5\n"})
    got = _by_path(_mine(root))
    assert got["shell"].effect == E.DUPLICATE and "1" in got["shell"].message
    assert got["shell.timeot_s"].line == 7  # located in the block that wins


def test_unreadable_agent_settings_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": b"meta:\n  name: \xff\n"})  # type: ignore[dict-item]
    (i,) = _mine(root)
    assert i.effect == E.FAILS


def test_non_string_top_key_is_unknown_section(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "1: x\n"})
    (i,) = _mine(root)
    assert (i.path, i.message, i.effect) == ("1", "unknown section", E.IGNORED)


def test_unknown_transport_drops_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
        "mcp:\n  servers:\n    t:\n      transport: http\n      url: u\n"})
    errs = [i for i in _mine(root) if i.severity == "error"]
    assert [(i.path, i.effect) for i in errs] == [("mcp.servers.t", E.SERVER_UNUSED)]


def test_one_issue_per_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
        "mcp:\n  servers:\n    s:\n      command: npx\n      timeout_s: abc\n"})
    errs = [i for i in _mine(root) if i.severity == "error"]
    assert len(errs) == 1 and errs[0].path == "mcp.servers.s.timeout_s"


def test_logging_state_restored() -> None:
    import logging

    logging.disable(logging.INFO)
    try:
        run_doctor()
        assert logging.root.manager.disable == logging.INFO
    finally:
        logging.disable(logging.NOTSET)


def _seed_catalog(monkeypatch: pytest.MonkeyPatch, models: dict[str, frozenset[str]]) -> None:
    from ziro.llm.providers.openrouter import catalog
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    monkeypatch.setattr(catalog, "_CATALOG", {m: ModelSpec(m, 200000, 8192, p) for m, p in models.items()})


def test_models_yaml_malformed_is_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"models.yaml": "tiers: [x"})
    (i,) = _mine(root)
    assert i.severity == "error" and i.effect == E.MODELS_YAML


def test_models_yaml_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"models.yaml": (
        "long_context_tokens: big\nwat: 1\ncache: {enabled: true}\ntiers:\n"
        "  openrouter: {thinking: a/b}\n  nosuch: {planning: c/d}\ncapabilities:\n"
        "  openrouter: {m: {vision: true, colour: red}}\n"
    )})
    got = _by_path(_mine(root))
    assert (got["long_context_tokens"].severity, got["long_context_tokens"].effect) == ("error", E.IGNORED)
    assert (got["wat"].severity, got["wat"].message) == ("warning", "unknown key")
    assert not any(p.startswith("cache") for p in got)
    assert got["tiers.openrouter.thinking"].severity == "warning"
    assert "unknown tier" in got["tiers.openrouter.thinking"].message
    assert got["tiers.nosuch"].severity == "warning"
    assert "unconfigured provider" in got["tiers.nosuch"].message
    colour = got["capabilities.openrouter.m.colour"]
    assert (colour.severity, colour.effect) == ("error", E.IGNORED)
    vision = got["capabilities.openrouter.m.vision"]
    assert (vision.severity, vision.effect) == ("warning", E.UNTRUSTED)


def test_models_yaml_tier_without_tools_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core import trust

    _seed_catalog(monkeypatch, {"m": frozenset({"max_tokens"})})
    root = _project(tmp_path, monkeypatch, {"models.yaml": "tiers: {openrouter: {execution: m}}"})
    trust.record_trust(root)
    got = _by_path(_mine(root))
    i = got["tiers.openrouter.execution"]
    assert (i.severity, i.effect) == ("warning", E.TOOLS_OFF_TIER)


def test_models_yaml_untrusted_tier_warns_without_fetching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.llm import capabilities as llm_caps

    def no_fetch(provider: str | None = None) -> list[str]:
        raise AssertionError("fetched a model list")

    monkeypatch.setattr(llm_caps, "list_models", no_fetch)
    root = _project(tmp_path, monkeypatch, {"models.yaml": "tiers: {openrouter: {planning: evil/x}}"})
    got = _by_path(_mine(root))
    i = got["tiers.openrouter.planning"]
    assert (i.severity, i.effect) == ("warning", E.UNTRUSTED)


def test_subagent_md_unknown_requires_is_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {".subagents/x.agent.md":
                                            "---\nname: X\nrequires: [vision, telepathy]\n---\nBody.\n"})
    issues = _mine(root)
    assert len(issues) == 1, issues
    got = issues[0]
    assert got.path == "requires"
    assert got.severity == "error"
    assert "telepathy" in got.message
    assert got.effect == E.IGNORED


def test_literal_model_id_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {".subagents/x.agent.md":
                                            "---\nname: X\nmodel: openai/gpt-6\n---\nBody.\n"})
    from ziro.core import trust

    trust.record_trust(root)  # an untrusted project's model pin is ignored, so it gets no literal-id warning
    got = _by_path(_mine(root))
    assert got["model"].severity == "warning"
    assert got["model"].effect == E.LITERAL_MODEL

    root = _project(tmp_path / "two", monkeypatch, {"agents/a/subagent_policy.yaml":
                                            "model_defaults:\n  default:\n    openrouter:\n"
                                            "      model: [openai/gpt-6, \"${EXECUTION_MODEL}\"]\n"})
    issues = [i for i in _mine(root) if i.effect == E.LITERAL_MODEL]
    assert [i.path for i in issues] == ["model_defaults.default.openrouter.model[0]"]
    assert issues[0].severity == "warning"


def test_doctor_reports_invalid_response_format(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {".subagents/x.agent.md":
                                            "---\nname: X\nresponse_format: {type: array}\n---\nBody.\n"})
    issues = [i for i in _mine(root) if i.severity == "error"]
    assert len(issues) == 1, issues
    got = issues[0]
    assert got.path == "response_format"
    assert got.message == "response_format root must be type: object"
    assert got.effect == E.RESPONSE_FORMAT
    (root / ".ziro" / ".subagents" / "x.agent.md").write_text(
        "---\nname: X\nresponse_format: [1]\n---\nBody.\n", encoding="utf-8")
    assert [i.effect for i in _mine(root) if i.path == "response_format"] == [E.IGNORED]


def test_doctor_accepts_valid_response_format_and_counts_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {".subagents/keep.md": "not an agent file\n"})
    before = run_doctor().files_checked
    (root / ".ziro" / ".subagents" / "x.agent.md").write_text(
        "---\nname: X\nresponse_format:\n  type: object\n  properties:\n    n: {type: integer}\n---\nBody.\n",
        encoding="utf-8")
    report = run_doctor()
    assert [i for i in report.issues if i.file.endswith("x.agent.md")] == []
    assert report.files_checked == before + 1


def test_narrow_only_names_the_layer_it_tightens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#223: a narrow-only key tightens whichever lower layer sets it, which may
    be the bundled agent rather than the user."""
    import os

    root = _project(tmp_path, monkeypatch, {"agents/default/settings.yaml": "subagents:\n  max_depth: 3\n"})
    effect = _by_path(_mine(root))["subagents.max_depth"].effect
    assert effect == "Can only tighten the bundled value until this project is trusted."
    user = Path(os.environ["ZIRO_HOME"]) / "agents" / "default"
    user.mkdir(parents=True, exist_ok=True)
    (user / "settings.yaml").write_text("subagents:\n  max_depth: 2\n", encoding="utf-8")
    effect = _by_path(_mine(root))["subagents.max_depth"].effect
    assert effect == "Can only tighten the user's value until this project is trusted."
    root = _project(tmp_path / "two", monkeypatch, {"settings.yaml": "resources:\n  jobs:\n    workers: 64\n"})
    effect = _by_path(_mine(root))["resources.jobs.workers"].effect
    assert effect == "Can only tighten the default value until this project is trusted."


def test_configured_server_with_a_colon_is_told_to_rename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#223: a server in a config file is the user's own, never a plugin's, so the fix is a rename."""
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
        "mcp:\n  servers:\n    'fs:x':\n      command: npx\n"})
    (i,) = [i for i in _mine(root) if i.severity == "error"]
    assert "rename the server" in i.message and "plugin" not in i.message


def _sandbox_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project agent whose shell runs in sandbox mode (an untrusted project may
    only tighten to ``sandbox``, which is honoured)."""
    return _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
                                            "shell:\n  enabled: true\n  mode: sandbox\n"})


def test_doctor_sandbox_check_lists_gaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.sandbox import select
    from ziro.sandbox.backends.srt import SRT_GAPS
    from ziro.sandbox.models import Availability

    root = _sandbox_project(tmp_path, monkeypatch)

    class _Backend:
        name = "srt"

        def available(self) -> Availability:
            return Availability(True, "", SRT_GAPS)

    monkeypatch.setattr(select, "resolve_backend", lambda cfg: _Backend())

    issues = [i for i in _mine(root) if i.path == "sandbox"]
    assert len(issues) == 1, [(i.path, i.message) for i in issues]
    got = issues[0]
    assert (got.severity, got.effect) == ("warning", E.SANDBOX_BACKEND)
    assert "srt (network: off)" in got.message
    for gap in SRT_GAPS:
        assert gap in got.message
    # Spec 4.2's limits.
    assert ".git" in got.message and "git push" in got.message
    assert "_policy.yaml" in got.message
    assert "read-deny glob" in got.message
    assert "macOS" in got.message and "certificate" in got.message
    # CI showed `curl --cacert` still fails on macOS, so no CA-bundle remedy.
    assert "cacert" not in got.message and "CA bundle" not in got.message


def test_doctor_reports_sandbox_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.sandbox import select
    from ziro.sandbox.models import Availability

    root = _sandbox_project(tmp_path, monkeypatch)
    reason = "srt is not installed; run: npm install -g @anthropic-ai/sandbox-runtime@0.0.83"

    class _Backend:
        name = "srt"

        def available(self) -> Availability:
            return Availability(False, reason, ())

    monkeypatch.setattr(select, "resolve_backend", lambda cfg: _Backend())

    (got,) = [i for i in _mine(root) if i.path == "sandbox"]
    assert (got.severity, got.effect) == ("error", E.SANDBOX_UNAVAILABLE)
    assert got.message == f"sandbox unavailable ({reason}); every run_shell call in sandbox mode is refused"


@pytest.mark.parametrize("case", ["network-on", "user-root-inside"])
def test_doctor_reports_a_policy_the_runtime_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """I4: a config whose every command ``ready()`` refuses is not healthy.

    The doctor runs the same policy-only checks ``ready()`` applies, so the two
    agree on ``network: on`` and on a user root inside a write root (ziro
    started from ``$HOME`` with no project)."""
    from ziro.core import agent_profiles, paths
    from ziro.sandbox import select
    from ziro.sandbox.backends.srt import SRT_GAPS, SrtBackend
    from ziro.sandbox.config import SandboxConfig
    from ziro.sandbox.models import Availability
    from ziro.tools.shell_models import ShellConfig

    root = _sandbox_project(tmp_path, monkeypatch)
    workspace = tmp_path / "home"
    workspace.mkdir()
    user_root = tmp_path / "user-root"
    user_root.mkdir()
    sandbox = SandboxConfig(network="on" if case == "network-on" else "off")
    cfg = ShellConfig(
        enabled=True, mode="sandbox",
        workdir=str(workspace if case == "network-on" else tmp_path), sandbox=sandbox,
    )

    class _Profile:
        def load_shell_config(self) -> ShellConfig:
            return cfg

    monkeypatch.setattr(agent_profiles, "get_agent_profile", lambda agent: _Profile())
    # ``user-root-inside``: ``shell.workdir`` (the runtime's policy root) contains the
    # user root; the ambient workspace root is clean, so only the workdir can trip it.
    monkeypatch.setattr(paths, "resolve_workspace_root", lambda: workspace)
    monkeypatch.setattr(paths, "resolve_user_root", lambda: user_root)
    backend = SrtBackend(user_root)
    monkeypatch.setattr(SrtBackend, "available", lambda self: Availability(True, "", SRT_GAPS))
    monkeypatch.setattr(select, "resolve_backend", lambda shell_cfg: backend)

    (got,) = [i for i in _mine(root) if i.path == "sandbox"]
    assert (got.severity, got.effect) == ("error", E.SANDBOX_UNAVAILABLE)
    if case == "network-on":
        assert got.message == (
            "sandbox unavailable (srt cannot run with open network; use allowlist); "
            "every run_shell call in sandbox mode is refused"
        )
    else:
        # The reason names the path (the workspace write root contains it).
        assert got.message.startswith("sandbox unavailable (")
        assert "set ZIRO_HOME outside the workspace" in got.message


def test_doctor_warns_when_srt_is_newer_than_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ziro.sandbox import select
    from ziro.sandbox.backends.srt import SRT_GAPS, SrtBackend
    from ziro.sandbox.models import Availability

    root = _sandbox_project(tmp_path, monkeypatch)
    backend = SrtBackend(tmp_path / "home")
    backend.version = "0.1.0"
    monkeypatch.setattr(SrtBackend, "available", lambda self: Availability(True, "", SRT_GAPS))
    monkeypatch.setattr(select, "resolve_backend", lambda cfg: backend)

    messages = [i.message for i in _mine(root)]
    assert any("newer than tested" in message for message in messages), messages


def test_doctor_warns_on_a_nested_shell_sandbox_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
        "shell:\n  enabled: true\n  mode: sandbox\n  sandbox:\n    network: allowlist\n"})
    got = [i for i in _mine(root) if i.path.startswith("shell.sandbox")]
    assert got, [(i.path, i.message) for i in _mine(root)]
    assert "top-level" in got[0].message or "sandbox:" in got[0].message


def test_doctor_warns_on_a_sandbox_key_in_a_split_shell_file_and_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path, monkeypatch, {
        "agents/a/shell_policy.yaml": "enabled: true\nsandbox:\n  network: allowlist\n",
        "flavours/f/flavour.yaml": (
            "agents: [default]\n"
            "shared_policies:\n  shell_policy.yaml: {sandbox: {network: allowlist}}\n"
        ),
    })
    got = {(Path(i.file).name, i.path): i for i in _mine(root) if "shell.sandbox is ignored" in i.message}
    assert set(got) == {("shell_policy.yaml", "sandbox"),
                        ("flavour.yaml", "shared_policies.shell_policy.yaml.sandbox")}, got
    assert all(i.severity == "warning" and i.effect == E.IGNORED for i in got.values())


def test_doctor_reports_a_policy_that_cannot_be_built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.sandbox import policy, select
    from ziro.sandbox.backends.srt import SRT_GAPS, SrtBackend
    from ziro.sandbox.models import Availability

    root = _sandbox_project(tmp_path, monkeypatch)
    monkeypatch.setattr(SrtBackend, "available", lambda self: Availability(True, "", SRT_GAPS))
    monkeypatch.setattr(select, "resolve_backend", lambda cfg: SrtBackend(tmp_path / "home"))

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("cannot resolve")

    monkeypatch.setattr(policy, "build_policy", boom)
    (got,) = [i for i in _mine(root) if i.path == "sandbox"]
    assert got.severity == "error" and "cannot resolve" in got.message


_ROOT_TEMPLATE = {"sandbox_policy.yaml": "backend: template\n"}


def test_doctor_shadowed_agent_sandbox_file_does_not_hide_the_root_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path, monkeypatch, {
        **_ROOT_TEMPLATE,
        "agents/a/settings.yaml": "shell:\n  enabled: true\n  mode: sandbox\nsandbox:\n  network: 'off'\n",
        "agents/a/sandbox_policy.yaml": "backend: srt\n",
    })
    from ziro.core import trust

    trust.record_trust(root)
    errors = [i for i in _mine(root) if i.severity == "error"]
    assert any(Path(i.file).as_posix().endswith("/.ziro/sandbox_policy.yaml") for i in errors), _mine(root)


def test_doctor_unrelated_load_error_is_not_put_on_the_root_sandbox_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path, monkeypatch, {
        **_ROOT_TEMPLATE,
        "agents/a/settings.yaml": "shell:\n  mode: bogus\n  sandbox_launcher: env\n",
    })
    from ziro.core import trust

    trust.record_trust(root)
    assert not [i for i in _mine(root) if Path(i.file).as_posix().endswith("/.ziro/sandbox_policy.yaml")], _mine(root)


def test_models_cache_keys_are_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"models.yaml": 'cache: {enabled: "yes", ttl: 2h, routing_hint: true}\n'})
    got = _by_path(_mine(root))
    assert {p: (i.severity, i.effect) for p, i in got.items() if p.startswith("cache")} == {
        "cache.enabled": ("warning", E.READ_AS_FALSE),
        "cache.ttl": ("warning", E.DEFAULT_USED),
        "cache.routing_hint": ("warning", E.IGNORED),
    }


def test_models_cache_not_a_mapping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"models.yaml": "cache: off\n"})
    assert _by_path(_mine(root))["cache"].effect == E.IGNORED


def test_models_cache_valid_is_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"models.yaml": "cache: {enabled: true, ttl: 1h, routing_hints: false}\n"})
    assert not _mine(root)


def test_doctor_reports_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    f = tmp_path / "custom_providers.json"

    def got() -> dict[str, tuple[str, int | None, str, str]]:
        return {i.path: (i.severity, i.line, i.message, i.effect) for i in run_doctor().issues if i.file == str(f)}

    assert got() == {}
    f.write_text('{\n"a": {oops', encoding="utf-8")
    ((path, (severity, line, message, effect)),) = got().items()
    assert (path, severity, line, effect) == ("", "error", 2, "No custom provider loads.")
    assert message.startswith("not valid JSON")
    f.write_text("[]", encoding="utf-8")
    assert got()[""] == ("error", None, "expected a JSON object", E.PROVIDERS_UNREAD)

    zen = {"catalog": "opencode-zen", "style": "anthropic", "base_url": "https://opencode.ai/inference/anthropic"}
    clean = {"opencode-zen": zen, "ollama": {"catalog": "ollama", "base_url": "http://192.168.1.5:11434/v1"},
             "deepseek": {"base_url": "https://mine.example/v1"}}
    f.write_text(json.dumps(clean), encoding="utf-8")
    assert got() == {}
    f.write_text(json.dumps({"a": "text", "opencode-zen": {**zen, "base_url": "https://old.example"}}), encoding="utf-8")
    assert got() == {
        "a": ("warning", None, "expected an object", E.PROVIDER_SKIPPED),
        "opencode-zen": ("warning", None, "the address differs from ziro's list", E.PROVIDER_ADDRESS),
    }
