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
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, field_validator

from ziro.plugins.manifest import LSP_MAX_ARG_CHARS, LSP_MAX_ARGS, LSP_MAX_ENV, LSP_MAX_EXTENSIONS
from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from ziro.plugins.models import Plugin

MAX_SERVERS_PER_PLUGIN = 16
_EXT_RE = re.compile(r"\.[a-z0-9][a-z0-9_+.-]{0,31}")
_LANG_RE = re.compile(r"[A-Za-z0-9_.+-]{1,64}")
_SEPS = ("/", "\\") if os.name == "nt" else ("/",)


class LspServerConfig(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    command: str = Field(min_length=1, max_length=LSP_MAX_ARG_CHARS)
    args: tuple[str, ...] = Field(default=(), max_length=LSP_MAX_ARGS)
    extension_to_language: dict[str, str] = Field(
        alias="extensionToLanguage", min_length=1, max_length=LSP_MAX_EXTENSIONS)
    transport: Literal["stdio", "socket"] = "stdio"  # socket runs as stdio, as in CC
    env: dict[str, str] = Field(default_factory=dict, max_length=LSP_MAX_ENV)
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
    env: tuple[tuple[str, str], ...]
    workspace: Path
    languages: tuple[tuple[str, str], ...]
    config: LspServerConfig
    missing: bool = False


def _note(plugin: "Plugin", text: str) -> None:
    if text not in plugin.import_errors:
        plugin.import_errors.append(text)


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

    return not trust._hash_excluded(rel)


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
    try:
        root = plugin_dir.resolve()
        real = Path(found).resolve()
    except (OSError, RuntimeError, ValueError):
        return None, "the command cannot be resolved"
    lexical_in = _lexically_under(Path(found), plugin_dir) or _lexically_under(Path(found), root)
    real_in = real.is_relative_to(root)
    if lexical_in or real_in:
        if not real_in:
            return None, "the command resolves outside the plugin"
        if not _hashed(real.relative_to(root)):
            return None, "the command is in a directory the plugin's consent does not cover"
        for base in (plugin_dir, root):
            if _lexically_under(Path(found), base):
                lexical = Path(_norm(found)).relative_to(_norm(base))
                if not _hashed(lexical):
                    return None, "the command is in a directory the plugin's consent does not cover"
                break
        return found, None
    if explicit_abs and os.path.dirname(_norm(found)) in {_norm(d) for d in dirs}:
        return found, None
    return None, "the command is not inside the plugin and not on PATH"


def _languages(name: str, cfg: LspServerConfig) -> tuple[list[tuple[str, str]], list[str]]:
    """The extension -> language pairs, normalised: lowercased, one per extension, a
    plausible extension and language id only (both come from the plugin)."""
    pairs: list[tuple[str, str]] = []
    notes: list[str] = []
    seen: set[str] = set()
    for raw_ext, lang in cfg.extension_to_language.items():
        ext = raw_ext.strip().lower()
        if not _EXT_RE.fullmatch(ext) or not _LANG_RE.fullmatch(lang):
            notes.append(f'LSP server "{_shown(name)}" ignores extension "{_shown(raw_ext, 40)}": not a file extension')
        elif ext not in seen:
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

    # D83 code view for env (its only secret sink); the argv view has no sensitive option at all
    argv_values = user_config.argv_values(plugin.id)
    env_values = user_config.code_values(plugin.id)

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
            return None, [f'LSP server "{shown}" workspaceFolder not found: {_shown(folder.as_posix(), 200)}']
        try:
            inside = folder.resolve().is_relative_to(workspace.resolve())
        except (OSError, RuntimeError, ValueError):
            inside = False
        if not inside:
            return None, [f'LSP server "{shown}" workspaceFolder is outside the workspace: {_shown(folder.as_posix(), 200)}']
    # user options are substituted BEFORE the anchoring check: a value cannot smuggle a path past it
    command = expand(cfg.command, argv_values)
    args = tuple(expand(a, argv_values) for a in cfg.args)
    if any("\x00" in a for a in (command, *args)):
        return invalid("args", "contains a NUL character")
    exe, refusal = _resolve_command(command, plugin_dir)
    if refusal:
        return None, [f'LSP server "{shown}" command is not allowed: {refusal} ({_shown(command, 120)})']
    pairs, notes = _languages(name, cfg)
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
    except Exception:  # noqa: BLE001 - discovery never breaks a session start
        logger.opt(exception=True).debug("lsp server discovery failed")
        return []
    owned: set[str] = set()
    labels: set[str] = set()
    per_plugin: dict[str, int] = {}
    out: list[LspServerSpec] = []
    for plugin, base, name, raw in sorted(found, key=lambda t: t[0].id):  # stable: component order inside a plugin
        per_plugin[plugin.id] = per_plugin.get(plugin.id, 0) + 1
        if per_plugin[plugin.id] > MAX_SERVERS_PER_PLUGIN:
            _note(plugin, f"Only {MAX_SERVERS_PER_PLUGIN} LSP servers per plugin are used")
            continue
        try:
            spec, notes = build_spec(plugin, base, name, raw, workspace=workspace)
        except Exception:  # noqa: BLE001 - one bad server must not block the others
            logger.opt(exception=True).debug("lsp server {} of {} skipped", name, plugin.id)
            _note(plugin, f'LSP server "{_shown(name)}" could not be set up')
            continue
        for text in notes:
            _note(plugin, text)
        if spec is None:
            continue
        kept: list[tuple[str, str]] = []
        for ext, lang in spec.languages:
            if ext in owned:
                _note(plugin, f'LSP server "{_shown(name)}" is not used for {ext} files')
            else:
                owned.add(ext)
                kept.append((ext, lang))
        label = spec.label
        if label in labels:  # two plugins with one last id segment: the full id tells them apart
            label = f"{_shown(plugin.id, 200).replace(':', '-')}:{_shown(name, 100).replace(':', '-')}"
        labels.add(label)
        out.append(dataclasses.replace(spec, label=label, languages=tuple(kept)))
    return out
