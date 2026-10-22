"""Content-Length framed JSON-RPC 2.0 over a child process's stdio (the LSP base
protocol): requests, notifications, server-to-client requests, cancellation and
the D57 size caps. Runs on the LSP loop thread; logs through loguru only.

The peer is a plugin-controlled process, so every byte it sends is hostile:
header and body sizes are capped, the length must be one plain decimal number,
anything that is not a frame disconnects, and nothing the peer does can queue
unbounded work or block a caller past its timeout."""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Protocol

from loguru import logger

HEADER_CAP = 64 * 1024
BODY_CAP = 32 * 1024 * 1024
MAX_SERVER_REQUESTS = 128  # server-to-client requests being answered at once
WRITE_TIMEOUT_S = 30.0  # a peer that stops reading stdin is disconnected, whatever a request's own timeout
WRITE_CEILING = 2 * BODY_CAP  # bytes queued for a peer that is not reading before it is disconnected
FRAME_TIMEOUT_S = 30.0  # a frame must arrive in full within this once its first byte did
REQUEST_HANDLER_TIMEOUT_S = 10.0  # a server-to-client request is answered within this
MAX_CONTAINERS = 1_500_000  # `{` and `[` bytes per body: a 32 MiB body of `{}` would parse into ~840 MiB
_MAX_ID_CHARS = 256  # a server request id is echoed back, so it is short
_LOG_CAP = 100
_NON_PROTOCOL = "non-protocol output on stdout"
_LENGTH = re.compile(rb"[0-9]{1,12}")
_ERROR_TEXT_CAP = 500

JsonObject = dict[str, object]
RequestHandler = Callable[[str, object], Awaitable[object]]
NotificationHandler = Callable[[str, object], None]


class LspProtocolError(Exception):
    """The server broke the base protocol (stdout that is not a frame, oversize frame)."""


class LspClosedError(Exception):
    """The connection is closed (the server exited or was disconnected)."""


class LspMethodNotFound(Exception):
    """Raised by a request handler for a server request the client does not serve."""


class LspResponseError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"{message} (code {code})")
        self.code = code
        self.message = message


class StreamWriterLike(Protocol):
    def write(self, data: bytes) -> object: ...
    async def drain(self) -> None: ...
    def is_closing(self) -> bool: ...


_ENCODER = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _clip(value: object, limit: int = _LOG_CAP) -> str:
    """A peer-controlled value as a short repr for a log record: the repr escapes control
    characters, so a record can never carry a terminal escape sequence."""
    return repr(str(value)[:limit])


def encode_message(msg: Mapping[str, object]) -> bytes:
    """The framed bytes of ``msg``. The size cap is enforced WHILE encoding (chunk by chunk),
    so a small value that fans out into a huge body (one object referenced a million times)
    is refused before it is built, not after."""
    parts: list[bytes] = []
    size = 0
    try:
        for chunk in _ENCODER.iterencode(msg):
            data = chunk.encode("utf-8")
            size += len(data)
            if size > BODY_CAP:
                raise LspProtocolError("message body exceeds 32 MiB")
            parts.append(data)
    except (TypeError, ValueError, RecursionError) as exc:  # unserializable value, NaN, lone surrogate
        raise LspProtocolError(f"message is not JSON serializable: {exc}") from exc
    return b"Content-Length: %d\r\n\r\n" % size + b"".join(parts)


async def read_message(reader: asyncio.StreamReader) -> JsonObject | None:
    """One framed message, or ``None`` on a clean EOF between messages. The
    reader's stream limit should be ``HEADER_CAP`` (it bounds ``readuntil``); the
    header size is re-checked here so a larger limit cannot widen the cap. Waiting
    for a message to START has no deadline; once its first byte arrived the whole
    frame must follow within ``FRAME_TIMEOUT_S``."""
    first = await reader.read(1)
    if not first:
        return None
    try:
        async with asyncio.timeout(FRAME_TIMEOUT_S):
            return await _read_frame(reader, first)
    except TimeoutError as exc:
        raise LspProtocolError("timed out reading a message") from exc


async def _read_frame(reader: asyncio.StreamReader, first: bytes) -> JsonObject:
    try:
        head = first + await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError as exc:
        raise LspProtocolError("message header exceeds 64 KiB") from exc
    except asyncio.IncompleteReadError as exc:
        raise LspProtocolError(_NON_PROTOCOL) from exc
    if len(head) > HEADER_CAP:
        raise LspProtocolError("message header exceeds 64 KiB")
    length: int | None = None
    for line in head[:-4].split(b"\r\n"):
        name, sep, value = line.partition(b":")
        if not sep:
            raise LspProtocolError(_NON_PROTOCOL)
        if name.strip().lower() == b"content-length":
            digits = value.strip()
            # one plain decimal number: no sign, no underscores, no non-ASCII digits, no repeats
            if length is not None or _LENGTH.fullmatch(digits) is None:
                raise LspProtocolError(_NON_PROTOCOL)
            length = int(digits)
    if length is None:
        raise LspProtocolError(_NON_PROTOCOL)
    if length > BODY_CAP:
        raise LspProtocolError("message body exceeds 32 MiB")
    try:
        body = await reader.readexactly(length)
    except asyncio.IncompleteReadError as exc:
        raise LspProtocolError("truncated message") from exc
    # a cheap bound on how far the body expands when parsed (every dict and list is an allocation)
    if body.count(b"{") + body.count(b"[") > MAX_CONTAINERS:
        raise LspProtocolError("message structure is too large")
    try:
        msg = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # RecursionError: deeply nested JSON
        raise LspProtocolError(_NON_PROTOCOL) from exc
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        raise LspProtocolError(_NON_PROTOCOL)
    return msg


def _error_reply(rid: object, code: int, message: str) -> JsonObject:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _is_id(value: object) -> bool:
    return isinstance(value, (int, str)) and not isinstance(value, bool)


class JsonRpcConnection:
    """One client connection. Every message is ONE ``write()`` so frames never
    interleave; ids are per-connection integers from 1."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: StreamWriterLike,
        *,
        on_request: RequestHandler,
        on_notification: NotificationHandler,
        name: str,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._on_request = on_request
        self._on_notification = on_notification
        self._name = name
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[object]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._read_task: asyncio.Task[None] | None = None
        self._flusher: asyncio.Task[bool] | None = None
        self._written = 0  # writes so far (the flusher re-drains when it moved)
        self._queued = 0  # bytes written since the peer last drained
        self.closed = asyncio.Event()
        self.closed_reason = ""

    def start(self) -> None:
        self._read_task = asyncio.create_task(self._read_loop(), name=f"lsp-read-{self._name}")

    async def request(self, method: str, params: object, *, timeout_s: float) -> object:
        if self.closed.is_set():
            raise LspClosedError(self.closed_reason)
        rid = next(self._ids)
        fut: asyncio.Future[object] = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        msg: JsonObject = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params

        flushed = False

        async def _roundtrip() -> object:
            nonlocal flushed
            await self._send(msg)
            flushed = True
            return await fut

        try:
            # the timeout covers the write too: a peer that never reads stdin cannot hang the caller
            return await asyncio.wait_for(_roundtrip(), timeout_s)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            # a cancel is only worth sending once the request itself reached the peer
            if self._pending.pop(rid, None) is not None and flushed and not self.closed.is_set():
                self._write_quietly(
                    {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": rid}})
            raise
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: object = None) -> None:
        if self.closed.is_set():
            raise LspClosedError(self.closed_reason)
        msg: JsonObject = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        await self._send(msg)

    async def _send(self, msg: Mapping[str, object]) -> None:
        self._write(msg)
        assert self._flusher is not None
        # shielded: a caller that times out or is cancelled leaves the flusher watching the peer
        if not await asyncio.shield(self._flusher):
            raise LspClosedError(self.closed_reason)

    async def _flush(self) -> bool:
        """Drain the writer for as long as writes keep arriving. A peer that has not drained within
        ``WRITE_TIMEOUT_S`` is disconnected: this runs apart from every caller, so no request
        timeout can hide a stalled peer. False when the link closed first."""
        closing = asyncio.ensure_future(self.closed.wait())
        drain: asyncio.Future[None] | None = None
        try:
            while not self.closed.is_set():
                seen = self._written
                drain = asyncio.ensure_future(self._writer.drain())
                done, _ = await asyncio.wait({drain, closing}, timeout=WRITE_TIMEOUT_S,
                                             return_when=asyncio.FIRST_COMPLETED)
                if drain not in done:
                    self._close("server stopped reading stdin")  # no-op when it was already closed
                    return False
                if drain.exception() is not None:  # a dead pipe
                    self._close("server exited")
                    return False
                if seen == self._written:
                    self._queued = 0
                    return True
            return False
        finally:
            closing.cancel()
            if drain is not None:
                drain.cancel()

    def _write(self, msg: Mapping[str, object]) -> None:
        # never write once closed: a dead pipe makes asyncio log to stderr
        if self.closed.is_set() or self._writer.is_closing():
            raise LspClosedError(self.closed_reason or "stdin closed")
        data = encode_message(msg)
        if self._queued + len(data) > WRITE_CEILING:  # the peer is not reading: stop feeding it
            self._close("server stopped reading stdin")
            raise LspClosedError(self.closed_reason)
        self._queued += len(data)
        self._written += 1
        self._writer.write(data)
        if self._flusher is None or self._flusher.done():
            self._flusher = asyncio.create_task(self._flush(), name=f"lsp-flush-{self._name}")

    def _write_quietly(self, msg: Mapping[str, object]) -> None:
        try:
            self._write(msg)
        except Exception:  # noqa: BLE001 - best effort ($/cancelRequest, late answers)
            pass

    async def _read_loop(self) -> None:
        try:
            while not self.closed.is_set():
                msg = await read_message(self._reader)
                if msg is None:
                    self._close("server exited")
                    return
                self._dispatch(msg)
                await asyncio.sleep(0)  # a message flood must not starve the loop
        except LspProtocolError as exc:
            self._close(str(exc))
        except (ConnectionError, OSError):
            self._close("server exited")
        except Exception as exc:  # noqa: BLE001 - nothing the peer sends may leave the link half-open
            logger.warning("LSP '{}' read loop failed: {}", self._name, _clip(repr(exc), 300))
            self._close("internal error reading from the server")

    def _dispatch(self, msg: JsonObject) -> None:
        method = msg.get("method")
        if "method" in msg and not isinstance(method, str):
            self._close(_NON_PROTOCOL)
        elif isinstance(method, str) and "id" in msg:
            rid = msg["id"]
            if not _is_id(rid) or (isinstance(rid, str) and len(rid) > _MAX_ID_CHARS):
                logger.debug("LSP '{}' request {} with an invalid id ignored", self._name, _clip(method))
            elif len(self._tasks) >= MAX_SERVER_REQUESTS:
                self._close("too many server requests in flight")
            else:
                task = asyncio.create_task(self._answer(rid, method, msg.get("params")))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        elif isinstance(method, str):
            try:
                self._on_notification(method, msg.get("params"))
            except Exception as exc:  # noqa: BLE001 - a bad notification never kills the link
                logger.warning("LSP '{}' notification {} failed: {}", self._name, _clip(method), _clip(repr(exc), 300))
        elif "id" in msg:
            rid = msg.get("id")
            # unknown, late or non-integer ids are ignored (a bool is not an id)
            fut = self._pending.pop(rid, None) if isinstance(rid, int) and not isinstance(rid, bool) else None
            if fut is None or fut.done():
                return
            err = msg.get("error")
            if "error" in msg and not isinstance(err, dict):
                fut.set_exception(LspResponseError(-32603, "malformed error response"))
            elif isinstance(err, dict):
                code = err.get("code")
                text = str(err.get("message") or "error")[:_ERROR_TEXT_CAP]
                fut.set_exception(LspResponseError(
                    code if isinstance(code, int) and not isinstance(code, bool) else -32603, text))
            else:
                fut.set_result(msg.get("result"))
        else:
            self._close(_NON_PROTOCOL)

    async def _answer(self, rid: object, method: str, params: object) -> None:
        reply: JsonObject
        try:
            result = await asyncio.wait_for(self._on_request(method, params), REQUEST_HANDLER_TIMEOUT_S)
            reply = {"jsonrpc": "2.0", "id": rid, "result": result}
        except LspMethodNotFound:
            reply = _error_reply(rid, -32601, f"Method not found: {method[:200]}")
        except asyncio.TimeoutError:
            reply = _error_reply(rid, -32603, "request handler timed out")
        except Exception as exc:  # noqa: BLE001
            reply = _error_reply(rid, -32603, str(exc)[:_ERROR_TEXT_CAP])
        try:
            try:
                await self._send(reply)
            except LspProtocolError:  # a result that is too large (or not JSON): the server still gets an answer
                await self._send(_error_reply(rid, -32603, "reply could not be encoded"))
        except (LspClosedError, LspProtocolError):
            pass

    def _close(self, reason: str) -> None:
        if self.closed.is_set():
            return
        self.closed_reason = reason
        self.closed.set()
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(LspClosedError(reason))
                fut.exception()  # mark retrieved: a waiter that already left must not log to stderr
        self._pending.clear()

    async def aclose(self) -> None:
        self._close(self.closed_reason or "disconnected")
        tasks = [t for t in (self._read_task, self._flusher, *self._tasks) if t is not None and not t.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
