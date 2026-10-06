"""config_doctor building blocks: report, line lookup, strict validation."""
from __future__ import annotations

import pytest
import yaml

from ziro.config_doctor.locate import error_line, parse, resolve
from ziro.config_doctor.report import Issue, Report
from ziro.config_doctor.validate import strict_problems, with_backend_types
from ziro.schemas.settings import AgentSettings
from ziro.tools.shell_models import ShellConfig

DOC = "meta:\n  name: A\nshell:\n  enabeld: true\n  timeout_s: soon\nmcp:\n  servers:\n    g:\n      transport: sse\n      ulr: x\n"


def test_report_counts_and_json() -> None:
    r = Report(files_checked=3, issues=[
        Issue("f", 1, "project", "error", "a", "m", "e"),
        Issue("f", 2, "project", "warning", "b", "m", "e"),
    ])
    assert (r.errors, r.warnings, r.has_errors) == (1, 1, True)
    j = r.to_json()
    assert (j["files_checked"], j["errors"], j["warnings"]) == (3, 1, 1)
    issues = j["issues"]
    assert isinstance(issues, list)
    assert issues[0] == {"file": "f", "line": 1, "layer": "project", "severity": "error",
                              "path": "a", "message": "m", "effect": "e"}
    assert Report().has_errors is False


def test_strict_flags_unknown_keys_at_every_depth() -> None:
    probs = strict_problems(AgentSettings, yaml.safe_load(DOC))
    locs = {(p.loc, p.unknown_key) for p in probs}
    assert (("shell", "enabeld"), True) in locs
    assert (("shell", "timeout_s"), False) in locs
    assert any(p.unknown_key and p.loc[-1] == "ulr" for p in probs)


def test_strict_reports_value_and_input() -> None:
    (p,) = [p for p in strict_problems(ShellConfig, {"timeout_s": "soon"})]
    assert p.loc == ("timeout_s",) and "'soon'" in p.message


def test_runtime_accepted_inputs_not_flagged() -> None:
    doc = {
        "tools": {"denylist": "web:web_fetch"},
        "mcp": {"servers": {"s": {"command": "npx", "timeout_s": "${T}"}}},
        # r inherits its type from a lower layer; j gets the loader default (openai).
        "guardrails": with_backend_types(
            {"backends": {"r": {"detect_base64": False}, "j": {"model": "m"}}}, {"r": "regex_injection"}
        ),
    }
    assert strict_problems(AgentSettings, doc) == []


def test_backend_without_type_judged_by_loader_default() -> None:
    g = with_backend_types({"backends": {"x": {"nonsense": 1}}})
    assert g["backends"]["x"]["type"] == "openai"  # type: ignore[index]


def test_resolve_lines_and_paths() -> None:
    parsed = parse(DOC)
    assert resolve(parsed, ("shell", "enabeld")) == (4, "shell.enabeld")
    assert resolve(parsed, ("shell", "timeout_s")) == (5, "shell.timeout_s")
    # union tag segments that are not keys are skipped
    assert resolve(parsed, ("mcp", "servers", "g", "sse", "ulr")) == (10, "mcp.servers.g.ulr")
    assert resolve(parsed, ()) == (1, "")


def test_resolve_list_items() -> None:
    parsed = parse("tools:\n  core_tools:\n    - a\n    - 5\n")
    assert resolve(parsed, ("tools", "core_tools", 1)) == (4, "tools.core_tools[1]")


def test_resolve_non_string_key() -> None:
    parsed = parse("1: x\nshell: {}\n")
    assert resolve(parsed, (1,)) == (1, "1")


def test_error_line() -> None:
    with pytest.raises(yaml.YAMLError) as exc:
        parse("a: 1\nb: [x\n")
    assert error_line(exc.value) == 3


def test_attachment_legacy_and_unknown_key_effects() -> None:
    from ziro.config_doctor import effects as E
    from ziro.io.attachments import AttachmentConfig

    probs = {p.loc: p for p in strict_problems(
        AttachmentConfig, {"max_image_bytes": 1, "allowed_image_types": [".png"], "max_ref_per_turn": 2})}
    assert all(p.unknown_key for p in probs.values())
    eff = {loc: E.section_effect("attachments", loc, unknown_key=True) for loc in probs}
    assert eff[("max_image_bytes",)] == E.LEGACY_IMAGE_CAP
    assert eff[("allowed_image_types",)] == eff[("max_ref_per_turn",)] == E.IGNORED
