import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from ziro.lsp.jsonrpc import HEADER_CAP, JsonRpcConnection, LspMethodNotFound, LspResponseError

FAKE = Path(__file__).parent / "fixtures" / "lsp" / "fake_lsp_server.py"


async def test_fake_server_initializes_and_publishes_on_save(tmp_path):
    log = tmp_path / "fake.log"
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(FAKE), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=HEADER_CAP, env={**os.environ, "FAKE_LSP_LOG": str(log)})
    notes: list = []

    async def on_request(method, params):
        if method == "workspace/configuration":
            return [None]
        raise LspMethodNotFound(method)

    conn = JsonRpcConnection(proc.stdout, proc.stdin, on_request=on_request,
                             on_notification=lambda m, p: notes.append((m, p)), name="fake")
    conn.start()
    init = await conn.request("initialize", {"processId": None, "rootUri": tmp_path.as_uri(),
                                             "capabilities": {}}, timeout_s=5)
    assert init["capabilities"]["hoverProvider"] is True
    await conn.notify("initialized", {})
    uri = (tmp_path / "a.py").as_uri()
    await conn.notify("textDocument/didOpen", {"textDocument": {
        "uri": uri, "languageId": "python", "version": 1, "text": "ok\nx = FAKE_ERROR\n"}})
    await conn.notify("textDocument/didSave", {"textDocument": {"uri": uri}})
    for _ in range(100):
        if any(m == "textDocument/publishDiagnostics" for m, _ in notes):
            break
        await asyncio.sleep(0.02)
    pub = next(p for m, p in notes if m == "textDocument/publishDiagnostics")
    assert pub["version"] == 1 and pub["diagnostics"][0]["range"]["start"]["line"] == 1
    await conn.request("shutdown", None, timeout_s=5)
    await conn.notify("exit")
    assert await asyncio.wait_for(proc.wait(), 5) == 0
    await conn.aclose()
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert events[0]["event"] == "spawn"
    assert any(e.get("id") == "srv-1" and e.get("result") == [None] for e in events)


async def _start(tmp_path, mode=""):
    """The fake with all three stdio streams piped; the caller must `await _stop`."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(FAKE), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=HEADER_CAP,
        env={**os.environ, "FAKE_LSP_LOG": str(tmp_path / "fake.log"), "FAKE_LSP_MODE": mode})
    notes: list = []

    async def on_request(method, params):
        if method == "workspace/configuration":
            return [None]
        raise LspMethodNotFound(method)

    conn = JsonRpcConnection(proc.stdout, proc.stdin, on_request=on_request,
                             on_notification=lambda m, p: notes.append((m, p)), name="fake")
    conn.start()
    return proc, conn, notes


async def _stop(proc, conn):
    await conn.aclose()
    if proc.returncode is None:
        proc.kill()
    await proc.wait()


async def _init(conn, tmp_path):
    await conn.request("initialize", {"processId": None, "rootUri": tmp_path.as_uri(),
                                      "capabilities": {}}, timeout_s=5)
    await conn.notify("initialized", {})


async def test_fake_server_canned_answers(tmp_path):
    proc, conn, _ = await _start(tmp_path)
    try:
        await _init(conn, tmp_path)
        uri = (tmp_path / "a.py").as_uri()
        doc = {"textDocument": {"uri": uri}}
        assert await conn.request("textDocument/definition", {**doc, "position": {"line": 0, "character": 0}},
                                  timeout_s=5) == {"uri": uri, "range": {
                                      "start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 7}}}
        refs = await conn.request("textDocument/references", doc, timeout_s=5)
        assert [r["range"]["start"] for r in refs] == [{"line": 0, "character": 4}, {"line": 1, "character": 0}]
        hover = await conn.request("textDocument/hover", {**doc, "position": {"line": 2, "character": 3}}, timeout_s=5)
        assert hover["contents"]["value"] == "fake hover at 2:3"
        syms = await conn.request("textDocument/documentSymbol", doc, timeout_s=5)
        assert syms[0]["name"] == "FakeClass" and syms[0]["children"][0]["name"] == "method"
        ws = await conn.request("workspace/symbol", {"query": "abc"}, timeout_s=5)
        assert ws[0]["name"] == "abc_sym" and ws[0]["location"]["uri"] == tmp_path.as_uri() + "/sym.py"
        assert (await conn.request("textDocument/implementation", doc, timeout_s=5))[0]["range"]["start"]["line"] == 2
        item = (await conn.request("textDocument/prepareCallHierarchy", doc, timeout_s=5))[0]
        assert item["name"] == "target"
        inc = await conn.request("callHierarchy/incomingCalls", {"item": item}, timeout_s=5)
        out = await conn.request("callHierarchy/outgoingCalls", {"item": item}, timeout_s=5)
        assert inc[0]["from"]["name"] == "caller" and out[0]["to"]["name"] == "callee"
        with pytest.raises(LspResponseError) as info:
            await conn.request("textDocument/nope", doc, timeout_s=5)
        assert info.value.code == -32601
    finally:
        await _stop(proc, conn)


async def test_fake_server_diagnostic_severities_and_stable_versions(tmp_path):
    proc, conn, notes = await _start(tmp_path)
    try:
        await _init(conn, tmp_path)
        uri = (tmp_path / "a.py").as_uri()
        await conn.notify("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": "python", "version": 1, "text": "FAKE_ERROR\nFAKE_WARNING\nFAKE_INFO\n"}})
        await conn.notify("textDocument/didChange", {"textDocument": {"uri": uri, "version": 2},
                                                     "contentChanges": [{"text": "x = FAKE_WARNING\n"}]})
        await conn.notify("textDocument/didSave", {"textDocument": {"uri": uri}})
        for _ in range(100):
            if notes and any(m == "textDocument/publishDiagnostics" for m, _ in notes):
                break
            await asyncio.sleep(0.02)
        pub = next(p for m, p in notes if m == "textDocument/publishDiagnostics")
        assert pub["version"] == 2
        assert [(d["severity"], d["code"], d["source"], d["message"]) for d in pub["diagnostics"]] == [
            (2, "F2", "fake", "fake_warning found")]
    finally:
        await _stop(proc, conn)


async def test_fake_server_log_modes(tmp_path):
    # garbage_after_init: the client sees a disconnect with the protocol reason
    proc, conn, _ = await _start(tmp_path, "garbage_after_init")
    try:
        await conn.request("initialize", {"processId": None, "rootUri": tmp_path.as_uri(),
                                          "capabilities": {}}, timeout_s=5)
        await asyncio.wait_for(conn.closed.wait(), 5)
        assert conn.closed_reason == "non-protocol output on stdout"
    finally:
        await _stop(proc, conn)
    # huge_header: oversize header disconnects
    proc, conn, _ = await _start(tmp_path, "huge_header")
    try:
        await conn.request("initialize", {"processId": None, "rootUri": tmp_path.as_uri(),
                                          "capabilities": {}}, timeout_s=5)
        await asyncio.wait_for(conn.closed.wait(), 5)
        assert conn.closed_reason == "message header exceeds 64 KiB"
    finally:
        await _stop(proc, conn)
    # crash_on_open: the process exits 3 on didOpen
    proc, conn, _ = await _start(tmp_path, "crash_on_open")
    try:
        await _init(conn, tmp_path)
        await conn.notify("textDocument/didOpen", {"textDocument": {
            "uri": (tmp_path / "a.py").as_uri(), "languageId": "python", "version": 1, "text": ""}})
        assert await asyncio.wait_for(proc.wait(), 5) == 3
        await asyncio.wait_for(conn.closed.wait(), 5)
        assert conn.closed_reason == "server exited"
    finally:
        await _stop(proc, conn)


async def test_fake_server_ignore_shutdown_and_hang_hover(tmp_path):
    proc, conn, _ = await _start(tmp_path, "ignore_shutdown,hang_hover")
    try:
        await _init(conn, tmp_path)
        with pytest.raises(asyncio.TimeoutError):
            await conn.request("textDocument/hover", {"textDocument": {"uri": (tmp_path / "a.py").as_uri()},
                                                      "position": {"line": 0, "character": 0}}, timeout_s=0.2)
        with pytest.raises(asyncio.TimeoutError):
            await conn.request("shutdown", None, timeout_s=0.2)
        await conn.notify("exit")
        await asyncio.sleep(0.2)
        assert proc.returncode is None  # still running: only a kill ends it
    finally:
        await _stop(proc, conn)
