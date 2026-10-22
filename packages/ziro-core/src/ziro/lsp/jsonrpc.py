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
WRITE_TIMEOUT_S = 30.0  # a peer that stops reading stdin is disconnected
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


def encode_message(msg: Mapping[str, object]) -> bytes:
    try:
        body = json.dumps(msg, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:  # unserializable value, NaN, lone surrogate
        raise LspProtocolError(f"message is not JSON serializable: {exc}") from exc
    if len(body) > BODY_CAP:
        raise LspProtocolError("message body exceeds 32 MiB")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


async def read_message(reader: asyncio.StreamReader) -> JsonObject | None:
    """One framed message, or ``None`` on a clean EOF between messages. The
    reader's stream limit should be ``HEADER_CAP`` (it bounds ``readuntil``); the
    header size is re-checked here so a larger limit cannot widen the cap."""
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError as exc:
        raise LspProtocolError("message header exceeds 64 KiB") from exc
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            return None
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
    try:
        msg = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # RecursionError: deeply nested JSON
        raise LspProtocolError(_NON_PROTOCOL) from exc
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        raise LspProtocolError(_NON_PROTOCOL)
    return msg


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

        async def _roundtrip() -> object:
            self._write(msg)
            await self._drain()
            return await fut

        try:
            # the timeout covers the write too: a peer that never reads stdin cannot hang the caller
            return await asyncio.wait_for(_roundtrip(), timeout_s)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if self._pending.pop(rid, None) is not None and not self.closed.is_set():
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
        self._write(msg)
        await self._drain()

    async def _drain(self) -> None:
        """Flush, bounded: a peer that stopped reading stdin is disconnected."""
        try:
            await asyncio.wait_for(self._writer.drain(), WRITE_TIMEOUT_S)
        except asyncio.TimeoutError as exc:
            self._close("server stopped reading stdin")
            raise LspClosedError(self.closed_reason) from exc
        except (ConnectionError, OSError) as exc:
            self._close("server exited")
            raise LspClosedError(self.closed_reason) from exc

    def _write(self, msg: Mapping[str, object]) -> None:
        # never write once closed: a dead pipe makes asyncio log to stderr
        if self.closed.is_set() or self._writer.is_closing():
            raise LspClosedError(self.closed_reason or "stdin closed")
        self._writer.write(encode_message(msg))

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
            logger.warning("LSP '{}' read loop failed: {!r}", self._name, exc)
            self._close("internal error reading from the server")

    def _dispatch(self, msg: JsonObject) -> None:
        method = msg.get("method")
        if "method" in msg and not isinstance(method, str):
            self._close(_NON_PROTOCOL)
        elif isinstance(method, str) and "id" in msg:
            rid = msg["id"]
            if not _is_id(rid):
                logger.debug("LSP '{}' request {} with an invalid id ignored", self._name, method)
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
                logger.warning("LSP '{}' notification {} failed: {}", self._name, method, exc)
        elif "id" in msg:
            rid = msg.get("id")
            # unknown, late or non-integer ids are ignored (a bool is not an id)
            fut = self._pending.pop(rid, None) if isinstance(rid, int) and not isinstance(rid, bool) else None
            if fut is None or fut.done():
                return
            err = msg.get("error")
            if isinstance(err, dict):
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
            reply = {"jsonrpc": "2.0", "id": rid, "result": await self._on_request(method, params)}
        except LspMethodNotFound:
            reply = {"jsonrpc": "2.0", "id": rid,
                     "error": {"code": -32601, "message": f"Method not found: {method}"}}
        except Exception as exc:  # noqa: BLE001
            reply = {"jsonrpc": "2.0", "id": rid,
                     "error": {"code": -32603, "message": str(exc)[:_ERROR_TEXT_CAP]}}
        self._write_quietly(reply)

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
        tasks = [t for t in (self._read_task, *self._tasks) if t is not None and not t.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
