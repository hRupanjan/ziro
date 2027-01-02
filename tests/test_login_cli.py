"""F61: ``ziro login``, ``ziro logout``, and the REPL's ``/login``, ``/logout`` and ``/settings``."""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from langgraph.store.memory import InMemoryStore

from tests.usage_gateway import _anthropic
from ziro.core import ui_prefs
from ziro.llm import registry
from ziro.llm.custom import load_custom_providers, provider_ready, save_custom_provider
from ziro.secrets import SecretStoreError
from ziro.state import threads_index
from ziro.state.env_store import read_env_file, user_env_path
from ziro_cli.cli.login import Back, UsageError, login_main, logout_main, run_login, run_logout
from ziro_cli.onboarding import login
from ziro_cli.onboarding.login import SignInError
from ziro_cli.secrets_store import default_store

KEY, NEW = "made-up-key-MARKER-1", "made-up-key-MARKER-2"
MODEL = "deepseek-flash"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))  # its own chats, not the checkout's ./data
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY",
                 "ANTHROPIC_AUTH_TOKEN", "ZIRO_LLM_PROVIDER", "DEEPSEEK_MODEL", "OPENROUTER_MODEL", "OLLAMA_MODEL",
                 "OPENCODE_ZEN_MODEL", "OPENCODE_GO_MODEL", "ACME_API_KEY", "ACME_MODEL"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(login, "_REFUSED", set())
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    before = dict(registry._PROVIDERS)
    yield
    registry._PROVIDERS.clear()
    registry._PROVIDERS.update(before)


class Server:
    """Every HTTP client of the process answers from here."""

    def __init__(self) -> None:
        self.status = 200
        self.down = False
        self.seen: list[httpx.Request] = []
        self.ollama = {"qwen3:latest": ["completion", "tools"], "plain:1b": ["completion"]}
        self.window: int | None = 4096
        self.loaded = True

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        if self.down:
            raise httpx.ConnectError("down")
        if request.url.host == "api.acme.example":
            return httpx.Response(404)
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": name} for name in self.ollama]})
        if path == "/api/show":
            return httpx.Response(200, json={"capabilities": self.ollama[json.loads(request.content)["model"]]})
        if path == "/api/ps":
            running = [{"name": name, "context_length": self.window} for name in self.ollama] if self.loaded else []
            return httpx.Response(200, json={"models": running})
        if path == "/api/generate":
            self.loaded = True
            return httpx.Response(200, json={"done": True})
        if path.endswith(("/messages", "/chat/completions")):
            return _anthropic(json.loads(request.content).get("stream", False))
        return httpx.Response(self.status, json={"is_available": True, "data": [{"id": MODEL}, {"id": "deepseek-v4-pro"}]})

    def chat_keys(self) -> list[str]:
        return [r.headers["x-api-key"] for r in self.seen if r.url.path.endswith("/messages")]


@pytest.fixture(autouse=True)
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    answers = Server()
    for client in (httpx.Client, httpx.AsyncClient):
        monkeypatch.setattr(client, "_transport_for_url", lambda *_: httpx.MockTransport(answers))
    return answers


def _stdin(monkeypatch: pytest.MonkeyPatch, text: str = "") -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


class Talk:
    """A user at a terminal: the answers they give, and what they read."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.lines: list[str] = []
        self.hidden: list[bool] = []

    def ask(self, question: str, hidden: bool) -> str:
        self.lines.append(question)
        self.hidden.append(hidden)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def say(self, text: str) -> None:
        self.lines.append(text)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def login(self, provider: str | None = None, **kw: object) -> tuple[str, str] | None:
        return run_login(provider, ask=self.ask, say=self.say, **kw)  # type: ignore[arg-type]

    def logout(self, provider: str | None = None, **kw: object) -> bool:
        return run_logout(provider, ask=self.ask, say=self.say, **kw)  # type: ignore[arg-type]


# -- without a terminal -----------------------------------------------------------------------------


def test_login_from_stdin(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    _stdin(monkeypatch, f"{KEY}\n")
    assert login_main(["deepseek", "--model", "deepseek-v4-pro"]) == 0
    assert default_store().get("DEEPSEEK_API_KEY") == KEY
    env = read_env_file()
    assert (env["ZIRO_LLM_PROVIDER"], env["DEEPSEEK_MODEL"]) == ("deepseek", "deepseek-v4-pro")
    out, err = capfd.readouterr()
    assert "New chats use DeepSeek with deepseek-v4-pro." in out and "MARKER" not in out + err
    assert logout_main(["deepseek"]) == 0
    assert "Signed out of DeepSeek." in capfd.readouterr().out
    assert default_store().get("DEEPSEEK_API_KEY") is None and "deepseek" not in load_custom_providers()


def test_the_suggested_model_is_used_without_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    _stdin(monkeypatch, KEY)
    assert login_main(["deepseek"]) == 0
    assert read_env_file()["DEEPSEEK_MODEL"] == MODEL


def _refused(server: Server, _: pytest.MonkeyPatch) -> None:
    server.status = 401


def _down(server: Server, _: pytest.MonkeyPatch) -> None:
    server.down = True


def _no_store(_: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> None:
        raise SecretStoreError("the store is locked")

    monkeypatch.setattr(login, "save_credential", fail)


def _broken_file(_: Server, __: pytest.MonkeyPatch) -> None:
    from ziro.llm.custom import custom_providers_file

    custom_providers_file().parent.mkdir(parents=True, exist_ok=True)
    custom_providers_file().write_text("{broken", encoding="utf-8")


@pytest.mark.parametrize(("argv", "stdin", "trouble", "code", "says"), [
    (["deepseek"], KEY, _refused, 1, "DeepSeek refused this key."),
    (["deepseek"], KEY, _down, 1, "Could not reach DeepSeek. Check your connection.\n"),
    (["deepseek"], KEY, _no_store, 1, "the store is locked"),
    (["deepseek"], KEY, _broken_file, 1, "custom_providers.json"),
    (["deepseek"], "", None, 1, "does not look like a key"),
    (["openrouter"], KEY, None, 2, "`--model <model>`"),
    (["nobody"], KEY, None, 2, "There is no provider with that name."),
    ([], KEY, None, 2, "`ziro login <provider>`"),
    (["deepseek", "--address", "http://127.0.0.1:1"], KEY, None, 2, "only for Ollama"),
    (["ollama", "--model", "x", "--address", "ftp://x"], "", None, 2, "Type an address"),
    (["ollama", "--model", "x"], "", _down, 1, "Nothing answers at"),
    (["ollama", "--model", "x"], "", None, 1, "`ollama pull <model>`"),
    (["ollama", "--model", "x", "--use-exported"], "", None, 2, "--use-exported is only"),
    (["deepseek", "--use-exported"], KEY, None, 1, "DEEPSEEK_API_KEY is not exported."),
])
def test_exit_codes(
    argv: list[str], stdin: str, trouble: Callable[[Server, pytest.MonkeyPatch], None] | None, code: int, says: str,
    server: Server, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str],
) -> None:
    if trouble:
        trouble(server, monkeypatch)
    _stdin(monkeypatch, stdin)
    assert login_main(argv) == code
    out, err = capfd.readouterr()
    assert says in err and "Enter again" not in err and "MARKER" not in out + err
    assert "ZIRO_LLM_PROVIDER" not in read_env_file() and default_store().get("DEEPSEEK_API_KEY") is None


@pytest.mark.parametrize("argv", [
    ["deepseek", KEY], [KEY], ["deepseek", f"--key={KEY}"], ["deepseek", "--key", KEY], ["deepseek", "--model"],
    ["deepseek", "--model", f"{KEY} x"], ["ollama", "--model", "x", "--address", f"http://me:{KEY}@127.0.0.1:11434"],
])
@pytest.mark.parametrize("main", [login_main, logout_main])
def test_key_as_argument_is_not_repeated(
    main: Callable[[list[str]], int], argv: list[str], monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    _stdin(monkeypatch)
    assert main(argv) == 2
    out, err = capfd.readouterr()
    assert err and "MARKER" not in out + err


def test_the_null_device_is_not_a_terminal(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str],
) -> None:
    """On Windows ``isatty`` is true for it: the hidden prompt would wait for a key that never comes."""
    with open(os.devnull, encoding="utf-8") as null:
        monkeypatch.setattr(sys, "stdin", null)
        assert login_main([]) == 2 and login_main(["deepseek"]) == 1 and logout_main([]) == 2
    assert "does not look like a key" in capfd.readouterr().err


def test_use_exported_does_not_copy_the_key(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", KEY)
    _stdin(monkeypatch)
    assert login_main(["deepseek", "--use-exported"]) == 0
    assert default_store().get("DEEPSEEK_API_KEY") is None and "deepseek" in load_custom_providers()
    _stdin(monkeypatch, NEW)
    assert login_main(["deepseek"]) == 0  # now a saved login wins over the exported key
    _stdin(monkeypatch)
    assert login_main(["deepseek", "--use-exported"]) == 1
    assert ("To use the exported key, run `ziro logout deepseek`, then `ziro login deepseek --use-exported`."
            in capfd.readouterr().err)
    assert logout_main(["deepseek"]) == 0
    assert not provider_ready("deepseek")
    assert login_main(["deepseek", "--use-exported"]) == 0
    assert provider_ready("deepseek") and default_store().get("DEEPSEEK_API_KEY") is None
    assert registry.get_provider("deepseek").connection.resolve().api_key == KEY


def test_logout_codes(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    _stdin(monkeypatch)
    assert logout_main(["deepseek"]) == 1 and "DeepSeek is not connected." in capfd.readouterr().err
    assert logout_main([]) == 2
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    assert logout_main(["openrouter"]) == 1
    assert "Ziro does not remove it." in capfd.readouterr().err and os.environ["OPENROUTER_API_KEY"] == KEY


def test_login_in_another_home(tmp_path: Path, server: Server) -> None:
    """The real command, with ``--home``: only that home is written. Ollama, so no credential store is used."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Ollama(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            self.rfile.read(int(self.headers.get("content-length") or 0))
            answer = server(httpx.Request(self.command, f"http://x{self.path}", json={"model": "qwen3:latest"}))
            self.send_response(answer.status_code)
            self.end_headers()
            self.wfile.write(answer.content)

        do_GET = do_POST = _answer

        def log_message(self, *args: object) -> None:
            pass

    web = HTTPServer(("127.0.0.1", 0), Ollama)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    one, other = tmp_path / "one", tmp_path / "other"
    one.mkdir()
    (one / ".env").write_text("OPENROUTER_MODEL=mine\n", encoding="utf-8")
    try:
        done = subprocess.run(
            [sys.executable, "-c", "from ziro_cli.homes import main; main()", "--home", str(other), "login", "ollama",
             "--address", f"http://127.0.0.1:{web.server_port}", "--model", "qwen3"],
            env={**os.environ, "ZIRO_HOME": str(one)}, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", timeout=90, cwd=tmp_path)
    finally:
        web.shutdown()
        web.server_close()
    assert done.returncode == 0, done.stderr
    assert [p.name for p in one.iterdir()] == [".env"]
    assert (one / ".env").read_text(encoding="utf-8") == "OPENROUTER_MODEL=mine\n"
    assert "ollama" in json.loads((other / "custom_providers.json").read_text(encoding="utf-8"))
    assert "ZIRO_LLM_PROVIDER" in (other / ".env").read_text(encoding="utf-8")


# -- the steps --------------------------------------------------------------------------------------


def test_ollama_model_prompt_accepts_untagged_latest(server: Server) -> None:
    assert Talk("", "qwen3", "").login("ollama") == ("ollama", "qwen3:latest")


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_ollama_window_command(platform: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    note = login.ollama_window_note(4096)
    if platform == "win32":
        assert "PowerShell" in note and "`$env:OLLAMA_CONTEXT_LENGTH=64000; ollama serve`" in note
    else:
        assert "Or start Ollama with `OLLAMA_CONTEXT_LENGTH=64000 ollama serve`." in note


def test_ollama_login(server: Server) -> None:
    server.loaded = False
    talk = Talk("nonsense", "http://192.168.1.5:11434/v1", "1")
    assert talk.login("ollama") == ("ollama", "qwen3:latest")
    entry = load_custom_providers()["ollama"]
    assert entry["base_url"] == "http://192.168.1.5:11434/v1" and entry["context_length"] == 4096
    assert entry["models"] == ["qwen3:latest"]
    assert "Type an address like" in talk.text and "without encryption" in talk.text
    assert "Loading qwen3:latest in Ollama..." in talk.text
    assert ("Ollama gives this model 4096 tokens. Ziro needs about 64000 to work well. In the Ollama app, raise the "
            "context length in Settings.") in talk.text
    assert " 1. qwen3:latest\n" in talk.text and " 2. plain:1b  (no tools)" in talk.text

    server.window = 128_000
    again = Talk("1", "plain")  # Use it: the saved address, no question about it; letters narrow the list
    again.answers.append("1")
    assert again.login("ollama") == ("ollama", "plain:1b")
    assert "Ollama address" not in again.text and "tokens" not in again.text
    assert load_custom_providers()["ollama"]["context_length"] == 128_000


def test_list_prints_groups_and_marks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    Talk(KEY, "").login("deepseek")
    talk = Talk("b")
    with pytest.raises(Back):
        talk.login(active=("deepseek", MODEL))
    assert talk.lines[:-1] == [
        "Connected",
        "   1. OpenRouter     ✓ using OPENROUTER_API_KEY · default",
        "   2. DeepSeek       ✓ signed in · this chat",
        "Popular",
        "   3. Anthropic      Claude models",
        "   4. OpenAI         GPT models",
        "   5. OpenCode Zen   many models, pay as you go",
        "   6. OpenCode Go    many models, monthly plan",
        "On this computer",
        "   7. Ollama         models on your own computer",
        "Other",
        "   8. Something else any OpenAI or Anthropic style address",
    ]


def test_key_step_says_what_is_wrong_and_saves_unchecked_on_repeat(server: Server) -> None:
    server.down = True
    talk = Talk(KEY, "", "")
    assert talk.login("deepseek") == ("deepseek", MODEL)  # Enter keeps the suggested model
    assert "Enter again saves the key without a check." in talk.text
    assert default_store().get("DEEPSEEK_API_KEY") == KEY
    assert "https://platform.deepseek.com/api_keys" in talk.text and "MARKER" not in talk.text
    assert talk.hidden == [True, True, False]


def test_a_refused_key_is_never_saved_by_enter(server: Server) -> None:
    server.status = 401
    talk = Talk(KEY, "", "b")
    with pytest.raises(Back):
        talk.login("deepseek")
    assert default_store().get("DEEPSEEK_API_KEY") is None and "deepseek" not in load_custom_providers()


def test_exported_and_saved_keys_are_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", KEY)
    talk = Talk("", "")
    assert talk.login("deepseek") == ("deepseek", MODEL)
    assert "Enter = use the exported DEEPSEEK_API_KEY" in talk.text
    assert default_store().get("DEEPSEEK_API_KEY") is None

    Talk(NEW).login("opencode-zen")
    go = Talk("", "glm-5")
    go.answers.append("y")
    assert go.login("opencode-go") == ("opencode-go", "glm-5")
    assert "Enter = use the saved OPENCODE_API_KEY" in go.text
    assert "The key must come from a workspace with OpenCode Go. The check cannot tell." in go.text


def test_connected_menu(monkeypatch: pytest.MonkeyPatch) -> None:
    Talk(KEY).login("deepseek")
    use = Talk("", "2")
    assert use.login("deepseek") == ("deepseek", "deepseek-v4-pro")
    assert "3. Sign out" in use.text and True not in use.hidden
    login.mark_refused("deepseek")
    new = Talk("", NEW, "")  # "sign in again": Enter goes to the new key
    new.login("deepseek")
    assert default_store().get("DEEPSEEK_API_KEY") == NEW
    out = Talk("3", "y")
    assert out.login("deepseek", active=("deepseek", MODEL)) is None
    assert "This chat waits." in out.text and "deepseek" not in load_custom_providers()

    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    native = Talk("b")
    with pytest.raises(Back):
        native.login("openrouter")
    assert "2. Sign in with a key" in native.text and "Sign out" not in native.text


def test_logout_asks_and_names_the_shared_key() -> None:
    Talk(KEY).login("opencode-zen")
    Talk("").login("opencode-go")
    no = Talk("")
    assert no.logout("opencode-go") is False and default_store().get("OPENCODE_API_KEY") == KEY
    assert "OpenCode Zen and OpenCode Go share this key. Both will be signed out." in no.text
    yes = Talk("1", "y")
    assert yes.logout() is True and default_store().get("OPENCODE_API_KEY") is None
    assert not load_custom_providers()
    nothing = Talk()
    assert nothing.logout() is False and nothing.text == "No provider is connected."


def test_something_else_and_its_key_after_sign_out() -> None:
    talk = Talk("8", "openai", "acme", "https://api.acme.example/v1", KEY, "", "acme-lg,acme-sm", "")
    assert talk.login() == ("acme", "acme-lg")
    assert Talk("y").logout("acme") is True
    assert "acme" in load_custom_providers() and default_store().get("ACME_API_KEY") is None
    again = Talk(NEW, "acme-sm")
    assert again.login("acme") == ("acme", "acme-sm")
    assert default_store().get("ACME_API_KEY") == NEW and "MARKER" not in talk.text + again.text


def test_an_own_entry_with_a_catalog_name_is_not_the_catalog_provider() -> None:
    save_custom_provider("deepseek", style="openai", base_url="https://mine.example/v1", headers={}, models=["m"])
    talk = Talk(KEY, "")
    assert talk.login("deepseek") == ("deepseek", "m")
    assert load_custom_providers()["deepseek"]["base_url"] == "https://mine.example/v1"


def test_wrong_names_raise_a_usage_error() -> None:
    for call in (Talk().login, Talk().logout):
        with pytest.raises(UsageError) as info:
            call(KEY)
        assert KEY not in str(info.value) and "deepseek" in str(info.value)
    assert issubclass(UsageError, SignInError)


# -- the REPL ---------------------------------------------------------------------------------------


async def _repl(monkeypatch: pytest.MonkeyPatch, lines: list[str | Callable[[], object]]) -> None:
    """The real REPL on its real reader. The user types a line when a question or the chat waits for one."""
    from ziro_cli import main, repl_input

    agent = Path(os.environ["ZIRO_HOME"]) / "agents" / "plain"
    agent.mkdir(parents=True, exist_ok=True)
    (agent / "settings.yaml").write_text(
        "meta: {enabled: true}\nguardrails: {enable_input_guard: false, enable_output_guard: false}\n"
        "memory: {enabled: false}\ntools: {core_tools: [search_tools]}\n", encoding="utf-8")
    script, idle = iter(lines), threading.Event()
    wait = main._next_queue_item

    async def waiting(*args: object, **kwargs: object) -> object:
        idle.set()
        return await wait(*args, **kwargs)  # type: ignore[arg-type]

    def read(self: repl_input.ReplInput, prompt: str, *, secret: bool, armed: bool) -> str:
        while (request := self._current()) is None and not idle.is_set():
            time.sleep(0.002)
        if request is not None and request.secret and not secret:
            return ""  # the visible read that was in flight is ended first
        for line in script:
            if callable(line):
                line()
                continue
            if request is None:
                idle.clear()
            return line
        raise EOFError

    def no_getpass(*_: object) -> str:
        raise AssertionError("getpass races the REPL's reader")

    monkeypatch.setattr(main, "_next_queue_item", waiting)
    monkeypatch.setattr(main, "_route_autoupdate_logging", lambda: None)
    monkeypatch.setattr(repl_input.ReplInput, "_read", read)
    monkeypatch.setattr("getpass.getpass", no_getpass)
    monkeypatch.setattr("ziro.core.embeddings.EmbeddingsProvider.start_warming", lambda *a, **k: None)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    try:
        await asyncio.wait_for(main.chat("u", agent="plain"), timeout=60)
    finally:
        idle.set()  # the reader thread is a daemon: without this it polls on into later tests


async def test_repl_login_switches_the_chat_and_the_default(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Sign in, send, sign out, wait, sign in again: the same chat goes on with its model and history."""
    counts: list[int] = []

    def count() -> None:
        counts.append(len(server.chat_keys()))

    await _repl(monkeypatch, [
        "/login deepseek", KEY, "deepseek-v4-pro", "first", "/logout deepseek", "y", count, "second", count,
        "/connect deepseek", NEW, "", "third", "/quit"])
    text = " ".join(capsys.readouterr().out.split())
    assert "This chat and new chats use DeepSeek with deepseek-v4-pro." in text
    assert "This chat uses DeepSeek, which is not connected." in text
    assert counts[0] >= 1 and counts[0] == counts[1]
    assert server.chat_keys()[0] == KEY and server.chat_keys()[-1] == NEW
    last = json.loads([r for r in server.seen if r.url.path.endswith("/messages")][-1].content)
    assert last["model"] == "deepseek-v4-pro"
    env = read_env_file()
    assert (env["ZIRO_LLM_PROVIDER"], env["DEEPSEEK_MODEL"]) == ("deepseek", "deepseek-v4-pro")
    stored = [(row.get("provider"), row.get("model")) for row in threads_index.load_index().values()]
    assert stored == [("deepseek", "deepseek-v4-pro")]
    assert "MARKER" not in text
    bodies = b"".join(r.content for r in server.seen)
    assert b"MARKER" not in bodies  # a typed key is never a chat line


async def test_repl_login_uses_the_one_reader(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """``_repl`` fails on any getpass. The settings list asks on the same reader, and a key typed after
    the provider is refused without repeating it."""
    await _repl(monkeypatch, [
        "/settings", "1", "4", KEY, "", "/settings", "4", "on", f"/login deepseek {KEY}", "/login", "b", "/quit"])
    text = capsys.readouterr().out
    assert default_store().get("DEEPSEEK_API_KEY") == KEY
    assert "usage: /login [provider]" in text and "Stopped." in text and "MARKER" not in text


async def test_a_login_without_a_pick_does_not_move_the_chat(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """With no default set, a new login can change which provider new chats use. This chat stays."""
    assert await asyncio.to_thread(Talk(KEY).login, "deepseek") is None
    await _repl(monkeypatch, ["first", "/login anthropic", NEW, "b", "second", "/quit"])
    hosts = {r.url.host for r in server.seen if r.url.path.endswith("/messages")}
    assert hosts == {"api.deepseek.com"} and set(server.chat_keys()) == {KEY}
    assert default_store().get("ANTHROPIC_API_KEY") == NEW and "MARKER" not in capsys.readouterr().out


async def test_refused_switch_keeps_the_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from ziro.hooks.model_switch import ModelSwitchRefused
    from ziro_cli.commands.session import ChatSession

    async def refuse(*_: object, **__: object) -> None:
        raise ModelSwitchRefused("not today")

    monkeypatch.setattr(ChatSession, "rebuild_for_model", refuse)
    await _repl(monkeypatch, ["/login deepseek", KEY, "1", "/quit"])
    assert "Model switch refused: not today" in capsys.readouterr().out
    assert default_store().get("DEEPSEEK_API_KEY") == KEY
    assert "ZIRO_LLM_PROVIDER" not in read_env_file()


def test_first_run_setup_in_the_repl(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """P7: leaving after the key keeps the login, and sets no default pair."""
    from ziro_cli.onboarding import prompts
    from ziro_cli.onboarding.flow import FlowState

    shown = iter(["1", "b"])
    monkeypatch.setattr("builtins.input", lambda _="": next(shown))
    monkeypatch.setattr("getpass.getpass", lambda _="": KEY)
    monkeypatch.setattr("ziro_cli.cli.login.at_terminal", lambda: True)
    state = FlowState(user_flag=None, agent_flag=None, thread_flag=None, setup_forced=True)
    assert prompts._wizard_console(state) is False
    assert state.key_present and not state.setup_forced
    assert default_store().get("OPENROUTER_API_KEY") == KEY
    assert not {"ZIRO_LLM_PROVIDER", "OPENROUTER_MODEL"} & read_env_file(user_env_path()).keys()
    assert "MARKER" not in capsys.readouterr().out


def test_a_model_cannot_call_login() -> None:
    """No tool signs in or out, and the commands are for a person at a prompt."""
    from ziro.tools.bootstrap import build_local_registry
    from ziro_cli.commands.builtins import is_safe_while_busy, register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    names = [tool.qualified_name for tool in build_local_registry(InMemoryStore()).all_descriptors()]
    assert names and not [n for n in names if any(w in n for w in ("login", "logout", "sign_in", "sign_out"))]
    commands = CommandRegistry()
    register_builtins(commands)
    for name in ("login", "connect", "logout"):
        command = commands.get(name)
        assert command is not None and command.interactive_only and command.category == "config"
        assert is_safe_while_busy(f"/{name}")


def test_the_saved_key_is_checked_not_the_exported_one(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    default_store().set("DEEPSEEK_API_KEY", KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", NEW)
    talk = Talk("", MODEL)
    assert talk.login("deepseek") == ("deepseek", MODEL)
    assert "Enter = use the saved DEEPSEEK_API_KEY" in talk.text
    sent = [r.headers.get("authorization") or r.headers.get("x-api-key") or "" for r in server.seen]
    assert sent and all(KEY in value and NEW not in value for value in sent)
