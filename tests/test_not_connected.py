"""F61: a chat whose provider is signed out waits, and nothing leaves with the old key."""
from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from tests.test_tui import _FakeRunner, _transcript_text
from tests.usage_gateway import _anthropic
from ziro.compaction.models import CompactionConfig
from ziro.core import config
from ziro.llm import registry
from ziro.llm.catalog import catalog_entry
from ziro.llm.custom import connection_problem, save_custom_provider, sync_custom_provider
from ziro.llm.not_connected import NotConnected, NotConnectedAdapter
from ziro.runtime.runner import TurnRunner
from ziro.state import env_store, threads_index
from ziro_cli.onboarding import login
from ziro_cli.onboarding.login import plan_sign_out, save_default_pair, save_sign_in, sign_out

OLD, NEW = "made-up-old-key-MARKER", "made-up-new-key-MARKER"
WAITS = ("This chat uses DeepSeek, which is not connected. Run `/login deepseek`, "
         "or pick another model with `/model`.")
MODEL = "deepseek-flash"


@pytest.fixture(autouse=True)
def _clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "")
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY",
                 "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL",
                 "ANTHROPIC_AUTH_TOKEN", "ZIRO_LLM_PROVIDER", "DEEPSEEK_MODEL", "OPENROUTER_MODEL"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(login, "_REFUSED", set())
    monkeypatch.setattr("ziro.core.embeddings.EmbeddingsProvider.start_warming", lambda *a, **k: None)
    before = dict(registry._PROVIDERS)
    yield
    registry._PROVIDERS.clear()
    registry._PROVIDERS.update(before)


class Server:
    """Every HTTP client of the process answers from here. ``chats`` are the model calls."""

    def __init__(self) -> None:
        self.chats: list[httpx.Request] = []
        self.status = 200
        self.failure: httpx.TransportError | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith(("/messages", "/chat/completions")):
            return httpx.Response(503)
        self.chats.append(request)
        if self.failure:
            raise self.failure
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"type": "authentication_error", "message": "no"}})
        return _anthropic(json.loads(request.content).get("stream", False))

    def keys(self) -> list[str]:
        return [r.headers["x-api-key"] for r in self.chats]


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    answers = Server()
    for client in (httpx.Client, httpx.AsyncClient):
        monkeypatch.setattr(client, "_transport_for_url", lambda *_: httpx.MockTransport(answers))
    return answers


def _sign_in(key: str | None = OLD, provider: str = "deepseek", model: str = MODEL) -> None:
    row = catalog_entry(provider)
    assert row is not None
    save_sign_in(row, key=key, models=[model])


def _sign_out(provider: str = "deepseek", active: str | None = None) -> str:
    return sign_out(plan_sign_out(provider), active=active)


def _agent(name: str = "plain", provider: str = "") -> str:
    from ziro.core.paths import resolve_user_root

    folder = resolve_user_root() / "agents" / name
    folder.mkdir(parents=True)
    pin = f"provider: {provider}, model: {MODEL}" if provider else ""
    (folder / "settings.yaml").write_text(
        f"meta: {{enabled: true, {pin}}}\n"
        "guardrails: {enable_input_guard: false, enable_output_guard: false}\n"
        "memory: {enabled: false}\n"
        "tools: {core_tools: [search_tools]}\n", encoding="utf-8")
    return name


async def _in_chat(body: Callable[[TurnRunner], object], *, thread_id: str | None = None) -> None:
    runner = TurnRunner("u", agent="plain", thread_id=thread_id, interactive=False,
                        store=InMemoryStore(), checkpointer=InMemorySaver())
    async with runner.session():
        await body(runner)  # type: ignore[misc]


async def _say(runner: TurnRunner, text: str) -> str:
    from ziro.graph.approvals import render_non_interactive

    human, _ = runner.make_human(text, None)
    return (await runner.run_turn(human, renderer=render_non_interactive)).reply


# -- the core ---------------------------------------------------------------------------------------


def test_a_provider_that_is_not_connected_has_a_spec_that_knows_nothing(server: Server) -> None:
    spec = registry.get_provider("deepseek")
    assert spec.capabilities.list_models() == [] and spec.capabilities.context_length("x") is None
    adapter = registry.build_adapter("deepseek", model="x")
    assert isinstance(adapter, NotConnectedAdapter) and adapter.model == "x"
    assert adapter.bind_tools([]) is adapter.bind_tools_uncallable([]) is adapter
    for call in (adapter.invoke, adapter.stream, adapter.astream):
        with pytest.raises(NotConnected) as error:
            call("hi")
        assert str(error.value) == WAITS
    with pytest.raises(NotConnected):
        asyncio.run(adapter.ainvoke("hi"))
    assert "deepseek" not in registry.available_providers() and server.chats == []
    with pytest.raises(ValueError, match="Unknown LLM provider"):
        registry.get_provider("nonsense")


@pytest.mark.parametrize("provider", ["openrouter", "openai", "my-corp"])
def test_no_provider_gets_the_openai_key_of_the_environment(provider: str, monkeypatch: pytest.MonkeyPatch) -> None:
    save_custom_provider("my-corp", style="openai", base_url="https://llm.corp.example/v1", headers={}, models=["m"])
    sync_custom_provider("my-corp")
    if provider != "openai":
        monkeypatch.setenv("OPENAI_API_KEY", OLD)
    assert isinstance(registry.build_adapter(provider, model="m"), NotConnectedAdapter)


def _corp(headers: dict[str, str], style: str = "anthropic") -> None:
    save_custom_provider("corp", style=style, base_url="https://llm.corp.example/v1", headers=headers, models=["m"])
    sync_custom_provider("corp")


@pytest.mark.parametrize("gateway_token", [False, True])
@pytest.mark.parametrize("name", ["Authorization", "authorization", "x-api-key", "X-API-KEY"])
@pytest.mark.parametrize("style", ["anthropic", "openai"])
def test_an_own_entry_signs_in_with_its_own_header(
    style: str, name: str, gateway_token: bool, server: Server, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for other in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY",
                  *(["ANTHROPIC_AUTH_TOKEN"] if gateway_token else [])):
        monkeypatch.setenv(other, OLD)
    value = f"Bearer {NEW}" if name.lower() == "authorization" else NEW
    _corp({name: value}, style)
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "corp")
    assert connection_problem("corp", "m") is None and config.headless_problem() is None
    adapter = registry.build_adapter("corp", model="m")
    for call in (adapter.invoke, lambda text: asyncio.run(adapter.ainvoke(text))):
        with contextlib.suppress(TypeError):  # the answer is anthropic's, the openai client cannot read it
            call("hi")
    assert len(server.chats) == 2
    for request in server.chats:
        assert request.url.host == "llm.corp.example" and request.headers.get_list(name) == [value]
        assert OLD not in str(request.headers.raw)


@pytest.mark.parametrize("headers", [{}, {"X-Org": "a"}, {"Authorization": " "}])
def test_an_own_entry_without_a_login_is_not_connected(headers: dict[str, str]) -> None:
    _corp(headers)
    assert connection_problem("corp", "m")
    assert isinstance(registry.build_adapter("corp", model="m"), NotConnectedAdapter)


def test_a_header_is_no_login_for_a_provider_of_the_list() -> None:
    save_custom_provider("deepseek", style="anthropic", base_url="https://api.deepseek.com/anthropic",
                         headers={"Authorization": "Bearer x"}, models=["m"], catalog="deepseek")
    sync_custom_provider("deepseek")
    assert connection_problem("deepseek", "m")
    assert isinstance(registry.build_adapter("deepseek", model="m"), NotConnectedAdapter)


def test_connected_without_a_model_asks_for_one(server: Server) -> None:
    row = catalog_entry("opencode-zen")
    assert row is not None
    save_sign_in(row, key=OLD)
    text = "Pick a model for OpenCode Zen with `/model`."
    assert config.get_default_model("opencode-zen") == ""
    assert connection_problem("opencode-zen", "") == text
    assert connection_problem("opencode-zen", "m") is None
    with pytest.raises(NotConnected, match="Pick a model"):  # never OpenRouter's default name
        config.get_llm("", provider="opencode-zen").invoke("hi")
    assert server.chats == []


def test_set_provider_that_is_not_connected_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "made-up")
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "deepseek")
    assert env_store.default_provider() == "deepseek"
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "nonsense")
    assert env_store.default_provider() == "openrouter"


# -- an open chat -----------------------------------------------------------------------------------


async def test_old_chat_opens_and_waits(server: Server) -> None:
    _agent()
    threads_index.set_thread_llm("old", "deepseek", "deepseek-v4-pro")

    async def body(runner: TurnRunner) -> None:
        assert (runner.active_provider, runner.active_model) == ("deepseek", "deepseek-v4-pro")
        assert await runner.waits_for() == WAITS
        with pytest.raises(NotConnected):
            await _say(runner, "hi")

    await _in_chat(body, thread_id="old")
    assert server.chats == []


async def test_out_and_in_again_keeps_pair_and_history(server: Server) -> None:
    _agent()
    _sign_in()
    save_default_pair("deepseek", MODEL)

    async def body(runner: TurnRunner) -> None:
        assert await runner.waits_for() is None
        assert await _say(runner, "first") == "ok"
        assert threads_index.thread_llm(runner.thread_id) == (None, None)  # it follows the default
        runner.hold_pair()
        assert _sign_out(active="deepseek").startswith(
            "Signed out of DeepSeek. This chat waits. Run `/login deepseek` to go on")
        await runner.rebind()
        assert await runner.waits_for() == WAITS
        assert threads_index.thread_llm(runner.thread_id) == ("deepseek", MODEL)
        sent = len(server.chats)
        _sign_in(NEW)
        assert await runner.waits_for() is None  # this builds the adapter again
        assert await _say(runner, "second") == "ok"
        assert server.keys()[:sent] == [OLD] * sent and set(server.keys()[sent:]) == {NEW}
        body = server.chats[sent].content.decode()
        assert "first" in body and json.loads(body)["model"] == MODEL

    await _in_chat(body)


async def test_a_new_key_from_another_process_is_picked_up(server: Server) -> None:
    from ziro_cli.secrets_store import default_store

    _agent()
    _sign_in()
    save_default_pair("deepseek", MODEL)

    async def body(runner: TurnRunner) -> None:
        graph = runner.graph
        assert await runner.waits_for() is None and runner.graph is graph  # nothing changed: nothing is built
        default_store().set("DEEPSEEK_API_KEY", NEW)
        assert await runner.waits_for() is None
        await _say(runner, "hi")

    await _in_chat(body)
    assert set(server.keys()) == {NEW}


async def test_nothing_is_sent_after_sign_out(server: Server) -> None:
    """Every holder of an adapter that was built before: the chat, a title, a summary, a subagent,
    a job. None of them was built again here."""
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.core.thread_titles import maybe_title_thread

    _agent()
    _sign_in()
    save_default_pair("deepseek", MODEL)
    child = config.get_llm(MODEL, provider="deepseek").bind_tools([])
    summary = config.get_summary_llm(CompactionConfig(), MODEL, provider="deepseek")

    async def body(runner: TurnRunner) -> None:
        runner.hold_pair()
        _sign_out()
        with pytest.raises(NotConnected):
            await _say(runner, "hi")
        for old in (child, summary):
            with pytest.raises(NotConnected):
                await old.ainvoke("hi")
            with pytest.raises(NotConnected):
                await asyncio.to_thread(old.invoke, "hi")
            with pytest.raises(NotConnected):
                async for _ in old.astream("hi"):
                    pass
            with pytest.raises(NotConnected):
                await asyncio.to_thread(list, old.stream("hi"))
        await maybe_title_thread(runner.thread_id, get_agent_profile("plain"), "hi", "hello",
                                 provider="deepseek", model=MODEL)
        _sign_in(NEW)  # the old adapters stay dead, and no old key comes back
        with pytest.raises(NotConnected):
            await child.ainvoke("hi")

    await _in_chat(body)
    assert server.chats == []


async def test_native_with_an_exported_key_goes_on(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    _agent()
    monkeypatch.setenv("ANTHROPIC_API_KEY", NEW)
    row = catalog_entry("anthropic")
    assert row is not None
    save_sign_in(row, key=OLD)
    save_default_pair("anthropic", "claude-sonnet-5")

    async def body(runner: TurnRunner) -> None:
        await _say(runner, "one")
        runner.hold_pair()
        assert "Ziro now uses the exported `ANTHROPIC_API_KEY`." in _sign_out("anthropic", active="anthropic")
        await runner.rebind()
        assert await runner.waits_for() is None
        await _say(runner, "two")

    await _in_chat(body)
    assert server.keys()[0] == OLD and server.keys()[-1] == NEW


async def test_other_chats_follow_the_default(monkeypatch: pytest.MonkeyPatch, server: Server) -> None:
    _agent()
    _sign_in()
    save_default_pair("deepseek", MODEL)
    threads_index.set_thread_llm("chose", "deepseek", MODEL)
    _sign_in(None, provider="ollama", model="qwen3")
    _sign_out()

    async def follows(runner: TurnRunner) -> None:
        assert (runner.active_provider, runner.active_model) == ("ollama", "qwen3")

    async def waits(runner: TurnRunner) -> None:
        assert await runner.waits_for() == WAITS

    await _in_chat(follows, thread_id="never-chose")
    await _in_chat(waits, thread_id="chose")


def _save_elsewhere(name: str, value: str) -> None:
    """Another ziro process saves a key: this one is told nothing."""
    from ziro_cli.secrets_store import default_store

    default_store().set(name, value)


async def test_a_chat_with_a_header_login(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    _agent()
    _corp({"authorization": f"Bearer {NEW}"})
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "corp")

    async def body(runner: TurnRunner) -> None:
        assert await runner.waits_for() is None and await _say(runner, "hi") == "ok"

    await _in_chat(body)
    assert {r.headers["authorization"] for r in server.chats} == {f"Bearer {NEW}"}


async def test_a_login_elsewhere_does_not_move_an_open_chat(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    _agent()
    monkeypatch.setenv("ANTHROPIC_API_KEY", OLD)

    async def body(runner: TurnRunner) -> None:
        pair = (runner.active_provider, runner.active_model)
        assert pair[0] == "anthropic" and await _say(runner, "one") == "ok"
        _save_elsewhere("OPENROUTER_API_KEY", "made-up-openrouter")
        assert env_store.default_provider() == "openrouter"  # the defaults did move
        await runner.switch_effort("high")
        assert (runner.active_provider, runner.active_model) == pair
        assert await runner.waits_for() is None and await _say(runner, "two") == "ok"
        assert (runner.active_provider, runner.active_model) == pair == threads_index.thread_llm(runner.thread_id)
        _save_elsewhere("ANTHROPIC_API_KEY", NEW)  # a new key for its own provider still counts
        assert await runner.waits_for() is None and await _say(runner, "three") == "ok"

    await _in_chat(body)
    assert {r.url.host for r in server.chats} == {"api.anthropic.com"} and server.keys()[-1] == NEW


@pytest.mark.parametrize("effort", [None, "high"])
async def test_a_sign_out_elsewhere_does_not_move_an_open_chat(
    effort: str | None, server: Server, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ziro_cli.secrets_store import default_store

    _agent()
    monkeypatch.setenv("ANTHROPIC_API_KEY", OLD)
    _save_elsewhere("OPENROUTER_API_KEY", "made-up-openrouter")

    async def body(runner: TurnRunner) -> None:
        pair = (runner.active_provider, runner.active_model)
        assert pair[0] == "openrouter" and await runner.waits_for() is None
        default_store().delete("OPENROUTER_API_KEY")
        assert env_store.default_provider() == "anthropic"
        if effort:
            await runner.switch_effort(effort)
        for _ in range(2):
            assert "uses OpenRouter, which is not connected" in str(await runner.waits_for())
        assert (runner.active_provider, runner.active_model) == pair == threads_index.thread_llm(runner.thread_id)

    await _in_chat(body)
    assert server.chats == []


async def test_a_first_login_elsewhere_gets_the_chat_going(server: Server) -> None:
    _agent()

    async def body(runner: TurnRunner) -> None:
        assert "not connected" in str(await runner.waits_for())
        _save_elsewhere("ANTHROPIC_API_KEY", NEW)
        assert await runner.waits_for() is None and await _say(runner, "hi") == "ok"
        assert runner.active_provider == "anthropic" and threads_index.thread_llm(runner.thread_id) == (None, None)

    await _in_chat(body)
    assert set(server.keys()) == {NEW}


# -- Ollama -----------------------------------------------------------------------------------------


OLLAMA_DOWN = "Ollama does not answer at http://localhost:12345. Start Ollama, then send the message again."


def _ollama() -> None:
    row = catalog_entry("ollama")
    assert row is not None
    save_sign_in(row, key=None, base_url="http://localhost:12345", models=["gemma4:latest"])
    save_default_pair("ollama", "gemma4:latest")


def test_headless_after_ollama_logout(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from ziro_cli import main

    _ollama()
    _sign_out("ollama")
    monkeypatch.setattr("sys.argv", ["ziro", "--user", "u", "-p", "hi"])
    with pytest.raises(SystemExit) as stop:
        main.main()
    assert stop.value.code == 1
    assert capsys.readouterr().err.strip() == "error: No provider is connected. Run `ziro login`, or export a key such as OPENROUTER_API_KEY."


def test_headless_ollama_down(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from ziro_cli import main

    _ollama()
    server.failure = httpx.ConnectError("down")
    monkeypatch.setenv("ZIRO_MAX_RETRIES", "1")
    monkeypatch.setattr("sys.argv", ["ziro", "--user", "u", "--agent", _agent(), "-p", "hi"])
    with pytest.raises(SystemExit) as stop:
        main.main()
    assert stop.value.code == 1
    assert OLLAMA_DOWN in capsys.readouterr().err


async def test_repl_ollama_down_keeps_prompt(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _agent()
    _ollama()
    server.failure = httpx.ConnectError("down")
    monkeypatch.setenv("ZIRO_MAX_RETRIES", "1")
    await _repl(monkeypatch, ["hi", "again", "/quit"])
    assert capsys.readouterr().out.count(OLLAMA_DOWN) == 2


async def test_tui_reports_the_ollama_address(server: Server) -> None:
    from ziro.core.retry import RetryConfig
    from ziro_cli.tui.app import ZiroTUI

    _ollama()
    server.failure = httpx.ConnectError("down")
    adapter = registry.build_adapter("ollama", model="gemma4:latest", retry_cfg=RetryConfig(enabled=False))
    with pytest.raises(NotConnected) as failure:
        adapter.invoke("hi")
    app = ZiroTUI(runner=_FakeRunner())  # type: ignore[arg-type]
    async with app.run_test(size=(140, 40)) as pilot:
        app._report_turn_error(failure.value)
        await pilot.pause()
        assert OLLAMA_DOWN in " ".join(_transcript_text(app).split())


def test_ollama_timeout_is_not_a_stopped_server(server: Server) -> None:
    from openai import APITimeoutError
    from ziro.core.retry import RetryConfig

    _ollama()
    server.failure = httpx.ReadTimeout("slow")
    adapter = registry.build_adapter("ollama", model="gemma4:latest", retry_cfg=RetryConfig(enabled=False))
    with pytest.raises(APITimeoutError):
        adapter.invoke("hi")


# -- headless ---------------------------------------------------------------------------------------


def test_headless_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    _agent("pinned", provider="deepseek")
    assert config.headless_problem(_agent("explicit", provider="openrouter")) == (
        "OPENROUTER_API_KEY is not set. Run `ziro login openrouter`, or export the key.")
    monkeypatch.setenv("OPENROUTER_API_KEY", OLD)
    assert config.headless_problem() is None
    text = "DeepSeek is not connected. Run `ziro login deepseek`."
    assert config.headless_problem("pinned") == text
    threads_index.set_thread_llm("t", "deepseek", "x")
    assert config.headless_problem(None, "t") == text
    _sign_in()
    assert config.headless_problem("pinned") is config.headless_problem(None, "t") is None
    row = catalog_entry("opencode-zen")
    assert row is not None
    save_sign_in(row, key=OLD)
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "opencode-zen")
    assert config.headless_problem() == "No model is picked for OpenCode Zen. Run `ziro login opencode-zen`."


@pytest.mark.parametrize("front_end", ["main", "chat_once"])
def test_headless_run_stops_with_exit_1(
    front_end: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], server: Server,
) -> None:
    from ziro_cli import main
    from ziro_cli.cli import chat_once

    threads_index.set_thread_llm("t", "deepseek", "x")
    monkeypatch.setenv("OPENROUTER_API_KEY", OLD)
    argv = ["ziro", "--user", "u", "--thread", "t"]
    monkeypatch.setattr("sys.argv", [*argv, *(["-p", "hi"] if front_end == "main" else ["--message", "hi"])])
    with pytest.raises(SystemExit) as stop:
        (main if front_end == "main" else chat_once).main()
    out, err = capsys.readouterr()
    assert stop.value.code == 1 and out == ""
    assert err.strip() == "error: DeepSeek is not connected. Run `ziro login deepseek`."
    assert server.chats == []


# -- a 401 in a chat --------------------------------------------------------------------------------


async def test_401_in_a_chat(server: Server) -> None:
    _agent()
    _sign_in()
    save_default_pair("deepseek", MODEL)
    server.status = 401

    async def body(runner: TurnRunner) -> None:
        with pytest.raises(Exception) as error:
            await _say(runner, "hi")
        wrapped = RuntimeError("the turn failed")
        wrapped.__cause__ = error.value
        assert login.login_refused(wrapped, "deepseek") == (
            "DeepSeek refused the saved login. Run `/login deepseek`.")

    await _in_chat(body)
    assert [r.status for r in login.provider_rows() if r.label == "deepseek"] == ["sign in again"]
    _sign_in(NEW)
    assert [r.status for r in login.provider_rows() if r.label == "deepseek"] == ["signed in"]
    assert login.login_refused(RuntimeError("other"), "deepseek") is None


def test_401_with_an_exported_key_is_not_about_a_saved_login(monkeypatch: pytest.MonkeyPatch) -> None:
    class Refused(Exception):
        status_code = 401

    monkeypatch.setenv("OPENROUTER_API_KEY", OLD)
    assert login.login_refused(Refused(), "openrouter") is None


# -- the front-ends ---------------------------------------------------------------------------------


class _WaitingRunner(_FakeRunner):
    problem: str | None = WAITS

    async def waits_for(self) -> str | None:
        return self.problem


async def test_tui_keeps_the_text_and_still_runs_commands() -> None:
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.widgets import ChatInput

    runner = _WaitingRunner()
    app = ZiroTUI(runner=runner)  # type: ignore[arg-type]
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        box = app.query_one(ChatInput)
        box.value = "my long question"
        await pilot.press("enter")
        await pilot.pause()
        assert runner.runs == [] and box.value == "my long question"
        assert WAITS in _transcript_text(app).replace("\n", "")
        # queued lines: both come back, in order
        box.value = ""
        app._queue.put("message", "one")
        app._queue.put("message", "two")
        app._drain_pending()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert runner.runs == [] and box.value == "one\ntwo"
        # a wake or a re-invoke has no typed text
        app._queue.put("reinvoke", HumanMessage("done"))
        app._drain_pending()
        await app.workers.wait_for_complete()
        assert runner.runs == []
        box.value = "/think high"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert ("effort", "high") in runner.switches
        runner.problem = None
        box.value = "my long question"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert len(runner.runs) == 1


@pytest.mark.parametrize("line", ["/login", "/connect deepseek", "/logout deepseek"])
async def test_tui_handles_login_itself(line: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without its own branch the TUI would run the REPL's handler, which reads the terminal."""
    from ziro_cli.cli import login as cli_login
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.widgets import ChatInput

    def no_handler(*_: object, **__: object) -> None:
        raise AssertionError("the REPL's handler ran")

    monkeypatch.setattr(cli_login, "run_login", no_handler)
    monkeypatch.setattr(cli_login, "run_logout", no_handler)
    runner = _WaitingRunner()
    app = ZiroTUI(runner=runner)  # type: ignore[arg-type]
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        app.query_one(ChatInput).value = line
        await pilot.press("enter")
        from ziro_cli.tui.screens.login import KeyScreen, ProviderListScreen

        assert isinstance(app.screen, (ProviderListScreen, KeyScreen))
        await pilot.press("escape")
        assert runner.runs == []


async def test_tui_offers_a_cut_off_turn_after_the_sign_in() -> None:
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.widgets import ChatInput

    offered: list[int] = []

    class Runner(_WaitingRunner):
        async def resume_pending(self, *_: object, **__: object) -> None:
            offered.append(len(self.runs))

    runner = Runner()
    app = ZiroTUI(runner=runner)  # type: ignore[arg-type]
    async with app.run_test(size=(140, 40)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert offered == [] and WAITS in _transcript_text(app).replace("\n", "")
        runner.problem = None
        app.query_one(ChatInput).value = "go on"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert offered == [0] and len(runner.runs) == 1


async def _repl(monkeypatch: pytest.MonkeyPatch, lines: list[str | Callable[[], object]]) -> None:
    """The real REPL on real sessions. A callable line runs at that point, between two turns."""
    from ziro_cli import main, repl_input

    script = iter(lines)
    idle = asyncio.Event()
    idle.set()
    wait = main._next_queue_item

    async def waiting(*args: object, **kwargs: object) -> object:
        idle.set()
        return await wait(*args, **kwargs)  # type: ignore[arg-type]

    async def read(self: repl_input.ReplInput) -> str:
        await idle.wait()
        for line in script:
            if callable(line):
                line()
                continue
            idle.clear()
            return line
        raise EOFError

    monkeypatch.setattr(main, "_next_queue_item", waiting)
    monkeypatch.setattr(repl_input.ReplInput, "aread_chat_line", read)
    monkeypatch.setattr(main, "_route_autoupdate_logging", lambda: None)
    await asyncio.wait_for(main.chat("u", agent="plain"), timeout=60)


async def test_repl_waits_and_goes_on(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _agent()
    _sign_in()
    save_default_pair("deepseek", MODEL)
    counts: list[int] = []

    def out() -> None:
        counts.append(len(server.chats))
        _sign_out()

    def refuse() -> None:
        counts.append(len(server.chats))
        _sign_in(NEW)
        server.status = 401

    await _repl(monkeypatch, ["first", "/model deepseek-v4-pro", out, "second", "/think off", refuse, "third", "/quit"])
    text = capsys.readouterr().out
    assert counts[0] >= 1 and counts[1] == counts[0]  # nothing between sign-out and sign-in
    assert WAITS in text and "DeepSeek refused the saved login. Run `/login deepseek`." in text
    assert server.keys()[-1] == NEW
    assert OLD not in text and NEW not in text


async def test_repl_chat_stays_when_another_process_signs_in_or_out(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from ziro_cli.secrets_store import default_store

    _agent()
    monkeypatch.setenv("ANTHROPIC_API_KEY", OLD)
    sent: list[int] = []

    def sign_in() -> None:
        _save_elsewhere("OPENROUTER_API_KEY", "made-up-openrouter")
        assert env_store.default_provider() == "openrouter"

    def count() -> None:
        sent.append(len(server.chats))

    def new_key() -> None:
        count()
        _save_elsewhere("ANTHROPIC_API_KEY", NEW)

    def sign_out() -> None:
        count()
        default_store().delete("ANTHROPIC_API_KEY")
        monkeypatch.delenv("ANTHROPIC_API_KEY")

    await _repl(monkeypatch, [
        "one", sign_in, "two", new_key, "three", sign_out, "/think high", "four", "five", "/quit"])
    assert {r.url.host for r in server.chats} == {"api.anthropic.com"}
    assert 1 <= sent[0] < sent[1] == len(server.chats) and server.keys()[-1] == NEW
    assert capsys.readouterr().out.count("uses Anthropic, which is not connected") == 2


async def test_repl_chat_that_never_had_a_provider_follows_the_first_login(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _agent()
    await _repl(monkeypatch, ["one", lambda: _save_elsewhere("ANTHROPIC_API_KEY", NEW), "two", "/quit"])
    assert "not connected" in capsys.readouterr().out
    assert server.chats and set(server.keys()) == {NEW}


async def test_repl_failed_turn_keeps_history_and_drains_queued_input(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from unittest.mock import AsyncMock, Mock

    from ziro_cli import main, repl_input

    _agent()
    _sign_in()
    save_default_pair("deepseek", MODEL)
    reset = Mock(return_value=None)
    monkeypatch.setattr(config, "reset_langfuse_handler", reset)
    monkeypatch.setattr("ziro.core.thread_titles.maybe_title_thread", AsyncMock())
    lines: asyncio.Queue[str] = asyncio.Queue()
    for line in ("first", "broken", "next", "/quit"):
        lines.put_nowait(line)

    original = Server.__call__

    def respond(self: Server, request: httpx.Request) -> httpx.Response:
        self.status = 404 if len(self.chats) == 1 else 200
        return original(self, request)

    monkeypatch.setattr(Server, "__call__", respond)
    monkeypatch.setattr(repl_input.ReplInput, "aread_chat_line", lambda self: lines.get())
    monkeypatch.setattr(main, "_route_autoupdate_logging", lambda: None)

    await asyncio.wait_for(main.chat("u", agent="plain"), timeout=60)
    out = capsys.readouterr().out
    assert out.count("error:") == 1 and "404" in out
    assert out.count("Agent:") == 2 and out.index("error:") < out.rindex("Agent:") < out.index("Goodbye.")
    assert len(server.chats) == 3 and b"first" in server.chats[-1].content and b"next" in server.chats[-1].content
    reset.assert_called_once()


def test_repl_logs_turn_traceback_off_console(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    import sys

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    result = subprocess.run([sys.executable, "-c", """
from ziro_cli.main import _route_autoupdate_logging
from ziro_cli.turn_errors import turn_error_text
_route_autoupdate_logging()
try:
    raise ValueError("internal\\nproblem")
except ValueError as exc:
    assert turn_error_text(exc) == "internal problem"
"""], capture_output=True, text=True, check=True, timeout=60)
    assert not result.stdout and "internal" not in result.stderr
    log = next(tmp_path.rglob("repl.log")).read_text(encoding="utf-8")
    assert "Traceback" in log and "ValueError: internal" in log


async def test_repl_banner_shows_resolved_model_and_provider(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from ziro.core.paths import resolve_user_root

    _agent(provider="deepseek")
    settings = resolve_user_root() / "agents/plain/settings.yaml"
    settings.write_text(settings.read_text(encoding="utf-8").replace(MODEL, '"${PLANNING_MODEL}"'), encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_PLANNING_MODEL", MODEL)
    _sign_in()
    await _repl(monkeypatch, ["/quit"])
    out = capsys.readouterr().out
    assert f"plain / {MODEL} (deepseek)" in out and "${PLANNING_MODEL}" not in out


@pytest.mark.parametrize("failure", ["refused", "timeout", "server", "remote", "hosted"])
@pytest.mark.parametrize("use_async", [False, True])
async def test_only_a_local_ollama_refusal_skips_retries(
    server: Server, monkeypatch: pytest.MonkeyPatch, failure: str, use_async: bool,
) -> None:
    from openai import APIConnectionError, APITimeoutError, InternalServerError
    from ziro.core.retry import RetryConfig

    # Count HTTP requests through both the SDK and the runnable, without backoff.
    monkeypatch.setattr("openai._base_client.BaseClient._calculate_retry_timeout", lambda *a, **kw: 0)
    provider = "ollama"
    if failure == "hosted":
        provider = "openai"
        monkeypatch.setenv("OPENAI_API_KEY", OLD)
    elif failure == "remote":
        row = catalog_entry("ollama")
        assert row
        save_sign_in(row, key=None, base_url="http://remote.example:11434", models=["gemma4:latest"])
    else:
        _ollama()
    expected: type[Exception] = NotConnected
    if failure == "server":
        server.status = 503
        expected = InternalServerError
    elif failure == "timeout":
        server.failure = httpx.ConnectTimeout("slow")
        expected = APITimeoutError
    else:
        server.failure = httpx.ConnectError("All connection attempts failed")
        server.failure.__cause__ = ConnectionRefusedError()
        if failure == "hosted":
            expected = APIConnectionError
    adapter = registry.build_adapter(provider, model="gemma4:latest",
                                     retry_cfg=RetryConfig(exponential_jitter=False))
    with pytest.raises(expected) as error:
        if use_async:
            await adapter.ainvoke("hi")
        else:
            adapter.invoke("hi")
    if failure == "refused":
        assert str(error.value) == OLLAMA_DOWN
        assert 1 <= len(server.chats) <= 2
    else:
        assert len(server.chats) == 9
