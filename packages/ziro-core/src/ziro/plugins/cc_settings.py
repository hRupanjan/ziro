"""Read-only reader for the plugin keys of Claude Code's settings files (spec D13, D58).
Ziro never writes these files."""

from __future__ import annotations

import json
import os
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from loguru import logger

from ziro.core.readonly import read_capped

_ALIASES: dict[str, str] = {
    "extraKnownMarketplaces": "additionalMarketplaces",
    "strictKnownMarketplaces": "allowedMarketplaces",
}


@dataclass(frozen=True)
class CCSettings:
    enabled_plugins: Mapping[str, bool] = field(default_factory=dict)
    # CC key -> its ``options`` object; user settings file only (D67).
    plugin_configs: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    extra_known_marketplaces: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    # None = unset (no allowlist); an empty tuple refuses every marketplace.
    strict_known_marketplaces: tuple[Mapping[str, object], ...] | None = None
    blocked_marketplaces: tuple[Mapping[str, object], ...] = ()


def user_settings_dir() -> Path:
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(override).expanduser() if override else Path.home() / ".claude"


def default_project_dir() -> Path | None:
    from ziro.core.paths import resolve_workspace_root

    return resolve_workspace_root()


def cc_key(plugin_id: str) -> str:
    if "@" in plugin_id:
        return plugin_id
    owner, sep, name = plugin_id.partition("/")
    return f"{name}@{owner}" if sep and name else plugin_id


def settings_files_stamp(project_dir: Path | None = None) -> tuple[object, ...]:
    """A cheap stamp of the CC settings files the reader consults.

    ``(path, mtime_ns, size)`` per file (a missing file contributes ``None``). The
    user file carries the ``pluginConfigs`` layer, so a value that was satisfied
    only by CC stops satisfying it as soon as that file changes - a cached
    "unblocked" verdict must not outlive it. Never raises."""
    files = [user_settings_dir() / "settings.json"]
    if project_dir is not None:
        files.append(project_dir / ".claude" / "settings.json")
        files.append(project_dir / ".claude" / "settings.local.json")
    out: list[object] = []
    for path in files:
        try:
            st = path.stat()
            out.append((str(path), st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((str(path), None, None))
    return tuple(out)


_MAX_BYTES = 1_048_576  # a settings file is small; more is hostile or not a settings file


def _read(path: Path, *, strict: bool = False) -> dict[str, object]:
    # Only a regular file under the cap is opened: a FIFO would block forever and /dev/zero would
    # exhaust memory, and a cloned project controls this path before any trust check.
    # ValueError covers bad JSON and non-UTF-8; RecursionError a deeply nested file;
    # OSError covers EACCES and a symlink loop. A missing file is empty either way; ``strict`` makes
    # every OTHER failure a ValueError, for a caller that must not mistake "unreadable" for "unset".
    try:
        data = json.loads(read_capped(path, _MAX_BYTES).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, ValueError, RecursionError, MemoryError) as exc:
        if strict:
            raise ValueError(f"{path} is unreadable or malformed") from exc
        return {}
    return data


def _get(layer: Mapping[str, object], key: str) -> object:
    if key in layer:
        return layer[key]
    alias = _ALIASES.get(key)
    return layer.get(alias) if alias else None


def _sources(value: object) -> tuple[Mapping[str, object], ...] | None:
    if not isinstance(value, list):
        return None
    return tuple(v for v in value if isinstance(v, dict))


def _entries(value: object) -> dict[str, Mapping[str, object]]:
    if not isinstance(value, dict):
        return {}
    return {k: MappingProxyType(dict(v)) for k, v in value.items() if isinstance(v, dict)}


def load_cc_settings(project_dir: Path | None, *, raise_unreadable: bool = False) -> CCSettings:
    """Merge the plugin keys of the user, project and local CC settings files.
    Never raises; an unreadable file counts as empty. ``raise_unreadable`` raises ``ValueError`` instead
    when a settings file EXISTS but cannot be read as a JSON object."""
    try:
        user = _read(user_settings_dir() / "settings.json", strict=raise_unreadable)
        project: dict[str, object] = {}
        local: dict[str, object] = {}
        trusted = False
        if project_dir is not None:
            project = _read(project_dir / ".claude" / "settings.json", strict=raise_unreadable)
            local = _read(project_dir / ".claude" / "settings.local.json", strict=raise_unreadable)
            if project or local:
                from ziro.core import trust

                try:
                    trusted = trust.is_trusted(project_dir)
                except Exception:  # noqa: BLE001, an unreadable trust store means untrusted, not "drop every layer"
                    logger.debug("cc settings trust check failed")
        layers = (user, project, local)  # lowest precedence first

        enabled: dict[str, bool] = {}
        for i, layer in enumerate(layers):
            raw = _get(layer, "enabledPlugins")
            if isinstance(raw, dict):
                # An untrusted repo may only switch plugins off: a cloned `true` must not
                # re-enable what the user disabled or turn on what they never enabled.
                enabled.update({k: v for k, v in raw.items()
                                if isinstance(v, bool) and (i == 0 or trusted or not v)})

        configs: dict[str, Mapping[str, object]] = {}
        raw_configs = user.get("pluginConfigs")
        if isinstance(raw_configs, dict):
            for key, entry in raw_configs.items():
                if isinstance(entry, dict) and isinstance(entry.get("options"), dict):
                    configs[key] = MappingProxyType(dict(entry["options"]))

        extra: dict[str, Mapping[str, object]] = {}
        for i, layer in enumerate(layers):
            if i == 0 or trusted:  # a cloned repo adds marketplaces only once trusted
                extra.update(_entries(_get(layer, "extraKnownMarketplaces")))

        strict: tuple[Mapping[str, object], ...] | None = None
        blocked: list[Mapping[str, object]] = []
        for layer in layers:
            lst = _sources(_get(layer, "strictKnownMarketplaces"))
            if lst is not None:
                strict = lst if strict is None else tuple(e for e in strict if e in lst)
            blocked.extend(_sources(layer.get("blockedMarketplaces")) or ())

        return CCSettings(
            enabled_plugins=MappingProxyType(enabled),
            plugin_configs=MappingProxyType(configs),
            extra_known_marketplaces=MappingProxyType(extra),
            strict_known_marketplaces=strict,
            blocked_marketplaces=tuple(blocked),
        )
    except Exception:  # noqa: BLE001, a settings file must never break discovery
        if raise_unreadable:
            raise
        logger.debug("cc settings unreadable")
        return CCSettings()


# ---- marketplace allow/deny policy (D58) ----------------------------------------------------

_MAX_TEXT = 4096  # longest string a policy regex is run on; longer is undecidable
_SCP = re.compile(r"^[\w.-]+@([\w.-]+):(.+)$")
_SCHEMES = frozenset({"ssh", "git", "http", "https"})
_UNSAFE = re.compile(r"[\x00-\x20\x7f\\]|%2[ef]")  # controls, backslash, encoded dot or slash
_KINDS = ("github", "git", "url", "file", "directory", "skills-dir")


def _canon(source: Mapping[str, object]) -> str | None:
    """One form per repository (``https://host/owner/repo``) so equivalent URLs cannot evade a block.
    Built from ``urlsplit`` pieces only (never a regex over userinfo), dropping userinfo, port, query and
    fragment. None = not a canonicalisable network source (bad scheme, no host, ``..``, empty segment)."""
    kind, repo, url = source.get("source"), source.get("repo"), source.get("url")
    try:
        if kind == "github" and isinstance(repo, str):
            host, path = "github.com", repo.strip().lower()
            if not re.fullmatch(r"[a-z0-9_.-]+/[a-z0-9_.-]+", path):
                return None
        elif kind in ("git", "url") and isinstance(url, str):
            text = url.strip().lower()
            if _UNSAFE.search(text):
                return None
            if m := _SCP.match(text):
                text = f"ssh://{m.group(1)}/{m.group(2).removeprefix('/')}"
            parts = urlsplit(text)
            if parts.scheme not in _SCHEMES or not parts.hostname:
                return None
            host, path = _norm_host(parts.hostname).removeprefix("www."), parts.path
            host, path = _forge_repo(host, path)
        else:
            return None
    except ValueError:
        return None
    segs = path.split("/")
    segs = segs[1:] if segs[:1] == [""] else segs
    segs = segs[:-1] if segs[-1:] == [""] else segs
    segs = [s for s in segs if s != "."]
    if not segs or any(s in ("", "..") for s in segs):
        return None
    segs[-1] = segs[-1].removesuffix(".git")
    if not segs[-1]:
        return None
    return f"https://{f'[{host}]' if ':' in host else host}/{'/'.join(segs)}"


_FORGE_ALIASES = {"ssh.github.com": "github.com", "codeload.github.com": "github.com"}
_FORGE_ARCHIVE = frozenset({"archive", "tarball", "zipball", "tar.gz", "zip", "legacy.tar.gz", "legacy.zip"})


def _forge_repo(host: str, path: str) -> tuple[str, str]:
    """GitHub serves one repository under several spellings: its ssh-over-443 host, its tarball host and
    ``/<owner>/<repo>/archive/...`` (or ``api.github.com/repos/<owner>/<repo>/tarball/...``) download paths.
    All of them canonicalise to ``github.com/<owner>/<repo>``, so a blocklist entry for the repository
    also blocks it when it is fetched as an archive."""
    host = _FORGE_ALIASES.get(host, host)
    segs = [s for s in path.split("/") if s]
    if host == "api.github.com" and len(segs) >= 4 and segs[0] == "repos" and segs[3] in _FORGE_ARCHIVE:
        return "github.com", "/" + "/".join(segs[1:3])
    if host == "github.com" and len(segs) >= 3 and segs[2] in _FORGE_ARCHIVE:
        return host, "/" + "/".join(segs[:2])
    return host, path


def canonical_source(source: Mapping[str, object]) -> str | None:
    """The canonical form of a NETWORK source (one per repository), or None when
    it has none (a local path, an unparseable url).

    The public face of the matcher\'s canonicaliser: a caller that must recognise
    "the same source" (the marketplace consent key) uses the same form the policy
    matches on, so a GitHub repo and its clone url are one source."""
    return _canon(source)


_WIN_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|[\\/]{2})")  # a drive letter or a UNC prefix


def path_key(path: str) -> str:
    """One spelling per local path, for comparing a policy entry with a source.

    A Windows path (a drive letter or a UNC prefix) is the same path with either separator, with the
    extended-length prefix in front and in any letter case, so it is compared as lowercase ``/`` text.
    Ziro stores a directory source with ``as_posix()``, while a policy entry is written the way the admin
    typed the path: without this a blocked ``C:\\Users\\x\\market`` never matched ``C:/Users/x/market``
    and the block was bypassed. Any other path is only normalised."""
    if _WIN_PATH.match(path):
        return posixpath.normpath(_unprefixed(path.replace("\\", "/"))).casefold()
    return posixpath.normpath(path)


def _unprefixed(text: str) -> str:
    """A ``/`` Windows path without its extended-length or device prefix: ``//?/UNC/h/s`` and
    ``//./UNC/h/s`` are the share ``//h/s``, ``//?/C:/x`` is ``C:/x``. Without this a source
    registered as ``\\\\?\\UNC\\h\\s\\m`` never matched a block on ``\\\\h\\s\\m`` (#180)."""
    for prefix in ("//?/", "//./"):
        if text[:8].upper() == prefix + "UNC/":
            return "//" + text[8:]
        if text.startswith(prefix):
            return text[4:]
    return text


def _path_forms(text: str | None) -> list[str | None]:
    """A source path as the spellings a ``pathPattern`` may have been written against."""
    if text is not None and _WIN_PATH.match(text):
        spellings = (text, _unprefixed(text.replace("\\", "/")))
        return list(dict.fromkeys(f for t in spellings for f in (t, t.replace("/", "\\"))))
    return [text]


def _search(pattern: object, text: str | None) -> bool | None:
    """``re.search`` of an untrusted policy pattern; None = undecidable (bad, too long or too slow)."""
    from ziro.hooks.cc import _REGEX_TIMEOUT, _compile_matcher

    compiled = _compile_matcher(pattern) if isinstance(pattern, str) else None
    if compiled is None or (text is not None and len(text) > _MAX_TEXT):
        return None
    if text is None:
        return False
    try:
        return compiled.search(text, timeout=_REGEX_TIMEOUT) is not None
    except TimeoutError:
        return None


def _norm_host(host: str) -> str:
    """One spelling per host: lowercase, no trailing dot (``evil.com.`` is the
    same site as ``evil.com``) and IDNA/punycode for a unicode name."""
    host = host.strip().lower().rstrip(".")
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:  # not a valid IDNA name: keep the lowercase text
        return host


def _host_forms(url: object) -> tuple[str, ...]:
    """The normalised host of a url: the spelling given, with ``www.`` and
    without it (the canonicaliser drops ``www.``, a ``hostPattern`` may name
    it). ``www.evil.com`` and ``evil.com`` are one site, so the policy judges
    every form and neither spelling evades it. Empty when the url has no host."""
    if not isinstance(url, str) or not url.strip():
        return ()
    try:
        host = _norm_host(urlsplit(url.strip()).hostname or "")
    except ValueError:
        return ()
    if not host:
        return ()
    bare = host.removeprefix("www.")
    return tuple(dict.fromkeys((host, f"www.{bare}", bare)))


def _host_of(url: object) -> str:
    """The host of a url ("" when it has none), normalised and without ``www.``,
    so every spelling of one host compares equal."""
    forms = _host_forms(url)
    return forms[0].removeprefix("www.") if forms else ""


def source_host_blocked(source: Mapping[str, object], settings: CCSettings) -> bool:
    """Whether a blocked entry names the HOST of this source.

    A blocked ``url`` entry names ONE url, but the assets of a plugin are
    served from the same host by other paths (``/x.mcpb`` next to
    ``/marketplace``), so the block covers the HOST: a url of a blocked host
    is refused. A ``hostPattern`` entry matches the host of any url of that
    host, with or without ``www.`` and a trailing dot. Fails closed: an entry
    that cannot be evaluated blocks."""
    try:
        forms = _host_forms(source.get("url"))
        if not forms:
            return False
        host = forms[0].removeprefix("www.")
        for entry in settings.blocked_marketplaces:
            if not isinstance(entry, Mapping):
                continue
            kind = entry.get("source")
            if kind == "hostPattern":
                for form in forms:
                    hit = _search(entry.get("hostPattern"), form)
                    if hit is None or hit:
                        return True
                continue
            if kind != "url":
                continue
            if _host_of(entry.get("url")) == host:
                return True
        return False
    except Exception:  # noqa: BLE001 - a policy check never raises
        logger.debug("the host policy check failed closed")
        return True


def _valid_source(source: Mapping[str, object]) -> bool:
    kind = source.get("source")
    field_ = {"github": "repo", "git": "url", "url": "url", "file": "path", "directory": "path"}.get(str(kind))
    located = kind == "skills-dir" or (field_ is not None and isinstance(source.get(field_), str) and source[field_])
    pins = (source.get("ref"), source.get("path"))
    return bool(located) and all(p is None or isinstance(p, str) for p in pins)


def _matches(entry: object, source: Mapping[str, object], *, blocklist: bool) -> bool:
    """One policy entry against one source. A malformed entry blocks (blocklist) or admits nothing."""
    bad = blocklist
    if not isinstance(entry, Mapping):
        return bad
    kind = entry.get("source")
    ref, path = entry.get("ref"), entry.get("path")
    if not isinstance(kind, str) or any(p is not None and not isinstance(p, str) for p in (ref, path)):
        return bad
    src_kind = source.get("source")
    if kind in ("hostPattern", "pathPattern"):
        if kind == "hostPattern":
            canon = _canon(source)
            canon_host = urlsplit(canon).hostname if canon is not None else None
            # the canonical host has no ``www.``; a pattern may name it, so the
            # source's own spelling is judged too
            texts = [canon_host, *(f for f in _host_forms(source.get("url")) if f != canon_host)]
            hits = [_search(entry.get(kind), t) for t in texts]
            if any(hits):
                return True
            return bad if None in hits else False
        raw = source.get("path")
        text = raw if src_kind in ("file", "directory") and isinstance(raw, str) else None
        hits = [_search(entry.get(kind), t) for t in _path_forms(text)]
        if any(hits):
            return True
        return bad if None in hits else False
    if kind == "skills-dir":
        return src_kind == "skills-dir"
    if kind in ("file", "directory"):
        if not isinstance(path, str):
            return bad
        if blocklist:  # an entry that pins no ref blocks every ref: a pin must not evade the block
            return (src_kind == kind and path_key(str(source.get("path") or "")) == path_key(path)
                    and (ref is None or source.get("ref") == ref))
        located = source.get("path")
        return (src_kind == kind and isinstance(located, str) and path_key(located) == path_key(path)
                and source.get("ref") == ref)
    if kind not in _KINDS:
        return False  # a kind Ziro does not know cannot match a source it does
    locator = entry.get("repo" if kind == "github" else "url")
    if not isinstance(locator, str) or not locator:
        return bad
    if kind == "github" and locator.endswith("/*"):
        owner = locator[:-2].lower()
        if not owner or "/" in owner:
            return bad
        canon = _canon(source)  # no ".." or empty segment survives, so this compares the first segment exactly
        return canon is not None and canon.startswith(f"https://github.com/{owner}/")
    if blocklist:  # canonical repository first; a pin narrows the block only when the entry carries one
        if (ref is not None and ref != source.get("ref")) or (path is not None and path != source.get("path")):
            return False
        mine, theirs = _canon(entry), _canon(source)
        return bad if mine is None else mine == theirs
    if ref != source.get("ref") or path != source.get("path"):
        return False
    return src_kind == kind and source.get("repo" if kind == "github" else "url") == locator


def marketplace_allowed(source: Mapping[str, object], settings: CCSettings) -> tuple[bool, str]:
    """D58: may this marketplace source be used? Blocklist first (canonical URLs), then the allowlist
    (exact). Fails closed: a malformed source, entry or unevaluable pattern never widens access. Never raises."""
    name = ""
    try:
        name = str(source.get("name") or source.get("repo") or source.get("url") or source.get("path") or "")[:200]
    except Exception:  # noqa: BLE001
        pass
    from ziro.plugins.fetchers import redact
    from ziro.plugins.text import printable_ascii

    shown = printable_ascii(redact(name))
    not_listed = (False, f'Marketplace "{shown}" is not in the allowed marketplace list')
    try:
        strict = settings.strict_known_marketplaces
        if not (settings.blocked_marketplaces or strict is not None):
            return True, ""
        if not _valid_source(source):
            return not_listed
        if source.get("source") in ("github", "git", "url") and _canon(source) is None:
            return not_listed  # unparseable, "..", empty segment, odd scheme: never equivalent to anything listed
        if any(_matches(e, source, blocklist=True) for e in settings.blocked_marketplaces):
            return False, f'Marketplace "{shown}" is blocked by enterprise policy'
        if strict is not None and not any(_matches(e, source, blocklist=False) for e in strict):
            return not_listed
        return True, ""
    except Exception:  # noqa: BLE001, a policy check must never raise
        logger.debug("marketplace policy check failed closed")
        return not_listed
