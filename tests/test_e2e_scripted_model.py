"""The hermetic e2e scripted model server: matching, recording, streaming and loud failure.

Fast and PTY-free; the server is exercised over real HTTP on a free loopback port."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

from tests.e2e.hermetic.scripted_model import Match, ScriptedModel, Step, call, fail, say


def _post(model: ScriptedModel, messages: list[dict[str, Any]], *, stream: bool = False,
          tools: list[str] | None = None, usage: bool = False) -> tuple[int, Any]:
    body: dict[str, Any] = {"model": "scripted-1", "messages": messages, "stream": stream}
    if tools:
        body["tools"] = [{"type": "function", "function": {"name": t, "parameters": {}}} for t in tools]
    if usage:
        body["stream_options"] = {"include_usage": True}
    req = urllib.request.Request(model.base_url + "/chat/completions", json.dumps(body).encode(),
                                 {"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode()
            return resp.status, (raw if stream else json.loads(raw))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def _sse(raw: str) -> list[dict[str, Any]]:
    lines = [ln[len("data: "):] for ln in raw.splitlines() if ln.startswith("data: ")]
    assert lines[-1] == "[DONE]"
    return [json.loads(ln) for ln in lines[:-1]]


def _user(text: str) -> list[dict[str, Any]]:
    return [{"role": "system", "content": "SYS-PROMPT"}, {"role": "user", "content": text}]


def test_plain_reply_and_request_recording():
    with ScriptedModel([say("PONG-1")]) as m:
        status, out = _post(m, _user("hello"))
    assert status == 200
    assert out["choices"][0]["message"]["content"] == "PONG-1"
    assert out["choices"][0]["finish_reason"] == "stop"
    (rec,) = m.chat_requests
    assert rec.last_user_text == "hello" and rec.system_text == "SYS-PROMPT"
    assert rec.index == 0 and not rec.streaming
    m.assert_consumed()
    m.assert_clean()


def test_streaming_text_reassembles_and_reports_usage():
    with ScriptedModel([say("a longer scripted reply")], chunk_chars=5) as m:
        status, raw = _post(m, _user("hi"), stream=True, usage=True)
    assert status == 200
    chunks = _sse(raw)
    text = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks if c["choices"])
    assert text == "a longer scripted reply"
    assert chunks[-1]["choices"] == [] and chunks[-1]["usage"]["total_tokens"] > 0
    assert any(c["choices"] and c["choices"][0]["finish_reason"] == "stop" for c in chunks)


def test_tool_call_streams_name_and_exact_arguments():
    args = {"path": "notes.txt", "text": "x" * 80}
    with ScriptedModel([call("write_file", args, text="writing")]) as m:
        status, raw = _post(m, _user("go"), stream=True, tools=["write_file"])
    assert status == 200
    chunks = [c for c in _sse(raw) if c["choices"]]
    calls = [tc for c in chunks for tc in c["choices"][0]["delta"].get("tool_calls", [])]
    assert calls[0]["function"]["name"] == "write_file" and calls[0]["id"]
    assert json.loads("".join(tc["function"]["arguments"] for tc in calls)) == args
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"


def test_non_streaming_tool_call():
    with ScriptedModel([call("fs_read", {"path": "a"})]) as m:
        status, out = _post(m, _user("go"), tools=["fs_read"])
    msg = out["choices"][0]["message"]
    assert status == 200 and out["choices"][0]["finish_reason"] == "tool_calls"
    assert msg["tool_calls"][0]["function"] == {"name": "fs_read", "arguments": '{"path": "a"}'}


def test_unoffered_tool_fails_loudly():
    with ScriptedModel([call("nope", {})]) as m:
        status, out = _post(m, _user("go"), tools=["fs_read"])
        assert status == 400 and "nope" in out["error"]["message"]
        with pytest.raises(AssertionError, match="SCRIPTED TOOL 'nope' NOT OFFERED"):
            m.assert_clean()


def test_unscripted_request_is_a_fast_400_not_a_hang():
    with ScriptedModel([say("one")]) as m:
        assert _post(m, _user("first"))[0] == 200
        status, out = _post(m, _user("second"))
        assert status == 400 and "UNSCRIPTED REQUEST" in out["error"]["message"]
        assert len(m.unscripted) == 1
        with pytest.raises(AssertionError, match="UNSCRIPTED #1"):
            m.assert_clean()


def test_matching_by_last_user_turn_system_tool_and_tool_result():
    script = [
        say("T2", when=Match(turn=2)),
        say("BETA", when=Match(last_user="beta")),
        say("SYS", when=Match(system="SPECIAL-SYSTEM")),
        say("HASTOOL", when=Match(tool="fs_read")),
        say("RESULT", when=Match(tool_result="file says")),
        say("ANY"),
    ]
    with ScriptedModel(script) as m:
        def reply(msgs: list[dict[str, Any]], **kw: Any) -> str:
            return str(_post(m, msgs, **kw)[1]["choices"][0]["message"]["content"])

        assert reply(_user("alpha")) == "ANY"           # turn 0: only the matcher-less step accepts
        assert reply(_user("say beta now")) == "BETA"   # turn 1
        assert reply(_user("alpha")) == "T2"            # turn 2
        assert reply([{"role": "system", "content": "SPECIAL-SYSTEM"}, {"role": "user", "content": "x"}]) == "SYS"
        assert reply(_user("x"), tools=["fs_read"]) == "HASTOOL"
        msgs = _user("x") + [{"role": "assistant", "content": None, "tool_calls": []},
                             {"role": "tool", "tool_call_id": "c", "content": "file says hi"}]
        assert reply(msgs) == "RESULT"
    m.assert_consumed()


def test_times_none_is_unlimited_and_fallback_answers_the_rest():
    with ScriptedModel([say("title", when=Match(system="TITLE"), times=None)], fallback=say("fb")) as m:
        titles = [_post(m, [{"role": "system", "content": "TITLE"}, {"role": "user", "content": "q"}])
                  for _ in range(3)]
        other = _post(m, _user("q"))
    assert [t[1]["choices"][0]["message"]["content"] for t in titles] == ["title"] * 3
    assert other[1]["choices"][0]["message"]["content"] == "fb"
    m.assert_clean()


def test_the_thread_title_call_is_answered_apart_and_is_not_a_chat_request():
    from ziro.core.thread_titles import TITLE_PROMPT

    with ScriptedModel([say("hello")]) as m:
        status, body = _post(m, _user(TITLE_PROMPT.format(human="q", reply="a")))
        reply = _post(m, _user("q"))
    assert status == 200 and body["choices"][0]["message"]["content"] == "Scripted title"
    assert reply[1]["choices"][0]["message"]["content"] == "hello"   # the title did not consume the step
    assert [r.last_user_text for r in m.chat_requests] == ["q"]
    m.assert_clean()


def test_scripted_error_step_and_unreached_step_reporting():
    with ScriptedModel([fail(429, "slow down"), say("never")]) as m:
        status, out = _post(m, _user("q"))
        assert status == 429 and out["error"]["message"] == "slow down"
        with pytest.raises(AssertionError, match="never reached"):
            m.assert_consumed()


def test_gate_holds_the_reply_until_released() -> None:
    gate = threading.Event()
    with ScriptedModel([Step(text="late", gate=gate)]) as m:
        result: list[tuple[int, Any]] = []
        t = threading.Thread(target=lambda: result.append(_post(m, _user("q"))))
        t.start()
        t.join(0.3)
        assert t.is_alive() and not result          # parked on the gate
        gate.set()
        t.join(10)
    assert result[0][1]["choices"][0]["message"]["content"] == "late"


def test_stop_releases_a_gated_handler():
    gate = threading.Event()
    m = ScriptedModel([Step(text="late", gate=gate)]).start()
    t = threading.Thread(target=lambda: _post(m, _user("q")))
    t.start()
    t.join(0.2)
    m.stop()
    t.join(10)
    assert not t.is_alive()


def test_models_endpoint_and_stray_proxy_requests_are_recorded():
    import http.client

    with ScriptedModel() as m:
        with urllib.request.urlopen(m.base_url + "/models", timeout=10) as resp:
            assert json.load(resp)["data"][0]["id"] == "scripted-1"
        conn = http.client.HTTPConnection("127.0.0.1", m.port, timeout=10)
        conn.request("GET", "http://example.invalid/leak")   # what an HTTP proxy client sends
        assert conn.getresponse().status == 403
        conn = http.client.HTTPConnection("127.0.0.1", m.port, timeout=10)
        conn.request("CONNECT", "example.invalid:443")
        assert conn.getresponse().status == 403
        with pytest.raises(AssertionError, match="STRAY CONNECT example.invalid:443"):
            m.assert_clean()
    assert len(m.stray) == 2
    assert "http://example.invalid/leak" in m.dump()
