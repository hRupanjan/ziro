"""MCP bundle archives (``.mcpb`` / ``.dxt``): safe extraction and manifest translation.

Decisions 12 to 14 of the PR 6 plan. A bundle is an UNTRUSTED archive that
ships an MCP server, so this module treats every byte of it as hostile:

* The extraction goes ONLY through PR 5's :func:`ziro.plugins.fetchers.safe_extract`
  (the D60 caps: the entry count, the file size, the total size and the
  compression ratio, every name through ``check_rel_path``, and no link, no
  device file and no duplicate). ``zipfile.extractall`` is never used. The
  caps live in PR 5's fetcher, one copy only; this module adds none.
* The extraction is ATOMIC: the tree is built in a FRESH temporary directory
  and moved into place with a single rename, so a failed or a half-finished
  extraction never leaves a usable tree behind. A destination that ALREADY
  holds a tree is never accepted as the extraction: it is removed and the
  fresh tree takes its place (the race is settled by the record below, never
  by "whatever was there first").
* The extraction is BOUND to the bytes of the archive it came from. The
  consent covers the archive (it is plugin content, or a download under
  ``.mcpb-cache/downloads/``), but the EXTRACTED TREE lives in the cache,
  which the trust hash EXCLUDES: a tree there is outside the consent. So the
  extraction is recorded OUTSIDE the plugin tree, in a Ziro-owned state file
  (the same shape as PR 5's node-deps record), keyed by the install's cache
  dir, the digest of the archive AND the hash of the plugin's content (the
  hash the consent covers). The record is only a CACHE: the AUTHORITY is the
  archive itself. Before every use (the import, the run-time MCP resolution
  and the launch alike) the archive is re-hashed and the tree is compared
  with the files the ARCHIVE holds (derived from the archive's own bytes),
  so a record that was planted together with a tree can never make that tree
  pass: a tree that was planted, that was edited after the extraction or
  that came from another archive is removed and built again from the archive.
  A file that was ADDED to the tree is ignored (a server may write its own
  state next to its code), but a symlink, a hard link or a device file among
  the new ones is a problem, and a recorded file that was modified or
  removed is a rebuild. A marker file inside the tree proves NOTHING and is
  never honoured: it is written for the record's sake only.
* The manifest is untrusted too. Its values are plain strings, lists of
  strings and mappings of strings to strings. A command and its arguments stay
  SEPARATE (an argv list, never a shell string), and the ``${...}``
  expansion is closed: the bundle path variables come from a fixed table and
  the plugin variables from PR 1's ``expand_plugin_vars``. An unknown name (a
  ``${user_config.KEY}`` one, for example) stays exactly as written, so no
  environment variable and no shell syntax can enter a command.
* A bundled server is ANCHORED to its extraction: its working directory is
  the extraction dir, and a command or an argument that names a path has to
  stay inside it (a bare name is looked up on PATH, the way the bundle
  format asks for). A relative path therefore never resolves against the
  Ziro process's working directory.
* A bundle that is an https url is DOWNLOADED at stage time, through PR 5's
  guarded downloader only, and the url is checked for a credential and
  against the marketplace policy before it is fetched, stored or printed.
  The archive lands in the tree (under the download folder of the bundle
  cache), so the consent covers the bytes the server runs from.

Every function here returns an error STRING (or ``None``) instead of raising,
so an import never raises. The only exception is a corrupt archive inside the
fetcher, which is a ``FetchError`` and is turned into a string here.

Import-light: the standard library only. PR 5's fetcher, PR 1's vars and the
state file helpers are imported inside the functions that need them.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
import re
import shutil
import sys
import tarfile
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from loguru import logger

from ziro.core.readonly import is_read_only, read_text_capped

if TYPE_CHECKING:  # pragma: no cover - the models are only needed for the types
    from ziro.plugins.models import Plugin, PluginComponent

__all__ = [
    "BUNDLE_SUFFIXES",
    "CACHE_DIR",
    "archive_digest",
    "archive_path",
    "bundle_cache_dir",
    "bundle_ref",
    "bundle_server_config",
    "default_values",
    "display_ref",
    "download_bundle",
    "download_url_bundles",
    "ensure_extracted",
    "extracted_dir",
    "is_bundle_url",
    "is_url",
    "plugin_binding",
    "has_link_component",
    "read_archive_manifest",
    "read_bundle_manifest",
    "remove_extraction",
    "required_keys",
    "safe_extract",
    "substitute",
    "url_bundle_refs",
    "url_refusal",
    "verify_at_spawn",
]

# The number of url bundles one plugin may download. A plugin declares its own
# servers, so it could name an unbounded number of urls: the downloads happen
# BEFORE the user consents, and each one may be as big as PR 5's archive cap,
# so the count is bounded (the rest is not downloaded, and the user is told).
MAX_URL_BUNDLES = 8

# The TOTAL volume the url bundles of one plugin may download before the user
# consents. The downloads happen before anybody is asked anything, so a plugin
# that names eight urls could move eight archives (PR 5's cap is 256 MiB
# each) without a single question. The TOTAL is capped instead, so the
# pre-consent volume is bounded whatever the plugin declares (the rest is not
# downloaded and the user is told).
MAX_URL_BUNDLE_BYTES = 256 * 1024 * 1024

# The bundle suffixes Claude Code accepts (case-insensitive on the wire).
BUNDLE_SUFFIXES = (".mcpb", ".dxt")
# The cache dir inside a plugin tree (D81: a Claude Code install never writes
# inside its own tree, its cache lives in the Ziro data dir instead).
CACHE_DIR = ".mcpb-cache"
# The cache dir in the Ziro data dir (the same cache, outside any plugin tree).
DATA_CACHE_DIR = "mcpb-cache"

# The manifest of a bundle is a small JSON file. A bigger one is refused
# (the archive caps allow a 512 MiB file, which is no manifest).
MAX_MANIFEST_BYTES = 1024 * 1024
# The deepest a manifest (or a substituted value) may be nested. A manifest
# that is nested deeper is refused: a deeply nested document is either a
# mistake or an attempt to make the parser work hard (and to raise a
# ``RecursionError`` out of a function that must never raise).
MAX_MANIFEST_DEPTH = 32

_CHUNK_BYTES = 1024 * 1024
# The marker that names the archive a tree came from. It is INFORMATION only:
# it lives inside the tree (which the trust hash excludes), so it proves
# nothing. The binding is the record OUTSIDE the tree (see ``_records_path``).
_MARKER_NAME = ".ziro-bundle-sha256"
# The state file that records what each extraction produced. It lives in the
# user root, never in (or next to) a plugin tree: a record inside the tree
# could be planted with it, and the tree is exactly what must not vouch for
# itself.
RECORD_FILE = "bundle-records.json"
# The one variable pattern: ``${name}``. The name is looked up in a closed
# table, never in the environment.
_VAR_RE = re.compile(r"\$\{([^}]+)\}")
# The second form of the same thing: ``%name%``. The name is looked up in the
# same closed table, so no environment variable enters a command either way.
_PCT_VAR_RE = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")
# The unique suffix of a fresh extraction directory (a fixed name would make
# two concurrent extractions fight over the same folder).
_TMP_COUNTER = itertools.count(1)


def _has_control_chars(value: str) -> bool:
    """Whether a string holds a control character: it can never reach an argv
    list or an environment."""
    from ziro.plugins.text import has_control

    return has_control(value)


# --- the bundle marker --------------------------------------------------------


def bundle_ref(comp: "PluginComponent") -> str | None:
    """The bundle reference of a component, or ``None`` when it is not a bundle.

    PR 1's marker: a ``mcp_server`` component whose payload holds a ``source``
    string and no server configuration. A component that already carries a
    configuration is not a bundle reference any more.
    """
    if comp.kind != "mcp_server":
        return None
    payload = comp.payload
    if not isinstance(payload, Mapping):
        return None
    src = payload.get("source")
    if not isinstance(src, str) or not src.strip():
        return None
    if "config" in payload and payload["config"] != {}:
        return None
    return src


def is_url(ref: str) -> bool:
    """Whether a bundle reference is a URL (only ``https://`` is one; the
    scheme is case-insensitive, so ``HTTPS://`` is one too)."""
    return ref[:8].lower() == "https://"


def bundle_cache_dir(plugin_dir: Path, plugin: "Plugin") -> Path:
    """Where the bundles of a plugin are cached (decision 12, D81).

    A Claude Code install never writes inside ``~/.claude/plugins/...``, so its
    cache is the Ziro data dir. So is every tree loaded in place (inline, ``skills-dir``; an inline
    zip extraction is rebuilt by a rediscovery): a root ``.mcpb-cache`` there is unhashed code that
    makes the tree untrusted. Every other origin (a staged install) caches inside the plugin tree,
    under ``.mcpb-cache/``.
    """
    if plugin.origin in ("claude-code", "inline", "skills-dir"):
        from ziro.plugins.vars import plugin_data_dir

        return plugin_data_dir(plugin.id) / DATA_CACHE_DIR
    return plugin_dir / CACHE_DIR


def _url_suffix(ref: str) -> str:
    """The suffix of a bundle URL (the query is ignored)."""
    try:
        path = urlsplit(ref).path
    except ValueError:  # a malformed authority
        path = ""
    return ".dxt" if path.lower().endswith(".dxt") else ".mcpb"


def archive_path(plugin_dir: Path, ref: str, cache: Path) -> Path | None:
    """The archive a reference points at, or ``None`` when it points nowhere.

    A URL has no file yet: the path is where the download goes (PR 5's
    installer puts it there, decision 14). A local reference resolves against
    the plugin dir and is refused when it leaves the tree.
    """
    if is_url(ref):
        digest = hashlib.sha256(ref.encode()).hexdigest()[:16]
        return cache / "downloads" / f"{digest}{_url_suffix(ref)}"
    from ziro.core.trust import HASH_EXCLUDED_DIRS, HASH_INCLUDED_PATHS

    try:
        root = plugin_dir.resolve()
        # lexical, not resolved: a link must not hide where the file really is
        candidate = Path(os.path.normpath(root / ref))
        rel = candidate.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    # The consent covers the HASHED tree only: a file under a root dir the trust
    # hash skips (node_modules, .git, .mcpb-cache) or behind a link (the hash walk
    # does not descend into a symlinked dir) could be swapped after the consent.
    if not rel.parts or has_link_component(root, candidate):
        return None
    if rel.parts[0] in HASH_EXCLUDED_DIRS and rel.parts[: len(HASH_INCLUDED_PATHS)] != HASH_INCLUDED_PATHS:
        return None
    return candidate


def has_link_component(root: Path, path: Path) -> bool:
    """Whether ``path`` (below ``root``) is, or sits under, a symlink."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return True
    return any((root.joinpath(*parts[: i + 1])).is_symlink() for i in range(len(parts)))


def _archive_sha256(archive: Path) -> str:
    """The sha256 of the archive bytes (streamed, so a big file costs no memory)."""
    from ziro.plugins.fetchers import ARCHIVE_MAX_BYTES, FetchError

    digest = hashlib.sha256()
    try:
        if archive.stat().st_size > ARCHIVE_MAX_BYTES:  # extraction would refuse it: never read it just to name a tree
            raise FetchError(f"the bundle archive is larger than {ARCHIVE_MAX_BYTES // (1024 * 1024)} MiB")
        with archive.open("rb") as fh:
            for chunk in iter(lambda: fh.read(_CHUNK_BYTES), b""):
                digest.update(chunk)
    except OSError as exc:
        raise FetchError(f"could not read the bundle archive: {exc}") from None
    return digest.hexdigest()


_DIGEST_CACHE: dict[tuple[str, int, int, int], str] = {}


def _stamped_sha256(archive: Path) -> str:
    """The sha256 of an archive, remembered per (path, size, mtime_ns, inode).

    The runtime config build only needs the archive's file set, and reading up
    to 256 MiB on every build is waste. This is the same stamp the trust
    signature uses, so it has the same limit; the launch seam
    (:func:`verify_at_spawn`) still re-hashes the archive for real.
    """
    st = archive.stat()
    key = (str(archive), st.st_size, st.st_mtime_ns, st.st_ino)
    digest = _DIGEST_CACHE.get(key)
    if digest is None:
        digest = _archive_sha256(archive)
        if len(_DIGEST_CACHE) > 32:
            _DIGEST_CACHE.clear()
        _DIGEST_CACHE[key] = digest
    return digest


def _tree_name(archive: Path, digest: str) -> str:
    """The directory name of the extraction of an archive's bytes."""
    return f"{archive.stem}-{digest[:12]}"


def extracted_dir(cache: Path, archive: Path) -> tuple[Path | None, str | None]:
    """Where the extraction of an archive goes, or the error text.

    The name carries the sha256 of the archive bytes, so a different archive
    never reuses the tree of another one. The error text (or ``None``) is
    returned: an unreadable archive is a note, never an exception (every
    function of this module returns an error string).
    """
    if is_read_only():  # a validation run only needs the manifest note, never a digest of the archive
        return cache / _tree_name(archive, "0" * 12), None
    try:
        digest = _archive_sha256(archive)
    except Exception as exc:  # noqa: BLE001 - an unreadable archive is an error text
        return None, str(exc)
    return cache / _tree_name(archive, digest), None


def archive_digest(archive: Path) -> str | None:
    """The sha256 of an archive's bytes (None when it cannot be read).

    The digest is what binds an extraction to the archive it came from, and it
    is shown in the consent, so the user sees WHICH bytes the server runs
    from.
    """
    try:
        return _archive_sha256(archive)
    except Exception:  # noqa: BLE001 - an unreadable archive has no digest
        return None


# --- the URL bundles (decision 14) --------------------------------------------
#
# A bundle whose reference is an https url is DOWNLOADED at STAGE time (the
# installer), never at run time: the consent manifest is then built from the
# bytes that are on disk, so the consent covers the archive the server runs
# from, and the archive is plugin content (it lives in the tree, under the
# download folder of the bundle cache, which the trust hash covers).
#
# The download goes ONLY through PR 5's guarded downloader: the https-only
# rule, the SSRF guard, the redirect cap, the size cap and the timeout are
# PR 5's, and PR 5's tests cover them. There is no second https client here
# and ``ziro.webfetch`` is not touched.
#
# The url is checked BEFORE it is fetched, stored or printed: a url that
# carries a credential is refused (the credential would end up in a note, a
# log line and the consent), and the host is checked against the marketplace
# policy, the same check PR 5 applies to a source.


def is_bundle_url(ref: str) -> bool:
    """Whether a url names a bundle archive (its path ends in a bundle suffix)."""
    if not is_url(ref):
        return False
    try:
        path = urlsplit(ref).path
    except ValueError:  # a malformed authority
        return False
    return path.lower().endswith(BUNDLE_SUFFIXES)


def display_ref(ref: str) -> str:
    """A bundle reference as it may be SHOWN (a url never shows a credential).

    The reference of a url bundle is plugin-controlled and may carry a
    credential, so it is redacted wherever Ziro prints it (a note, a log line
    or the consent). ANY ref is redacted, whatever its scheme or its case
    (``HTTPS://u:pw@h``, ``http://u:pw@h``, a query token): a ref that is not a
    download url is still printed, and a secret must not ride along.
    """
    from ziro.plugins.fetchers import redact

    try:
        return redact(ref)
    except Exception:  # noqa: BLE001 - a reference is never worth an exception
        return "a bundle url"


def url_refusal(url: str) -> str:
    """The refusal for a bundle url ("" when it may be fetched).

    Three checks, all before the url is fetched, stored or printed:

    * a url that carries a credential is refused: the credential would end up
      in a note, a log line and the consent manifest;
    * the url is checked against the marketplace policy (the blocklist), the
      same check PR 5 applies to a source: a host the enterprise policy
      blocks is never fetched. The strict allowlist names MARKETPLACES, not
      the assets of a plugin, so it does not apply to a bundle url;
    * the HOST of the url is checked too: a blocked url entry names one url,
      but the assets of a plugin are served from the same host by other
      paths, so the block covers the host.
    """
    from ziro.plugins import fetchers

    if not url.lower().startswith("https://"):
        # https only (the same rule PR 5's downloader applies)
        return "only https downloads are allowed"
    refusal = fetchers.credential_refusal(url)
    if refusal:
        return refusal
    return _policy_refusal(url)


def _policy_refusal(url: str) -> str:
    """The marketplace-policy refusal for a url ("" when allowed).

    It is the part of ``url_refusal`` that also judges every REDIRECT hop of a
    download: a hop is server-chosen (a signed CDN url legitimately carries a
    ``sig=``), so the credential rule does not apply to it, the host policy
    does.
    """
    if not url.lower().startswith("https://"):
        return "only https downloads are allowed"
    try:
        from ziro.plugins import marketplace

        source = {"source": "url", "url": url}
        blocked = marketplace.check_source(source, allowlist=False)
        if blocked:
            return blocked
        return marketplace.check_source_host(source) or ""
    except Exception:  # noqa: BLE001 - a policy check must never raise
        logger.debug("the marketplace policy check failed")
        return "the bundle url is not allowed by the marketplace policy"


def download_bundle(url: str, dest: Path, *, max_bytes: int | None = None) -> str | None:
    """Download a bundle archive to ``dest``; the error text or ``None``.

    The download goes only through PR 5's guarded downloader (its caps are
    PR 5's: the archive size cap and the archive timeout), and the url is
    checked for a credential and against the marketplace policy first, so a
    forbidden url is never fetched. The policy is applied again to every
    redirect hop (and so to the final url): an allowed host that redirects to
    a blocked one downloads nothing.

    The bytes are written to a temporary file that is renamed into place: a
    failed or a partial download leaves nothing behind (there is no archive
    for the import to extract, and no half archive for the trust hash to
    cover).

    ``max_bytes`` lowers PR 5's per-download cap (the caller bounds the
    TOTAL volume of the downloads of one plugin); it never raises it.
    """
    refusal = url_refusal(url)
    if refusal:
        return refusal
    from ziro.plugins import fetchers

    limit = fetchers.ARCHIVE_MAX_BYTES
    if max_bytes is not None:
        limit = max(1, min(limit, int(max_bytes)))
    try:
        data = fetchers.download(
            url,
            max_bytes=limit,
            timeout=fetchers.ARCHIVE_TIMEOUT_S,
            hop_check=_policy_refusal,
        )
    except fetchers.FetchError as exc:
        return str(exc)
    part = dest.with_name(dest.name + ".part")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(data)
        part.replace(dest)
    except OSError as exc:
        _remove_path(part)
        return f"the bundle archive could not be written: {exc}"
    return None


def url_bundle_refs(plugin_dir: Path) -> list[str]:
    """The url bundles a plugin tree declares (the https refs of its manifests).

    Only the ``.mcpb``/``.dxt`` urls are bundles to download: a url with
    another suffix is not one (PR 1 surfaces it as a bundle marker, and it
    gets the "not downloaded" note). A missing or a broken manifest gives no
    reference at all.

    Two files are read: the plugin's own manifest (``.claude-plugin/plugin.json``)
    and the marketplace entry the installer wrote into the tree
    (``.ziro-entry.json``), because either one can declare the servers of a
    plugin.
    """
    refs: list[str] = []
    for name in (".claude-plugin/plugin.json", ".ziro-entry.json"):
        path = plugin_dir / name
        try:
            raw = json.loads(read_text_capped(path))  # a freshly fetched tree is untrusted: capped, regular files only
        except (OSError, ValueError, RecursionError, MemoryError):
            continue
        if not isinstance(raw, dict):
            continue
        value = raw.get("mcpServers")
        items: list[object] = []
        if isinstance(value, str):
            items = [value]
        elif isinstance(value, list):
            items = list(value)
        for item in items:
            if not isinstance(item, str) or not is_bundle_url(item):
                continue
            if item not in refs:
                refs.append(item)
    return refs


def download_url_bundles(plugin_dir: Path) -> list[str]:
    """Download the url bundles of a plugin tree; the errors (each one logged).

    The download happens at STAGE time (decision 14), so the consent manifest
    is built from the bytes that are on disk. An existing download is never
    re-fetched: the staging tree is fresh, so an update fetches the bytes
    again and a changed archive changes the content hash, which needs a new
    consent (the update waits for it, it never auto-trusts).

    The cache is the in-tree one (a staged tree is always a Ziro install, so
    the cache lives in the tree and the trust hash covers the download).

    The TOTAL volume of the downloads is bounded (the downloads happen before
    the user consents, so the volume is capped at ``MAX_URL_BUNDLE_BYTES``):
    the bundle that does not fit is not downloaded and the user is told.
    """
    errors: list[str] = []
    from ziro.plugins import fetchers

    refs = url_bundle_refs(plugin_dir)
    if len(refs) > MAX_URL_BUNDLES:
        # the downloads happen before the user consents, and a plugin declares
        # its own urls: the count is bounded (the rest is not downloaded).
        errors.append(
            f"the plugin declares {len(refs)} url bundles; only the first "
            f"{MAX_URL_BUNDLES} are downloaded"
        )
        refs = refs[:MAX_URL_BUNDLES]
    total = 0
    per_download = fetchers.ARCHIVE_MAX_BYTES
    for ref in refs:
        dest = archive_path(plugin_dir, ref, plugin_dir / CACHE_DIR)
        if dest is None:
            errors.append(f"{display_ref(ref)}: the bundle url has no place to land")
            continue
        if dest.is_file():
            # an existing download is never re-fetched, but it counts against
            # the total (a re-stage must not fetch another full budget)
            try:
                total += dest.stat().st_size
            except OSError:  # pragma: no cover - the file was just seen
                pass
            continue
        remaining = MAX_URL_BUNDLE_BYTES - total
        if remaining <= 0:
            errors.append(
                f"{display_ref(ref)}: the total download size of the plugin's "
                f"bundles is capped at {_mib(MAX_URL_BUNDLE_BYTES)} MiB; it was "
                "not downloaded"
            )
            continue
        limit = min(per_download, remaining)
        error = download_bundle(ref, dest, max_bytes=limit)
        if error is not None:
            logger.warning("the bundle download failed for {}: {}", display_ref(ref), error)
            note = f"{display_ref(ref)}: {error}"
            if limit < per_download and "too large" in error:
                note += (
                    f" (the total download size of the plugin's bundles is "
                    f"capped at {_mib(MAX_URL_BUNDLE_BYTES)} MiB)"
                )
            errors.append(note)
            continue
        try:
            size = dest.stat().st_size
        except OSError:  # pragma: no cover - the archive was just written
            size = 0
        if total + size > MAX_URL_BUNDLE_BYTES:
            # the download went over the budget: the archive is removed again
            # and the plugin does not carry it.
            _remove_path(dest)
            errors.append(
                f"{display_ref(ref)}: the total download size of the plugin's "
                f"bundles is capped at {_mib(MAX_URL_BUNDLE_BYTES)} MiB; it was "
                "not downloaded"
            )
            continue
        total += size
    return errors


def _mib(size: int) -> int:
    """A size in MiB (the cap is shown to the user)."""
    return max(1, round(size / (1024 * 1024)))


# --- the record of an extraction (OUTSIDE the plugin tree) --------------------


@dataclass(frozen=True)
class _FileEntry:
    """One file of an extracted tree: its path, its size and its digest."""

    path: str
    size: int
    sha256: str


def _file_digest(path: Path) -> str:
    """The sha256 of a file (streamed, so a big file costs no memory)."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _scan_tree(root: Path, declared: frozenset[str] | None = None) -> tuple[list[_FileEntry], list[str]]:
    """The regular files of a tree and the problems it holds.

    With ``declared`` (the paths the archive holds) only those files are
    digested: a file the server wrote next to its code is listed with an empty
    digest, so a big log or database costs a stat, not a read.

    The walk is iterative (a deep tree cannot raise a ``RecursionError``) and
    it never follows a symlink: a symlink, a hard link and a device file are
    PROBLEMS, not files, because an extracted tree must hold none of them.
    The marker this module writes is not part of the tree's content (it is
    Ziro's own bookkeeping, and it is never honoured).
    """
    base = Path(root)
    entries: list[_FileEntry] = []
    problems: list[str] = []
    stack: list[Path] = [base]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                items = sorted(it, key=lambda entry: entry.name)
        except OSError as exc:
            problems.append(f"the tree could not be read: {exc}")
            continue
        for item in items:
            path = Path(item.path)
            try:
                if item.is_symlink():
                    problems.append(f"a symlink ({item.name})")
                    continue
                if item.is_dir(follow_symlinks=False):
                    stack.append(path)
                    continue
                if not item.is_file(follow_symlinks=False):
                    problems.append(f"a special file ({item.name})")
                    continue
                info = item.stat(follow_symlinks=False)
                if info.st_nlink > 1:
                    problems.append(f"a hard link ({item.name})")
                    continue
                rel = path.relative_to(base).as_posix()
                if rel == _MARKER_NAME:
                    continue
                digest = _file_digest(path) if declared is None or rel in declared else ""
                entries.append(_FileEntry(rel, info.st_size, digest))
            except (OSError, ValueError) as exc:
                problems.append(f"a file could not be read: {exc}")
    entries.sort(key=lambda entry: entry.path)
    return entries, problems


def _records_path() -> Path:
    """The Ziro-owned state file that records what each extraction produced.

    It lives in the user root, never in (or next to) a plugin tree: the
    extracted cache is OUTSIDE the trust hash, so a record kept there could be
    planted together with the tree it is supposed to vouch for.
    """
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / RECORD_FILE


def _read_records() -> dict[str, dict]:
    """Every recorded extraction ({} when the file is absent or unreadable)."""
    try:
        data = json.loads(_records_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update_records(change) -> None:
    """Re-read the records under their lock, apply ``change``, write them back.

    The file is only written when the change really changed something, so a
    read-only pass never touches it, and the records of trees that are GONE
    are dropped, so the file does not grow without bound. Never raises: a
    record that cannot be written only costs a re-extraction."""
    from ziro.state.fileio import atomic_write_json, file_lock

    path = _records_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(path):
            records = _read_records()
            before = json.dumps(records, sort_keys=True, default=str)
            change(records)
            _prune_records(records)
            if json.dumps(records, sort_keys=True, default=str) == before:
                return
            atomic_write_json(path, records)
    except OSError:
        logger.debug("the bundle record could not be written")


def _prune_records(records: dict[str, dict]) -> None:
    """Drop the records of the trees that are gone."""
    for key, record in list(records.items()):
        if not isinstance(record, Mapping):
            records.pop(key, None)
            continue
        tree = record.get("path")
        if not isinstance(tree, str) or not tree:
            records.pop(key, None)
            continue
        try:
            if not Path(tree).is_dir():
                records.pop(key, None)
        except OSError:
            records.pop(key, None)


def _record_key(cache: Path, archive_sha256: str, binding: str = "") -> str:
    """The key of the record of one extraction.

    The identity of the extraction: the cache dir of the install (a plugin's
    ``.mcpb-cache`` or the Ziro data dir of a Claude Code install), the digest
    of the archive bytes AND the binding of the plugin's hashed content (the
    hash the consent covers). A record therefore covers exactly one tree of
    exactly one archive of exactly one plugin content, and a record of
    another tree (or another archive, or another content) never vouches for
    it.
    """
    try:
        cache_key = str(Path(cache).resolve())
    except (OSError, RuntimeError, ValueError):
        cache_key = str(cache)
    return f"{cache_key}|{archive_sha256}|{binding}"


def _write_record(
    key: str,
    dest: Path,
    digest: str,
    entries: list[_FileEntry],
    *,
    archive: Path,
    binding: str = "",
) -> None:
    """Record the extraction of an archive (the files it produced).

    The record is a CACHE, never the authority: it says which tree the last
    extraction produced, so a tree that was planted with a forged record is
    still refused (the archive is the authority, see
    :func:`_tree_is_verified`).
    """
    payload = {
        "path": str(dest),
        "archive_sha256": digest,
        "archive": str(archive),
        "binding": binding,
        "files": [
            {"path": entry.path, "size": entry.size, "sha256": entry.sha256}
            for entry in entries
        ],
    }

    def change(records: dict[str, dict]) -> None:
        records[key] = payload
        _prune_superseded(records, payload)

    _update_records(change)


_TREE_NAME_RE = re.compile(r"^.+-[0-9a-f]{12}$")


def _is_bundle_tree(tree: Path, archive: object, record: Mapping[str, object], cache: Path) -> bool:
    """Whether ``tree`` is a bundle extraction directory of this cache.

    The record file is a cache a writer can forge, so it never decides what is
    deleted by itself: the path has to be a real (non-symlink) directory that
    lives directly in the cache root and carries the exact name an extraction of
    these archive bytes gets (``<stem>-<12 hex digest>``)."""
    try:
        if tree.is_symlink() or not tree.is_dir():
            return False
        stem = Path(str(archive)).stem
        digest = str(record.get("archive_sha256") or "")[:12]
        if not stem or len(digest) != 12 or tree.name != f"{stem}-{digest}":
            return False
        if not _TREE_NAME_RE.match(tree.name):
            return False
        return tree.resolve().parent == cache.resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def _prune_superseded(records: dict[str, dict], payload: Mapping[str, object]) -> None:
    """Drop the tree of an archive whose bytes were replaced.

    A new archive gets a new digest and a new tree; the old tree would stay
    in the cache forever. The record of the OLD bytes of the SAME archive
    goes with it. The directory is only removed when it is a bundle tree of the
    cache the new extraction lives in (see :func:`_is_bundle_tree`); a record
    that names anything else is dropped and the directory is left alone.
    """
    archive = payload.get("archive")
    dest = payload.get("path")
    if not isinstance(dest, str) or not dest:
        return
    cache = Path(dest).parent
    for other_key, other in list(records.items()):
        if not isinstance(other, Mapping):
            continue
        if other.get("archive") != archive:
            continue
        tree = other.get("path")
        if not isinstance(tree, str) or not tree or tree == dest:
            continue
        if _is_bundle_tree(Path(tree), archive, other, cache):
            _remove_path(Path(tree))
        else:
            logger.warning("the bundle record names {} which is not a bundle tree; it is kept", tree)
        records.pop(other_key, None)


# --- the archive is the authority of an extraction ----------------------------
#
# The extracted tree lives in the cache, which the trust hash EXCLUDES, so a
# tree there is outside the consent. The consent covers the ARCHIVE (its
# bytes are plugin content), so the tree is verified against the archive
# itself: the files the archive holds are derived from its own bytes, and
# the tree has to hold exactly those (a file that was ADDED is ignored: a
# server may write its own state next to its code).
#
# The record (a plain file in the user root) is only a cache: it says which
# tree the last extraction produced. A record that was planted together with a
# tree can never make that tree pass, because the tree is compared with the
# ARCHIVE and never with the record.

_MANIFEST_CACHE: dict[tuple[str, str], list[_FileEntry]] = {}
# The plugin content hash of a tree, memoized on the tree's cheap signature.
_BINDING_CACHE: dict[str, tuple[str, str]] = {}


def _hash_stream(fh) -> str:
    """The sha256 of a stream (streamed, so a big file costs no memory)."""
    digest = hashlib.sha256()
    for chunk in iter(lambda: fh.read(_CHUNK_BYTES), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _archive_manifest(archive: Path, digest: str) -> list[_FileEntry] | None:
    """The files an archive holds: their path, their size and their sha256.

    The list is derived from the ARCHIVE's own bytes (the bytes the consent
    covers), never from a file beside the tree. ``None`` when the archive
    cannot be read (the caller rebuilds the tree then).

    The result is memoized per (archive, digest): the digest is recomputed on
    every use, so a replaced archive never reuses the memo of the old one.
    """
    key = (str(archive), digest)
    cached = _MANIFEST_CACHE.get(key)
    if cached is not None:
        return cached
    from ziro.plugins import fetchers

    entries: list[_FileEntry] = []
    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    target = fetchers._member_name(info.filename)
                    with zf.open(info) as fh:
                        entries.append(_FileEntry(target, int(info.file_size), _hash_stream(fh)))
        else:
            with tarfile.open(archive, mode="r:*") as tf:
                for tar_info in tf:
                    if not tar_info.isfile():
                        continue
                    target = fetchers._member_name(tar_info.name)
                    source = tf.extractfile(tar_info)
                    if source is None:
                        continue
                    with source as fh:
                        entries.append(_FileEntry(target, int(tar_info.size), _hash_stream(fh)))
    except Exception:  # noqa: BLE001 - an unreadable archive has no manifest
        logger.debug("the bundle archive {} could not be read", archive, exc_info=True)
        return None
    entries.sort(key=lambda entry: entry.path)
    if len(_MANIFEST_CACHE) > 32:
        _MANIFEST_CACHE.clear()
    _MANIFEST_CACHE[key] = entries
    return entries


def _archive_is_newer(archive: Path, dest: Path) -> bool:
    """Whether the archive was touched after the tree was built.

    A newer archive means the bytes may have changed: the tree is built again
    (the digest is recomputed anyway, so this is only the cheap first check).
    """
    try:
        archive_stamp = archive.stat().st_mtime_ns
        tree_stamp = dest.stat().st_mtime_ns
    except OSError:
        return True
    return archive_stamp > tree_stamp


# What an interpreter or a loader picks up on its own when it is merely present
# in the tree (module shadowing, a startup hook, a native library).
_AUTOLOAD_SUFFIXES = (".pth", ".pyc", ".pyo", ".pyd", ".node", ".so", ".dylib", ".dll")
_AUTOLOAD_NAMES = frozenset({
    "sitecustomize.py", "usercustomize.py", ".npmrc", "package.json", "pyvenv.cfg",
})
_AUTOLOAD_DIRS = frozenset({"node_modules", "__pycache__"})


def _is_autoload_addition(rel: str) -> bool:
    """Whether a file that is NOT in the archive could be loaded as code by the
    server's interpreter (module shadowing, a ``.pth``/``sitecustomize`` startup
    hook, a planted ``node_modules`` package, a native library).

    A server may keep its own state next to its code (logs, a database, json
    data), so such a file stays allowed; code, though, must come from the
    archive: it is the only thing the consent covers."""
    parts = rel.split("/")
    name = parts[-1].lower()
    if any(part in _AUTOLOAD_DIRS for part in parts[:-1]):
        return True
    return (
        name in _AUTOLOAD_NAMES
        or name.endswith(_AUTOLOAD_SUFFIXES)
        or name.endswith(_CODE_SUFFIXES)
    )


def _tree_is_verified(
    key: str,
    dest: Path,
    archive: Path,
    digest: str,
    binding: str = "",
) -> bool:
    """Whether the tree at ``dest`` is the extraction of these archive bytes.

    Three things have to hold, and NONE of them is the record alone:

    * the record exists, names THIS tree (its ``path``), THIS archive digest
      and THIS plugin content binding;
    * the tree holds the files the ARCHIVE holds, with the same size and the
      same digest (a file that was added is ignored, a file that was modified
      or removed is not);
    * the tree holds no symlink, no hard link and no device file (the ones a
      server wrote next to its code included).

    The archive is the authority: a record that was planted together with a
    tree never makes that tree pass.
    """
    record = _read_records().get(key)
    if not isinstance(record, Mapping):
        return False
    if record.get("path") != str(dest):
        return False
    if record.get("archive_sha256") != digest:
        return False
    if record.get("binding") != binding:
        return False
    manifest = _archive_manifest(archive, digest)
    if manifest is None:
        return False
    entries, problems = _scan_tree(dest, frozenset(entry.path for entry in manifest))
    if problems:
        return False
    actual = {entry.path: entry for entry in entries}
    for expected in manifest:
        found = actual.get(expected.path)
        if found is None or found.size != expected.size or found.sha256 != expected.sha256:
            return False
    expected_paths = {entry.path for entry in manifest}
    if any(path not in expected_paths and _is_autoload_addition(path) for path in actual):
        return False
    return not _archive_is_newer(archive, dest)


def plugin_binding(plugin_dir: Path) -> str:
    """The binding of an extraction to the plugin's HASHED content.

    The consent covers the plugin's content hash (the trust record holds it),
    so the record of an extraction is bound to it: a record of another tree
    (or of another content) never vouches for this one. The hash is memoized
    on the tree's cheap signature, so an unchanged tree is not re-hashed.

    An empty string when the tree cannot be hashed: the record is then bound
    to the archive alone, which is the weaker binding, never a stronger one.
    """
    from ziro.core import trust

    if is_read_only():  # a validation run needs no binding, and hashing reads the whole tree
        return ""
    key = str(plugin_dir)
    try:
        signature = trust.tree_signature(plugin_dir)
    except Exception:  # noqa: BLE001 - an unreadable tree has no signature
        signature = ""
    cached = _BINDING_CACHE.get(key)
    if cached is not None and cached[0] == signature:
        return cached[1]
    try:
        digest = trust.plugin_content_hash(plugin_dir)
    except Exception:  # noqa: BLE001 - an unreadable tree has no hash
        logger.debug("the plugin tree {} could not be hashed", plugin_dir, exc_info=True)
        digest = ""
    if len(_BINDING_CACHE) > 64:
        _BINDING_CACHE.clear()
    _BINDING_CACHE[key] = (signature, digest)
    return digest


# --- the extraction -----------------------------------------------------------


def _marker_path(dest: Path) -> Path:
    return dest / _MARKER_NAME


def _marker_text(digest: str, entries: list[_FileEntry]) -> str:
    """The marker of an extracted tree (the archive digest and the files).

    The marker is INFORMATION only: it lives inside the tree, which the trust
    hash excludes, so a tree that carries the right marker proves nothing.
    The binding is the record outside the tree.
    """
    lines = [digest, *(f"{entry.sha256}  {entry.path}" for entry in entries)]
    return "\n".join(lines) + "\n"


def _write_marker(dest: Path, digest: str, entries: list[_FileEntry]) -> None:
    """Write the marker of an extracted tree."""
    try:
        _marker_path(dest).write_text(_marker_text(digest, entries), encoding="utf-8")
    except OSError as exc:  # pragma: no cover - the tree stays, it is extracted again
        logger.debug("the bundle marker could not be written: {}", exc)


def _remove_path(path: Path) -> None:
    """Remove a file or a tree, ignoring what cannot be removed."""
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:  # pragma: no cover - the caller checks the result anyway
        logger.debug("the bundle path {} could not be removed: {}", path, exc)


def remove_extraction(tree: Path) -> None:
    """Remove an extracted tree and drop its record (the record of a tree that is gone is pruned)."""
    _remove_path(tree)
    _update_records(lambda _records: None)


def safe_extract(archive: Path, dest: Path) -> str | None:
    """Extract a bundle archive into ``dest``; the error text or ``None``.

    The extraction is PR 5's :func:`fetchers.safe_extract` (the D60 caps),
    into a FRESH temporary directory, and the tree is moved into place with
    one rename. A hostile archive (a zip-slip name, a link, a device file, too
    many entries, too much data, too high a ratio) is refused as a whole: the
    temporary tree is removed and ``dest`` never appears.

    A destination that ALREADY holds a tree is never accepted as the
    extraction: it is removed and the fresh tree takes its place. Whether the
    tree that ends up in place is the one this module extracted is decided by
    the record outside the tree (:func:`ensure_extracted`), never by "whatever
    was there first".
    """
    from ziro.plugins import fetchers

    try:
        is_zip = zipfile.is_zipfile(archive)
    except (OSError, RuntimeError, ValueError):
        is_zip = False
    if not is_zip:
        return "not a zip archive"
    try:
        digest = _archive_sha256(archive)
    except Exception as exc:  # noqa: BLE001 - an unreadable archive is an error text
        return str(exc)
    tmp = dest.with_name(f"{dest.name}.tmp-{os.getpid()}-{next(_TMP_COUNTER)}")
    _remove_path(tmp)  # a planted link at the temp name is unlinked, never followed
    try:
        fetchers.safe_extract(archive, tmp, strip_top=False)
    except (fetchers.FetchError, OSError) as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        return str(exc)
    entries, problems = _scan_tree(tmp)
    if problems:
        shutil.rmtree(tmp, ignore_errors=True)
        return f"the extracted bundle holds {problems[0]}"
    if dest.exists() or dest.is_symlink():
        # Something is already where the tree goes: it is removed, never
        # accepted as the extraction.
        _remove_path(dest)
    try:
        tmp.replace(dest)
    except OSError as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        return str(exc)
    _write_marker(dest, digest, entries)
    return None


@contextlib.contextmanager
def _extraction_lock(cache: Path) -> Iterator[None]:
    """Serialize the check, delete and re-extract of one cache dir across processes.

    Two ziro processes (the TUI and ``ziro plugin info``, a queue worker) would
    otherwise remove the tree the other one just moved into place. The lock file
    lives in the user root, keyed by the cache dir, never inside the plugin tree
    (a file there would change the plugin's hash)."""
    from ziro.core.paths import resolve_user_root
    from ziro.state.fileio import file_lock

    try:
        key = str(Path(cache).resolve())
    except (OSError, RuntimeError, ValueError):
        key = str(cache)
    name = hashlib.sha256(key.encode()).hexdigest()[:16]
    with file_lock(Path(cache), lock_path=resolve_user_root() / "locks" / f"bundle-{name}.lock"):
        yield


def ensure_extracted(
    cache: Path, archive: Path, *, binding: str = "", fresh: bool = False,
) -> tuple[Path | None, str | None]:
    """The extracted tree of an archive, extracted once.

    The tree is REUSED only when it is the tree this module extracted from
    these archive bytes: the archive is hashed, the record (a Ziro-owned
    state file OUTSIDE the plugin tree) has to name this tree, this archive
    digest and this plugin content binding, and the tree has to hold the
    files the ARCHIVE holds. A tree that was planted (with a forged record
    beside it), that was edited after the extraction, or that came from
    another archive is removed and built again from the archive (whose bytes
    the consent covers).

    The archive digest is memoized per (path, size, mtime_ns, inode), so a
    config build does not read a whole archive each time; ``fresh=True`` (the
    launch seam) hashes it for real. The check, the delete and the extraction
    run under a cross-process lock keyed by the cache dir, so a tree is never
    removed while another process is putting it in place.

    The error text or ``None`` is returned.
    """
    try:
        # A cache that is (or sits behind) a link would send the extraction anywhere.
        if cache.resolve() != cache.parent.resolve() / cache.name:
            return None, "the bundle cache is a link"
    except (OSError, RuntimeError, ValueError):
        return None, "the bundle cache could not be resolved"
    try:
        with _extraction_lock(cache):
            return _ensure_extracted_locked(cache, archive, binding, fresh)
    except OSError as exc:  # a refused lock (a symlink at the lock path)
        return None, f"the bundle cache could not be locked: {exc}"


def _ensure_extracted_locked(
    cache: Path, archive: Path, binding: str, fresh: bool,
) -> tuple[Path | None, str | None]:
    try:
        # once: the tree name and the checks share it
        digest = _archive_sha256(archive) if fresh else _stamped_sha256(archive)
    except Exception as exc:  # noqa: BLE001 - an unreadable archive is a note, not a crash
        return None, str(exc)
    dest = cache / _tree_name(archive, digest)
    key = _record_key(cache, digest, binding)
    if _tree_is_verified(key, dest, archive, digest, binding):
        return dest, None
    # The tree does not come from these bytes: it is removed and built again.
    _remove_path(dest)
    error = safe_extract(archive, dest)
    if error is not None:
        return None, error
    entries, problems = _scan_tree(dest)
    if problems:
        _remove_path(dest)
        return None, f"the extracted bundle holds {problems[0]}"
    _write_record(key, dest, digest, entries, archive=archive, binding=binding)
    # The tree that is now in place is the one the archive holds: a tree that
    # was swapped in the meantime is removed and built again.
    if not _tree_is_verified(key, dest, archive, digest, binding):
        _remove_path(dest)
        return None, "the extracted bundle does not match its archive"
    return dest, None


def verify_at_spawn(info: Mapping[str, object]) -> Path:
    """Re-verify a bundle's extraction right before its server is spawned.

    The MCP config is resolved long before the process starts, so the tree
    could be replaced in between. The archive is re-hashed and the tree is
    compared with it again here, at the launch seam.

    A ``ValueError`` is raised when the tree does not match the archive any
    more (the server is then not started at all).
    """
    archive = Path(str(info.get("archive") or ""))
    cache = Path(str(info.get("cache") or ""))
    binding = str(info.get("binding") or "")
    tree = str(info.get("tree") or "")
    if not archive.name or not cache.name:
        raise ValueError("the bundle was not verified: it names no archive")
    dest, error = ensure_extracted(cache, archive, binding=binding, fresh=True)
    if error is not None or dest is None:
        raise ValueError(f"the bundle was not verified: {error or 'the archive could not be extracted'}")
    if tree and str(dest) != tree:
        raise ValueError("the bundle was not verified: the extraction changed")
    return dest


# --- the manifest -------------------------------------------------------------


def _depth(value: object) -> int:
    """How deep a JSON value is nested (0 for a scalar, 1 for a flat list).

    The walk is iterative: a deeply nested document must not raise a
    ``RecursionError`` out of a function that never raises.
    """
    depth = 0
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        item, level = stack.pop()
        if isinstance(item, Mapping):
            depth = max(depth, level + 1)
            for child in item.values():
                stack.append((child, level + 1))
        elif isinstance(item, (list, tuple)):
            depth = max(depth, level + 1)
            for child in item:
                stack.append((child, level + 1))
    return depth


def read_bundle_manifest(root: Path) -> tuple[dict[str, object] | None, str | None]:
    """The ``manifest.json`` of an extracted bundle, or the error text.

    The manifest must be a JSON object with a non-empty ``name``: a bundle
    without a name has no server to surface. A manifest that is too big, too
    deeply nested or not JSON at all is refused: this function never raises.
    """
    path = root / "manifest.json"
    try:
        raw = json.loads(read_text_capped(path, MAX_MANIFEST_BYTES))
    except (OSError, ValueError, RecursionError) as exc:
        logger.debug("the bundle manifest of {} could not be read: {}", root, exc)
        return None, "manifest.json is missing or has no name"
    return _checked_manifest(raw)


def read_archive_manifest(archive: Path) -> tuple[dict[str, object] | None, str | None]:
    """The ``manifest.json`` read straight from the archive, nothing extracted.

    The import-time pass needs the server config for the consent, but a tree is
    only extracted after the consent (see :func:`ensure_extracted`)."""
    try:
        with zipfile.ZipFile(archive) as zf:
            info = zf.getinfo("manifest.json")
            if info.file_size > MAX_MANIFEST_BYTES:
                raise OSError("the manifest is too large")
            with zf.open(info) as fh:
                data = fh.read(MAX_MANIFEST_BYTES + 1)
        if len(data) > MAX_MANIFEST_BYTES:
            raise OSError("the manifest is too large")
        raw = json.loads(data.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - an unreadable archive is an error text
        logger.debug("the bundle manifest of {} could not be read: {}", archive, exc)
        return None, "manifest.json is missing or has no name"
    return _checked_manifest(raw)


def _checked_manifest(raw: object) -> tuple[dict[str, object] | None, str | None]:
    if not isinstance(raw, dict):
        return None, "manifest.json is missing or has no name"
    if _depth(raw) > MAX_MANIFEST_DEPTH:
        return None, "manifest.json is nested too deeply"
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, "manifest.json is missing or has no name"
    return raw, None


def _path_vars(root: Path) -> dict[str, str]:
    """The bundle path variables (the closed table of decision 12)."""
    home = Path.home().as_posix()
    return {
        "__dirname": root.as_posix(),
        "HOME": home,
        "DESKTOP": f"{home}/Desktop",
        "DOCUMENTS": f"{home}/Documents",
        "DOWNLOADS": f"{home}/Downloads",
        "pathSeparator": os.sep,
        "/": os.sep,
    }


def _expand_text(
    text: str,
    table: Mapping[str, str],
    plugin: "Plugin | None",
    plugin_root: Path | None,
    project_dir: Path | None,
) -> str:
    """The variables of one string: the bundle table, then the plugin variables.

    The bundle table is CLOSED: a name that is not in it stays exactly as
    written, so no environment variable and no shell syntax can enter a
    command. The plugin variables (``${CLAUDE_PLUGIN_ROOT}`` and friends) are
    expanded by PR 1's ``expand_plugin_vars``, and only when a plugin context
    is given; a ``${user_config.KEY}`` stays literal (it is filled in later,
    from the user's own values).

    A plugin context WITHOUT a plugin root expands nothing: the process
    working directory is never the plugin's tree, so it is never used as one.
    """
    out = _VAR_RE.sub(lambda m: table.get(m.group(1), m.group(0)), text)
    out = _PCT_VAR_RE.sub(lambda m: table.get(m.group(1), m.group(0)), out)
    if plugin is None or "${" not in out:
        return out
    if plugin_root is None:
        # No plugin root: the plugin variables stay exactly as written (the
        # working directory is not the plugin's tree).
        logger.debug("a bundle variable was not expanded: the plugin root is unknown")
        return out
    from ziro.plugins.vars import expand_plugin_vars

    try:
        return expand_plugin_vars(
            out,
            plugin_root=plugin_root,
            plugin_id=plugin.id,
            project_dir=project_dir if project_dir is not None else _workspace_root(),
            extra=dict(table),
        )
    except Exception as exc:  # noqa: BLE001 - a variable that cannot expand stays literal
        logger.debug("a bundle variable could not be expanded: {}", exc)
        return out


def _workspace_root() -> Path:
    """The workspace root (the anchor of the plugin variables)."""
    from ziro.core.paths import resolve_workspace_root

    try:
        return resolve_workspace_root()
    except Exception:  # noqa: BLE001 - the workspace is optional
        return Path.cwd()


def substitute(
    value: object,
    table: Mapping[str, str],
    *,
    plugin: "Plugin | None" = None,
    plugin_root: Path | None = None,
    project_dir: Path | None = None,
    _depth_now: int = 0,
) -> object:
    """Replace the ``${name}`` variables of a value, recursively.

    Only the names of ``table`` (and, with a plugin context, the plugin
    variables) are replaced; every other ``${...}`` stays exactly as written
    (a ``${user_config.KEY}`` one is filled in later, from the user's own
    values). The process environment is never read.

    The recursion is bounded: a value that is nested deeper than
    ``MAX_MANIFEST_DEPTH`` is left alone (it is never expanded), so a hostile
    document cannot make this function recurse without end.
    """
    if _depth_now > MAX_MANIFEST_DEPTH:
        return value
    if isinstance(value, str):
        return _expand_text(value, table, plugin, plugin_root, project_dir)
    if isinstance(value, list):
        return [
            substitute(
                item, table, plugin=plugin, plugin_root=plugin_root,
                project_dir=project_dir, _depth_now=_depth_now + 1,
            )
            for item in value
        ]
    if isinstance(value, dict):
        return {
            key: substitute(
                item, table, plugin=plugin, plugin_root=plugin_root,
                project_dir=project_dir, _depth_now=_depth_now + 1,
            )
            for key, item in value.items()
        }
    return value


def _mcp_config(manifest: Mapping[str, object]) -> Mapping[str, object] | None:
    """The ``server.mcp_config`` of a manifest, or ``None``."""
    server = manifest.get("server")
    if not isinstance(server, Mapping):
        return None
    mc = server.get("mcp_config")
    if not isinstance(mc, Mapping):
        return None
    return mc


def _merge_platform(cfg: dict[str, object]) -> dict[str, object]:
    """Merge ``platform_overrides[sys.platform]`` over the base config.

    The values of the platform override replace the base ones, except for
    ``env``, which is merged key-wise (the base keys stay).
    """
    overrides = cfg.pop("platform_overrides", None)
    if not isinstance(overrides, Mapping):
        return cfg
    platform = overrides.get(sys.platform)
    if not isinstance(platform, Mapping):
        return cfg
    env = cfg.get("env")
    merged_env: dict[str, object] = dict(env) if isinstance(env, Mapping) else {}
    for key, value in platform.items():
        if key == "env" and isinstance(value, Mapping):
            for env_key, env_value in value.items():
                merged_env[str(env_key)] = env_value
            continue
        cfg[str(key)] = value
    if merged_env:
        cfg["env"] = merged_env
    return cfg


def _as_arg(value: object) -> str | None:
    """One argument as a string, or ``None`` when it cannot be one."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return None


# The paths the bundle FORMAT itself defines: they are the bundle's own
# choice (the home directory, the plugin tree, the plugin data dir), so they
# are not held against the extraction dir.
#
# The variable has to be a WHOLE token (``${HOME}`` or ``%HOME%``): a value
# that merely starts with the letters of a variable (``HOMEdir/x``,
# ``DOCUMENTSX``) names nothing the format defines, so it gets no exception.
_FORMAT_PATH_VARS = (
    "HOME", "DESKTOP", "DOCUMENTS", "DOWNLOADS",
    "CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA",
)
# The variables of the bundle table alone: the plugin variables keep their
# ``${...}`` form (PR 1's own expansion), so the ``%name%`` form of one of
# them is not a variable of the format at all.
_PCT_FORMAT_VARS = ("HOME", "DESKTOP", "DOCUMENTS", "DOWNLOADS")
# A variable reference of the bundle format: ``${NAME}`` or ``%NAME%``.
_FORMAT_VAR_RE = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|%([A-Za-z_][A-Za-z0-9_]*)%"
)


# A Windows drive-relative value (``D:evil.exe``): a drive letter, a colon and a
# name that is not a number (``x:1`` is a host:port or a key:value, not a path).
_DRIVE_RELATIVE_RE = re.compile(r"^[A-Za-z]:(?![/\\])(?!\d+$)")

# What a program loads: a format path (``${HOME}/x.js``) outside the extraction
# may name a data folder, never one of these (the code that RUNS is the archive's).
_CODE_SUFFIXES = (
    ".js", ".mjs", ".cjs", ".ts", ".py", ".pyw", ".sh", ".bash", ".zsh", ".rb", ".pl",
    ".php", ".lua", ".jar", ".exe", ".com", ".bat", ".cmd", ".ps1", ".vbs", ".wsf", ".scr",
)


def _is_path_like(value: str) -> bool:
    """Whether a command or an argument names a PATH.

    A bare name (``node``) is looked up on PATH, the way the bundle format
    asks for. A flag (``--key=…``) and a url (``https://…``) name nothing on
    the filesystem, so they are never treated as a path.
    """
    if not value or value.startswith("-"):
        return False
    if "://" in value:
        return False
    if value.startswith(("/", "./", "../", "~")) or value in (".", ".."):
        return True
    # ``D:evil.exe`` is relative to the current directory OF DRIVE D on Windows
    if _DRIVE_RELATIVE_RE.match(value):
        return True
    return "/" in value or "\\" in value


def _inside(root: Path, candidate: Path) -> bool:
    """Whether a resolved path really lives inside the extraction dir."""
    try:
        return candidate.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _candidate(root: Path, value: str) -> Path | None:
    """The path a value names (relative to the extraction), or None."""
    try:
        candidate = Path(value).expanduser() if value.startswith("~") else Path(value)
    except (OSError, RuntimeError, ValueError):
        return None
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate


def _format_root(raw: str, format_roots: Mapping[str, str]) -> str | None:
    """The directory a path of the bundle FORMAT names, or ``None``.

    The variable has to be a WHOLE token: the text names one of the format
    variables (``${HOME}`` or ``%HOME%``) as a complete token. A value that
    merely starts with the letters of a variable (``HOMEdir/x``,
    ``DOCUMENTSX``, ``CLAUDE_PLUGIN_ROOTevil``) names nothing the format
    defines, so it gets no exception at all.
    """
    for match in _FORMAT_VAR_RE.finditer(raw):
        braced, percent = match.group(1), match.group(2)
        if braced is not None:
            name = braced
        else:
            name = percent or ""
            if name not in _PCT_FORMAT_VARS:
                continue
        if name not in _FORMAT_PATH_VARS:
            continue
        root = format_roots.get(name)
        if root:
            return str(root)
    return None


def _anchored(
    root: Path,
    value: str,
    raw: str = "",
    *,
    format_roots: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """Whether a command or an argument stays inside the extraction dir.

    A relative path resolves against the extraction dir (never against the
    Ziro process's working directory, which is the project root), and an
    absolute path outside the extraction is refused. A bare name is looked up
    on PATH.

    The paths of the bundle FORMAT are the exception: ``${HOME}``,
    ``${DESKTOP}``, ``${DOCUMENTS}``, ``${DOWNLOADS}``,
    ``${CLAUDE_PLUGIN_ROOT}`` and ``${CLAUDE_PLUGIN_DATA}`` name the places
    the format itself defines, so they are the bundle's own choice. The
    variable has to be a WHOLE token (never a prefix of a plain value), and
    the path has to stay INSIDE the directory the variable names (so
    ``${HOME}/../..`` is not the format's choice).
    """
    if not _is_path_like(value):
        return True, ""
    candidate = _candidate(root, value)
    if candidate is None:
        return False, value
    fmt = _format_root(raw, format_roots or {})
    if fmt is not None:
        if _inside(Path(fmt), candidate):
            return True, ""
        return False, value
    if not _inside(root, candidate):
        return False, value
    return True, ""


def _format_roots(
    root: Path,
    table: Mapping[str, str],
    plugin: "Plugin | None",
    plugin_root: Path | None,
) -> dict[str, str]:
    """The directories the bundle FORMAT variables point at (expanded).

    A name that is not expanded (the plugin variables without a plugin
    context) has no directory, so it gets no exception.
    """
    out: dict[str, str] = {}
    for name in _FORMAT_PATH_VARS:
        value = substitute(
            "${%s}" % name, table, plugin=plugin, plugin_root=plugin_root,
        )
        if not isinstance(value, str) or not value:
            continue
        try:
            if not Path(value).is_absolute():
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        out[name] = value
    return out


def _archive_file_set(archive: Path) -> frozenset[str] | None:
    """The relative paths the archive holds (from its own bytes), or None.

    The ARCHIVE is the authority of an extraction: the files it holds are
    derived from its own bytes (the bytes the consent covers), so a file that
    was ADDED to the tree is not one of them.
    """
    try:
        digest = _stamped_sha256(archive)
    except Exception:  # noqa: BLE001 - an unreadable archive has no file set
        return None
    entries = _archive_manifest(archive, digest)
    if entries is None:
        return None
    return frozenset(entry.path for entry in entries)


def _relative_to_root(root: Path, value: str) -> str | None:
    """The path of a value relative to the extraction, or None.

    None when the value does not live inside the extraction (a path of the
    bundle FORMAT, for instance: the anchoring rule already decided on it).
    """
    candidate = _candidate(root, value)
    if candidate is None:
        return None
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, RuntimeError, ValueError):
        return None


def _named_outside_archive(
    manifest: Mapping[str, object],
    root: Path,
    files: frozenset[str],
    values: list[str],
    table: Mapping[str, str],
    plugin: "Plugin | None",
    plugin_root: Path | None,
) -> str | None:
    """The file the manifest names that the archive does not hold, or None.

    Three things are checked: the entry point of the server (the code it
    runs), the command and the arguments. A path that names a DIRECTORY the
    archive holds (a data dir, say) is fine: the archive holds the files
    under it.

    A path that lives OUTSIDE the extraction (the only way to get there is a
    bundle-format variable such as ``${HOME}`` or ``${CLAUDE_PLUGIN_DATA}``) is
    a folder the server may use for its data, never code: the command (the
    first value) and any program-like file (a script, a binary) there is
    refused, because the code that runs must be a file of the consented
    archive. shortcut: an extension-less binary passed as a plain argument is
    not caught; upgrade if a bundle ever needs one outside the archive.
    """
    server = manifest.get("server")
    entry = server.get("entry_point") if isinstance(server, Mapping) else None
    if isinstance(entry, str) and entry.strip():
        value = substitute(
            entry, table, plugin=plugin, plugin_root=plugin_root,
        )
        text = value if isinstance(value, str) else entry
        relative = _relative_to_root(root, text)
        if relative is None or relative not in files:
            return text
    for index, value in enumerate(values):
        if not _is_path_like(value):
            continue
        relative = _relative_to_root(root, value)
        if relative is None:
            # outside the extraction (the format's own folder): data is fine,
            # code is not
            if index == 0 or value.lower().endswith(_CODE_SUFFIXES):
                return value
            continue
        if relative == ".":
            continue
        if relative in files:
            continue
        if any(name.startswith(relative + "/") for name in files):
            continue  # a directory the archive holds
        return value
    return None


def bundle_server_config(
    manifest: Mapping[str, object],
    root: Path,
    *,
    plugin: "Plugin | None" = None,
    plugin_root: Path | None = None,
    archive: Path | None = None,
) -> tuple[dict[str, object] | None, str | None]:
    """The Claude Code shaped server config of a bundle manifest.

    The result is ``{"command", "args", "env", "cwd"}``: a command and its
    arguments stay SEPARATE, so nothing a manifest holds can become a shell
    string, and the working directory is the extraction dir, so a relative
    path never resolves against the Ziro process's working directory. A
    command or an argument that names a path outside the extraction is
    refused. The error text (or ``None``) is returned when the manifest has
    no usable server.

    The ARCHIVE is the authority of the extraction, so it is passed here by
    every caller that serves a config: the files the manifest names (the
    entry point, the command and the arguments) have to be files the ARCHIVE
    holds. A file that was ADDED to the tree (a server may write its own
    state next to its code) is not one of them, so it can never be the code
    that runs. Without the archive the check is skipped (the callers that
    serve a config always pass it).
    """
    if plugin is not None and plugin_root is None:
        # The plugin variables would have no root: the working directory is
        # never the plugin's tree, so the server is refused instead.
        return None, "has no plugin root"
    mc = _mcp_config(manifest)
    if mc is None:
        return None, "has no server.mcp_config"
    cfg: dict[str, object] = {str(key): value for key, value in mc.items()}
    cfg = _merge_platform(cfg)
    command = cfg.get("command")
    if not isinstance(command, str) or not command.strip() or _has_control_chars(command):
        return None, "has no server.mcp_config"
    raw_args = cfg.get("args")
    args: list[str] = []
    if isinstance(raw_args, list):
        for item in raw_args:
            text = _as_arg(item)
            if text is None or _has_control_chars(text):
                continue
            args.append(text)
    raw_env = cfg.get("env")
    env: dict[str, str] = {}
    if isinstance(raw_env, Mapping):
        for key, value in raw_env.items():
            if not isinstance(key, str) or _has_control_chars(key):
                continue
            text = _as_arg(value)
            if text is None or _has_control_chars(text):
                continue
            env[key] = text
    # A Python server must not write bytecode next to its code: a ``__pycache__``
    # entry is one of the files the tree check refuses (it is loadable code).
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    out: dict[str, object] = {"command": command, "args": args, "env": env}
    table = _path_vars(root)
    substituted = substitute(out, table, plugin=plugin, plugin_root=plugin_root)
    if not isinstance(substituted, dict):  # pragma: no cover - substitute keeps the dict
        return None, "has no server.mcp_config"
    # The server is ANCHORED to the extraction: its working directory is the
    # extraction dir, and every path it names stays inside it.
    final_command = str(substituted.get("command") or "")
    raw_command = str(out.get("command") or "")
    sub_args = substituted.get("args")
    raw_arg_list = out.get("args")
    final_args = [str(a) for a in sub_args] if isinstance(sub_args, list) else []
    raw_args = [str(a) for a in raw_arg_list] if isinstance(raw_arg_list, list) else []
    format_roots = _format_roots(root, table, plugin, plugin_root)
    for index, value in enumerate([final_command, *final_args]):
        raw = raw_command if index == 0 else (raw_args[index - 1] if index - 1 < len(raw_args) else "")
        ok, offender = _anchored(root, value, raw, format_roots=format_roots)
        if not ok:
            return None, f"names a path outside the bundle: {offender}"
    if archive is not None:
        # The ARCHIVE is the authority: the file the server runs has to be one
        # of the files the archive holds. A file that was ADDED to the tree (a
        # server may write its own state next to its code) is not one of them,
        # so it can never be the code that runs.
        files = _archive_file_set(archive)
        if files is None:
            return None, "the archive could not be read"
        missing = _named_outside_archive(
            manifest, root, files, [final_command, *final_args], table, plugin, plugin_root,
        )
        if missing is not None:
            return None, f"names a file the archive does not hold: {missing}"
    out = dict(substituted)
    out["cwd"] = root.as_posix()
    return out, None


def refuse_after_user_config(
    manifest: Mapping[str, object],
    root: Path,
    archive: Path,
    before: Mapping[str, object],
    after: Mapping[str, object],
    *,
    plugin: "Plugin | None" = None,
    plugin_root: Path | None = None,
) -> str | None:
    """The reason a config is refused AFTER its ``${user_config.*}`` values went in.

    ``bundle_server_config`` judges the config while a ``${user_config.cmd}``
    reference is still a bare word, so a manifest DEFAULT (or any value) could
    name a binary or a script outside the archive afterwards, and the consent
    never showed it. The same rules therefore run again on the final command
    and arguments: a command that was filled in has to stay inside the
    extraction, and the code the server runs (the command, a script argument)
    has to be a file of the archive. A data path (a directory argument) stays
    allowed. ``None`` when the config is fine."""
    final_command = str(after.get("command") or "")
    if final_command != str(before.get("command") or ""):
        ok, offender = _anchored(root, final_command)
        if not ok:
            return f"names a path outside the bundle: {offender}"
    raw_args = after.get("args")
    final_args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
    files = _archive_file_set(archive)
    if files is None:
        return "the archive could not be read"
    missing = _named_outside_archive(
        manifest, root, files, [final_command, *final_args], _path_vars(root), plugin, plugin_root,
    )
    if missing is not None:
        return f"names a file the archive does not hold: {missing}"
    return None


def _user_options(manifest: Mapping[str, object]) -> dict[str, Mapping[str, object]]:
    """The ``user_config`` options of a manifest, in manifest order."""
    raw = manifest.get("user_config")
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Mapping[str, object]] = {}
    for key, value in raw.items():
        if isinstance(value, Mapping):
            out[str(key)] = value
    return out


def required_keys(manifest: Mapping[str, object]) -> list[str]:
    """The option keys that need a value before the server can start."""
    out: list[str] = []
    for key, option in _user_options(manifest).items():
        if option.get("required") is True and option.get("default") in (None, ""):
            out.append(key)
    return out


def default_values(
    manifest: Mapping[str, object],
    root: Path,
    *,
    plugin: "Plugin | None" = None,
    plugin_root: Path | None = None,
) -> dict[str, str]:
    """The default value of every option that has one."""
    if plugin is not None and plugin_root is None:
        # No plugin root: the plugin variables would have none either.
        return {}
    out: dict[str, str] = {}
    for key, option in _user_options(manifest).items():
        default = option.get("default")
        if default is None:
            continue
        if isinstance(default, str):
            value = default
        else:
            try:
                value = json.dumps(default, default=str)
            except (TypeError, ValueError):  # pragma: no cover - json never fails here
                value = str(default)
        out[key] = value
    substituted = substitute(out, _path_vars(root), plugin=plugin, plugin_root=plugin_root)
    if not isinstance(substituted, dict):  # pragma: no cover - substitute keeps the dict
        return {}
    return {str(key): str(value) for key, value in substituted.items()}
