"""One check per kind of config file, plus the cross-file checks."""
from __future__ import annotations

import copy
from collections.abc import Callable, Sequence

import yaml

from ziro.config_doctor import effects as E
from ziro.config_doctor.discover import ConfigFile
from ziro.config_doctor.locate import Parsed, error_line, parse, resolve
from ziro.config_doctor.report import Issue, Severity
from ziro.config_doctor.validate import strict_problems, with_backend_types


def _issue(f: ConfigFile, parsed: Parsed | None, loc: Sequence[str | int], severity: Severity,
           message: str, effect: str) -> Issue:
    line, path = resolve(parsed, loc) if parsed is not None else (None, "")
    return Issue(str(f.path), line, f.layer, severity, path, message, effect)


def _load(f: ConfigFile, yaml_effect: str, not_mapping: str) -> tuple[Parsed | None, list[Issue]]:
    """``(parsed, [])`` for a usable mapping or an empty file (``parsed.data`` None),
    ``(None, [issue])`` otherwise."""
    try:
        parsed = parse(f.path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: not UTF-8
        return None, [Issue(str(f.path), None, f.layer, "error", "", f"cannot read: {exc}", yaml_effect)]
    except yaml.YAMLError as exc:
        problem = getattr(exc, "problem", None) or str(exc)
        return None, [Issue(str(f.path), error_line(exc), f.layer, "error", "", f"YAML syntax error: {problem}", yaml_effect)]
    if parsed.data is not None and not isinstance(parsed.data, dict):
        msg = f"expected a mapping, got {type(parsed.data).__name__}"
        return None, [Issue(str(f.path), 1, f.layer, "error", "", msg, not_mapping)]
    return parsed, []


def _drop_unusable_servers(f: ConfigFile, parsed: Parsed, doc: dict, prefix: tuple[str, ...]) -> list[Issue]:
    """Report MCP servers the loader removes whole, and remove them from ``doc``
    (a copy) so their fields are not reported again."""
    from ziro.tools.mcp_models import _unusable

    node: object = doc
    for key in prefix:
        node = node.get(key) if isinstance(node, dict) else None
    servers = node.get("servers") if isinstance(node, dict) else None
    if not isinstance(servers, dict):
        return []
    out: list[Issue] = []
    for name in list(servers):
        entry = servers[name]
        reason = _unusable(entry) if isinstance(entry, dict) else None
        if reason:
            out.append(_issue(f, parsed, (*prefix, "servers", name), "error", reason, E.SERVER_UNUSED))
            del servers[name]
    return out


def check_agent(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.core.trust import DANGEROUS_SECTIONS
    from ziro.schemas.settings import AgentSettings

    parsed, issues = _load(f, E.AGENT_YAML, E.FILE_IGNORED)
    if parsed is None or parsed.data is None:
        return issues
    doc = copy.deepcopy(parsed.data)
    assert isinstance(doc, dict)
    issues += _drop_unusable_servers(f, parsed, doc, ("mcp",))
    if "guardrails" in doc:
        doc["guardrails"] = with_backend_types(doc["guardrails"])
    for p in strict_problems(AgentSettings, doc):
        section = str(p.loc[0]) if p.loc else ""
        if len(p.loc) == 1 and p.unknown_key:
            issues.append(_issue(f, parsed, p.loc, "error", "unknown section", E.IGNORED))
        else:
            effect = E.section_effect(section, p.loc[1:], unknown_key=p.unknown_key)
            issues.append(_issue(f, parsed, p.loc, "error", p.message, effect))
    if f.untrusted:
        for section in sorted(DANGEROUS_SECTIONS & set(doc)):
            issues.append(_issue(f, parsed, (section,), "warning",
                                 f"{section} in an untrusted project", E.UNTRUSTED))
    return issues


def check_split(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.core.trust import DANGEROUS_PROJECT_FILES
    from ziro.schemas.sections import section_model

    assert f.section is not None
    not_mapping = E.PLUGINS_OFF if f.section == "plugins" else E.FILE_IGNORED
    parsed, issues = _load(f, E.split_yaml_effect(f.section), not_mapping)
    if parsed is not None and parsed.data is not None:
        data = copy.deepcopy(parsed.data)
        assert isinstance(data, dict)
        if f.section == "mcp":
            issues += _drop_unusable_servers(f, parsed, data, ())
        checked = with_backend_types(data) if f.section == "guardrails" else data
        for p in strict_problems(section_model(f.section), checked):
            effect = E.section_effect(f.section, p.loc, unknown_key=p.unknown_key)
            issues.append(_issue(f, parsed, p.loc, "error", p.message, effect))
    if f.shadowed:
        issues.append(Issue(str(f.path), None, f.layer, "warning", "",
                            f"settings.yaml in this folder has a {f.section} section", E.SHADOWED))
    if f.untrusted and f.path.name in DANGEROUS_PROJECT_FILES | {"hooks.yaml"}:
        issues.append(Issue(str(f.path), None, f.layer, "warning", "",
                            f"{f.path.name} in an untrusted project", E.UNTRUSTED))
    return issues


def check_layer(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.schemas.settings import LayerSettings

    parsed, issues = _load(f, E.LAYER_YAML, E.FILE_IGNORED)
    if parsed is None or parsed.data is None:
        return issues
    doc = copy.deepcopy(parsed.data)
    assert isinstance(doc, dict)
    issues += _drop_unusable_servers(f, parsed, doc, ("mcp",))
    for p in strict_problems(LayerSettings, doc):
        section = str(p.loc[0]) if p.loc else ""
        if len(p.loc) == 1 and p.unknown_key:
            issues.append(_issue(f, parsed, p.loc, "error", "unknown section", E.IGNORED))
        else:
            issues.append(_issue(f, parsed, p.loc, "error", p.message,
                                 E.layer_effect(section, unknown_key=p.unknown_key)))
    if f.untrusted:
        for section in ("mcp", "skills"):
            if section in doc:
                issues.append(_issue(f, parsed, (section,), "warning",
                                     f"{section} in an untrusted project", E.UNTRUSTED))
    return issues


def check_registry(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.core.agent_models import RegistrySpec

    parsed, issues = _load(f, E.REGISTRY_DEFAULT, E.REGISTRY_DEFAULT)
    if parsed is None or parsed.data is None:
        return issues
    for p in strict_problems(RegistrySpec, parsed.data):
        effect = E.IGNORED if p.unknown_key else E.REGISTRY_DEFAULT
        issues.append(_issue(f, parsed, p.loc, "error", p.message, effect))
    return issues


def check_flavour(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.core.flavours import FlavourSpec
    from ziro.core.settings_io import SECTION_MAP
    from ziro.schemas.lenient import validate_lenient
    from ziro.schemas.sections import section_model

    parsed, issues = _load(f, E.FLAVOUR_YAML, E.FLAVOUR_YAML)
    if parsed is None or parsed.data is None:
        return issues
    data = parsed.data
    assert isinstance(data, dict)
    for p in strict_problems(FlavourSpec, data):
        issues.append(_issue(f, parsed, p.loc, "error", p.message,
                             E.IGNORED if p.unknown_key else E.DEFAULT_USED))
    for group in ("policies", "shared_policies"):
        overlays = data.get(group)
        if not isinstance(overlays, dict):
            continue
        for key, patch in overlays.items():
            fname = str(key).rpartition("/")[2]
            if str(key).count("/") > 1 or fname not in SECTION_MAP:
                issues.append(_issue(f, parsed, (group, key), "error", "unknown policy file", E.OVERLAY_IGNORED))
            elif not isinstance(patch, dict):
                issues.append(_issue(f, parsed, (group, key), "error", "expected a mapping", E.OVERLAY_IGNORED))
            else:
                section = SECTION_MAP[fname]
                checked = with_backend_types(patch) if section == "guardrails" else patch
                for p in strict_problems(section_model(section), checked):
                    issues.append(_issue(f, parsed, (group, key, *p.loc), "error", p.message, E.OVERLAY_VALUE))
    spec = validate_lenient(FlavourSpec, data, source=str(f.path))
    missing = [a for a in spec.agents if a not in agents]
    if missing:
        issues.append(_issue(f, parsed, ("agents",), "warning",
                             f"no such agent: {', '.join(missing)}", E.FLAVOUR_AGENT))
    if (spec.default_agent or "default") not in agents:
        issues.append(_issue(f, parsed, ("default_agent",), "warning",
                             f"no such agent: {spec.default_agent or 'default'}", E.FLAVOUR_AGENT))
    return issues


def check_registry_default(f: ConfigFile, agents: set[str]) -> list[Issue]:
    """The effective registry (the most specific one) names an existing agent."""
    from ziro.core.agent_models import RegistrySpec
    from ziro.schemas.lenient import validate_lenient

    try:
        parsed = parse(f.path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return []
    spec = validate_lenient(RegistrySpec, parsed.data, source=str(f.path))
    if spec.default in agents:
        return []
    return [_issue(f, parsed, ("default",), "warning",
                   f"no such agent: {spec.default}", E.REGISTRY_FALLBACK)]


CHECKS: dict[str, Callable[[ConfigFile, set[str]], list[Issue]]] = {
    "agent": check_agent,
    "split": check_split,
    "layer": check_layer,
    "registry": check_registry,
    "flavour": check_flavour,
}
