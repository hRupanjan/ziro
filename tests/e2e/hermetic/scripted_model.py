"""An in-process OpenAI-compatible chat-completions server that replays a SCRIPT.

Stdlib only, threaded, bound to 127.0.0.1 on a free port. It answers
``POST /v1/chat/completions`` (streaming SSE and plain JSON) and ``GET /v1/models`` from an
ordered list of ``Step`` objects, records every request body, and answers an unscripted request
with an immediate HTTP 400 (never a hang, never a retryable 5xx) that also lands in
``ScriptedModel.unscripted`` so the harness can fail the test with the full request dump.

Matching: a request is answered by the FIRST pending step (list order) whose matcher accepts it;
a step without a matcher accepts any request. ``times`` is how often a step may fire (``None`` =
unlimited, for auxiliary calls such as a thread title).

The server doubles as the child's proxy trap: the harness points ``HTTP(S)_PROXY`` at it with
``NO_PROXY=127.0.0.1``, so any request that would have left the machine arrives here as a
``CONNECT`` or an absolute-URI request, is recorded in ``ScriptedModel.stray`` and refused.
"""
from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# The background thread-title call (`ziro.core.thread_titles.TITLE_PROMPT`) is housekeeping, not part of a
# scenario: it is answered with a fixed title and kept out of `chat_requests`.
TITLE_PREFIX = "Give this conversation a short title"
TITLE_TEXT = "Scripted title"

# How long a gated step waits for the test to open the gate before it gives up (a bug in the
# test must not hang the child for minutes).
GATE_TIMEOUT_S = 60.0


@dataclass(frozen=True)
class ToolCall:
    """One scripted tool call: the exact tool name and its argument object."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    id: str | None = None


@dataclass(frozen=True)
class Match:
    """All given conditions must hold (an empty Match accepts any request).

    ``last_user``: substring of the last ``user`` message. ``system``: substring of the system
    prompt. ``tool_result``: substring of a trailing ``tool`` message. ``turn``: this is the
    n-th (0-based) chat request the server has seen. ``tool``: the request offers a tool of this
    name. ``where``: arbitrary predicate over the ``RecordedRequest``.
    """

    last_user: str | None = None
    system: str | None = None
    tool_result: str | None = None
    turn: int | None = None
    tool: str | None = None
    where: Callable[[RecordedRequest], bool] | None = None

    def accepts(self, req: RecordedRequest) -> bool:
        if self.turn is not None and req.index != self.turn:
            return False
        if self.last_user is not None and self.last_user not in req.last_user_text:
            return False
        if self.system is not None and self.system not in req.system_text:
            return False
        if self.tool_result is not None and self.tool_result not in req.tool_result_text:
            return False
        if self.tool is not None and self.tool not in req.tool_names:
            return False
        return self.where is None or self.where(req)


@dataclass
class Step:
    """One scripted response: assistant ``text``, ``tool_calls``, or an ``error`` (status, message).

    ``gate``: the reply is held until the test sets the event (an interrupt or a slow model
    without a sleep). ``check_tools``: refuse (HTTP 400) a tool call whose name the request did
    not offer, so a misspelled scripted tool fails loudly instead of being silently ignored.
    """

    text: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    error: tuple[int, str] | None = None
    when: Match | None = None
    times: int | None = 1
    gate: threading.Event | None = None
    check_tools: bool = True
    fired: int = 0


def say(text: str, *, when: Match | None = None, times: int | None = 1,
        gate: threading.Event | None = None) -> Step:
    return Step(text=text, when=when, times=times, gate=gate)


def call(name: str, arguments: dict[str, Any] | None = None, *, text: str | None = None,
         when: Match | None = None, times: int | None = 1, id: str | None = None,
         check_tools: bool = True) -> Step:
    """A single tool call (use ``Step(tool_calls=(...))`` directly for parallel calls)."""
    return Step(text=text, tool_calls=(ToolCall(name, arguments or {}, id),), when=when,
                times=times, check_tools=check_tools)


def fail(status: int, message: str, *, when: Match | None = None, times: int | None = 1) -> Step:
    return Step(error=(status, message), when=when, times=times)


@dataclass
class RecordedRequest:
    """One request the server received (``kind`` is ``chat``, ``title``, ``models``, ``stray`` or ``other``)."""

    index: int            # position among CHAT requests; -1 for the other kinds
    kind: str
    method: str
    path: str
    headers: dict[str, str]
    body: dict[str, Any]
    matched: Step | None = None
    note: str = ""

    @property
    def messages(self) -> list[dict[str, Any]]:
        msgs = self.body.get("messages")
        return msgs if isinstance(msgs, list) else []

    @property
    def streaming(self) -> bool:
        return bool(self.body.get("stream"))

    @property
    def tool_names(self) -> list[str]:
        out: list[str] = []
        for t in self.body.get("tools") or []:
            fn = t.get("function") if isinstance(t, dict) else None
            if isinstance(fn, dict) and isinstance(fn.get("name"), str):
                out.append(fn["name"])
        return out

    def _text_of(self, role: str) -> str:
        return "\n".join(_flat(m.get("content")) for m in self.messages if m.get("role") == role)

    @property
    def system_text(self) -> str:
        """Every system (and developer) message, joined."""
        return self._text_of("system") + self._text_of("developer")

    @property
    def last_user_text(self) -> str:
        for m in reversed(self.messages):
            if m.get("role") == "user":
                return _flat(m.get("content"))
        return ""

    @property
    def tool_result_text(self) -> str:
        """The tool messages after the last assistant message (what the model just got back)."""
        out: list[str] = []
        for m in reversed(self.messages):
            if m.get("role") == "assistant":
                break
            if m.get("role") == "tool":
                out.append(_flat(m.get("content")))
        return "\n".join(reversed(out))

    @property
    def all_text(self) -> str:
        """Every message's text, for 'the model was sent X anywhere' assertions."""
        return "\n".join(_flat(m.get("content")) for m in self.messages)

    def summary(self) -> str:
        roles = ",".join(str(m.get("role")) for m in self.messages)
        tail = self.last_user_text[:120].replace("\n", " ")
        return (f"#{self.index} {self.kind} {self.method} {self.path} stream={self.streaming} "
                f"tools={len(self.tool_names)} roles=[{roles}] last_user={tail!r} {self.note}").strip()


def _flat(content: Any) -> str:
    """A message ``content`` as plain text (a string, or a list of typed parts)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(_flat(p.get("text") if isinstance(p, dict) else p) for p in content)
    return str(content)


class ScriptedModel:
    """The server. Use as a context manager, or ``start()`` / ``stop()``."""

    def __init__(self, script: list[Step] | None = None, *, model: str = "scripted-1",
                 chunk_chars: int = 12, fallback: Step | None = None) -> None:
        self.steps: list[Step] = list(script or [])
        self.model = model
        self.chunk_chars = max(1, chunk_chars)
        self.fallback = fallback  # answers any request no step accepts (instead of failing it)
        self.requests: list[RecordedRequest] = []
        self.unscripted: list[RecordedRequest] = []
        self.stray: list[RecordedRequest] = []
        self._lock = threading.Lock()
        self._chat_seen = 0
        self._stopping = threading.Event()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ---- lifecycle -------------------------------------------------------------------------

    def start(self) -> ScriptedModel:
        handler = _make_handler(self)
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="scripted-model",
                                        kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stopping.set()  # releases handlers parked on a gate
        for s in self.steps:
            if s.gate is not None:
                s.gate.set()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> ScriptedModel:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    @property
    def port(self) -> int:
        assert self._httpd is not None, "ScriptedModel is not started"
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        """The OpenAI-style base URL (what ``OPENAI_BASE_URL`` takes)."""
        return f"http://127.0.0.1:{self.port}/v1"

    @property
    def proxy_url(self) -> str:
        """The same server as an HTTP proxy, used as the child's network trap."""
        return f"http://127.0.0.1:{self.port}"

    # ---- script ----------------------------------------------------------------------------

    def add(self, *steps: Step) -> ScriptedModel:
        with self._lock:
            self.steps.extend(steps)
        return self

    @property
    def chat_requests(self) -> list[RecordedRequest]:
        return [r for r in self.requests if r.kind == "chat"]

    def pending(self) -> list[Step]:
        """Steps that still have firings left and have not fired at all (never-reached steps)."""
        return [s for s in self.steps if s.fired == 0 and s.times is not None]

    def assert_consumed(self) -> None:
        """Every one-shot step fired at least once (the child did what the script expected)."""
        left = self.pending()
        assert not left, "scripted steps never reached:\n" + "\n".join(_describe(s) for s in left) \
            + "\n" + self.dump()

    def assert_clean(self, allow_stray: tuple[str, ...] = ()) -> None:
        """No unscripted request and no request that tried to leave the machine (a stray whose
        path contains one of `allow_stray` is a known, refused probe and does not count)."""
        problems = [f"UNSCRIPTED {r.summary()}" for r in self.unscripted] \
            + [f"STRAY {r.method} {r.path} {r.note}" for r in self.stray
               if not any(a in r.path for a in allow_stray)]
        assert not problems, "\n".join(problems) + "\n" + self.dump()

    def dump(self, *, bodies: bool = False) -> str:
        """The request log, for a failure message. ``bodies`` adds each chat request's JSON."""
        lines = ["--- scripted model request log ---"]
        for r in self.requests:
            lines.append(r.summary())
            if bodies and r.kind == "chat":
                lines.append(json.dumps(r.body, indent=1)[:4000])
        lines.append(f"({len(self.requests)} requests, {len(self.unscripted)} unscripted, "
                     f"{len(self.stray)} stray)")
        return "\n".join(lines)

    # ---- internals (called from handler threads) --------------------------------------------

    def _record(self, kind: str, method: str, path: str, headers: dict[str, str],
                body: dict[str, Any]) -> RecordedRequest:
        with self._lock:
            index = -1
            if kind == "chat":
                index = self._chat_seen
                self._chat_seen += 1
            req = RecordedRequest(index, kind, method, path, headers, body)
            self.requests.append(req)
            return req

    def _pick(self, req: RecordedRequest) -> Step | None:
        with self._lock:
            for s in self.steps:
                if s.times is not None and s.fired >= s.times:
                    continue
                if s.when is not None and not s.when.accepts(req):
                    continue
                s.fired += 1
                req.matched = s
                return s
            if self.fallback is not None:
                req.matched = self.fallback
                return self.fallback
            self.unscripted.append(req)
            return None


def _describe(s: Step) -> str:
    what = s.text if s.text is not None else ", ".join(c.name for c in s.tool_calls) or s.error
    return f"  step text/tools={str(what)[:80]!r} when={s.when}"


def _make_handler(model: ScriptedModel) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"  # one request per connection: no keep-alive state to leak

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 -- silence the access log
            return

        # -- plumbing --
        def _body(self) -> dict[str, Any]:
            n = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(n) if n else b""
            try:
                data = json.loads(raw or b"{}")
            except ValueError:
                return {"_unparsable": raw[:200].decode("utf-8", "replace")}
            return data if isinstance(data, dict) else {"_value": data}

        def _headers(self) -> dict[str, str]:
            return {k.lower(): v for k, v in self.headers.items()
                    if k.lower() in ("authorization", "content-type", "user-agent", "x-opencode-session")
                    or k.lower().startswith("x-")}

        def _json(self, status: int, obj: dict[str, Any]) -> None:
            data = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _error(self, status: int, message: str) -> None:
            self._json(status, {"error": {"message": message, "type": "invalid_request_error",
                                          "code": "scripted_model"}})

        # -- verbs --
        def do_CONNECT(self) -> None:  # noqa: N802 -- http.server naming
            req = model._record("stray", "CONNECT", self.path, self._headers(), {})
            req.note = "(CONNECT: the child tried to reach the network through the proxy)"
            model.stray.append(req)
            self._error(403, f"hermetic: network access refused ({self.path})")

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith(("http://", "https://")):
                self._stray()
                return
            body: dict[str, Any] = {}
            if self.path.rstrip("/").endswith("/models"):
                model._record("models", "GET", self.path, self._headers(), body)
                data = [{"id": model.model, "object": "model", "created": 0, "owned_by": "scripted"}]
                self._json(200, {"object": "list", "data": data})
                return
            model._record("other", "GET", self.path, self._headers(), body)
            self._error(404, f"scripted model has no GET {self.path}")

        def do_POST(self) -> None:  # noqa: N802
            body = self._body()
            if self.path.startswith(("http://", "https://")):
                self._stray(body)
                return
            if not self.path.rstrip("/").endswith("/chat/completions"):
                model._record("other", "POST", self.path, self._headers(), body)
                self._error(404, f"scripted model has no POST {self.path}")
                return
            is_title = TITLE_PREFIX in RecordedRequest(-1, "chat", "POST", self.path, {}, body).last_user_text
            req = model._record("title" if is_title else "chat", "POST", self.path, self._headers(), body)
            step = Step(text=TITLE_TEXT) if is_title else model._pick(req)
            if step is None:
                req.note = "UNSCRIPTED"
                self._error(400, f"UNSCRIPTED REQUEST. {req.summary()}")
                return
            if step.gate is not None and not model._stopping.is_set():
                step.gate.wait(GATE_TIMEOUT_S)
            if step.error is not None:
                self._error(*step.error)
                return
            offered = req.tool_names
            for tc in step.tool_calls:
                if step.check_tools and tc.name not in offered:
                    model.unscripted.append(req)
                    req.note = f"SCRIPTED TOOL {tc.name!r} NOT OFFERED"
                    self._error(400, f"scripted tool call {tc.name!r} is not in the request's "
                                     f"tools {offered}")
                    return
            if req.streaming:
                self._stream(step, req)
            else:
                self._complete(step, req)

        do_PUT = do_DELETE = do_PATCH = do_HEAD = do_POST  # noqa: N815

        def _stray(self, body: dict[str, Any] | None = None) -> None:
            req = model._record("stray", self.command, self.path, self._headers(), body or {})
            model.stray.append(req)
            self._error(403, f"hermetic: network access refused ({self.path})")

        # -- replies --
        def _tool_calls_json(self, step: Step, req: RecordedRequest) -> list[dict[str, Any]]:
            return [{"id": tc.id or f"call_{req.index}_{i}", "type": "function",
                     "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
                    for i, tc in enumerate(step.tool_calls)]

        def _usage(self, req: RecordedRequest, step: Step) -> dict[str, int]:
            prompt = max(1, len(req.all_text) // 4)
            done = max(1, len(step.text or "") // 4)
            return {"prompt_tokens": prompt, "completion_tokens": done, "total_tokens": prompt + done}

        def _complete(self, step: Step, req: RecordedRequest) -> None:
            msg: dict[str, Any] = {"role": "assistant", "content": step.text}
            calls = self._tool_calls_json(step, req)
            if calls:
                msg["tool_calls"] = calls
            self._json(200, {
                "id": f"chatcmpl-scripted-{req.index}", "object": "chat.completion", "created": 0,
                "model": model.model,
                "choices": [{"index": 0, "message": msg,
                             "finish_reason": "tool_calls" if calls else "stop"}],
                "usage": self._usage(req, step)})

        def _stream(self, step: Step, req: RecordedRequest) -> None:
            cid = f"chatcmpl-scripted-{req.index}"
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("cache-control", "no-cache")
            self.end_headers()

            def chunk(delta: dict[str, Any], finish: str | None = None, *, usage: bool = False) -> None:
                obj: dict[str, Any] = {"id": cid, "object": "chat.completion.chunk", "created": 0,
                                       "model": model.model,
                                       "choices": [] if usage else
                                       [{"index": 0, "delta": delta, "finish_reason": finish}]}
                if usage:
                    obj["usage"] = self._usage(req, step)
                self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
                self.wfile.flush()

            chunk({"role": "assistant", "content": ""})
            text = step.text or ""
            for i in range(0, len(text), model.chunk_chars):
                chunk({"content": text[i:i + model.chunk_chars]})
            for i, c in enumerate(self._tool_calls_json(step, req)):
                args = c["function"]["arguments"]
                chunk({"tool_calls": [{"index": i, "id": c["id"], "type": "function",
                                       "function": {"name": c["function"]["name"], "arguments": ""}}]})
                for j in range(0, len(args), 24):
                    chunk({"tool_calls": [{"index": i, "function": {"arguments": args[j:j + 24]}}]})
            chunk({}, "tool_calls" if step.tool_calls else "stop")
            if (req.body.get("stream_options") or {}).get("include_usage"):
                chunk({}, usage=True)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    return Handler
