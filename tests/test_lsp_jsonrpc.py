import asyncio
import json
import time

import pytest

from ziro.lsp.jsonrpc import (
    BODY_CAP,
    HEADER_CAP,
    JsonRpcConnection,
    LspClosedError,
    LspMethodNotFound,
    LspProtocolError,
    LspResponseError,
    encode_message,
    read_message,
)


async def _reader(data: bytes, eof: bool = True) -> asyncio.StreamReader:
    r = asyncio.StreamReader(limit=HEADER_CAP)
    r.feed_data(data)
    if eof:
        r.feed_eof()
    return r


class _Pipe:
    """Collects what the client writes (stands in for a child's stdin)."""

    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, b: bytes) -> None:
        self.data.extend(b)

    async def drain(self) -> None:
        return None

    def is_closing(self) -> bool:
        return False

    def sent(self) -> list[dict]:
        out, buf = [], bytes(self.data)
        while buf:
            head, _, rest = buf.partition(b"\r\n\r\n")
            n = int(head.split(b":")[1])
            out.append(json.loads(rest[:n]))
            buf = rest[n:]
        return out


async def _conn(on_request=None):
    reader = asyncio.StreamReader(limit=HEADER_CAP)
    pipe, notes = _Pipe(), []

    async def _req(method, params):
        if on_request is not None:
            return await on_request(method, params)
        raise LspMethodNotFound(method)

    conn = JsonRpcConnection(reader, pipe, on_request=_req,
                             on_notification=lambda m, p: notes.append((m, p)), name="t")
    conn.start()
    return conn, reader, pipe, notes


async def test_reads_frames_case_insensitive_headers_then_clean_eof():
    body = json.dumps({"jsonrpc": "2.0", "method": "x"}).encode()
    data = (b"content-length: %d\r\nContent-Type: application/vscode-jsonrpc; charset=utf-8\r\n\r\n"
            % len(body)) + body
    r = await _reader(data + encode_message({"jsonrpc": "2.0", "id": 1, "result": None}))
    assert (await read_message(r))["method"] == "x"
    assert (await read_message(r))["id"] == 1
    assert await read_message(r) is None


@pytest.mark.parametrize("data", [
    b"hello world\r\n\r\n",
    b"Content-Length: nope\r\n\r\n{}",
    b"X-Other: 1\r\n\r\n{}",
    b"Content-Length: 2\r\n\r\n[]",
    b"Content-Length: 4\r\n\r\nnull",
    b"Content-Length: 2\r\n\r\n{}",
    b"Starting server...",
])
async def test_non_protocol_output_is_a_protocol_error(data):
    with pytest.raises(LspProtocolError, match="non-protocol output on stdout"):
        await read_message(await _reader(data))


async def test_header_cap():
    with pytest.raises(LspProtocolError, match="header exceeds 64 KiB"):
        await read_message(await _reader(b"X-Pad: " + b"a" * (HEADER_CAP + 10)))


async def test_body_cap_checked_before_reading():
    with pytest.raises(LspProtocolError, match="exceeds 32 MiB"):
        await read_message(await _reader(b"Content-Length: %d\r\n\r\n" % (BODY_CAP + 1), eof=False))


def test_encode_refuses_oversize_body():
    with pytest.raises(LspProtocolError, match="exceeds 32 MiB"):
        encode_message({"jsonrpc": "2.0", "method": "x", "params": "a" * (BODY_CAP + 1)})


async def test_request_matches_response_by_id_and_ids_increase():
    conn, reader, pipe, _ = await _conn()
    t1 = asyncio.create_task(conn.request("a", {}, timeout_s=2))
    t2 = asyncio.create_task(conn.request("b", {}, timeout_s=2))
    await asyncio.sleep(0.01)
    assert [m["id"] for m in pipe.sent()] == [1, 2]
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": 2, "result": "B"}))
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": 1, "result": "A"}))
    assert await t1 == "A" and await t2 == "B"
    await conn.aclose()


async def test_params_omitted_when_none():
    conn, _, pipe, _ = await _conn()
    await conn.notify("exit")
    assert pipe.sent() == [{"jsonrpc": "2.0", "method": "exit"}]
    await conn.aclose()


async def test_error_response_raises():
    conn, reader, _, _ = await _conn()
    t = asyncio.create_task(conn.request("a", {}, timeout_s=2))
    await asyncio.sleep(0.01)
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": 1,
                                     "error": {"code": -32602, "message": "bad params"}}))
    with pytest.raises(LspResponseError, match="bad params"):
        await t
    await conn.aclose()


async def test_timeout_sends_cancel_request():
    conn, _, pipe, _ = await _conn()
    with pytest.raises(asyncio.TimeoutError):
        await conn.request("slow", {}, timeout_s=0.05)
    assert pipe.sent()[-1] == {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 1}}
    await conn.aclose()


async def test_caller_cancellation_sends_cancel_request():
    conn, _, pipe, _ = await _conn()
    t = asyncio.create_task(conn.request("slow", {}, timeout_s=5))
    deadline = time.monotonic() + 5
    while not pipe.data and time.monotonic() < deadline:  # asyncio.sleep(0.01) returns at once on Windows: poll a real clock
        await asyncio.sleep(0.01)
    for _ in range(20):  # let the request finish its send: a cancel is only sent for a request the peer received
        await asyncio.sleep(0)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert pipe.sent()[-1]["method"] == "$/cancelRequest"
    await conn.aclose()


async def test_server_requests_answered_and_unknown_is_method_not_found():
    async def on_request(method, params):
        if method == "workspace/configuration":
            return [{"x": 1}]
        raise LspMethodNotFound(method)

    conn, reader, pipe, _ = await _conn(on_request)
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": "s1",
                                     "method": "workspace/configuration", "params": {"items": [{}]}}))
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": "s2", "method": "weird/thing"}))
    await asyncio.sleep(0.05)
    sent = {m["id"]: m for m in pipe.sent()}
    assert sent["s1"]["result"] == [{"x": 1}]
    assert sent["s2"]["error"]["code"] == -32601
    await conn.aclose()


async def test_notifications_dispatched():
    conn, reader, _, notes = await _conn()
    reader.feed_data(encode_message({"jsonrpc": "2.0", "method": "window/logMessage",
                                     "params": {"type": 3, "message": "hi"}}))
    await asyncio.sleep(0.02)
    assert notes == [("window/logMessage", {"type": 3, "message": "hi"})]
    await conn.aclose()


async def test_protocol_violation_closes_and_fails_pending():
    conn, reader, _, _ = await _conn()
    t = asyncio.create_task(conn.request("a", {}, timeout_s=2))
    await asyncio.sleep(0.01)
    reader.feed_data(b"garbage\r\n\r\n")
    with pytest.raises(LspClosedError, match="non-protocol output on stdout"):
        await t
    assert conn.closed.is_set() and conn.closed_reason == "non-protocol output on stdout"
    with pytest.raises(LspClosedError):
        await conn.request("b", {}, timeout_s=1)
    await conn.aclose()


async def test_eof_closes_with_server_exited():
    conn, reader, _, _ = await _conn()
    reader.feed_eof()
    await asyncio.wait_for(conn.closed.wait(), 1)
    assert conn.closed_reason == "server exited"
    await conn.aclose()


# Hostile peer: the server is a plugin-controlled process.


def _frame(body: bytes, *, header: bytes | None = None) -> bytes:
    return (header if header is not None else b"Content-Length: %d" % len(body)) + b"\r\n\r\n" + body


@pytest.mark.parametrize("header", [
    b"Content-Length: 2\r\nContent-Length: 2",  # duplicate
    b"Content-Length: 2\r\ncontent-length: 3",
    b"Content-Length: -2",
    b"Content-Length: +2",
    b"Content-Length: 1_0",
    b"Content-Length: 0x2",
    b"Content-Length: 2.0",
    b"Content-Length: ",
    b"Content-Length: \xd9\xa2",  # Arabic-indic digit
    b"Content-Length: " + b"9" * 4000,
])
async def test_malformed_content_length_is_a_protocol_error(header):
    with pytest.raises(LspProtocolError, match="non-protocol output on stdout"):
        await read_message(await _reader(_frame(b"{}", header=header)))


async def test_truncated_body_is_a_protocol_error():
    body = json.dumps({"jsonrpc": "2.0", "method": "x"}).encode()
    with pytest.raises(LspProtocolError, match="truncated message"):
        await read_message(await _reader(_frame(body)[:-3]))


async def test_truncated_header_is_a_protocol_error():
    with pytest.raises(LspProtocolError, match="non-protocol output on stdout"):
        await read_message(await _reader(b"Content-Length: 5\r\n"))


@pytest.mark.parametrize("body", [
    b"\xff\xfe not utf-8",
    b'{"jsonrpc": "2.0", "method": "\xc3(" }',
    b"[" * 200_000,  # RecursionError in the JSON parser
    b'{"a":' * 100_000,
    b"1" * 20_000 + b" ",
    b'{"jsonrpc": "1.0", "method": "x"}',
    b'{"jsonrpc": "2.0", "method": "x"',
], ids=["not-utf8", "bad-utf8-in-string", "deep-array", "deep-object", "huge-number", "bad-version", "truncated-json"])
async def test_hostile_bodies_are_protocol_errors(body):
    with pytest.raises(LspProtocolError):
        await read_message(await _reader(_frame(body)))


async def test_header_cap_holds_even_with_a_larger_stream_limit():
    r = asyncio.StreamReader(limit=4 * HEADER_CAP)
    r.feed_data(b"X-Pad: " + b"a" * (HEADER_CAP + 10) + b"\r\n\r\n{}")
    r.feed_eof()
    with pytest.raises(LspProtocolError, match="header exceeds 64 KiB"):
        await read_message(r)


async def test_body_at_the_cap_is_accepted_up_to_the_declared_length():
    r = await _reader(b"Content-Length: %d\r\n\r\n" % BODY_CAP, eof=False)
    task = asyncio.create_task(read_message(r))
    await asyncio.sleep(0.01)
    assert not task.done()  # waiting for the body, not refusing it
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_encode_refuses_unserializable_and_nan():
    for bad in (object(), float("nan"), "\ud800"):
        with pytest.raises(LspProtocolError, match="not JSON serializable"):
            encode_message({"jsonrpc": "2.0", "method": "x", "params": bad})


async def test_unknown_late_and_bool_ids_are_ignored():
    conn, reader, _, _ = await _conn()
    t = asyncio.create_task(conn.request("a", {}, timeout_s=2))
    await asyncio.sleep(0.01)
    for rid in (99, True, "1", None, [1], 1.5):
        reader.feed_data(encode_message({"jsonrpc": "2.0", "id": rid, "result": "no"}))
    await asyncio.sleep(0.02)
    assert not t.done() and not conn.closed.is_set()
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": 1, "result": "yes"}))
    assert await t == "yes"
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": 1, "result": "again"}))  # duplicate
    await asyncio.sleep(0.02)
    assert not conn.closed.is_set()
    await conn.aclose()


async def test_request_never_answered_times_out():
    conn, _, _, _ = await _conn()
    with pytest.raises(asyncio.TimeoutError):
        await conn.request("silent", {}, timeout_s=0.05)
    assert not conn.closed.is_set()  # a timeout is the caller's problem, not a disconnect
    await conn.aclose()


class _StuckPipe(_Pipe):
    """A child that never reads stdin: drain blocks forever."""

    async def drain(self) -> None:
        await asyncio.Event().wait()


async def test_stalled_stdin_cannot_hang_a_request():
    reader = asyncio.StreamReader(limit=HEADER_CAP)
    conn = JsonRpcConnection(reader, _StuckPipe(), on_request=lambda m, p: asyncio.sleep(0),
                             on_notification=lambda m, p: None, name="t")
    conn.start()
    with pytest.raises(asyncio.TimeoutError):
        await conn.request("big", {}, timeout_s=0.05)
    await conn.aclose()


async def test_stalled_stdin_disconnects_a_notify(monkeypatch):
    import ziro.lsp.jsonrpc as jr

    monkeypatch.setattr(jr, "WRITE_TIMEOUT_S", 0.05)
    reader = asyncio.StreamReader(limit=HEADER_CAP)
    conn = JsonRpcConnection(reader, _StuckPipe(), on_request=lambda m, p: asyncio.sleep(0),
                             on_notification=lambda m, p: None, name="t")
    conn.start()
    with pytest.raises(LspClosedError, match="stopped reading stdin"):
        await conn.notify("x")
    assert conn.closed.is_set()
    await conn.aclose()


async def test_broken_pipe_on_drain_is_a_closed_error():
    class _Broken(_Pipe):
        async def drain(self) -> None:
            raise BrokenPipeError

    reader = asyncio.StreamReader(limit=HEADER_CAP)
    conn = JsonRpcConnection(reader, _Broken(), on_request=lambda m, p: asyncio.sleep(0),
                             on_notification=lambda m, p: None, name="t")
    conn.start()
    with pytest.raises(LspClosedError, match="server exited"):
        await conn.request("a", {}, timeout_s=1)
    await conn.aclose()


async def test_nothing_is_written_after_close():
    conn, reader, pipe, _ = await _conn()
    reader.feed_eof()
    await asyncio.wait_for(conn.closed.wait(), 1)
    before = bytes(pipe.data)
    with pytest.raises(LspClosedError):
        await conn.notify("x")
    assert bytes(pipe.data) == before
    await conn.aclose()


async def test_huge_error_message_is_truncated():
    conn, reader, _, _ = await _conn()
    t = asyncio.create_task(conn.request("a", {}, timeout_s=2))
    await asyncio.sleep(0.01)
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": 1,
                                     "error": {"code": 5, "message": "x" * 100_000}}))
    with pytest.raises(LspResponseError) as info:
        await t
    assert len(info.value.message) == 500 and info.value.code == 5
    await conn.aclose()


async def test_server_request_flood_is_a_disconnect_not_unbounded_tasks():
    release = asyncio.Event()

    async def on_request(method, params):
        await release.wait()  # never finishes on its own
        return None

    conn, reader, _, _ = await _conn(on_request)
    for i in range(500):
        reader.feed_data(encode_message({"jsonrpc": "2.0", "id": f"s{i}", "method": "x/y"}))
    await asyncio.wait_for(conn.closed.wait(), 2)
    assert conn.closed_reason == "too many server requests in flight"
    assert len(conn._tasks) <= 128
    await conn.aclose()
    release.set()


async def test_notification_flood_does_not_starve_the_loop():
    conn, reader, _, notes = await _conn()
    for _ in range(2000):
        reader.feed_data(encode_message({"jsonrpc": "2.0", "method": "n"}))
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    t = asyncio.create_task(ticker())
    deadline = time.monotonic() + 5  # a real clock: asyncio.sleep(0.01) is shorter than the Windows clock tick (16 ms)
    while len(notes) < 2000 and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    t.cancel()
    assert len(notes) == 2000 and ticks > 100
    await conn.aclose()


@pytest.mark.parametrize("msg", [
    {"jsonrpc": "2.0", "method": 5},
    {"jsonrpc": "2.0", "method": None, "id": 1},
    {"jsonrpc": "2.0"},
])
async def test_malformed_envelopes_disconnect(msg):
    conn, reader, _, _ = await _conn()
    reader.feed_data(encode_message(msg))
    await asyncio.wait_for(conn.closed.wait(), 1)
    assert conn.closed_reason == "non-protocol output on stdout"
    await conn.aclose()


async def test_server_request_with_a_bad_id_is_ignored():
    conn, reader, pipe, _ = await _conn()
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": {"a": 1}, "method": "weird/thing"}))
    await asyncio.sleep(0.05)
    assert pipe.sent() == [] and not conn.closed.is_set()
    await conn.aclose()


# --- hardening after the Tasks 1 to 3 review ------------------------------------------------------

class _Stalled(_Pipe):
    """A peer that never reads stdin: the write buffer only grows and drain never returns."""

    async def drain(self) -> None:
        await asyncio.Event().wait()


async def _stalled_conn(on_request=None):
    reader = asyncio.StreamReader(limit=HEADER_CAP)
    pipe = _Stalled()

    async def _req(method, params):
        if on_request is not None:
            return await on_request(method, params)
        raise LspMethodNotFound(method)

    conn = JsonRpcConnection(reader, pipe, on_request=_req, on_notification=lambda m, p: None, name="t")
    conn.start()
    return conn, reader, pipe


def _msg(obj: dict) -> bytes:
    return encode_message({"jsonrpc": "2.0", **obj})


async def _closed_within(conn, seconds: float = 3.0) -> None:
    await asyncio.wait_for(conn.closed.wait(), seconds)


async def test_replies_to_a_peer_that_never_reads_are_backpressured(monkeypatch):
    from ziro.lsp import jsonrpc

    monkeypatch.setattr(jsonrpc, "WRITE_TIMEOUT_S", 0.2)
    conn, reader, pipe = await _stalled_conn()
    for i in range(1, 51):
        reader.feed_data(_msg({"id": i, "method": "m" * 100}))
    await _closed_within(conn)
    assert conn.closed_reason in ("server stopped reading stdin", "too many server requests in flight")
    await conn.aclose()


async def test_write_ceiling_bounds_what_is_queued_for_a_peer_that_never_reads(monkeypatch):
    from ziro.lsp import jsonrpc

    monkeypatch.setattr(jsonrpc, "WRITE_CEILING", 2000)
    conn, reader, pipe = await _stalled_conn()
    for i in range(1, 41):
        reader.feed_data(_msg({"id": i, "method": "m" * 100}))
    await _closed_within(conn)
    assert conn.closed_reason == "server stopped reading stdin"
    assert len(pipe.data) <= 2000  # nothing past the ceiling was ever queued
    await conn.aclose()


async def test_stalled_peer_is_disconnected_whatever_the_request_timeout(monkeypatch):
    from ziro.lsp import jsonrpc

    monkeypatch.setattr(jsonrpc, "WRITE_TIMEOUT_S", 0.3)
    conn, _, pipe = await _stalled_conn()
    with pytest.raises(asyncio.TimeoutError):
        await conn.request("x", {"pad": "a" * 1000}, timeout_s=0.05)
    await _closed_within(conn)
    assert conn.closed_reason == "server stopped reading stdin"
    assert len(pipe.sent()) == 1  # no $/cancelRequest piled onto the blocked buffer
    await conn.aclose()


def test_encode_bounds_allocation_before_the_body_is_built():
    import tracemalloc

    shared = {"k": "x" * 1024}
    msg = {"jsonrpc": "2.0", "id": 1, "result": [shared] * 100_000}  # ~100 MiB once serialized
    tracemalloc.start()
    try:
        with pytest.raises(LspProtocolError, match="exceeds 32 MiB"):
            encode_message(msg)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 80 * 1024 * 1024


async def test_an_oversize_reply_still_gets_an_error_answer(monkeypatch):
    from ziro.lsp import jsonrpc

    monkeypatch.setattr(jsonrpc, "BODY_CAP", 1000)

    async def big(method, params):
        return "x" * 5000

    conn, reader, pipe, _ = await _conn(big)
    reader.feed_data(_msg({"id": 7, "method": "workspace/configuration"}))
    for _ in range(100):
        if pipe.data:
            break
        await asyncio.sleep(0.01)
    reply = pipe.sent()[0]
    assert reply["id"] == 7 and reply["error"]["code"] == -32603
    await conn.aclose()


async def test_peer_strings_are_clipped_and_escaped_in_logs():
    from loguru import logger

    records: list[str] = []
    sink = logger.add(lambda m: records.append(str(m)), level="DEBUG")
    evil = "\x1b]0;pwned\x07\x1b[2J" + "A" * 5000
    boom_calls = []

    def boom(method, params):
        boom_calls.append(method)
        raise ValueError("\x1b]52;c;cm0gLXJmIH4=\x07" + "B" * 5000)

    reader = asyncio.StreamReader(limit=HEADER_CAP)
    conn = JsonRpcConnection(reader, _Pipe(), on_request=lambda m, p: None, on_notification=boom, name="t")
    conn.start()
    try:
        reader.feed_data(_msg({"id": None, "method": evil}))
        reader.feed_data(_msg({"method": evil}))
        for _ in range(100):
            if boom_calls and len(records) >= 2:
                break
            await asyncio.sleep(0.01)
    finally:
        logger.remove(sink)
        await conn.aclose()
    assert len(records) >= 2
    assert all("\x1b" not in r and "\x07" not in r and len(r) < 1000 for r in records), records


async def test_a_non_object_error_is_an_error_result():
    conn, reader, pipe, _ = await _conn()
    task = asyncio.create_task(conn.request("shutdown", None, timeout_s=2))
    await asyncio.sleep(0.01)
    reader.feed_data(_msg({"id": 1, "error": "boom"}))
    with pytest.raises(LspResponseError, match="malformed error response"):
        await task
    await conn.aclose()


async def test_closing_wakes_a_writer_blocked_on_a_peer_that_stopped_reading():
    conn, reader, _ = await _stalled_conn()
    task = asyncio.create_task(conn.notify("x", {"a": 1}))
    await asyncio.sleep(0.05)
    reader.feed_data(b"garbage\r\n\r\n")  # a protocol error closes the link
    with pytest.raises(LspClosedError):
        await asyncio.wait_for(task, 2)  # not the 30 s write timeout
    await conn.aclose()


async def test_a_handler_that_never_returns_is_answered_with_an_error(monkeypatch):
    from ziro.lsp import jsonrpc

    monkeypatch.setattr(jsonrpc, "REQUEST_HANDLER_TIMEOUT_S", 0.1)

    async def hang(method, params):
        await asyncio.Event().wait()

    conn, reader, pipe, _ = await _conn(hang)
    reader.feed_data(_msg({"id": 3, "method": "m"}))
    for _ in range(100):
        if pipe.data:
            break
        await asyncio.sleep(0.02)
    assert pipe.sent()[0]["error"]["code"] == -32603
    await conn.aclose()


async def test_an_overlong_server_request_id_is_ignored():
    conn, reader, pipe, _ = await _conn()
    reader.feed_data(_msg({"id": "i" * 1000, "method": "m"}))
    await asyncio.sleep(0.1)
    assert not pipe.data and not conn.closed.is_set()
    await conn.aclose()


async def test_a_stalled_body_and_lf_only_framing_time_out(monkeypatch):
    from ziro.lsp import jsonrpc

    monkeypatch.setattr(jsonrpc, "FRAME_TIMEOUT_S", 0.2)
    with pytest.raises(LspProtocolError, match="timed out"):
        await read_message(await _reader(b"Content-Length: 1000\r\n\r\n{}", eof=False))
    with pytest.raises(LspProtocolError, match="timed out"):
        await read_message(await _reader(b"Content-Length: 2\n\n{}", eof=False))
    # waiting for a message to start has no deadline
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(read_message(await _reader(b"", eof=False)), 0.5)


async def test_a_body_that_would_parse_into_too_many_containers_is_refused(monkeypatch):
    from ziro.lsp import jsonrpc

    monkeypatch.setattr(jsonrpc, "MAX_CONTAINERS", 100)
    body = b'{"jsonrpc":"2.0","method":"x","params":[' + b",".join([b"{}"] * 200) + b"]}"
    with pytest.raises(LspProtocolError, match="too large"):
        await read_message(await _reader(b"Content-Length: %d\r\n\r\n" % len(body) + body))
