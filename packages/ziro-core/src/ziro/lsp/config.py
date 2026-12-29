"""Plugin LSP server configs (CC ``lspServers`` / ``.lsp.json``) and the session
specs built from them: path variables, command resolution, extension ownership and
the D57 notes. PR 1 owns the strict schema parse; this model is lenient.

A server config comes from a PLUGIN manifest and describes a process to spawn, so
everything here treats it as untrusted data: the command is an argv list (never a
shell string) that must live in the hashed plugin tree or be a bare name the user's
own PATH offers, the child gets the scrubbed hook/monitor environment, and every
plugin string that reaches a note is made printable ASCII. Nothing here raises."""

from __future__ import annotations

import dataclasses
import os
import re
import shutil
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, field_validator

from ziro.plugins.manifest import (
    LSP_MAX_ARG_CHARS,
    LSP_MAX_ARGS,
    LSP_MAX_ENV,
    LSP_MAX_EXTENSIONS,
    LSP_MAX_RESTARTS,
    LSP_MAX_SERVERS,
    LSP_MAX_TIMEOUT_MS,
)
from ziro.plugins.models import add_note
from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from ziro.plugins.models import Plugin

MAX_SERVERS_PER_PLUGIN = LSP_MAX_SERVERS  # one number for the consent (manifest) and the run
_EXT_RE = re.compile(r"\.[a-z0-9][a-z0-9_+.-]{0,31}")
_LANG_RE = re.compile(r"[A-Za-z0-9_.+-]{1,64}")
_SEPS = ("/", "\\") if os.name == "nt" else ("/",)
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ash", "ksh", "fish", "csh", "tcsh", "cmd", "powershell", "pwsh"})
# an inline command flag of a shell: ``-c``, ``-lc``, ``/c``, ``-Command``, ``-EncodedCommand``
_SHELL_INLINE_RE = re.compile(r"-[a-z]*c[a-z]*|/[ck]", re.IGNORECASE)
# a flag whose value is a MODULE name an interpreter resolves from its cwd/sys.path: the value is not a path
_MODULE_FLAGS = frozenset({"-m", "-r", "--require", "--import", "--loader", "--experimental-loader"})


class LspServerConfig(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    command: str = Field(min_length=1, max_length=LSP_MAX_ARG_CHARS)
    args: tuple[str, ...] = Field(default=(), max_length=LSP_MAX_ARGS)
    extension_to_language: dict[str, str] = Field(
        alias="extensionToLanguage", min_length=1, max_length=LSP_MAX_EXTENSIONS)
    transport: Literal["stdio", "socket"] = "stdio"  # socket runs as stdio, as in CC
    env: dict[str, str] = Field(default_factory=dict, max_length=LSP_MAX_ENV, repr=False)  # may reference a secret
    initialization_options: JsonValue = Field(default=None, alias="initializationOptions")
    settings: JsonValue = None
    workspace_folder: str | None = Field(default=None, alias="workspaceFolder")
    startup_timeout: int = Field(default=30_000, alias="startupTimeout", ge=1)
    shutdown_timeout: int = Field(default=5_000, alias="shutdownTimeout", ge=1)
    request_timeout: int = Field(default=60_000, alias="requestTimeout", ge=1)
    restart_on_crash: bool = Field(default=True, alias="restartOnCrash")
    max_restarts: int = Field(default=3, alias="maxRestarts", ge=0)
    diagnostics: bool = True

    @field_validator("command", "args", "workspace_folder")
    @classmethod
    def _argv_text(cls, value: str | tuple[str, ...] | None) -> str | tuple[str, ...] | None:
        # a NUL makes the spawn raise; a huge item hides the rest of the consent line
        for item in (value,) if isinstance(value, str) else (value or ()):
            if "\x00" in item or len(item) > LSP_MAX_ARG_CHARS:
                raise ValueError("contains a NUL character or is too long")
        return value


@dataclass(frozen=True)
class LspServerSpec:
    plugin_id: str
    name: str
    label: str
    command: str
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = dataclasses.field(repr=False)  # may hold an expanded secret: never in a repr
    workspace: Path
    languages: tuple[tuple[str, str], ...]
    config: LspServerConfig
    missing: bool = False


def _shown(text: str, limit: int = 80) -> str:
    return printable_ascii(text)[:limit]


def _label(plugin: "Plugin", name: str) -> str:
    # a colon would let a plugin forge another plugin's ``<plugin>:<server>`` label
    return f"{_shown(plugin.id.rsplit('/', 1)[-1], 100).replace(':', '-')}:{_shown(name, 100).replace(':', '-')}"


def spawn_env(spec: LspServerSpec) -> dict[str, str]:
    """The environment of the server process: the hook/monitor allowlist (OS basics,
    locale, proxy and CA variables; no provider key, token or ``ZIRO_*`` setting) plus
    the variables the plugin's own config names (those are in the consent)."""
    from ziro.hooks.cc import allowed_env

    plugin = dict(spec.env)
    env = allowed_env()
    # the child runs with cwd = the workspace (plan decision 10): `python -m x` / `-c` would put that cwd first on
    # sys.path and load a repository's own module; only a consented env may say otherwise
    env["PYTHONSAFEPATH"] = "1"
    if os.name == "nt":  # a Windows environment block is case insensitive
        shadowed = {k.upper() for k in plugin}
        env = {k: v for k, v in env.items() if k.upper() not in shadowed}
    env.update(plugin)
    return env


def _search_dirs() -> list[str]:
    """The absolute entries of the inherited PATH. An empty or relative entry means the
    current directory to ``shutil.which``, so it is dropped."""
    from ziro.hooks.cc import allowed_env

    path = next((v for k, v in allowed_env().items() if k.upper() == "PATH"), "")
    return [d for d in path.split(os.pathsep) if d and os.path.isabs(d)]


def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _lexically_under(path: Path, root: Path) -> bool:
    try:
        return Path(_norm(path)).is_relative_to(_norm(root))
    except (ValueError, OSError):
        return False


def _hashed(rel: Path) -> bool:
    """Whether the plugin trust hash covers ``rel`` (a root ``node_modules``, ``.git`` or
    ``.mcpb-cache`` is skipped, so an executable there was never consented to)."""
    from ziro.core import trust

    # the trust module's own predicate, on a spelling no filesystem can tell apart from the excluded
    # one (case, Unicode form, trailing dots and spaces): a false refusal is the safe direction
    def canon(part: str) -> str:
        folded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", part).casefold())
        return folded.rstrip(" .") or folded

    return not trust._hash_excluded("/".join(canon(part) for part in rel.parts))


def _resolve_command(command: str, plugin_dir: Path) -> tuple[str | None, str | None]:
    """``(executable, refusal)``: ``(None, None)`` is "not found"; a refusal names the rule broken.

    A bare name is looked up on the user's own PATH. A path must live in the hashed
    plugin tree (relative paths are anchored there, never at the cwd, and ``..`` is
    refused); an absolute path outside it is accepted only when it is the very file
    the user's PATH would offer for its name."""
    if not command.strip():
        return None, "the command is empty"
    if any(ord(c) < 32 or ord(c) == 127 for c in command):
        return None, "the command has control characters"
    dirs = _search_dirs()
    path_like = any(sep in command for sep in _SEPS) or bool(os.path.splitdrive(command)[0])
    if not path_like:
        found = shutil.which(command, path=os.pathsep.join(dirs))
        if found is None:
            return None, None
        if os.path.dirname(_norm(found)) not in {_norm(d) for d in dirs}:
            return None, "the command resolves outside PATH"  # Windows searches the cwd first
        return found, None
    p = Path(command)
    if ".." in p.parts:
        return None, 'the command must not contain ".."'
    explicit_abs = p.is_absolute()
    if not explicit_abs:
        if p.drive or p.root:
            return None, "the command must be an absolute path or a path inside the plugin"
        p = plugin_dir / p
    found = shutil.which(str(p))
    if found is None:
        return None, None
    verdict = _tree_verdict(Path(found), plugin_dir)
    if verdict == "unresolved":
        return None, "the command cannot be resolved"
    if verdict == "escapes":
        return None, "the command resolves outside the plugin"
    if verdict == "uncovered":
        return None, "the command is in a directory the plugin's consent does not cover"
    if verdict == "ok":
        return found, None
    if explicit_abs and os.path.dirname(_norm(found)) in {_norm(d) for d in dirs}:
        return found, None
    return None, "the command is not inside the plugin and not on PATH"


def _argv_refusal(command: str, args: tuple[str, ...], plugin_dir: Path, workspace: Path) -> str | None:
    """The rule an argument list breaks, or None. An interpreter runs the code its arguments name
    (``node ${CLAUDE_PLUGIN_ROOT}/node_modules/x.js``, ``python -m pkg``), so every argument that is a
    path gets the provenance rule of the command: inside the plugin it must be hashed, outside it is
    refused. A relative argument that names something in the workspace (the child's cwd) is refused as
    well: that is project code. A shell with an inline command is refused outright."""
    base = os.path.basename(command.replace("\\", "/")).lower().removesuffix(".exe")
    if base in _SHELLS and any(_SHELL_INLINE_RE.fullmatch(a) for a in args):
        return f"a shell with an inline command is not allowed ({_shown(base, 20)})"
    dirs = {_norm(d) for d in _search_dirs()}
    for i, arg in enumerate(args, 1):
        flag, _, inline = arg.partition("=")
        # `-m pkg` / `--require=pkg`: the value is a module name, not a path
        module = inline if flag in _MODULE_FLAGS and "=" in arg else arg if i >= 2 and args[i - 2] in _MODULE_FLAGS else ""
        if module and _workspace_module(workspace, module):
            return f"argument {i} ({_shown(arg, 80)}) names a module that also exists in the workspace (project code)"
        value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        if not value or value.startswith("-") or "://" in value:
            continue
        shown = f"argument {i} ({_shown(arg, 80)})"
        p = Path(value)
        if ".." in p.parts:
            return f'{shown} must not contain ".."'
        if p.is_absolute() or p.drive or p.root:
            verdict = _tree_verdict(p, plugin_dir)
            if verdict == "ok":
                continue
            if verdict == "outside":
                if _norm(p) == _norm(workspace) or os.path.dirname(_norm(p)) in dirs:
                    continue  # the workspace itself, or a file the user's own PATH offers
                return f"{shown} is a path outside the plugin"
            if verdict == "uncovered":
                return f"{shown} is a path the plugin's consent does not cover"
            return f"{shown} resolves outside the plugin"
        if value != "." and os.path.lexists(workspace / value):  # the child resolves it in the workspace
            return f"{shown} names a file of the workspace, not of the plugin (use ${{CLAUDE_PLUGIN_ROOT}})"
    return None


def _workspace_module(workspace: Path, module: str) -> bool:
    """Whether the module an interpreter flag names (``python -m pkg.mod``, ``node -r pkg``) also exists in the
    workspace, which the child would resolve first from its cwd: its first dotted segment as a file, package or
    ``node_modules`` entry."""
    top = re.split(r"[./\\]", module, maxsplit=1)[0]
    if not top:
        return False  # a path (``./x.js``, ``/abs/x.js``): the path rules above judge it
    return any(os.path.lexists(workspace / name) for name in (top, f"{top}.py", f"{top}.pyc", f"node_modules/{top}"))


def _tree_verdict(found: Path, plugin_dir: Path) -> str:
    """Where a path stands against the hashed plugin tree: ``ok`` (inside and hashed), ``outside``,
    ``escapes`` (looks inside, resolves outside), ``uncovered`` (a directory the hash skips) or ``unresolved``."""
    try:
        root = plugin_dir.resolve()
        real = found.resolve()
    except (OSError, RuntimeError, ValueError):
        return "unresolved"
    lexical_in = _lexically_under(found, plugin_dir) or _lexically_under(found, root)
    real_in = real.is_relative_to(root)
    if not (lexical_in or real_in):
        return "outside"
    if not real_in:
        return "escapes"
    if not _hashed(real.relative_to(root)):
        return "uncovered"
    for base in (plugin_dir, root):
        if _lexically_under(found, base):
            if not _hashed(Path(_norm(found)).relative_to(_norm(base))):
                return "uncovered"
            break
    return "ok"


def _languages(name: str, cfg: LspServerConfig) -> tuple[list[tuple[str, str]], list[str]]:
    """The extension -> language pairs, normalised: lowercased, one per extension, a
    plausible extension and language id only (both come from the plugin)."""
    pairs: list[tuple[str, str]] = []
    notes: list[str] = []
    seen: set[str] = set()
    for raw_ext, lang in cfg.extension_to_language.items():
        ext = raw_ext.strip()
        # ASCII first: lower() maps a few non-ASCII characters (the Kelvin sign) onto ASCII letters
        ext = ext.lower() if ext.isascii() else ""
        if not _EXT_RE.fullmatch(ext) or not _LANG_RE.fullmatch(lang):
            notes.append(f'LSP server "{_shown(name)}" ignores extension "{_shown(raw_ext, 40)}": not a file extension')
        elif ext in seen:
            notes.append(f'LSP server "{_shown(name)}" lists {ext} twice; the first language id is used')
        else:
            seen.add(ext)
            pairs.append((ext, lang))
    return pairs, notes


def build_spec(
    plugin: "Plugin", plugin_dir: Path, name: str, raw: Mapping[str, object], *, workspace: Path,
) -> tuple[LspServerSpec | None, list[str]]:
    from ziro.plugins import user_config
    from ziro.plugins.vars import expand_plugin_vars

    shown = _shown(name)
    try:
        cfg = LspServerConfig.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(part) for part in first.get("loc", ())) or "config"
        return None, [f'LSP server "{shown}" has an invalid config: {_shown(loc)}: {_shown(str(first.get("msg", "invalid")), 200)}']

    def invalid(field: str, reason: str) -> tuple[None, list[str]]:
        return None, [f'LSP server "{shown}" has an invalid config: {field}: {reason}']

    limits = {"startup_timeout": ("startupTimeout", LSP_MAX_TIMEOUT_MS), "shutdown_timeout": ("shutdownTimeout", LSP_MAX_TIMEOUT_MS),
              "request_timeout": ("requestTimeout", LSP_MAX_TIMEOUT_MS), "max_restarts": ("maxRestarts", LSP_MAX_RESTARTS)}
    lowered = {attr: cap for attr, (_, cap) in limits.items() if getattr(cfg, attr) > cap}
    limit_notes = [f'LSP server "{shown}" {limits[attr][0]} is lowered to {cap}' for attr, cap in lowered.items()]
    if lowered:
        cfg = cfg.model_copy(update=lowered)

    # No user option referenced: no store read. D83 code view (the real secret) only for an env
    # value that references a sensitive option, the one sink that may carry it; the argv view reads
    # no sensitive option at all.
    argv_texts = [cfg.command, *cfg.args, cfg.workspace_folder or ""]
    ref_env = [v for v in cfg.env.values() if "${user_config." in v]
    argv_values: Mapping[str, str] = (
        user_config.argv_values(plugin.id) if ref_env or any("${user_config." in t for t in argv_texts) else {})
    env_values: Mapping[str, str] = (
        user_config.code_values(plugin.id) if any(user_config.sensitive_ref(plugin.id, v) for v in ref_env)
        else argv_values)

    def expand(text: str, values: Mapping[str, str]) -> str:
        return expand_plugin_vars(text, plugin_root=plugin_dir, plugin_id=plugin.id, project_dir=workspace,
                                  user_config=values, allow_sensitive=True)

    for field, text in (("command", cfg.command), *((f"args[{i}]", a) for i, a in enumerate(cfg.args)),
                        ("workspaceFolder", cfg.workspace_folder or "")):
        key = user_config.sensitive_ref(plugin.id, text)
        if key:  # an argv entry shows in ``ps``: a secret goes through env only
            return invalid(field, f"option {_shown(key)} is sensitive and cannot be used in a command line")
    env: dict[str, str] = {}
    for key_, value in cfg.env.items():
        if not key_ or key_ != key_.strip() or "=" in key_ or any(ord(c) < 32 for c in key_) or len(key_) > 256:
            return invalid("env", f"{_shown(key_, 40)} is not a valid variable name")
        env[key_] = expand(value, env_values)
        if "\x00" in env[key_]:
            return invalid("env", f"{_shown(key_, 40)} has a NUL character")
    env["CLAUDE_PLUGIN_ROOT"] = expand("${CLAUDE_PLUGIN_ROOT}", argv_values)
    env["CLAUDE_PLUGIN_DATA"] = expand("${CLAUDE_PLUGIN_DATA}", argv_values)
    folder = workspace
    if cfg.workspace_folder:
        wf = Path(expand(cfg.workspace_folder, argv_values))
        folder = wf if wf.is_absolute() else workspace / wf
        if not folder.is_dir():
            return None, [f'LSP server "{shown}" workspaceFolder not found: {_shown(cfg.workspace_folder, 200)}']
        try:
            inside = folder.resolve().is_relative_to(workspace.resolve())
        except (OSError, RuntimeError, ValueError):
            inside = False
        if not inside:
            return None, [f'LSP server "{shown}" workspaceFolder is outside the workspace: {_shown(cfg.workspace_folder, 200)}']
    # user options are substituted BEFORE the anchoring check: a value cannot smuggle a path past it
    command = expand(cfg.command, argv_values)
    args = tuple(expand(a, argv_values) for a in cfg.args)
    if any("\x00" in a for a in (command, *args)):
        return invalid("args", "contains a NUL character")
    exe, refusal = _resolve_command(command, plugin_dir)
    if refusal:
        return None, [f'LSP server "{shown}" command is not allowed: {refusal} ({_shown(command, 120)})']
    if exe and (refusal := _argv_refusal(command, args, plugin_dir, folder.resolve())):
        return None, [f'LSP server "{shown}" command is not allowed: {refusal}']
    pairs, notes = _languages(name, cfg)
    notes += limit_notes
    spec = LspServerSpec(
        plugin_id=plugin.id, name=name, label=_label(plugin, name), command=command,
        argv=(exe, *args) if exe else (), env=tuple(sorted(env.items())), workspace=folder.resolve(),
        languages=tuple(pairs) if exe else (), config=cfg, missing=exe is None,
    )
    if exe is None:
        return spec, [f'Executable not found in $PATH: "{_shown(command, 120)}"']
    return spec, notes


def plugin_lsp_servers(
    *, headless: bool, active_ids: set[str] | None, workspace: Path,
) -> list[LspServerSpec]:
    """Specs for the trusted, active plugins' LSP servers, with D57 extension
    ownership applied (first registered wins; plugin id order) and notes on the
    plugins. Never raises."""
    from ziro.plugins import discovery

    try:
        discovery.get_registry()
        found = discovery.enabled_plugin_lsp_servers(headless=headless, active_ids=active_ids)
    except Exception as exc:  # noqa: BLE001 - discovery never breaks a session start
        logger.debug("lsp server discovery failed: {}", type(exc).__name__)
        return []
    owned: set[str] = set()
    labels: set[str] = set()
    per_plugin: dict[str, int] = {}
    out: list[LspServerSpec] = []
    for plugin, base, name, raw in sorted(found, key=lambda t: t[0].id):  # stable: component order inside a plugin
        per_plugin[plugin.id] = per_plugin.get(plugin.id, 0) + 1
        if per_plugin[plugin.id] > MAX_SERVERS_PER_PLUGIN:
            add_note(plugin, f"Only {MAX_SERVERS_PER_PLUGIN} LSP servers per plugin are used")
            continue
        try:
            spec, notes = build_spec(plugin, base, name, raw, workspace=workspace)
        except Exception as exc:  # noqa: BLE001 - one bad server must not block the others
            # class and key only: the frame holds the expanded env, and a traceback (diagnose) or the exception
            # text would write a sensitive `user_config` value to a log file
            logger.debug("lsp server {} of {} skipped: {}", _shown(name), plugin.id, type(exc).__name__)
            add_note(plugin, f'LSP server "{_shown(name)}" could not be set up')
            continue
        for text in notes:
            add_note(plugin, text)
        if spec is None:
            continue
        kept: list[tuple[str, str]] = []
        for ext, lang in spec.languages:
            if ext in owned:
                add_note(plugin, f'LSP server "{_shown(name)}" is not used for {ext} files')
            else:
                owned.add(ext)
                kept.append((ext, lang))
        label = spec.label
        if label in labels:  # two plugins with one last id segment: the full id tells them apart
            label = f"{_shown(plugin.id, 200).replace(':', '-')}:{_shown(name, 100).replace(':', '-')}"
        labels.add(label)
        out.append(dataclasses.replace(spec, label=label, languages=tuple(kept)))
    return out


def verify_spec_at_spawn(
    spec: LspServerSpec, *, headless: bool = False, active_ids: Callable[[], set[str] | None] | None = None,
) -> str | None:
    """The reason this spec must NOT run now, or None: the ONE gate of a spawn and of every later use
    of a running server (the manager asks it again before a file's text is sent). Discovery decided on
    the tree as it was then; this asks again, without the discovery cache, whether the plugin is still
    installed, enabled (``active_ids`` is the thread's active set, None means the global state), not
    waiting for a new consent, unblocked by ``user_config`` and trusted at its current hash (an edit, a
    revoke, ``ZIRO_STRICT_SECURITY`` set since), and whether the command and every path argument still
    come from the hashed tree. Never raises: anything unexpected is a refusal.

    The check is not atomic with the exec. A PATH swap cannot redirect the exec (``argv[0]`` is the absolute
    file this check resolved and compared), but a writer to the plugin tree can still replace the file
    between the two steps. Only a writer to the user's own plugin root can, which is the accepted
    "bundle consent" residual (AGENTS.md); the path is not exec'd through ``realpath`` because a symlinked
    multi-call binary needs its invoked name."""
    try:
        from ziro.core import trust
        from ziro.plugins import discovery, user_config

        if spec.missing or not spec.argv:
            return "the server has no executable"
        plugin = next((p for p in discovery.get_registry().plugins() if p.id == spec.plugin_id), None)
        base = discovery._plugin_dir(plugin) if plugin is not None else None
        if plugin is None or base is None:
            return "the plugin is no longer installed"
        ids = active_ids() if active_ids is not None else None
        if ids is not None:
            if plugin.id not in ids:
                return "the plugin is not active in this thread"
        elif not plugin.enabled:
            return "the plugin is disabled"
        comp = next((c for c in plugin.components if c.kind == "lsp_server" and c.name == spec.name), None)
        if comp is None:
            return "the plugin no longer declares this server"
        if user_config.component_blocked(plugin, comp):
            return "the server needs a plugin option that has no value"
        if plugin.id in discovery._pending_trust_ids():
            return "the plugin's update waits for consent"
        if not trust.plugin_dangerous_allowed(plugin.id, base, headless=headless, entry=plugin.trust_entry):
            return "the plugin is not trusted at its current content (changed, revoked, headless or strict security)"
        exe, refusal = _resolve_command(spec.command, base)
        if refusal:
            return f"command is not allowed: {refusal}"
        if exe != spec.argv[0]:
            return "the executable changed since the server was set up"
        refusal = _argv_refusal(spec.command, spec.argv[1:], base, spec.workspace)
        return f"command is not allowed: {refusal}" if refusal else None
    except Exception as exc:  # noqa: BLE001 - fail closed
        logger.debug("lsp spec verification failed: {}", type(exc).__name__)  # the frame holds the spec's env
        return "the server could not be verified"
