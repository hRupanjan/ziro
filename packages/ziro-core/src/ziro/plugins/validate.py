"""``ziro plugin validate``: a pure, read-only analysis of a plugin or marketplace tree.

Strict checks layered on PR 1's lenient parser (D19: standalone, no ``ziro config doctor``
integration). The plugin tree is untrusted input: the validator never executes plugin code,
never extracts a bundle, never runs a hook or a monitor and never raises on hostile input;
a crash becomes a reported error. Messages are built from ASCII literals plus the user's
own names and paths; the renderer sanitizes those before printing.

Reserved plugin names come only from the vendor policy (D102): this module holds no
vendor name of its own.
"""

from __future__ import annotations

import ipaddress
import json
import re
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ziro.plugins import cc_settings
from ziro.plugins.adapters.import_claude_code import import_claude_code
from ziro.plugins.manifest import load_manifest
from ziro.plugins.models import PluginComponent, PluginOrigin, PluginSource
from ziro.plugins.user_config import parse_user_config
from ziro.plugins.vendor_policy import load_vendor_policy

Level = Literal["error", "warning", "note"]
Result = Literal["passed", "passed_with_warnings", "failed"]

SUMMARY: dict[Result, str] = {
    "passed": "Validation passed",
    "passed_with_warnings": "Validation passed with warnings",
    "failed": "Validation failed",
}
_RANK: dict[Result, int] = {"passed": 0, "passed_with_warnings": 1, "failed": 2}


@dataclass(frozen=True)
class Finding:
    level: Level
    message: str


@dataclass
class ValidationReport:
    kind: Literal["plugin", "marketplace"]
    path: Path
    name: str = ""
    findings: list[Finding] = field(default_factory=list)

    def add(self, level: Level, message: str) -> None:
        """Record a finding; a message already present keeps its first level."""
        if all(f.message != message for f in self.findings):
            self.findings.append(Finding(level, message))

    def _of(self, level: Level) -> list[str]:
        return [f.message for f in self.findings if f.level == level]

    @property
    def errors(self) -> list[str]:
        return self._of("error")

    @property
    def warnings(self) -> list[str]:
        return self._of("warning")

    @property
    def notes(self) -> list[str]:
        return self._of("note")

    def result(self, *, strict: bool = False) -> Result:
        if self.errors or (strict and self.warnings):
            return "failed"
        return "passed_with_warnings" if self.warnings else "passed"


def overall(reports: Sequence[ValidationReport], *, strict: bool = False) -> Result:
    """The worst result of the reports (``passed`` for none)."""
    worst: Result = "passed"
    for r in reports:
        res = r.result(strict=strict)
        if _RANK[res] > _RANK[worst]:
            worst = res
    return worst


_SEP_RUN = re.compile(r"[\s_.\-]+")
_BAD_CHARS = re.compile(r"[\s@:/\\\x00-\x1f\x7f‎‏‪-‮⁦-⁩]")
_KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def check_name(name: str, *, what: str = "Plugin", reserved: bool = True) -> list[Finding]:
    """The name rules: characters and reserved names are errors, non-kebab and a brand word
    elsewhere are warnings. ``what`` words the empty, character and kebab messages."""
    if not name.strip():
        return [Finding("error", f"{what} name is empty")]
    out: list[Finding] = []
    if _BAD_CHARS.search(name):
        out.append(Finding("error", f'{what} name "{name}" must not contain spaces, "@", ":", '
                                    "path separators, control or bidi characters"))
    if reserved:
        rules = load_vendor_policy().reserved_plugin_names  # D102: the only source of vendor names
        norm = _SEP_RUN.sub("-", name.strip().lower()).strip("-")
        words = set(norm.split("-"))
        if (norm in rules.error_exact or norm.startswith(rules.error_prefixes)
                or ("official" in words and words & rules.official_with)):
            out.append(Finding("error", f'Plugin name "{name}" is reserved: it passes as one of Anthropic\'s own'))
        elif words & rules.warning_words:
            out.append(Finding("warning", f'Plugin name "{name}" reads as one of Anthropic\'s own'))
    if not _KEBAB.match(name):
        out.append(Finding("warning", f'{what} name "{name}" is not kebab-case '
                                      "(lowercase letters, digits and single hyphens)"))
    return out


PLUGIN_JSON_AT_ROOT = "plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json"
CLAUDE_MD_AT_ROOT = "CLAUDE.md at the plugin root is not loaded as project context"
SKILL_NAME_FOLDER = (
    'skills.{folder}: name "{name}" differs from its folder name; '
    "Claude Code uses the name, the Agent Skills standard requires them to match"
)
NO_MANIFEST = "No .claude-plugin/plugin.json: the plugin loads by its default layout and is named after its directory"

KNOWN_MANIFEST_KEYS = frozenset({
    "$schema", "name", "version", "description", "author", "homepage", "repository", "license",
    "keywords", "displayName", "skills", "commands", "agents", "hooks", "mcpServers", "lspServers",
    "outputStyles", "themes", "workflows", "userConfig", "channels", "dependencies", "defaultEnabled",
    "settings", "experimental",
})

MAX_JSON_BYTES = 1024 * 1024  # a manifest or marketplace file is a few KB; more is not read

_ERROR_MARKERS = ("path escapes plugin directory", "path not found", 'path must start with "./"',
                  "path must be a string", "is not a valid URL",
                  "has conflicting manifests", "headers are not supported")
_WARNING_MARKERS = ("folder is ignored because the manifest sets", PLUGIN_JSON_AT_ROOT,
                    "is shadowed by a skill of the same name")


def classify_import_note(message: str, *, from_manifest: bool) -> Level:
    """The level of a PR 1 to 6 import string: the loader dropped the thing (error), a
    precedence or placement quirk (warning), or a Ziro support note (note)."""
    if any(m in message for m in _ERROR_MARKERS):
        return "error"
    if any(m in message for m in _WARNING_MARKERS):
        return "warning"
    return "error" if from_manifest else "note"


def read_json_capped(path: Path) -> tuple[object, str | None]:
    """Read a JSON file as an untrusted input: size capped, never raises.

    Returns ``(value, None)`` or ``(None, reason)``. A nesting that overflows the parser's
    stack (RecursionError) is a reason, not a crash.
    """
    name = path.name
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            return None, f"{name} is larger than {MAX_JSON_BYTES} bytes and is not read"
        with path.open("rb") as fh:
            raw = fh.read(MAX_JSON_BYTES + 1)
        return json.loads(raw.decode("utf-8")), None
    except json.JSONDecodeError as exc:
        return None, f"{name} is not valid JSON: {exc.msg} at line {exc.lineno} column {exc.colno}"
    except RecursionError:
        return None, f"{name} is nested too deeply to read"
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return None, f"{name} could not be read: {type(exc).__name__}"


def _origin_for(plugin_dir: Path) -> PluginOrigin:
    """``claude-code`` for a tree inside the Claude Code config dir (honors CLAUDE_CONFIG_DIR,
    D67/D85), so a bundle of that install is read against the Ziro data dir (D81), never ``~/.claude``."""
    try:
        if plugin_dir.resolve().is_relative_to(cc_settings.user_settings_dir().resolve()):
            return "claude-code"
    except (OSError, RuntimeError, ValueError):
        pass
    return "marketplace"


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _manifest_findings(raw: dict[str, object], report: ValidationReport) -> None:
    for key in sorted(k for k in raw if k not in KNOWN_MANIFEST_KEYS):
        report.add("warning", f'Unknown top-level field "{key}" in plugin.json')
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        report.add("error", 'plugin.json: missing required field "name"')
    for field_name in ("version", "description", "author"):
        if not raw.get(field_name):
            report.add("warning", f'plugin.json has no "{field_name}"')


def validate_plugin_dir(plugin_dir: Path) -> ValidationReport:
    """Validate one plugin directory. Pure and read-only; never raises."""
    report = ValidationReport(kind="plugin", path=plugin_dir, name=plugin_dir.name)
    try:
        _validate_plugin_dir(plugin_dir, report)
    except Exception as exc:  # noqa: BLE001 - hostile input must become a reported error
        report.add("error", f"Import failed: {type(exc).__name__}: {exc}")
    return report


def _validate_plugin_dir(plugin_dir: Path, report: ValidationReport) -> None:
    shown = plugin_dir.as_posix()
    if not plugin_dir.exists():
        report.add("error", f"{shown} does not exist")
        return
    if not plugin_dir.is_dir():
        report.add("error", f"{shown} is not a plugin or marketplace directory")
        return
    manifest_path = plugin_dir / ".claude-plugin" / "plugin.json"
    has_manifest = _is_file(manifest_path)
    if has_manifest:
        try:
            too_big = manifest_path.stat().st_size > MAX_JSON_BYTES
        except OSError:
            too_big = False
        if too_big:  # load_manifest reads without a cap, so an oversized file is refused first
            report.add("error", f"plugin.json is larger than {MAX_JSON_BYTES} bytes and is not read")
            return
    manifest, merrs = load_manifest(plugin_dir)
    raw: dict[str, object] | None = None
    if not has_manifest:
        report.add("note", NO_MANIFEST)
    elif manifest is not None:
        data, reason = read_json_capped(manifest_path)
        if isinstance(data, dict):
            raw = data
            _manifest_findings(raw, report)
        elif reason:
            report.add("error", reason)
    named = raw.get("name") if raw is not None else None
    if isinstance(named, str) and named.strip():
        report.name = named
    if raw is None or named:  # a manifest without a name has its error already
        for finding in check_name(report.name):
            report.add(finding.level, finding.message)
    if _is_file(plugin_dir / "plugin.json"):
        report.add("warning", PLUGIN_JSON_AT_ROOT)
    if _is_file(plugin_dir / "CLAUDE.md"):
        report.add("warning", CLAUDE_MD_AT_ROOT)
    declared: set[str] = set()
    if raw is not None and "userConfig" in raw:
        schema, uerrs = parse_user_config(raw["userConfig"])
        declared = set(schema)
        for message in uerrs:
            report.add("error", message)
    for message in merrs:
        report.add(classify_import_note(message, from_manifest=True), message)
    try:
        plugin = import_claude_code(
            plugin_dir, source=PluginSource(kind="local", locator=str(plugin_dir)), scope="user",
            origin=_origin_for(plugin_dir),
        )
    except Exception as exc:  # noqa: BLE001 - the importer's failure is a finding
        report.add("error", f"Import failed: {type(exc).__name__}: {exc}")
        return
    for message in plugin.import_errors:
        report.add(classify_import_note(message, from_manifest=False), message)
    _check_hooks(plugin.components, report)
    _check_mcp(plugin.components, declared, report)
    _check_skills(plugin.components, plugin_dir, report)


_ROOT_VAR = "${CLAUDE_PLUGIN_ROOT}"


def has_unquoted_plugin_root(command: str) -> bool:
    """Does the shell command hold ``${CLAUDE_PLUGIN_ROOT}`` outside any quotes? A path with a
    space breaks it. Single and double quote state is tracked left to right; a backslash outside
    single quotes skips the next character."""
    quote: str | None = None
    i = 0
    while i < len(command):
        c = command[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote is None and command.startswith(_ROOT_VAR, i):
            return True
        if c in ("'", '"') and quote in (None, c):
            quote = None if quote == c else c
        i += 1
    return False


def _check_hooks(components: Sequence[PluginComponent], report: ValidationReport) -> None:
    for comp in components:
        if comp.kind != "hook":
            continue
        payload = comp.payload
        args = payload.get("args")
        if (isinstance(args, list) and args) or str(payload.get("shell", "")).lower() == "powershell":
            continue  # exec form and PowerShell do not word-split the path
        command = payload.get("command")
        if isinstance(command, str) and has_unquoted_plugin_root(command):
            report.add("warning", f'hooks.{payload.get("cc_event", "")}: {_ROOT_VAR} is unquoted in '
                                  f'"{command[:60]}"; wrap it in double quotes')


_USER_CONFIG_REF = re.compile(r"\$\{user_config\.([A-Za-z0-9_]+)\}")
_CRED_SCHEME = re.compile(r"(?i)^(bearer|basic|token)\s+\S{8,}$")
_CRED_NAME = re.compile(r"(?i)auth|token|key|secret|password")
_CRED_VALUE = re.compile(r"[A-Za-z0-9._~+/=_\-]{16,}")
_WEB_SCHEMES = ("http", "https", "ws", "wss")


def _is_loopback(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check_url(name: str, url: str, report: ValidationReport) -> None:
    if "${" in url:  # a template such as ${SIA_MCP_URL:-https://...} is resolved at load time
        return
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        parts, host = None, ""
    if parts is None or parts.scheme.lower() not in _WEB_SCHEMES or not host:
        report.add("error", f'mcpServers.{name}: url "{url}" is not an absolute URL')
    elif parts.scheme.lower() in ("http", "ws") and not _is_loopback(host):
        report.add("warning", f'mcpServers.{name}: url uses {parts.scheme.lower()}:// to non-loopback '
                              f'host "{host}"; traffic is not encrypted')


def _check_headers(name: str, headers: dict[object, object], report: ValidationReport) -> None:
    for header, value in headers.items():
        if not isinstance(header, str) or not isinstance(value, str) or "${" in value:
            continue
        if _CRED_SCHEME.match(value) or (_CRED_NAME.search(header) and _CRED_VALUE.fullmatch(value)):
            report.add("warning", f'mcpServers.{name}: header "{header}" looks like a literal credential; '
                                  "use ${user_config.KEY} or an environment variable")


def _check_mcp(components: Sequence[PluginComponent], declared: set[str], report: ValidationReport) -> None:
    for comp in components:
        if comp.kind != "mcp_server":
            continue
        name = comp.name
        cfg = comp.payload.get("config")
        if not isinstance(cfg, dict) or ("command" not in cfg and "url" not in cfg):
            report.add("error", f'mcpServers.{name}: entry has neither "command" nor "url" and is not loaded')
            continue
        try:
            for key in dict.fromkeys(_USER_CONFIG_REF.findall(json.dumps(cfg, default=str))):
                if key not in declared:
                    report.add("error", f"mcpServers.{name}: ${{user_config.{key}}} names an undeclared userConfig option")
        except (RecursionError, ValueError, TypeError):
            continue  # a config nested beyond the encoder's reach: nothing more to check
        url = cfg.get("url")
        if isinstance(url, str) and "command" not in cfg:
            _check_url(name, url, report)
        headers = cfg.get("headers")
        if isinstance(headers, dict):
            _check_headers(name, headers, report)


def _check_skills(components: Sequence[PluginComponent], plugin_dir: Path, report: ValidationReport) -> None:
    """D86: open-standard frontmatter findings, all warnings (Claude Code accepts both forms).

    The rules live in PR 2's single parser; this only relays them. The name-versus-folder check is
    the validator's own because ``validate_open_standard`` sees the frontmatter, not the folder (D104).
    """
    from ziro.skills.frontmatter import validate_open_standard

    for comp in components:
        if comp.kind != "skill":
            continue
        fm = comp.payload.get("frontmatter")
        if not isinstance(fm, Mapping):
            continue
        folder = str(comp.payload.get("skill_id") or Path(comp.path).parent.name or plugin_dir.name)
        try:
            messages = validate_open_standard(fm)
        except Exception as exc:  # noqa: BLE001 - hostile frontmatter is a finding, not a crash
            messages = [f"frontmatter could not be checked ({type(exc).__name__})"]
        for message in messages:
            report.add("warning", f"skills.{folder}: {message}")
        name = fm.get("name")
        if isinstance(name, str) and name and name != folder:
            report.add("warning", SKILL_NAME_FOLDER.format(folder=folder, name=name))
