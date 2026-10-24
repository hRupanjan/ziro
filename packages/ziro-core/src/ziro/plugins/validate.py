"""``ziro plugin validate``: a pure, read-only analysis of a plugin or marketplace tree.

Strict checks layered on PR 1's lenient parser (D19: standalone, no ``ziro config doctor``
integration). The plugin tree is untrusted input: the validator never executes plugin code,
never extracts a bundle, never runs a hook or a monitor and never raises on hostile input;
a crash becomes a reported error. Messages are built from ASCII literals plus the user's
own names and paths; ``ValidationReport.add`` sanitizes every message at the source (ASCII
only, no control or bidi characters, bounded length), so any consumer can print it as is.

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

from ziro.core.readonly import MAX_FILE_BYTES, UnsafeFile, read_capped, read_only
from ziro.plugins import cc_settings
from ziro.plugins.adapters.import_claude_code import import_claude_code
from ziro.plugins.bundles import bundle_ref
from ziro.plugins.inline import SYNTHETIC_MARKETS, name_problem
from ziro.plugins.manifest import COMPONENT_KEYS, load_manifest
from ziro.plugins.marketplace import (
    MARKETPLACE_JSON_LOCATIONS,
    MAX_MARKETPLACE_JSON_BYTES,
    MAX_RENAME_HOPS,
)
from ziro.plugins.models import PluginComponent, PluginOrigin, PluginSource
from ziro.plugins.user_config import parse_user_config
from ziro.plugins.text import printable_ascii
from ziro.plugins.vendor_policy import load_vendor_policy, plugin_name_verdict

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


# A hostile tree can make one finding per entry with plugin-provided text in each: both the
# length of a message and the number of findings per level are bounded.
MAX_MESSAGE_CHARS = 400
MAX_FINDINGS_PER_LEVEL = 1000


@dataclass
class ValidationReport:
    kind: Literal["plugin", "marketplace"]
    path: Path
    name: str = ""
    findings: list[Finding] = field(default_factory=list)
    _seen: set[str] = field(default_factory=set, init=False, repr=False, compare=False)
    _counts: dict[str, int] = field(default_factory=dict, init=False, repr=False, compare=False)

    def add(self, level: Level, message: str) -> None:
        """Record a finding; a message already present keeps its first level. The message is made
        printable ASCII first (controls dropped, bidi and surrogates escaped) and bounded."""
        message = printable_ascii(message)
        if len(message) > MAX_MESSAGE_CHARS:
            message = message[:MAX_MESSAGE_CHARS - 3] + "..."
        if message in self._seen:
            return
        if self._counts.get(level, 0) >= MAX_FINDINGS_PER_LEVEL:  # keep the level so the result is unchanged
            more = f"More than {MAX_FINDINGS_PER_LEVEL} {level}s were found; the rest are not shown"
            if more not in self._seen:
                self._seen.add(more)
                self.findings.append(Finding(level, more))
            return
        self._seen.add(message)
        self._counts[level] = self._counts.get(level, 0) + 1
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


_BAD_CHARS = re.compile(r"[\s@:/\\\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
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
        if load_vendor_policy().reserved_plugin_names.fail_closed:  # every name would match: say why instead
            out.append(Finding("error", POLICY_UNAVAILABLE))
        else:
            verdict = plugin_name_verdict(name)  # D102: the one rule, shared with the installer
            if verdict == "error":
                out.append(Finding("error", f'Plugin name "{name}" is reserved: it passes as one of Anthropic\'s own'))
            elif verdict == "warning":
                out.append(Finding("warning", f'Plugin name "{name}" reads as one of Anthropic\'s own'))
    problem = name_problem(name) if what == "Plugin" and not _BAD_CHARS.search(name) else None
    if problem:  # the one rule --plugin-dir applies, so a name it would skip is flagged here
        out.append(Finding("warning", f'Plugin name "{name}" cannot be loaded with --plugin-dir: {problem}'))
    if not _KEBAB.match(name):
        out.append(Finding("warning", f'{what} name "{name}" is not kebab-case '
                                      "(lowercase letters, digits and single hyphens)"))
    return out


POLICY_UNAVAILABLE = "The bundled vendor policy could not be read, so plugin names were not checked for reserved words"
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
    "outputStyles", "themes", "monitors", "workflows", "userConfig", "channels", "dependencies", "defaultEnabled",
    "settings", "experimental",
})

MAX_JSON_BYTES = MAX_FILE_BYTES  # a manifest or marketplace file is a few KB; more is not read

# The loaders word their notes as ``<fixed key> <fixed phrase>[: <user text>]`` or
# ``<user text> <fixed phrase>``: a phrase counts only at its fixed end of the string, so text of
# the plugin inside a note cannot make it read as another kind.
_ERROR_NOTES = re.compile(
    r"^\S+ path (escapes plugin directory|not found|must be a string|must start with \"\./\")"
    r"|^\.claude-plugin/plugin\.json path escapes plugin directory$"
    r"|^Plugin .* has conflicting manifests$|^ws server .*: headers are not supported$"
    r"|^homepage is not a valid URL$"
    r"|^(hooks|mcpServers|lspServers|themes|monitors) file is not valid JSON: ", re.DOTALL)  # the whole file is dropped
_WARNING_NOTES = re.compile(
    r"^Default \S+/ folder is ignored because the manifest sets "
    r"|^command .* is shadowed by a skill of the same name$"
    r"|^\S+ has more than \d+ entries; the rest are not loaded$"
    r"|^\S+ path is nested more than \d+ directories deep; deeper files are not loaded$"
    r"|^Bundled MCP server .*(?<! is not downloaded; reinstall the plugin to fetch it)$", re.DOTALL)


def classify_import_note(message: str, *, from_manifest: bool) -> Level:
    """The level of a PR 1 to 6 import string: the loader dropped the thing (error), a
    precedence or placement quirk or a bundle that is not ready (warning), or a Ziro support
    note (note). A remote bundle that is not downloaded yet is a note: Claude Code fetches it."""
    if _ERROR_NOTES.search(message):
        return "error"
    if message == PLUGIN_JSON_AT_ROOT or _WARNING_NOTES.search(message):
        return "warning"
    return "error" if from_manifest else "note"


def read_json_capped(path: Path, limit: int = MAX_JSON_BYTES) -> tuple[object, str | None]:
    """Read a JSON file as an untrusted input: size capped, never raises.

    Returns ``(value, None)`` or ``(None, reason)``. A nesting that overflows the parser's
    stack (RecursionError) is a reason, not a crash.
    """
    name = path.name
    try:
        return json.loads(read_capped(path, limit).decode("utf-8")), None
    except UnsafeFile as exc:  # too big, or a FIFO or device: refused before it can block
        return None, f"{exc} and is not read"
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


def _dir_name(path: Path) -> str:
    """The name of a directory as typed or resolved: ``Path(".").name`` is empty, so a plugin
    validated from inside itself would be called ``""``. The report keeps the path as typed."""
    try:
        return path.name or path.resolve().name or path.resolve().anchor
    except (OSError, RuntimeError, ValueError):
        return path.name


def validate_plugin_dir(plugin_dir: Path) -> ValidationReport:
    """Validate one plugin directory. Pure and read-only; never raises."""
    report = ValidationReport(kind="plugin", path=plugin_dir, name=_dir_name(plugin_dir))
    with read_only() as too_big:  # nothing is created under the user root, no tree is hashed
        try:
            _validate_plugin_dir(plugin_dir, report)
        except Exception as exc:  # noqa: BLE001 - hostile input must become a reported error
            report.add("error", f"Import failed: {type(exc).__name__}: {exc}")
    for path in too_big:
        try:
            shown = path.relative_to(plugin_dir).as_posix()
        except ValueError:
            shown = path.name
        report.add("error", f"{shown} is larger than {MAX_JSON_BYTES} bytes and is not read")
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
    manifest, merrs = load_manifest(plugin_dir)
    raw: dict[str, object] | None = None
    if not has_manifest:
        report.add("note", NO_MANIFEST)
    elif manifest is not None and _inside(manifest_path, plugin_dir):  # load_manifest checked it; a swap is not read
        data, reason = read_json_capped(manifest_path)
        if isinstance(data, dict):
            raw = data
            _manifest_findings(raw, report)
        elif reason:
            report.add("error", reason)
    named = raw.get("name") if raw is not None else None
    if isinstance(named, str) and named.strip():
        report.name = named
    if not has_manifest or named:  # a manifest that failed or has no name has its error already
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
        if uerrs:  # a broken userConfig has its errors; every reference would be a second one
            declared = {"*"}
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
    for label, check in (("hooks", lambda: _check_hooks(plugin.components, report)),
                         ("mcpServers", lambda: _check_mcp(plugin.components, declared, report)),
                         ("skills", lambda: _check_skills(plugin.components, plugin_dir, report))):
        try:  # one stage failing must not hide the findings of the others
            check()
        except Exception as exc:  # noqa: BLE001 - hostile input is a finding, not a crash
            report.add("error", f"The {label} checks failed: {type(exc).__name__}")


_ROOT_VAR = "${CLAUDE_PLUGIN_ROOT}"


def has_unquoted_plugin_root(command: str) -> bool:
    """Does the shell command hold ``${CLAUDE_PLUGIN_ROOT}`` outside any quotes? A path with a
    space breaks it. Single and double quote state is tracked left to right; a backslash outside
    single quotes skips the next character.

    Known blind spots, pinned by tests and not warned about: a reference inside ``$(...)`` or
    backticks within double quotes counts as quoted (the shell splits inside the substitution),
    a reference in a ``#`` comment or a heredoc body counts as unquoted, and ``$CLAUDE_PLUGIN_ROOT``
    without braces is never looked at."""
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
        from ziro.plugins.fetchers import redact

        shown = redact(re.sub(r"^[^/?#]*@", "***@", url))  # redact() only knows userinfo after a scheme
        report.add("error", f'mcpServers.{name}: url "{shown[:120]}" is not an absolute URL')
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
        if bundle_ref(comp) is not None:  # a .mcpb bundle that is not a ready local archive: the importer's note stands
            continue
        cfg = comp.payload.get("config")
        if not isinstance(cfg, dict) or ("command" not in cfg and "url" not in cfg):
            report.add("error", f'mcpServers.{name}: entry has neither "command" nor "url" and is not loaded')
            continue
        try:
            for key in dict.fromkeys(_USER_CONFIG_REF.findall(json.dumps(cfg, default=str))):
                if key not in declared and "*" not in declared:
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
        folder = str(comp.payload.get("skill_id") or Path(comp.path).parent.name or _dir_name(plugin_dir))
        try:
            messages = validate_open_standard(fm)
        except Exception as exc:  # noqa: BLE001 - hostile frontmatter is a finding, not a crash
            messages = [f"frontmatter could not be checked ({type(exc).__name__})"]
        for message in messages:
            report.add("warning", f"skills.{folder}: {message}")
        name = fm.get("name")
        if isinstance(name, str) and name and name != folder:
            report.add("warning", SKILL_NAME_FOLDER.format(folder=folder, name=name))


# --- marketplace.json ------------------------------------------------------------------------

MARKETPLACE_LOCATIONS = MARKETPLACE_JSON_LOCATIONS  # the runtime's lookup order
KNOWN_MARKETPLACE_KEYS = frozenset({
    "$schema", "name", "owner", "plugins", "description", "metadata", "version", "renames",
    "forceRemoveDeletedPlugins", "allowCrossMarketplaceDependenciesOn",
})
KNOWN_SOURCE_KINDS = frozenset({"github", "git", "url", "git-subdir", "npm", "archive", "command", "local"})


def find_marketplace_file(directory: Path) -> Path | None:
    """The marketplace file of a directory, in lookup order. A symlink counts as present so that
    ``validate_marketplace`` can report one that leaves the tree instead of silently skipping it."""
    for rel in MARKETPLACE_LOCATIONS:
        candidate = directory / rel
        try:
            if candidate.is_file() or candidate.is_symlink():
                return candidate
        except OSError:
            continue
    return None


def _has_dotdot(path: str) -> bool:
    return any(seg == ".." for seg in re.split(r"[\\/]", path))


def _is_remote(src: str) -> bool:
    if src.startswith(("./", ".\\")):
        return False  # a relative path is local whatever its suffix
    return "://" in src or src.startswith("git@") or src.endswith(".git")


def _rename_resolves(start: str, renames: Mapping[str, object], names: set[str],
                     memo: dict[str, bool] | None = None) -> bool:
    """Does the rename chain from ``start`` end at a removed plugin (``null``) or an entry name?
    Iterative and linear: ``memo`` caches per-key answers so a long hostile chain is walked once, and
    the walk stops after ``MAX_RENAME_HOPS`` (the hops the marketplace itself follows), which is
    "does not resolve" because the runtime would not get there either."""

    memo = {} if memo is None else memo
    seen: set[str] = set()
    order: list[str] = []
    cur = start
    ok: bool
    for _hop in range(MAX_RENAME_HOPS + 1):
        if cur in memo:
            ok = memo[cur]
            break
        if cur not in renames:
            ok = cur in names
            break
        if cur in seen:
            ok = False
            break
        seen.add(cur)
        order.append(cur)
        nxt = renames[cur]
        if nxt is None:
            ok = True
            break
        if not isinstance(nxt, str):
            ok = False
            break
        cur = nxt
    else:
        memo[start] = False  # out of hops: later links may still resolve from nearer, so only start is memoised
        return False
    for key in order:
        memo[key] = ok
    return ok


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError, RuntimeError):
        return False


def _local_source_dir(label: str, index: int, src: object, market_dir: Path,
                      report: ValidationReport) -> Path | None:
    """Check one entry's ``source`` and return its directory when it is a local one inside the tree.
    Sources are only checked syntactically: nothing is fetched."""
    from ziro.plugins.manifest import resolve_path

    rel: str | None = None
    if isinstance(src, str):
        if src in ("", ".", "./"):
            return market_dir
        if _has_dotdot(src):
            report.add("error", f'{label}: source must not contain ".."')
            return None
        if _is_remote(src):
            return None
        rel = src
    elif isinstance(src, dict):
        kind = src.get("source")
        if not isinstance(kind, str) or kind not in KNOWN_SOURCE_KINDS:
            report.add("error", f'{label}: unknown source type "{kind if isinstance(kind, str) else ""}"')
            return None
        path = src.get("path")
        if isinstance(path, str) and _has_dotdot(path):
            report.add("error", f'{label}: source must not contain ".."')
            return None
        if kind == "local" and isinstance(path, str):
            if path in ("", ".", "./"):
                return market_dir  # the marketplace directory itself, as for the string form
            rel = path
    else:
        report.add("error", f'plugins[{index}]: "source" must be a string or an object')
        return None
    if rel is None:
        return None
    errs: list[str] = []
    resolved = resolve_path(market_dir, rel, key=f"plugins[{index}].source", errors=errs)
    for message in errs:
        report.add("error" if "escapes" in message else "warning", message)
    return resolved


def _check_entry_version(entry: Mapping[str, object], src_dir: Path, market_dir: Path,
                         report: ValidationReport) -> None:
    version = entry.get("version")
    manifest = src_dir / ".claude-plugin" / "plugin.json"
    if not isinstance(version, str) or not _is_file(manifest) or not _inside(manifest, market_dir):
        return  # a manifest symlinked out of the tree is never read
    data, _reason = read_json_capped(manifest)
    theirs = data.get("version") if isinstance(data, dict) else None
    if not isinstance(theirs, str) or theirs == version:
        return
    try:
        shown = (src_dir / ".claude-plugin").relative_to(market_dir).as_posix()
    except ValueError:
        shown = (src_dir / ".claude-plugin").as_posix()
    report.add("warning", f'Entry declares version "{version}" but {shown}/plugin.json says "{theirs}"')


def _check_entries(entries: list[object], market_dir: Path, report: ValidationReport) -> set[str]:
    names: set[str] = set()
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            report.add("error", f"plugins[{i}]: entry must be an object")
            continue
        missing = False
        for key in ("name", "source"):
            if key not in entry:
                report.add("error", f'plugins[{i}]: missing required field "{key}"')
                missing = True
        if missing:
            continue
        name = entry["name"]
        if not isinstance(name, str):
            report.add("error", f'plugins[{i}]: "name" must be a string')
            continue
        label = f'plugins[{i}] "{name}"'
        for finding in check_name(name):
            report.add(finding.level, finding.message)
        if name in names:
            report.add("error", f'Duplicate plugin name "{name}" in marketplace.json')
        names.add(name)
        src_dir = _local_source_dir(label, i, entry["source"], market_dir, report)
        if src_dir is not None:
            _check_entry_version(entry, src_dir, market_dir, report)
    return names


def validate_marketplace(market_file: Path, *, market_dir: Path) -> ValidationReport:
    """Validate one marketplace file. Pure and read-only: sources are checked syntactically and
    never fetched, nothing outside ``market_dir`` is read, and a hostile file is a finding."""
    report = ValidationReport(kind="marketplace", path=market_dir, name="")
    try:
        _validate_marketplace(market_file, market_dir, report)
    except Exception as exc:  # noqa: BLE001 - hostile input must become a reported error
        report.add("error", f"Import failed: {type(exc).__name__}: {exc}")
    return report


def _validate_marketplace(market_file: Path, market_dir: Path, report: ValidationReport) -> None:
    if not _inside(market_file, market_dir):
        report.add("error", "marketplace.json is a symlink that leaves the directory and is not read")
        return
    data, reason = read_json_capped(market_file, MAX_MARKETPLACE_JSON_BYTES)  # the runtime reader's cap
    if reason:
        report.add("error", reason)
        return
    if not isinstance(data, dict):
        report.add("error", "marketplace.json must hold a JSON object")
        return
    name = data.get("name")
    if isinstance(name, str):
        report.name = name
    if "name" not in data:
        report.add("error", 'marketplace.json: missing required field "name"')
    elif not isinstance(name, str):
        report.add("error", 'marketplace.json: "name" must be a string')
    owner = data.get("owner")
    if not (isinstance(owner, dict) and isinstance(owner.get("name"), str)):
        if market_file.parent.parent.name == ".agents":
            # the Codex format has no owner; Claude Code never reads this file and Ziro's loader accepts it
            report.add("warning", 'marketplace.json: "owner" should be an object with a "name" '
                                  "(this .agents/plugins file is not read by Claude Code)")
        else:
            report.add("error", 'marketplace.json: "owner" must be an object with a "name"')
    plugins = data.get("plugins")
    if not isinstance(plugins, list):
        report.add("error", 'marketplace.json: "plugins" must be a list')
    for key in sorted(k for k in data if k not in KNOWN_MARKETPLACE_KEYS):
        report.add("warning", f'Unknown top-level field "{key}" in marketplace.json')
    if isinstance(name, str):
        for finding in check_name(name, what="Marketplace", reserved=False):
            report.add(finding.level, finding.message)
        if name.casefold() in SYNTHETIC_MARKETS:
            report.add("error", f'Marketplace name "{name}" is reserved for built-in plugin sources')
    names = _check_entries(plugins, market_dir, report) if isinstance(plugins, list) else set()
    if "renames" in data:
        renames = data["renames"]
        if not isinstance(renames, dict):
            report.add("error", "renames must be an object")
            return
        memo: dict[str, bool] = {}
        for key in renames:
            if not _rename_resolves(key, renames, names, memo):
                report.add("error", f"renames.{key}: chain does not resolve")


# --- targets and output -----------------------------------------------------------------------

def _plugin_like(directory: Path) -> bool:
    from ziro.plugins.discovery import _looks_like_plugin

    try:
        return _looks_like_plugin(directory) or (directory / "plugin.json").is_file()
    except OSError:
        return False


def _market_root(market_file: Path) -> Path:
    """The directory a marketplace file belongs to: ``.claude-plugin/`` and ``.agents/plugins/`` sit
    one and two levels below it."""
    parent = market_file.parent
    if parent.name == ".claude-plugin":
        return parent.parent
    if parent.name == "plugins" and parent.parent.name == ".agents":
        return parent.parent.parent
    return parent


def validate_path(path: Path) -> list[ValidationReport]:
    """Validate a plugin directory, a marketplace directory or either's manifest file.

    The path is used as typed (no ``resolve()``) so reports show what the user gave. Only a
    directory (or one of the two JSON files) is analysed; any other file, including a zip, is
    refused: nothing is extracted.
    """
    try:
        if path.is_file():
            if path.name == "plugin.json" and path.parent.name == ".claude-plugin":
                return [validate_plugin_dir(path.parent.parent)]
            if path.name == "marketplace.json":
                return [validate_marketplace(path, market_dir=_market_root(path))]
        if not path.is_dir():
            return [validate_plugin_dir(path)]  # reports "does not exist" or "is not a ... directory"
        reports: list[ValidationReport] = []
        market_file = find_marketplace_file(path)
        if _is_file(path / ".claude-plugin" / "plugin.json") or _plugin_like(path):
            reports.append(validate_plugin_dir(path))
        if market_file is not None:
            reports.append(validate_marketplace(market_file, market_dir=path))
        if not reports:
            empty = ValidationReport(kind="plugin", path=path, name=_dir_name(path))
            empty.add("error", f"{path.as_posix()} is not a plugin or marketplace directory")
            return [empty]
        return reports
    except (OSError, ValueError) as exc:  # an unreadable or NUL-holding path is a finding, not a crash
        report = ValidationReport(kind="plugin", path=path, name=_dir_name(path))
        report.add("error", f"{path.as_posix()} could not be read: {type(exc).__name__}")
        return [report]


_safe = printable_ascii  # plugin-provided text for a terminal or JSON: controls dropped, non-ASCII escaped


def render_text(reports: Sequence[ValidationReport], *, strict: bool = False) -> str:
    """The plain-text report: one block per report, a blank line between, the summary line last."""
    lines: list[str] = []
    for r in reports:
        lines.append(f"Validating {r.kind} {_safe(str(r.path))}")
        for level in ("error", "warning", "note"):
            lines.extend(f"  {level}: {_safe(f.message)}" for f in r.findings if f.level == level)
        lines.append("")
    lines.append(SUMMARY[overall(reports, strict=strict)])
    return "\n".join(lines)


def to_json(reports: Sequence[ValidationReport], *, strict: bool = False) -> dict[str, object]:
    """The machine-readable result (all strings sanitized like the text output)."""
    return {
        "result": overall(reports, strict=strict),
        "strict": strict,
        "reports": [
            {
                "kind": r.kind,
                "path": _safe(str(r.path)),
                "name": _safe(r.name),
                "result": r.result(strict=strict),
                "errors": [_safe(m) for m in r.errors],
                "warnings": [_safe(m) for m in r.warnings],
                "notes": [_safe(m) for m in r.notes],
            }
            for r in reports
        ],
    }
