"""A tiny stdio LSP server for hermetic tests (stdlib only). See the PR 8 plan,
Task 3, for its knobs (FAKE_LSP_LOG, FAKE_LSP_MODE) and canned answers."""

import json
import os
import sys
import time

MODES = set(filter(None, os.environ.get("FAKE_LSP_MODE", "").split(",")))
LOG = os.environ.get("FAKE_LSP_LOG")
DOCS: dict = {}
ROOT = {"uri": "file:///"}


def log(obj):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(obj) + "\n")


def read():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        key, _, value = line.decode("ascii").partition(":")
        headers[key.strip().lower()] = value.strip()
    return json.loads(sys.stdin.buffer.read(int(headers["content-length"])).decode("utf-8"))


def send(obj):
    body = json.dumps(obj).encode("utf-8")
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()


def rng(line, start=0, end=1):
    return {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}}


def item(name, uri, line):
    return {"name": name, "kind": 12, "uri": uri, "range": rng(line, 0, 5), "selectionRange": rng(line, 0, 5)}


def publish(uri):
    doc = DOCS[uri]
    diags = []
    for i, text in enumerate(doc["text"].splitlines()):
        for marker, sev in (("FAKE_ERROR", 1), ("FAKE_WARNING", 2), ("FAKE_INFO", 3)):
            if marker in text:
                col = text.index(marker)
                diags.append({"range": rng(i, col, col + len(marker)), "severity": sev,
                              "source": "fake", "code": f"F{sev}", "message": f"{marker.lower()} found"})
    params = {"uri": uri, "diagnostics": diags}
    if "no_version" not in MODES:  # a server that omits the document version
        params["version"] = doc["version"]
    send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": params})


def handle(msg):
    method, params, rid = msg.get("method"), msg.get("params") or {}, msg.get("id")
    uri = (params.get("textDocument") or {}).get("uri", "")

    def reply(result):
        send({"jsonrpc": "2.0", "id": rid, "result": result})

    if method == "initialize":
        ROOT["uri"] = params.get("rootUri") or "file:///"
        if "spawn_child" in MODES:  # a grandchild in the server's process group (like tsserver)
            import subprocess

            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
            log({"event": "child", "pid": child.pid})
        if "setsid_child" in MODES:  # a helper that leaves the server's session (like gopls -remote=auto)
            import subprocess

            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
            log({"event": "child", "pid": child.pid})
        if "noisy_stderr" in MODES:
            for _ in range(3000):
                sys.stderr.write("noise \x1b[31m\u202e" + "x" * 900 + "\n")
            sys.stderr.flush()
        if "slow_initialize" in MODES:
            time.sleep(5)
        if "hang_initialize" in MODES:  # never answers initialize
            time.sleep(600)
        reply({"capabilities": {
            "textDocumentSync": {"openClose": True, "change": 1, "save": {"includeText": False}},
            "definitionProvider": True, "referencesProvider": True, "hoverProvider": True,
            "documentSymbolProvider": True, "workspaceSymbolProvider": True,
            "implementationProvider": True, "callHierarchyProvider": True},
            "serverInfo": {"name": "fake-lsp"}})
        if "exit_after_init" in MODES:  # the leader dies; a child (spawn_child) still holds the pipes open
            sys.exit(0)
        if "garbage_after_init" in MODES:
            sys.stdout.buffer.write(b"hello from a misbehaving server\r\n\r\n")
            sys.stdout.buffer.flush()
        if "huge_header" in MODES:
            sys.stdout.buffer.write(b"X-Pad: " + b"a" * (70 * 1024))
            sys.stdout.buffer.flush()
    elif method == "initialized":
        send({"jsonrpc": "2.0", "id": "srv-1", "method": "workspace/configuration",
              "params": {"items": [{"section": "fake"}]}})
        send({"jsonrpc": "2.0", "method": "window/logMessage", "params": {"type": 3, "message": "fake ready"}})
    elif method == "textDocument/didOpen":
        if "crash_on_open" in MODES:
            sys.exit(3)
        td = params["textDocument"]
        DOCS[td["uri"]] = {"text": td["text"], "version": td["version"]}
        if "publish_on_change" in MODES:
            publish(td["uri"])
    elif method == "textDocument/didChange":
        DOCS[uri] = {"text": params["contentChanges"][-1]["text"], "version": params["textDocument"]["version"]}
        if "publish_on_change" in MODES:
            publish(uri)
    elif method == "textDocument/didSave":
        if "no_diagnostics" not in MODES:
            publish(uri)
    elif method == "textDocument/definition":
        reply({"uri": uri, "range": rng(0, 4, 7)})
    elif method == "textDocument/references":
        reply([{"uri": uri, "range": rng(0, 4, 7)}, {"uri": uri, "range": rng(1, 0, 3)}])
    elif method == "textDocument/hover":
        if "hang_hover" in MODES:
            return
        pos = params["position"]
        reply({"contents": {"kind": "markdown", "value": f"fake hover at {pos['line']}:{pos['character']}"}})
    elif method == "textDocument/documentSymbol":
        reply([{"name": "FakeClass", "kind": 5, "range": rng(0, 0, 9), "selectionRange": rng(0, 6, 9),
                "children": [{"name": "method", "kind": 6, "range": rng(1, 0, 9), "selectionRange": rng(1, 4, 9)}]}])
    elif method == "workspace/symbol":
        reply([{"name": params["query"] + "_sym", "kind": 12,
                "location": {"uri": ROOT["uri"].rstrip("/") + "/sym.py", "range": rng(2, 0, 3)}}])
    elif method == "textDocument/implementation":
        reply([{"uri": uri, "range": rng(2, 0, 4)}])
    elif method == "textDocument/prepareCallHierarchy":
        reply([item("target", uri, 0)])
    elif method == "callHierarchy/incomingCalls":
        reply([{"from": item("caller", params["item"]["uri"], 3), "fromRanges": [rng(3, 0, 6)]}])
    elif method == "callHierarchy/outgoingCalls":
        reply([{"to": item("callee", params["item"]["uri"], 5), "fromRanges": [rng(0, 0, 6)]}])
    elif method == "shutdown":
        if "ignore_shutdown" not in MODES:
            reply(None)
    elif method == "exit":
        if "ignore_shutdown" not in MODES:
            sys.exit(0)
    elif rid is not None and method is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown method " + method}})


def main():
    log({"event": "spawn", "pid": os.getpid()})
    while True:
        msg = read()
        if msg is None:
            return
        log(msg)
        handle(msg)


if __name__ == "__main__":
    main()
