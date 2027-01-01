"""One check per kind of config file, plus the cross-file checks."""
from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import yaml

from ziro.config_doctor import effects as E
from ziro.config_doctor.discover import ConfigFile
from ziro.config_doctor.locate import Parsed, duplicate_keys, error_line, parse, resolve
from ziro.config_doctor.report import Issue, Severity
from ziro.config_doctor.validate import strict_problems, with_backend_types

_TRANSPORTS = frozenset({"stdio", "sse", "streamable_http", "websocket"})


@dataclass
class Context:
    """What the checks share: every agent id, and every file in discovery order
    (most specific layer first)."""

    agents: set[str]
    files: list[ConfigFile] = field(default_factory=list)

    def inherited_backend_types(self, f: ConfigFile) -> dict[str, str]:
        """Guardrails backend types the layers below ``f`` define for the same
        agent (``f``'s own layer root included). Layers deep-merge before the
        loader fills ``type``, so a typeless backend takes its type from here."""
        types: dict[str, str] = {}
        later = self.files[self.files.index(f) + 1:] if f in self.files else []
        for other in later:
            if other.kind == "agent" and other.agent == f.agent:
                section = _read_section(other, "guardrails")
            elif other.kind == "split" and other.section == "guardrails" and other.agent in (f.agent, None):
                section = _read_whole(other)
            else:
                continue
            backends = section.get("backends") if isinstance(section, dict) else None
            for name, cfg in (backends or {}).items() if isinstance(backends, dict) else ():
                if isinstance(cfg, dict) and isinstance(cfg.get("type"), str):
                    types.setdefault(str(name), cfg["type"])
        return types

    def inherited_layer(self, f: ConfigFile, loc: Sequence[str]) -> str | None:
        """The nearest layer below ``f`` that sets ``loc`` (section first) for the
        same agent, or the host settings for a layer file; ``None`` when only the
        built-in default does."""
        later = self.files[self.files.index(f) + 1:] if f in self.files else []
        for other in later:
            if f.kind == "layer":
                if other.kind != "layer":
                    continue
                node = _read_whole(other)
            elif other.kind == "agent" and other.agent == f.agent:
                node = _read_whole(other)
            elif other.kind == "split" and other.section == loc[0] and other.agent in (f.agent, None):
                node = {loc[0]: _read_whole(other)}
            else:
                continue
            for key in loc:
                node = node.get(key) if isinstance(node, dict) else None
            if node is not None:
                return other.layer
        return None


def _read_whole(f: ConfigFile) -> object:
    try:
        return yaml.safe_load(f.path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return None


def _read_section(f: ConfigFile, name: str) -> object:
    doc = _read_whole(f)
    return doc.get(name) if isinstance(doc, dict) else None


def _issue(f: ConfigFile, parsed: Parsed | None, loc: Sequence[str | int], severity: Severity,
           message: str, effect: str) -> Issue:
    line, path = resolve(parsed, loc) if parsed is not None else (None, "")
    return Issue(str(f.path), line, f.layer, severity, path, message, effect)


def load_file(f: ConfigFile, yaml_effect: str, not_mapping: str,
              unreadable: str | None = None) -> tuple[Parsed | None, list[Issue]]:
    """``(parsed, issues)``. ``parsed`` is None when the file cannot be used; an
    empty file gives ``parsed.data`` None. Duplicate keys are reported here."""
    try:
        parsed = parse(f.path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: not UTF-8
        effect = unreadable or yaml_effect
        return None, [Issue(str(f.path), None, f.layer, "error", "", f"cannot read: {exc}", effect)]
    except yaml.YAMLError as exc:
        problem = getattr(exc, "problem", None) or str(exc)
        return None, [Issue(str(f.path), error_line(exc), f.layer, "error", "", f"YAML syntax error: {problem}", yaml_effect)]
    if parsed.data is not None and not isinstance(parsed.data, dict):
        msg = f"expected a mapping, got {type(parsed.data).__name__}"
        return None, [Issue(str(f.path), 1, f.layer, "error", "", msg, not_mapping)]
    issues = [
        Issue(str(f.path), later, f.layer, "error", ".".join(str(p) for p in path),
              f"duplicate key (also on line {first})", E.DUPLICATE)
        for path, first, later in duplicate_keys(parsed.root)
    ]
    return parsed, issues


def _drop_unusable_servers(f: ConfigFile, parsed: Parsed, doc: dict, prefix: tuple[str, ...]) -> list[Issue]:
    """Report MCP servers the loader removes whole, and remove them from ``doc``
    (a copy) so their fields are not reported again. Also drops ``auth: null``,
    which the loader reads as unset."""
    from ziro.tools.mcp_models import _unusable
    from ziro.tools.namespaces import is_builtin_namespace

    node: object = doc
    for key in prefix:
        node = node.get(key) if isinstance(node, dict) else None
    servers = node.get("servers") if isinstance(node, dict) else None
    if not isinstance(servers, dict):
        return []
    out: list[Issue] = []
    for name in list(servers):
        entry = servers[name]
        if not isinstance(entry, dict):
            reason: str | None = f"expected a mapping, got {type(entry).__name__}"
        elif is_builtin_namespace(name):
            reason = f"the name {name!r} is reserved for built-in tools; rename the server"
        elif "transport" in entry and entry["transport"] not in _TRANSPORTS:
            reason = f"unknown transport {entry['transport']!r}"
        else:
            if entry.get("auth", ...) is None:
                del entry["auth"]
            reason = _unusable(entry)
        if reason:
            out.append(_issue(f, parsed, (*prefix, "servers", name), "error", reason, E.SERVER_UNUSED))
            del servers[name]
    return out


def _top_key_issue(f: ConfigFile, parsed: Parsed, loc: tuple[str | int, ...], unknown_key: bool) -> Issue | None:
    """An unknown (or non-text) top-level key is an unknown section, ignored."""
    if loc and (not isinstance(loc[0], str) or (len(loc) == 1 and unknown_key)):
        return _issue(f, parsed, loc[:1], "error", "unknown section", E.IGNORED)
    return None


def _untrusted_key_issues(f: ConfigFile, ctx: Context, parsed: Parsed, section: str, data: object,
                          prefix: tuple[str | int, ...]) -> list[Issue]:
    """A key of an untrusted project's section that is dropped (``DANGEROUS_KEYS``),
    may only tighten the lower layers (``NARROW_KEYS``), or may only take its
    tightening value (``TIGHTEN_ONLY_VALUES``)."""
    from ziro.core.trust import NARROW_KEYS, strip_untrusted

    if not f.untrusted or not isinstance(data, dict):
        return []
    narrowed = NARROW_KEYS.get(section, frozenset())
    dropped = set(data) - set(strip_untrusted(section, data))
    flagged = {key for key in data if isinstance(key, str) and (key in dropped or key in narrowed)}
    return [
        _issue(f, parsed, (*prefix, key), "warning", f"{section}.{key} in an untrusted project",
               E.UNTRUSTED if key in dropped
               else E.narrow_only(ctx.inherited_layer(f, (section, key))))
        for key in sorted(flagged)
    ]


# Sandbox keys only the srt backend applies (the template's launcher decides).
_SANDBOX_TEMPLATE_KEYS = ("network", "allowed_domains", "deny_read", "deny_write", "extra_write_roots")


def _sandbox_template_issues(f: ConfigFile, parsed: Parsed, section: object,
                             prefix: tuple[str | int, ...]) -> list[Issue]:
    """A ``sandbox:`` key the resolved template backend does not apply: the
    launcher alone defines that boundary. An untrusted layer's section is
    reported as ignored instead (it never reaches the runtime)."""
    from ziro.sandbox.config import SandboxConfig

    if f.untrusted or f.agent is None or not isinstance(section, dict):
        return []
    try:
        cfg = SandboxConfig.model_validate(section)  # its own errors are reported already
    except ValueError:
        return []
    defaults = SandboxConfig()
    keys = [k for k in _SANDBOX_TEMPLATE_KEYS
            if k in section and getattr(cfg, k) != getattr(defaults, k)]
    if not keys:
        return []
    try:
        from ziro.core.agent_profiles import get_agent_profile
        from ziro.sandbox.select import backend_kind

        kind = backend_kind(get_agent_profile(f.agent).load_shell_config())
    except Exception:  # noqa: BLE001 - a load failure is reported by _effective_sandbox_issue
        return []
    if kind != "template":
        return []
    return [
        _issue(f, parsed, (*prefix, key), "warning",
               f"sandbox: {key} has no effect with the template backend", E.IGNORED)
        for key in keys
    ]


def _sandbox_section_at(f: ConfigFile) -> object:
    """The ``sandbox`` section a file defines: the whole file for a split
    ``sandbox_policy.yaml``, else the section of an agent's ``settings.yaml``."""
    return _read_whole(f) if f.kind == "split" else _read_section(f, "sandbox")


def _sandbox_backend_owner(agent: str, ctx: Context) -> ConfigFile | None:
    """The file whose ``sandbox.backend`` the loader resolves for ``agent``: the
    most specific layer that sets the key, the agent's own folder winning over
    its layer root (``AgentProfile._section_sources`` reads the two in that
    order). A layer-root split file applies to every agent. An untrusted layer's
    section never reaches the runtime, so it decides nothing."""
    rank: dict[str, int] = {}
    for i, other in enumerate(ctx.files):
        rank.setdefault(other.layer, i)
    owner: ConfigFile | None = None
    best: tuple[int, int] | None = None
    for other in ctx.files:
        if other.untrusted or other.shadowed:  # a shadowed file is never read
            continue
        if other.kind == "agent" and other.agent == agent:
            specificity = 0
        elif other.kind == "split" and other.section == "sandbox" and other.agent in (agent, None):
            specificity = 0 if other.agent == agent else 1
        else:
            continue
        section = _sandbox_section_at(other)
        if not isinstance(section, dict) or "backend" not in section:
            continue
        key = (rank[other.layer], specificity)
        if best is None or key < best:
            best, owner = key, other
    return owner


def _load_problem(exc: Exception) -> str:
    """The loader's own message for a validation failure, on one line."""
    from pydantic import ValidationError

    if isinstance(exc, ValidationError) and exc.errors():
        first = exc.errors()[0]
        message = str(first.get("msg", exc)).removeprefix("Value error, ")
        where = ".".join(str(part) for part in first.get("loc", ()))
        return f"{where}: {message}" if where else message
    return str(exc) or type(exc).__name__


def _effective_sandbox_issue(f: ConfigFile, ctx: Context, parsed: Parsed,
                             section: object) -> Issue | None:
    """The cross-section rule (``sandbox.backend: template`` needs a
    ``sandbox_launcher``) is only enforced when the effective ``ShellConfig`` is
    built, which the per-section validation cannot see. Report the failing load
    once, on the file that sets the backend, with the loader's own message. A
    layer-root split file is the owner for every agent that does not override the
    value, so any failing agent makes it report."""
    if not isinstance(section, dict) or section.get("backend") != "template":
        return None
    from pydantic import ValidationError

    from ziro.core.agent_profiles import get_agent_profile

    agents = sorted(ctx.agents) if f.agent is None else [f.agent]
    for agent in agents:
        if _sandbox_backend_owner(agent, ctx) != f:  # a more specific layer sets the value
            continue
        try:
            get_agent_profile(agent).load_shell_config()
        except ValidationError as exc:
            if all(e["loc"] for e in exc.errors()):  # a field error belongs to its own file
                continue
            return _issue(f, parsed, ("sandbox",) if f.kind == "agent" else (), "error",
                          _load_problem(exc), E.FAILS)
        except Exception:  # noqa: BLE001 - a YAML syntax error is reported on its own file
            continue
    return None


def check_agent(f: ConfigFile, ctx: Context) -> list[Issue]:
    from ziro.core.trust import DANGEROUS_SECTIONS
    from ziro.schemas.settings import AgentSettings

    parsed, issues = load_file(f, E.AGENT_YAML, E.FILE_IGNORED, unreadable=E.FAILS)
    if parsed is None or parsed.data is None:
        return issues
    doc = copy.deepcopy(parsed.data)
    assert isinstance(doc, dict)
    issues += _drop_unusable_servers(f, parsed, doc, ("mcp",))
    if "guardrails" in doc:
        doc["guardrails"] = with_backend_types(doc["guardrails"], ctx.inherited_backend_types(f))
    for p in strict_problems(AgentSettings, doc):
        top = _top_key_issue(f, parsed, p.loc, p.unknown_key)
        if top is not None:
            issues.append(top)
            continue
        section = str(p.loc[0]) if p.loc else ""
        effect = E.section_effect(section, p.loc[1:], unknown_key=p.unknown_key)
        if effect == E.FAILS and f.untrusted and section in DANGEROUS_SECTIONS:
            effect = E.UNTRUSTED  # the whole section is dropped before anything reads it
        issues.append(_issue(f, parsed, p.loc, "error", p.message, effect))
    issues += _literal_model_issues(f, parsed, doc.get("subagents"), ("subagents",))
    for section in ("subagents", "shell", "tools", "meta", "code"):
        issues += _untrusted_key_issues(f, ctx, parsed, section, doc.get(section), (section,))
    issues += _nested_sandbox_issues(f, parsed, doc.get("shell"), ("shell",))
    issues += _sandbox_template_issues(f, parsed, doc.get("sandbox"), ("sandbox",))
    effective = _effective_sandbox_issue(f, ctx, parsed, doc.get("sandbox"))
    if effective is not None:
        issues.append(effective)
    if f.untrusted:
        meta = doc.get("meta")
        if isinstance(meta, dict) and any(o.agent == f.agent and not o.untrusted for o in ctx.files):
            for key in sorted({"name", "description", "enabled"} & set(meta)):
                issues.append(_issue(f, parsed, ("meta", key), "warning",
                                     f"meta.{key} in an untrusted project", E.UNTRUSTED))
        for section in sorted(DANGEROUS_SECTIONS & {k for k in doc if isinstance(k, str)}):
            issues.append(_issue(f, parsed, (section,), "warning",
                                 f"{section} in an untrusted project", E.UNTRUSTED))
    return issues


def _nested_sandbox_issues(
    f: ConfigFile, parsed: Parsed, shell: object, loc: tuple[str | int, ...]
) -> list[Issue]:
    """``load_shell_config`` drops a ``sandbox`` key inside a shell config on every route."""
    if not (isinstance(shell, dict) and "sandbox" in shell):
        return []
    return [_issue(f, parsed, (*loc, "sandbox"), "warning",
                   "shell.sandbox is ignored; the sandbox is the top-level sandbox: section",
                   E.IGNORED)]


def check_split(f: ConfigFile, ctx: Context) -> list[Issue]:
    from ziro.core.trust import DANGEROUS_PROJECT_FILES
    from ziro.schemas.sections import section_model

    assert f.section is not None
    not_mapping = E.PLUGINS_OFF if f.section == "plugins" else E.FILE_IGNORED
    unreadable = E.PLUGINS_OFF if f.section == "plugins" else E.FAILS
    parsed, issues = load_file(f, E.split_yaml_effect(f.section), not_mapping, unreadable)
    if parsed is not None and parsed.data is not None:
        data = copy.deepcopy(parsed.data)
        assert isinstance(data, dict)
        if f.section == "mcp":
            issues += _drop_unusable_servers(f, parsed, data, ())
        checked = (with_backend_types(data, ctx.inherited_backend_types(f))
                   if f.section == "guardrails" else data)
        for p in strict_problems(section_model(f.section), checked):
            effect = E.section_effect(f.section, p.loc, unknown_key=p.unknown_key)
            if effect == E.FAILS and f.untrusted and f.path.name in DANGEROUS_PROJECT_FILES:
                effect = E.UNTRUSTED
            issues.append(_issue(f, parsed, p.loc, "error", p.message, effect))
        if f.section == "subagents":
            issues += _literal_model_issues(f, parsed, data, ())
        issues += _untrusted_key_issues(f, ctx, parsed, f.section, data, ())
        if f.section == "shell":
            issues += _nested_sandbox_issues(f, parsed, data, ())
        if f.section == "sandbox":
            issues += _sandbox_template_issues(f, parsed, data, ())
            effective = _effective_sandbox_issue(f, ctx, parsed, data)
            if effective is not None:
                issues.append(effective)
    if f.shadowed:
        issues.append(Issue(str(f.path), None, f.layer, "warning", "",
                            f"settings.yaml in this folder has a {f.section} section", E.SHADOWED))
    if f.untrusted and f.path.name in DANGEROUS_PROJECT_FILES | {"hooks.yaml"}:
        issues.append(Issue(str(f.path), None, f.layer, "warning", "",
                            f"{f.path.name} in an untrusted project", E.UNTRUSTED))
    return issues


def check_layer(f: ConfigFile, ctx: Context) -> list[Issue]:
    from ziro.schemas.settings import LayerSettings

    parsed, issues = load_file(f, E.LAYER_YAML, E.FILE_IGNORED)
    if parsed is None or parsed.data is None:
        return issues
    doc = copy.deepcopy(parsed.data)
    assert isinstance(doc, dict)
    issues += _drop_unusable_servers(f, parsed, doc, ("mcp",))
    for p in strict_problems(LayerSettings, doc):
        top = _top_key_issue(f, parsed, p.loc, p.unknown_key)
        if top is not None:
            issues.append(top)
            continue
        section = str(p.loc[0]) if p.loc else ""
        issues.append(_issue(f, parsed, p.loc, "error", p.message,
                             E.layer_effect(section, unknown_key=p.unknown_key)))
    if "data" in doc and f.layer != "user":
        issues.append(_issue(f, parsed, ("data",), "warning", f"data in the {f.layer} settings", E.DATA_PROJECT))
    if f.untrusted:
        for section in ("mcp", "skills"):
            if section in doc:
                issues.append(_issue(f, parsed, (section,), "warning",
                                     f"{section} in an untrusted project", E.UNTRUSTED))
        from ziro.core.resources import UNTRUSTED_IGNORED_RESOURCES

        res = doc.get("resources")
        for section, values in (res.items() if isinstance(res, dict) else ()):
            for key in (values if isinstance(values, dict) else ()):
                if isinstance(values[key], int | float):
                    effect = (E.UNTRUSTED if (section, key) in UNTRUSTED_IGNORED_RESOURCES
                              else E.narrow_only(ctx.inherited_layer(f, ("resources", section, key))))
                    issues.append(_issue(f, parsed, ("resources", section, key), "warning",
                                         f"resources.{section}.{key} in an untrusted project", effect))
    return issues


def check_registry(f: ConfigFile, ctx: Context) -> list[Issue]:
    from ziro.core.agent_models import RegistrySpec

    parsed, issues = load_file(f, E.REGISTRY_DEFAULT, E.REGISTRY_DEFAULT)
    if parsed is None or parsed.data is None:
        return issues
    if f.untrusted:
        issues.append(_issue(f, parsed, ("default",), "warning", "default agent in an untrusted project", E.UNTRUSTED))
    for p in strict_problems(RegistrySpec, parsed.data):
        effect = E.IGNORED if p.unknown_key else E.REGISTRY_DEFAULT
        issues.append(_issue(f, parsed, p.loc, "error", p.message, effect))
    return issues


def check_flavour(f: ConfigFile, ctx: Context) -> list[Issue]:
    from ziro.core.flavours import FlavourSpec
    from ziro.core.settings_io import SECTION_MAP
    from ziro.core.trust import DANGEROUS_SECTIONS
    from ziro.schemas.lenient import validate_lenient
    from ziro.schemas.sections import section_model

    parsed, issues = load_file(f, E.FLAVOUR_YAML, E.FLAVOUR_YAML)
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
                if f.untrusted and section in DANGEROUS_SECTIONS:
                    issues.append(_issue(f, parsed, (group, key), "warning",
                                         f"{section} in an untrusted project", E.UNTRUSTED))
                if section == "shell":  # stripped per key (_trusted_flavour_overrides)
                    issues += _untrusted_key_issues(f, ctx, parsed, section, patch, (group, key))
                    issues += _nested_sandbox_issues(f, parsed, patch, (group, key))
                # An overlay replaces the whole backends key, so a typeless
                # backend in it gets the loader default (openai).
                checked = with_backend_types(patch) if section == "guardrails" else patch
                for p in strict_problems(section_model(section), checked):
                    issues.append(_issue(f, parsed, (group, key, *p.loc), "error", p.message, E.OVERLAY_VALUE))
    spec = validate_lenient(FlavourSpec, data, source=str(f.path))
    missing = [a for a in spec.agents if a not in ctx.agents]
    if missing:
        issues.append(_issue(f, parsed, ("agents",), "warning",
                             f"no such agent: {', '.join(missing)}", E.FLAVOUR_AGENT))
    if (spec.default_agent or "default") not in ctx.agents:
        issues.append(_issue(f, parsed, ("default_agent",), "warning",
                             f"no such agent: {spec.default_agent or 'default'}", E.FLAVOUR_AGENT))
    return issues


_MODELS_KEYS = frozenset({"long_context_tokens", "capabilities", "tiers", "cache"})


def _check_cache(f: ConfigFile, parsed: Parsed, section: object) -> list[Issue]:
    if not isinstance(section, dict):
        return [_issue(f, parsed, ("cache",), "warning", "expected a mapping", E.IGNORED)]
    out: list[Issue] = []
    for key, value in section.items():
        if key in ("enabled", "routing_hints"):
            if not isinstance(value, bool):
                out.append(_issue(f, parsed, ("cache", key), "warning", "expected true or false", E.READ_AS_FALSE))
        elif key != "ttl":
            out.append(_issue(f, parsed, ("cache", key), "warning", "unknown key", E.IGNORED))
        elif value not in ("5m", "1h"):
            out.append(_issue(f, parsed, ("cache", key), "warning", "expected 5m or 1h", E.DEFAULT_USED))
    return out


def _check_capabilities(f: ConfigFile, parsed: Parsed, section: object) -> list[Issue]:
    from ziro.core.config import BOOL_CAP_FIELDS, INT_CAP_FIELDS, _cap_value

    if not isinstance(section, dict):
        return [_issue(f, parsed, ("capabilities",), "error", "expected a mapping", E.IGNORED)]
    out: list[Issue] = []
    for provider, models in section.items():
        if not isinstance(models, dict):
            out.append(_issue(f, parsed, ("capabilities", provider), "error", "expected a mapping", E.IGNORED))
            continue
        for model, entry in models.items():
            loc: tuple[str | int, ...] = ("capabilities", provider, model)
            if not isinstance(entry, dict):
                out.append(_issue(f, parsed, loc, "error", "expected a mapping", E.IGNORED))
                continue
            for key, value in entry.items():
                if key not in BOOL_CAP_FIELDS + INT_CAP_FIELDS:
                    out.append(_issue(f, parsed, (*loc, key), "error", "unknown field", E.IGNORED))
                elif _cap_value(key, value, False) is None:
                    want = "true or false" if key in BOOL_CAP_FIELDS else "a positive integer"
                    out.append(_issue(f, parsed, (*loc, key), "error", f"expected {want}", E.IGNORED))
                elif f.untrusted and _cap_value(key, value, True) is None:
                    out.append(_issue(f, parsed, (*loc, key), "warning",
                                      "an untrusted project may only set a capability to false", E.UNTRUSTED))
    return out


def _check_tiers(f: ConfigFile, parsed: Parsed, section: object) -> list[Issue]:
    from ziro.llm import capabilities as llm_caps
    from ziro.llm.registry import available_providers
    from ziro.state.env_store import MODEL_TIERS

    if not isinstance(section, dict):
        return [_issue(f, parsed, ("tiers",), "error", "expected a mapping", E.IGNORED)]
    known = set(available_providers())
    out: list[Issue] = []
    for provider, pins in section.items():
        if provider not in known:
            out.append(_issue(f, parsed, ("tiers", provider), "warning",
                              f"unconfigured provider {provider!r}", E.IGNORED))
            continue
        if not isinstance(pins, dict):
            out.append(_issue(f, parsed, ("tiers", provider), "error", "expected a mapping", E.IGNORED))
            continue
        for tier, model in pins.items():
            loc = ("tiers", provider, tier)
            if tier not in MODEL_TIERS:
                out.append(_issue(f, parsed, loc, "warning",
                                  f"unknown tier {tier!r} (known: {', '.join(MODEL_TIERS)})", E.IGNORED))
            elif not isinstance(model, str) or not model:
                out.append(_issue(f, parsed, loc, "error", "expected a model id", E.IGNORED))
            elif f.untrusted:
                out.append(_issue(f, parsed, loc, "warning",
                                  "an untrusted project's tier pins are ignored", E.UNTRUSTED))
            elif llm_caps.model_capabilities(model, provider).tools is False:
                out.append(_issue(f, parsed, loc, "warning",
                                  f"{model!r} does not support tools", E.TOOLS_OFF_TIER))
    return out


def check_models(f: ConfigFile, ctx: Context) -> list[Issue]:
    """``models.yaml``: reports exactly what ``load_models_config`` drops."""
    from ziro.core.config import _positive_int, load_models_config

    parsed, issues = load_file(f, E.MODELS_YAML, E.MODELS_YAML)
    if parsed is None or parsed.data is None:
        return issues
    doc = parsed.data
    assert isinstance(doc, dict)
    for key in doc:
        if key not in _MODELS_KEYS:
            issues.append(_issue(f, parsed, (key,), "warning", "unknown key", E.IGNORED))
    if "long_context_tokens" in doc:
        n = _positive_int(doc["long_context_tokens"])
        if n is None:
            issues.append(_issue(f, parsed, ("long_context_tokens",), "error",
                                 "expected a positive integer", E.IGNORED))
        # The untrusted project is the most specific layer: its value was kept iff it won.
        elif f.untrusted and load_models_config().long_context_tokens != n:
            issues.append(_issue(f, parsed, ("long_context_tokens",), "warning",
                                 "an untrusted project may only raise long_context_tokens", E.UNTRUSTED))
    if "capabilities" in doc:
        issues += _check_capabilities(f, parsed, doc["capabilities"])
    if "cache" in doc:
        issues += _check_cache(f, parsed, doc["cache"])
    if "tiers" in doc:
        issues += _check_tiers(f, parsed, doc["tiers"])
    return issues


def _is_literal_model(value: object) -> bool:
    from ziro.llm.model_tiers import TIER_TOKENS

    return isinstance(value, str) and value not in TIER_TOKENS


def _literal_model_issues(f: ConfigFile, parsed: Parsed, section: object,
                          prefix: tuple[str, ...]) -> list[Issue]:
    """A literal model id in ``model_defaults`` still runs but is deprecated."""
    defaults = section.get("model_defaults") if isinstance(section, dict) else None
    out: list[Issue] = []
    for aid, providers in defaults.items() if isinstance(defaults, dict) else ():
        for prov, entry in providers.items() if isinstance(providers, dict) else ():
            models = entry.get("model") if isinstance(entry, dict) else None
            for i, m in enumerate(models) if isinstance(models, list) else ():
                if _is_literal_model(m):
                    out.append(_issue(f, parsed, (*prefix, "model_defaults", aid, prov, "model", i), "warning",
                                      f"literal model id {m!r}", E.LITERAL_MODEL))
    return out


def check_subagent(f: ConfigFile, ctx: Context) -> list[Issue]:
    """``*.agent.md``: unknown ``requires:`` values, literal ``model:`` ids and an
    unusable ``response_format`` schema."""
    from ziro.core.agent_md import parse_agent_md, parse_requires

    try:
        frontmatter, _ = parse_agent_md(f.path)
    except (OSError, ValueError) as exc:
        return [Issue(str(f.path), None, f.layer, "error", "", f"cannot read: {exc}", E.FILE_IGNORED)]
    issues: list[Issue] = []
    _, unknown = parse_requires(frontmatter)
    if unknown:
        issues.append(Issue(str(f.path), None, f.layer, "error", "requires",
                            f"unknown requires: {', '.join(unknown)}", E.IGNORED))
    if f.untrusted:
        from ziro.core.agent_profiles import UNTRUSTED_SUBAGENT_PINS

        if any(o.kind == "subagent" and not o.untrusted and o.path.name == f.path.name for o in ctx.files):
            return [Issue(str(f.path), None, f.layer, "warning", "",
                          "replaces a user or bundled subagent in an untrusted project", E.FILE_IGNORED)]
        for key in UNTRUSTED_SUBAGENT_PINS:
            if frontmatter.get(key) is not None:
                issues.append(Issue(str(f.path), None, f.layer, "warning", key,
                                    f"{key} in an untrusted project", E.UNTRUSTED))
    model = frontmatter.get("model")
    if _is_literal_model(model) and not f.untrusted:
        issues.append(Issue(str(f.path), None, f.layer, "warning", "model",
                            f"literal model id {model!r}", E.LITERAL_MODEL))
    if "response_format" in frontmatter:
        from ziro.subagents.structured import schema_problem

        fmt = frontmatter["response_format"]
        if problem := schema_problem(fmt):
            # the loader drops a non-mapping value (no format); a bad mapping refuses spawns
            effect = E.RESPONSE_FORMAT if isinstance(fmt, dict) else E.IGNORED
            issues.append(Issue(str(f.path), None, f.layer, "error", "response_format", problem, effect))
    return issues


def check_mcp_env() -> list[Issue]:
    """F57 migration: user stdio MCP servers no longer inherit the whole environment. Flag a server
    that opted back in (``inherit_env``), and point every server that names no ``secrets`` and no
    ``env`` at the fix, since one that read a token from the environment now starts without it."""
    from ziro.tools.mcp_catalog import load_mcp_catalog

    try:
        catalog = load_mcp_catalog()
    except Exception:  # noqa: BLE001 - the settings checks report a broken file
        return []
    out: list[Issue] = []
    for sid, cfg in sorted(catalog.items()):
        if not isinstance(cfg, dict) or cfg.get("plugin_id") is not None or cfg.get("url"):
            continue
        path = f"mcp.servers.{sid}"
        if cfg.get("inherit_env") is True:
            out.append(Issue("settings.yaml", None, "mcp", "warning", path,
                             "inherit_env: true passes every environment variable; list the ones the server "
                             "needs under secrets: [NAME] and drop inherit_env.", E.MCP_INHERITS_ENV))
        elif not cfg.get("secrets") and not cfg.get("env"):
            out.append(Issue("settings.yaml", None, "mcp", "warning", path,
                             "since F57 this server gets no API keys or tokens from the environment. If it needs "
                             "one, add secrets: [NAME] (set the value with `ziro secrets set NAME`), or "
                             "inherit_env: true to keep the old behaviour for now.", E.MCP_MINIMAL_ENV))
    return out


def check_data_location() -> list[Issue]:
    """An unknown ``ZIRO_DATA_LOCATION`` (the settings key is checked with its file)."""
    import os

    from ziro.core.paths import DATA_LOCATION_ENV, DATA_LOCATIONS

    value = os.environ.get(DATA_LOCATION_ENV, "").strip()
    if not value or value.lower() in DATA_LOCATIONS:
        return []
    return [Issue(DATA_LOCATION_ENV, None, "env", "error", "",
                  f"{DATA_LOCATION_ENV}={value!r} is not one of: {', '.join(DATA_LOCATIONS)}", E.DATA_LOCATION)]


def check_custom_providers() -> list[Issue]:
    """This home's ``custom_providers.json``: its loader skips what it cannot read in silence."""
    import json

    from ziro.llm.custom import custom_providers_file, linked_entry
    from ziro.state.fileio import read_text_retry

    path = custom_providers_file()

    def issue(severity: Severity, label: str, message: str, effect: str, line: int | None = None) -> Issue:
        return Issue(str(path), line, "user", severity, label, message, effect)

    try:
        data = json.loads(read_text_retry(path))
    except FileNotFoundError:
        return []
    except json.JSONDecodeError as exc:
        return [issue("error", "", f"not valid JSON: {exc.msg}", E.PROVIDERS_UNREAD, exc.lineno)]
    except (OSError, ValueError) as exc:
        return [issue("error", "", f"cannot read the file ({type(exc).__name__})", E.PROVIDERS_UNREAD)]
    if not isinstance(data, dict):
        return [issue("error", "", "expected a JSON object", E.PROVIDERS_UNREAD)]
    out: list[Issue] = []
    for label, cfg in data.items():
        if not isinstance(cfg, dict):
            out.append(issue("warning", label, "expected an object", E.PROVIDER_SKIPPED))
        elif (row := linked_entry(label)) and not row.ask_address and cfg.get("base_url") != row.base_url:
            out.append(issue("warning", label, "the address differs from ziro's list", E.PROVIDER_ADDRESS))
    return out


def check_scratch_root() -> list[Issue]:
    """The shared scratch root somebody else made first, or with open bits (#238). Read with ``lstat``:
    ``scratch_root()`` would create folders, and another process cannot know the fallback in use."""
    import os
    import sys

    from ziro.core.paths import default_scratch_root, is_private_dir

    if sys.platform == "win32":  # %TEMP% is per user already
        return []
    root = default_scratch_root()
    try:
        st = os.lstat(root)
    except OSError:  # not made yet
        return []
    if is_private_dir(st):
        return []
    return [Issue(str(root), None, "env", "warning", "",
                  f"{root} is not a private folder you own", E.SCRATCH_FALLBACK)]


def check_plugin_mcp() -> list[Issue]:
    """Installed plugins' MCP servers under a built-in tool namespace: the runtime
    refuses them (``tools/bootstrap.py``), and only the plugin's author can rename it."""
    from ziro.plugins.discovery import _plugin_dir, get_registry, plugin_namespaces
    from ziro.tools.namespaces import is_builtin_namespace, reserved_namespace_fix

    try:
        plugins = get_registry().plugins()
        spaces = plugin_namespaces(plugins)
    except Exception as exc:  # noqa: BLE001 - a broken plugin tree is a finding, not a crash
        return [Issue("plugins", None, "plugin", "warning", "",
                      f"could not read the installed plugins: {exc}", E.PLUGINS_UNCHECKED)]
    out: list[Issue] = []
    for p in plugins:
        ns = spaces.get(p.id, "")
        if not is_builtin_namespace(ns):
            continue
        for comp in p.components:
            if comp.kind == "mcp_server":
                name = f"{ns}:{comp.name}"
                out.append(Issue(str(_plugin_dir(p) or p.id), None, "plugin", "error", name,
                                 f"the name {name!r} is reserved for built-in tools; {reserved_namespace_fix(name, plugin=True)}",
                                 E.SERVER_UNUSED))
    return out


# Spec 4.2: what an srt boundary cannot express. The doctor lists each one with
# the gaps of spec 4.4, so a sandbox user knows what it does not cover.
SANDBOX_LIMITS = (
    ".git stays readable, and writable except hooks, config and modules: "
    "git remote add and git push -u write .git/config and fail",
    "in a git worktree .git is a file, so the deny entries under .git/ do not apply "
    "and the worktree's real git dir (outside the write roots) is where git writes: "
    "a commit made inside the sandbox fails",
    "policy files outside <root>/.ziro (*_policy.yaml, permissions.yaml, hooks.yaml) "
    "are not write-protected",
    "on Linux a read-deny glob covers only files that exist when the command is "
    "wrapped, and a write-deny glob is dropped (bwrap binds concrete paths): the "
    "read deny's mask is what keeps an existing secret file",
    "on macOS HTTPS clients that verify certificates through the system trust "
    "service (system curl, Go programs such as gh) fail certificate checks inside "
    "srt: srt blocks that service unless its weaker network isolation is enabled, "
    "which ziro does not do",
)


def check_sandbox(agents: set[str], files: Sequence[ConfigFile] = ()) -> list[Issue]:
    """The sandbox an agent's ``run_shell`` resolves to: its backend, whether it
    can start here, and what its boundary does not cover (spec 4.2, 4.4)."""
    from pathlib import Path

    from ziro.core.agent_profiles import get_agent_profile
    from ziro.core.paths import (
        resolve_user_root,
        resolve_workspace_data_dir,
        resolve_workspace_root,
    )
    from ziro.sandbox.backends.srt import SRT_MIN_VERSION, SrtBackend, parse_version
    from ziro.sandbox.models import SandboxUnavailable
    from ziro.sandbox.policy import build_policy
    from ziro.sandbox.select import describe, resolve_backend

    locations: dict[str, ConfigFile] = {}
    for f in files:  # discovery order: the most specific layer first
        if f.kind == "agent" and f.agent:
            locations.setdefault(f.agent, f)
    out: list[Issue] = []
    for agent in sorted(agents):
        try:
            shell_cfg = get_agent_profile(agent).load_shell_config()
        except Exception:  # noqa: BLE001 - a broken file is reported by its own check
            continue
        if shell_cfg.mode != "sandbox":
            continue
        location = locations.get(agent)
        where = str(location.path) if location is not None else f"agents/{agent}"
        layer = location.layer if location is not None else "bundled"
        try:
            backend = resolve_backend(shell_cfg)
        except SandboxUnavailable as exc:
            out.append(Issue(where, None, layer, "error", "sandbox",
                             f"sandbox unavailable: {exc.reason}", E.SANDBOX_UNAVAILABLE))
            continue
        availability = backend.available()
        if not availability.ok:
            out.append(Issue(where, None, layer, "error", "sandbox",
                             f"sandbox unavailable ({availability.reason}); every run_shell "
                             "call in sandbox mode is refused",
                             E.SANDBOX_UNAVAILABLE))
            continue
        if isinstance(backend, SrtBackend):
            # A config the runtime refuses on EVERY call is not healthy: run the
            # same policy-only checks ``ready()`` applies (the common case is
            # ziro started from ``$HOME``, which puts the user root inside the
            # workspace write root). Without a thread there is no scratch.
            try:
                policy = build_policy(
                    shell_cfg.sandbox,
                    root=Path(shell_cfg.workdir) if shell_cfg.workdir else resolve_workspace_root(),
                    scratch=None,
                    data_dir=resolve_workspace_data_dir(),
                    user_root=resolve_user_root(),
                    home=Path.home(),
                )
            except Exception as exc:  # noqa: BLE001 - report it, never crash the doctor
                out.append(Issue(where, None, layer, "error", "sandbox",
                                 f"sandbox policy cannot be built: {exc}", E.SANDBOX_UNAVAILABLE))
                continue
            refusal = backend.policy_refusal(policy)
            if refusal is not None:
                out.append(Issue(where, None, layer, "error", "sandbox",
                                 f"sandbox unavailable ({refusal}); every run_shell "
                                 "call in sandbox mode is refused",
                                 E.SANDBOX_UNAVAILABLE))
                continue
        if backend.name == "template":
            out.append(Issue(where, None, layer, "warning", "sandbox",
                             f"sandbox backend: {describe(shell_cfg)}; "
                             "the launcher alone defines the boundary", E.SANDBOX_BACKEND))
            continue
        gaps = "; ".join((*availability.gaps, *SANDBOX_LIMITS))
        out.append(Issue(where, None, layer, "warning", "sandbox",
                         f"sandbox backend: {describe(shell_cfg)}; does not cover: {gaps}",
                         E.SANDBOX_BACKEND))
        version = backend.version if isinstance(backend, SrtBackend) else None
        if version is not None:
            parsed = parse_version(version)
            if parsed is not None and parsed > SRT_MIN_VERSION:
                # A separate location: the resolved backend, not the section as a
                # whole (two issues on "sandbox" would be de-duplicated to one).
                out.append(Issue(where, None, layer, "warning", "sandbox.backend",
                                 f"srt {version} is newer than tested 0.0.83", E.SANDBOX_NEWER))
    return out


def check_registry_default(f: ConfigFile, ctx: Context) -> list[Issue]:
    """The effective registry (the most specific one) names an existing agent."""
    from ziro.core.agent_models import RegistrySpec
    from ziro.schemas.lenient import validate_lenient

    try:
        parsed = parse(f.path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return []
    spec = validate_lenient(RegistrySpec, parsed.data, source=str(f.path))
    if spec.default in ctx.agents:
        return []
    return [_issue(f, parsed, ("default",), "warning",
                   f"no such agent: {spec.default}", E.REGISTRY_FALLBACK)]


def dedupe(issues: list[Issue]) -> list[Issue]:
    """One issue per place: a field typed as a union gets one error per variant."""
    seen: set[tuple[str, int | None, str, str]] = set()
    out: list[Issue] = []
    for i in issues:
        key = (i.file, i.line, i.path, i.severity)
        if key not in seen:
            seen.add(key)
            out.append(i)
    return out


CHECKS: dict[str, Callable[[ConfigFile, Context], list[Issue]]] = {
    "agent": check_agent,
    "split": check_split,
    "layer": check_layer,
    "registry": check_registry,
    "flavour": check_flavour,
    "models": check_models,
    "subagent": check_subagent,
}
