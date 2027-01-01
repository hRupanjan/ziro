"""One plugin LSP server: process, connection, document sync, diagnostics store and the
crash/restart state machine (spec 8b, D57). Lives on the LspManager loop thread; logs through
loguru only, never stdout or stderr.

The server is a plugin-controlled process, so everything it sends is hostile input: strings are
sanitised and clipped before they are stored or logged, replies are small and safe, and the
client is read-only (``workspace/applyEdit`` is refused). ``lsprotocol`` (about 0.5 s to import)
is imported inside the functions that need it, so importing this module stays cheap."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import sys
from collections import OrderedDict, deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from loguru import logger

from ziro.core import proctree, winjob
from ziro.lsp.config import LspServerSpec, spawn_env, verify_spec_at_spawn
from ziro.lsp.jsonrpc import (
    HEADER_CAP,
    JsonRpcConnection,
    LspClosedError,
    LspMethodNotFound,
    LspProtocolError,
    LspResponseError,
    _clip,
)
from ziro.lsp.proc import kill_server, kill_server_now, tree_snapshot
from ziro.lsp.uris import path_key, path_to_uri, read_text_safe, uri_key, within
from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from lsprotocol import types

ServerState = Literal["idle", "starting", "running", "crashed", "failed", "missing", "stopped"]

MAX_DOCS = 64  # documents open in one server; the least recently used is closed beyond this
MAX_DOC_BYTES = 4 * 1024 * 1024  # a larger file is never sent
MAX_OPEN_BYTES = 16 * 1024 * 1024  # characters of all open documents together
MAX_DIAG_URIS = 256  # files whose diagnostics are remembered (least recently published goes first)
MAX_DIAGS_PER_URI = 200  # entries kept per publish, sliced before cattrs structures them
MAX_DIAG_BYTES = 4 * 1024 * 1024  # text of all remembered diagnostics together (least recently published goes first)
MAX_DIAG_MESSAGE_CHARS = 1_000  # a longer message is cut when it is stored
MAX_DIAG_FIELD_CHARS = 100  # `source` and `code`
MAX_CONFIG_ITEMS = 1_000  # `workspace/configuration` items answered per request
MAX_CONSECUTIVE_TIMEOUTS = 3  # requests in a row that time out before the server counts as hung
STDERR_LINES = 20
STDERR_LINE_CHARS = 300
RESTART_BACKOFF_S = 1.0  # first restart delay; doubles per restart
RESTART_BACKOFF_CAP_S = 30.0
REFUSAL_RETRY_S = 300.0  # a server refused at spawn (trust, consent, a changed file) is asked again after this long
SESSION_RESTART_BUDGET = 10  # restarts per session across all servers sharing one budget
_LAST_ERROR_CHARS = 300
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000

# method names are plain strings so this module never needs lsprotocol at import time
_INITIALIZE = "initialize"
_INITIALIZED = "initialized"
_SHUTDOWN = "shutdown"
_EXIT = "exit"
_DID_OPEN = "textDocument/didOpen"
_DID_CHANGE = "textDocument/didChange"
_DID_SAVE = "textDocument/didSave"
_DID_CLOSE = "textDocument/didClose"
_PUBLISH = "textDocument/publishDiagnostics"
_DID_CHANGE_CONFIGURATION = "workspace/didChangeConfiguration"
_CONFIGURATION = "workspace/configuration"
_WORKSPACE_FOLDERS = "workspace/workspaceFolders"
_APPLY_EDIT = "workspace/applyEdit"
_SHOW_DOCUMENT = "window/showDocument"
# answered `null`: nothing here executes, opens or changes anything
_NULL_REQUESTS = frozenset({
    "client/registerCapability", "client/unregisterCapability",
    "window/workDoneProgress/create", "window/showMessageRequest",
    "workspace/semanticTokens/refresh", "workspace/inlayHint/refresh", "workspace/inlineValue/refresh",
    "workspace/codeLens/refresh", "workspace/diagnostic/refresh",
})


class RestartBudget:
    """Restarts a session may spend across its servers: a crash loop in one server (or all of
    them) ends in `failed` instead of respawning without bound."""

    def __init__(self, limit: int = SESSION_RESTART_BUDGET) -> None:
        self.limit = limit
        self.used = 0

    @property
    def left(self) -> int:
        return max(0, self.limit - self.used)

    def take(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


@dataclass
class _Doc:
    uri: str
    version: int
    digest: bytes
    size: int


def _digest(text: str) -> bytes:
    return hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=16).digest()


def _slim_diagnostic(raw: object) -> dict[str, object] | None:
    """Only the fields the diagnostics block shows, clipped, so one publish cannot hold megabytes
    (`relatedInformation`, `data`, `codeDescription` and the rest are dropped unread)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("message"), str) or "range" not in raw:
        return None
    out: dict[str, object] = {"range": raw["range"], "message": raw["message"][:MAX_DIAG_MESSAGE_CHARS]}
    severity, source, code = raw.get("severity"), raw.get("source"), raw.get("code")
    if isinstance(severity, int) and not isinstance(severity, bool):
        out["severity"] = severity
    if isinstance(source, str):
        out["source"] = source[:MAX_DIAG_FIELD_CHARS]
    if isinstance(code, str):
        out["code"] = code[:MAX_DIAG_FIELD_CHARS]
    elif isinstance(code, int) and not isinstance(code, bool):
        out["code"] = code
    return out


def _client_version() -> str:
    try:
        from ziro._version import __version__

        return __version__
    except ImportError:
        return "0"


def initialize_params(spec: LspServerSpec) -> object:
    from lsprotocol import types
    from lsprotocol.converters import get_converter

    ws = path_to_uri(spec.workspace)
    params = types.InitializeParams(
        process_id=os.getpid(),
        client_info=types.ClientInfo(name="ziro", version=_client_version()),
        root_uri=ws,
        root_path=str(spec.workspace),
        workspace_folders=[types.WorkspaceFolder(uri=ws, name=spec.workspace.name or str(spec.workspace))],
        initialization_options=spec.config.initialization_options,
        capabilities=types.ClientCapabilities(
            general=types.GeneralClientCapabilities(position_encodings=[types.PositionEncodingKind.Utf16]),
            text_document=types.TextDocumentClientCapabilities(
                synchronization=types.TextDocumentSyncClientCapabilities(did_save=True),
                publish_diagnostics=types.PublishDiagnosticsClientCapabilities(version_support=True),
                definition=types.DefinitionClientCapabilities(link_support=True),
                references=types.ReferenceClientCapabilities(),
                hover=types.HoverClientCapabilities(
                    content_format=[types.MarkupKind.Markdown, types.MarkupKind.PlainText]),
                document_symbol=types.DocumentSymbolClientCapabilities(
                    hierarchical_document_symbol_support=True),
                implementation=types.ImplementationClientCapabilities(link_support=True),
                call_hierarchy=types.CallHierarchyClientCapabilities(),
            ),
            workspace=types.WorkspaceClientCapabilities(
                configuration=True, workspace_folders=True,
                symbol=types.WorkspaceSymbolClientCapabilities(),
                did_change_configuration=types.DidChangeConfigurationClientCapabilities(),
            ),
        ),
    )
    return get_converter().unstructure(params)


def _section(settings: object, section: object) -> object:
    if not isinstance(section, str) or not section:
        return settings
    node = settings
    for part in section.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


async def _spawn(argv: tuple[str, ...], cwd: Path, env: dict[str, str]) -> asyncio.subprocess.Process:
    pipe = asyncio.subprocess.PIPE  # never inherit stdio: an inherited stderr draws over the TUI
    if sys.platform == "win32":
        # Created suspended and put into a job object before it runs: whatever the server starts then dies with
        # it, even when the server crashed first or this process is killed (there is no process group to signal).
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=pipe, stdout=pipe, stderr=pipe, cwd=str(cwd), env=env, limit=HEADER_CAP,
            creationflags=_CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW | winjob.CREATE_SUSPENDED)
        winjob.adopt(proc.pid, resume=True, handle=winjob.process_handle(proc))
        return proc
    return await asyncio.create_subprocess_exec(
        *argv, stdin=pipe, stdout=pipe, stderr=pipe, cwd=str(cwd), env=env, limit=HEADER_CAP,
        start_new_session=True)  # its own session and group: stop kills the whole group


async def _exited(proc: asyncio.subprocess.Process) -> None:
    """Return once the leader exited. Polled, not ``proc.wait()``: that also waits for the pipes to
    close, which a surviving grandchild holding them open prevents."""
    while proc.returncode is None:
        await asyncio.sleep(0.1)


def _text(value: object, limit: int = _LAST_ERROR_CHARS) -> str:
    return printable_ascii(str(value))[:limit]


class LspServer:
    def __init__(
        self,
        spec: LspServerSpec,
        on_change: Callable[[], None] = lambda: None,
        *,
        headless: bool = False,
        budget: RestartBudget,
        active_ids: Callable[[], set[str] | None] | None = None,
    ) -> None:
        self.spec = spec
        self.state: ServerState = "missing" if spec.missing else "idle"
        self.restarts = 0
        self.last_error = f'Executable not found in $PATH: "{_text(spec.command, 200)}"' if spec.missing else ""
        self.pid: int | None = None
        self.stderr_tail: deque[str] = deque(maxlen=STDERR_LINES)
        self.headless = headless
        self.active_ids = active_ids  # the thread's active plugin set, asked at every spawn (None: global state)
        self.budget = budget  # one per session, shared by every server (required, no default)
        self._on_change = on_change
        self._proc: asyncio.subprocess.Process | None = None
        self._conn: JsonRpcConnection | None = None
        self._docs: OrderedDict[str, _Doc] = OrderedDict()
        self._open_bytes = 0
        # key -> (publish seq, diagnostics, document version the server named or None)
        self._diags: OrderedDict[str, tuple[int, tuple[types.Diagnostic, ...], int | None]] = OrderedDict()
        self._diag_sizes: dict[str, int] = {}  # estimated text bytes per remembered URI
        self._seq = 0
        self._waiters: dict[str, list[asyncio.Future[None]]] = {}
        self._start_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopping = False
        self._timeouts = 0
        self._last_timeout_at = 0.0  # loop time of the last timeout that was counted
        self._sync_lock = asyncio.Lock()  # one document sync at a time: version, open bytes, didOpen once
        self._retry_at = 0.0  # loop time before which a crashed server is not restarted
        self._refused_until = 0.0  # loop time after which a `failed` server that was refused at spawn may try again

    @property
    def publish_seq(self) -> int:
        return self._seq

    def publish_info(self, key: str) -> tuple[int, int | None] | None:
        """``(publish sequence, document version the server named or None)`` of the file's last publish."""
        entry = self._diags.get(key)
        return (entry[0], entry[2]) if entry is not None else None

    def refused(self) -> bool:
        """True for a server the spawn gate refused (trust, consent, a changed file): a new sync may replace it."""
        return self.state == "failed" and self._refused_until > 0

    def backoff_left(self) -> float:
        """Seconds before a crashed server may restart (0 when it may start now)."""
        if self.state != "crashed":
            return 0.0
        return max(0.0, self._retry_at - asyncio.get_running_loop().time())

    async def ensure_started(self) -> bool:
        """True when the server runs. Never raises. A restart is accounted (``restarts``, the session
        budget) only when it ran to an outcome, so a start cancelled by the caller's deadline or refused by the
        spawn gate spends nothing and keeps the backoff."""
        try:
            async with self._start_lock:
                if self._stopping or self.state == "running":
                    return self.state == "running"
                restart = False
                if self.state == "failed" and self._refused_until and asyncio.get_running_loop().time() >= self._refused_until:
                    self._set("idle")  # the refusal may have been transient (a consent, a pending tree hash)
                if self.state == "crashed":
                    if asyncio.get_running_loop().time() < self._retry_at:
                        return False  # backing off; the next use retries
                    if self.budget.left <= 0:
                        self._fail("the restart budget of this session is used up")
                        return False
                    restart = True
                elif self.state != "idle":
                    return False
                return await self._start(restart)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - starting a server never breaks the caller
            logger.opt(exception=True).debug("LSP '{}' start failed", self.spec.label)
            self._abandon()
            self._crash(f"could not start: {_text(exc)}")
            return False

    def _abandon(self) -> None:
        """Drop and reap whatever a failed start left behind."""
        proc, conn = self._detach()
        self.pid = None
        if proc is not None:
            kill_server_now(proc)
            self._spawn_task(self._reap(proc, conn))

    async def _start(self, restart: bool = False) -> bool:
        before = self.state
        try:
            return await self._boot(restart)
        except asyncio.CancelledError:  # a /stop at any await: nothing may stay `starting` or running
            self._abandon()
            if not self._stopping and self.state == "starting":
                self._set(before)  # `crashed` keeps its backoff and reason, `idle` starts afresh: nothing is spent
            raise

    def _spent_restart(self, restart: bool) -> None:
        """Account a restart that ran to an outcome (running, crashed again, could not spawn). One that was
        cancelled by the caller's deadline or refused by the spawn gate is not a crash: nothing is spent."""
        if restart:
            self.restarts += 1
            self.budget.take()

    async def _boot(self, restart: bool = False) -> bool:
        cfg = self.spec.config
        self._set("starting")
        self._clear_docs()
        self._diags.clear()
        self._diag_sizes.clear()
        self._timeouts = 0
        # right before every spawn (first start and each restart), without the discovery cache
        refusal = await asyncio.to_thread(
            verify_spec_at_spawn, self.spec, headless=self.headless, active_ids=self.active_ids)
        if self._stopping:
            return False  # stop() won the race while the tree was hashed: spawn nothing
        if refusal:
            self._fail(f"not started: {_text(refusal)}")
            self._refused_until = asyncio.get_running_loop().time() + REFUSAL_RETRY_S
            return False
        self._refused_until = 0.0
        if not self.spec.workspace.is_dir():
            self._fail(f"not started: workspace folder not found: {_text(self.spec.workspace)}")
            return False
        try:
            with proctree.spawning():  # until ``_proc`` is set, the signal handler's kill cannot see the child
                proc = await _spawn(self.spec.argv, self.spec.workspace, spawn_env(self.spec))
                orphan = self._stopping  # stop() ran during the spawn and found no process: this one is ours to end
                if orphan:
                    kill_server_now(proc)
                else:
                    self._proc, self.pid = proc, proc.pid
        except (OSError, ValueError) as exc:
            self._spent_restart(restart)
            self._crash(f"could not start: {_text(exc)}")
            return False
        if orphan:
            await kill_server(proc)
            return False
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        conn = JsonRpcConnection(proc.stdout, proc.stdin, on_request=self._on_request,
                                 on_notification=self._on_notification, name=self.spec.label)
        self._conn = conn
        conn.start()
        self._spawn_task(self._drain_stderr(proc.stderr))
        self._spawn_task(self._watch(conn, proc))
        try:
            await conn.request(_INITIALIZE, initialize_params(self.spec), timeout_s=cfg.startup_timeout / 1000)
            await conn.notify(_INITIALIZED, {})
            if cfg.settings is not None:
                await conn.notify(_DID_CHANGE_CONFIGURATION, {"settings": cfg.settings})
        except asyncio.TimeoutError:
            reason = f"no initialize answer within {cfg.startup_timeout} ms"
        except (LspClosedError, LspResponseError, LspProtocolError, OSError) as exc:
            reason = str(exc) or type(exc).__name__
        else:
            if self._stopping:
                return False  # stop() runs the teardown
            # no await between this check and "running"; a leader that already exited (a child holds
            # the pipes open) is a crash, and _watch has stopped looking by now
            if not conn.closed.is_set() and proc.returncode is None:
                self._spent_restart(restart)
                self._set("running")
                return True
            reason = conn.closed_reason or "server exited"
        if self._stopping:
            return False
        self._abandon()
        self._spent_restart(restart)
        self._crash(reason)
        return False

    def _spawn_task(self, coro: Coroutine[object, object, None]) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        """Read stderr to the end so the child never blocks on a full pipe; keep a short tail of
        sanitised lines (never printed, never logged raw)."""
        try:
            while chunk := await stream.read(4096):
                for line in chunk.decode("utf-8", "replace").splitlines():
                    self.stderr_tail.append(_text(line, STDERR_LINE_CHARS))
        except (OSError, ValueError):
            return

    async def _watch(self, conn: JsonRpcConnection, proc: asyncio.subprocess.Process) -> None:
        closed = asyncio.ensure_future(conn.closed.wait())
        exited = asyncio.ensure_future(_exited(proc))
        try:
            await asyncio.wait({closed, exited}, return_when=asyncio.FIRST_COMPLETED)
            if not closed.done():  # the leader exited but a child may hold the pipe open
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(closed), 1.0)
        finally:
            closed.cancel()
            exited.cancel()
        await self._conn_lost(conn, conn.closed_reason or "server exited")

    async def _conn_lost(self, conn: JsonRpcConnection, reason: str) -> None:
        if self._stopping or self._conn is not conn or self.state not in ("running", "starting"):
            return  # a stop, a superseded connection, or _start handles it
        if self.state == "starting":
            return  # _start sees the closed link itself
        proc, _ = self._detach()
        self._crash(reason)  # the state changes before the first await: a second caller sees it
        await self._reap(proc, conn)

    def _detach(self) -> tuple[asyncio.subprocess.Process | None, JsonRpcConnection | None]:
        proc, conn = self._proc, self._conn
        self._proc = self._conn = None
        return proc, conn

    async def _reap(self, proc: asyncio.subprocess.Process | None, conn: JsonRpcConnection | None) -> None:
        """Close the link and kill the whole process group, also when the leader already exited."""
        with contextlib.suppress(Exception):
            if conn is not None:
                await conn.aclose()
        if proc is not None:
            with contextlib.suppress(Exception):
                await kill_server(proc)

    def _crash(self, reason: str) -> None:
        if self._stopping:
            return
        cfg = self.spec.config
        self.pid = None
        self._clear_docs()
        self._wake(None)
        restartable = cfg.restart_on_crash and self.restarts < cfg.max_restarts
        if restartable and self.budget.left <= 0:
            reason, restartable = f"{reason} (the restart budget of this session is used up)", False
        self.last_error = _text(reason)
        if restartable:
            delay = min(RESTART_BACKOFF_CAP_S, RESTART_BACKOFF_S * 2 ** self.restarts)
            self._retry_at = asyncio.get_running_loop().time() + delay
        self._set("crashed" if restartable else "failed")
        logger.warning("LSP server '{}' stopped: {}", self.spec.label, self.last_error)

    def _fail(self, reason: str) -> None:
        """A permanent failure (refused spawn, restart budget): one note, never retried."""
        self.pid = None
        self.last_error = _text(reason)
        self._set("failed")
        self._wake(None)
        logger.warning("LSP server '{}' will not run: {}", self.spec.label, self.last_error)

    def _set(self, state: ServerState) -> None:
        self.state = state
        try:
            self._on_change()
        except Exception:  # noqa: BLE001 - a listener never breaks the state machine
            logger.opt(exception=True).debug("LSP on_change callback failed")

    def _wake(self, key: str | None) -> None:
        for k in list(self._waiters) if key is None else [key]:
            for fut in self._waiters.pop(k, []):
                if not fut.done():
                    fut.set_result(None)

    def _on_notification(self, method: str, params: object) -> None:
        if method != _PUBLISH:
            logger.debug("LSP '{}' {}", self.spec.label, _clip(method))
            return
        if not isinstance(params, dict):
            return
        uri, raw = params.get("uri"), params.get("diagnostics")
        if not isinstance(uri, str) or not isinstance(raw, list):
            return
        key = uri_key(uri, root=self.spec.workspace)
        if key is None:
            return  # not a local file, or outside the workspace: dropped
        try:
            from lsprotocol import types
            from lsprotocol.converters import get_converter

            converter = get_converter()
            diags: list[types.Diagnostic] = []
            for item in raw[:MAX_DIAGS_PER_URI]:  # sliced first: cattrs took seconds on 300,000 entries
                slim = _slim_diagnostic(item)
                if slim is None:
                    continue
                try:
                    diags.append(converter.structure(slim, types.Diagnostic))
                except Exception:  # noqa: BLE001 - one malformed entry does not drop the others
                    continue
        except Exception as exc:  # noqa: BLE001
            logger.debug("LSP '{}' malformed diagnostics: {}", self.spec.label, _clip(repr(exc), 300))
            return
        version = params.get("version")
        self._seq += 1
        self._diags[key] = (self._seq, tuple(diags),
                            version if isinstance(version, int) and not isinstance(version, bool) else None)
        self._diags.move_to_end(key)
        self._diag_sizes[key] = sum(len(d.message) + len(d.source or "") + 100 for d in diags)
        while len(self._diags) > 1 and (len(self._diags) > MAX_DIAG_URIS
                                        or sum(self._diag_sizes.values()) > MAX_DIAG_BYTES):
            old_key, _ = self._diags.popitem(last=False)
            self._diag_sizes.pop(old_key, None)
        self._wake(key)

    async def _on_request(self, method: str, params: object) -> object:
        """Server-to-client requests. Nothing here runs, opens or edits anything."""
        if method == _CONFIGURATION:
            items = params.get("items") if isinstance(params, dict) else None
            if not isinstance(items, list):
                return []
            return [_section(self.spec.config.settings, it.get("section") if isinstance(it, dict) else None)
                    for it in items[:MAX_CONFIG_ITEMS]]
        if method == _WORKSPACE_FOLDERS:
            return [{"uri": path_to_uri(self.spec.workspace), "name": self.spec.workspace.name}]
        if method == _APPLY_EDIT:  # the client is read-only: an edit is refused, not applied
            return {"applied": False, "failureReason": "this client is read-only"}
        if method == _SHOW_DOCUMENT:
            return {"success": False}
        if method in _NULL_REQUESTS:
            return None
        raise LspMethodNotFound(method)

    def _live(self) -> JsonRpcConnection:
        if self.state != "running" or self._conn is None or self._conn.closed.is_set():
            raise LspClosedError(self.last_error or self.state)
        return self._conn

    def _clear_docs(self) -> None:
        self._docs.clear()
        self._open_bytes = 0

    async def sync_document(self, path: Path, *, force_change: bool) -> int | None:
        """Send didOpen (first time) or didChange (full text). The document version, or None when
        the file cannot be read as a regular file under the size cap, or resolves outside the
        workspace (a path argument never pushes ``~/.aws/credentials`` into a plugin process).
        Raises only LspClosedError. Calls are serialised, so a file gets one didOpen and strictly
        increasing versions however many tool calls overlap."""
        self._live()
        real = Path(os.path.realpath(path))  # one canonical path for the URI sent and the key
        if not within(real, self.spec.workspace):
            return None
        async with self._sync_lock:
            conn = self._live()
            text = await asyncio.to_thread(read_text_safe, real, max_bytes=MAX_DOC_BYTES)
            if text is None:
                return None
            key, uri = path_key(real), path_to_uri(real)
            digest = _digest(text)
            doc = self._docs.get(key)
            # The bookkeeping comes BEFORE the awaited flush: `notify` writes the message at once, so a
            # caller cancelled while flushing (the graph seam's deadline) has already sent it, and the
            # next sync must neither re-open the document nor reuse the version.
            before = None if doc is None else (doc.version, doc.digest, doc.size)
            try:
                if doc is None:
                    lang = dict(self.spec.languages).get(path.suffix.lower(), "plaintext")
                    doc = self._docs[key] = _Doc(uri, 1, digest, len(text))
                    self._open_bytes += doc.size
                    await conn.notify(_DID_OPEN, {"textDocument": {
                        "uri": uri, "languageId": lang, "version": 1, "text": text}})
                elif force_change or doc.digest != digest:
                    self._open_bytes += len(text) - doc.size
                    doc.version, doc.digest, doc.size = doc.version + 1, digest, len(text)
                    await conn.notify(_DID_CHANGE, {
                        "textDocument": {"uri": uri, "version": doc.version}, "contentChanges": [{"text": text}]})
                self._docs.move_to_end(key)
                await self._evict(keep=key, conn=conn)
            except Exception as exc:  # a failed write (not a cancel): the server never got it
                self._undo_sync(key, doc, before)
                if isinstance(exc, LspClosedError):
                    raise
                if isinstance(exc, (LspProtocolError, OSError)):
                    raise LspClosedError(_text(exc)) from exc
                raise
            return doc.version

    def _undo_sync(self, key: str, doc: _Doc | None, before: tuple[int, bytes, int] | None) -> None:
        if doc is None or self._docs.get(key) is not doc:
            return
        if before is None:
            del self._docs[key]
            self._open_bytes -= doc.size
        else:
            self._open_bytes += before[2] - doc.size
            doc.version, doc.digest, doc.size = before

    async def _evict(self, *, keep: str, conn: JsonRpcConnection) -> None:
        """Close the least recently used documents beyond the count and size caps."""
        while len(self._docs) > MAX_DOCS or self._open_bytes > MAX_OPEN_BYTES:
            key = next((k for k in self._docs if k != keep), None)
            if key is None:
                return
            doc = self._docs.pop(key)
            self._open_bytes -= doc.size
            with contextlib.suppress(LspClosedError, LspProtocolError, OSError):
                await conn.notify(_DID_CLOSE, {"textDocument": {"uri": doc.uri}})

    async def save(self, path: Path) -> None:
        try:
            await self._live().notify(_DID_SAVE, {"textDocument": {"uri": path_to_uri(Path(os.path.realpath(path)))}})
        except (LspProtocolError, OSError) as exc:
            raise LspClosedError(_text(exc)) from exc

    async def wait_diagnostics(
        self, key: str, after_seq: int, timeout_s: float, min_version: int | None = None,
    ) -> tuple[types.Diagnostic, ...] | None:
        """The diagnostics published after `after_seq`; with `min_version` a publish that names an
        older document version (a slow server answering the previous edit) is not fresh."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while True:
            entry = self._diags.get(key)
            if entry is not None and entry[0] > after_seq and (
                    min_version is None or entry[2] is None or entry[2] >= min_version):
                return entry[1]
            remaining = deadline - loop.time()
            if self.state != "running" or remaining <= 0:
                return None
            fut: asyncio.Future[None] = loop.create_future()
            self._waiters.setdefault(key, []).append(fut)
            try:
                await asyncio.wait_for(fut, remaining)
            except asyncio.TimeoutError:
                return None
            finally:
                waiting = self._waiters.get(key)
                if waiting is not None and fut in waiting:
                    waiting.remove(fut)
                    if not waiting:
                        del self._waiters[key]

    async def request(self, method: str, params: object) -> object:
        """A request bounded by `requestTimeout`. Raises LspClosedError when not running. A server
        whose requests keep timing out is hung: it is killed and counts as a crash."""
        conn = self._live()
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            result = await conn.request(method, params, timeout_s=self.spec.config.request_timeout / 1000)
        except asyncio.TimeoutError:
            # parallel requests that time out together are one stall, not several: a timeout counts
            # only when its request began after the previously counted one fired (or in the same clock tick:
            # time.monotonic() ticks every ~16 ms on Windows, and a back-to-back request starts in the tick
            # in which the previous one timed out)
            if started >= self._last_timeout_at:
                self._last_timeout_at = loop.time()
                self._timeouts += 1
            if self._timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                await self._conn_lost(conn, "the server stopped answering requests")
            raise
        self._timeouts = 0
        return result

    def kill_now(self) -> None:
        """Synchronously kill the whole process group: the last resort when a bounded `stop` did
        not finish (the caller gave up waiting). Never raises."""
        self._stopping = True
        proc, _ = self._detach()
        if proc is not None:
            kill_server_now(proc)
        self.pid = None
        if self.state != "missing":
            self.state = "stopped"  # no callback: this may run in a signal handler; the status is republished by the caller

    async def stop(self, grace_s: float | None = None) -> None:
        """Shutdown, exit, then ALWAYS the group kill. Every wait is bounded (by ``shutdownTimeout``,
        or ``grace_s`` when that is shorter); never raises."""
        self._stopping = True
        proc, conn = self._proc, self._conn
        wait_s = self.spec.config.shutdown_timeout / 1000
        if grace_s is not None:
            wait_s = min(wait_s, grace_s)
        known = tree_snapshot(proc) if proc is not None else []  # before the leader may exit by itself
        try:
            if conn is not None and proc is not None and self.state == "running" and not conn.closed.is_set():
                with contextlib.suppress(Exception):
                    await conn.request(_SHUTDOWN, None, timeout_s=wait_s)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(conn.notify(_EXIT), wait_s)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(_exited(proc), wait_s)
        finally:
            proc, conn = self._detach()
            if proc is not None:
                kill_server_now(proc, known)  # sync, so a cancelled stop still ends with the kill
            # all synchronous work first: a second cancellation in the awaits below loses nothing
            for task in list(self._tasks):
                task.cancel()
            self.pid = None
            self._clear_docs()
            self._wake(None)
            if self.state != "missing":
                self._set("stopped")
            await self._reap(proc, conn)
            await asyncio.gather(*self._tasks, return_exceptions=True)
