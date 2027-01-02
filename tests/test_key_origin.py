"""F61: where a provider key comes from, and that a login stored in the home wins over an exported key."""
from __future__ import annotations

import base64
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from ziro.secrets import EnvSecretStore, get_secret
from ziro.state import env_store
from ziro.state.env_store import env_origin, home_env_value, load_env_layers, read_env_file, user_env_path, write_env_file
from ziro_cli import secrets_store as cs
from ziro_cli.secrets_store import Credential, credential_source, default_store

NAME = "OPENROUTER_API_KEY"


class DictSource:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def names(self) -> list[str]:
        return sorted(self.values)


@pytest.fixture(autouse=True)
def _clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # no repo .env up the tree
    for name in (NAME, "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(name, "")  # so what load_env_layers adds is undone after the test
        monkeypatch.delenv(name)


def _home_env(text: str) -> None:
    path = user_env_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _project_env(text: str) -> None:
    Path(".env").write_text(text, encoding="utf-8")  # a source checkout: the nearest .env up from the cwd


def _vault(monkeypatch: pytest.MonkeyPatch, values: dict[str, str], sources: str) -> None:
    monkeypatch.setenv(cs.STORES_ENV, sources)
    cs._SOURCES[("vault", default_store().home)] = DictSource(values)


def test_order_for_provider_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(NAME, "made-up-exported")
    assert get_secret(NAME) == "made-up-exported"
    _home_env(f"{NAME}=made-up-home\n")
    assert get_secret(NAME) == "made-up-home"
    default_store().set(NAME, "made-up-stored")
    assert get_secret(NAME) == "made-up-stored"
    assert os.environ[NAME] == "made-up-exported"  # a child process still gets the exported one


def test_sources_keep_their_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(NAME, "made-up-exported")
    default_store().set(NAME, "made-up-file")
    _vault(monkeypatch, {NAME: "made-up-vault"}, "vault,file")
    assert get_secret(NAME) == "made-up-vault"
    monkeypatch.setenv(cs.STORES_ENV, "file,vault")
    assert get_secret(NAME) == "made-up-file"


@pytest.mark.parametrize("name", ["LANGFUSE_SECRET_KEY", "GITHUB_TOKEN", "DEEPSEEK_API_KEY"])
def test_other_names_keep_the_environment_first(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    default_store().set(name, "made-up-stored")
    monkeypatch.setenv(name, "made-up-exported")
    assert get_secret(name) == "made-up-exported"
    monkeypatch.delenv(name)
    assert get_secret(name) == "made-up-stored"


def test_a_connected_providers_key_gets_the_new_order(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.llm.custom import save_custom_provider

    default_store().set("DEEPSEEK_API_KEY", "made-up-stored")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "made-up-exported")
    save_custom_provider("deepseek", style="anthropic", base_url="https://api.deepseek.com/anthropic",
                         headers={}, models=["m"], catalog="deepseek")
    assert get_secret("DEEPSEEK_API_KEY") == "made-up-stored"


def test_sdk_store_and_default_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    default_store().set(NAME, "made-up-stored")
    _home_env(f"{NAME}=made-up-home\n")
    sdk = EnvSecretStore()
    assert get_secret(NAME, sdk) == "" and get_secret(NAME, DictSource({})) == ""
    monkeypatch.setenv(NAME, "made-up-exported")
    assert get_secret(NAME, sdk) == "made-up-exported" and get_secret(NAME, DictSource({})) == ""
    assert get_secret(NAME, DictSource({NAME: "tenant"})) == "tenant"


def test_origin_of_each_layer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(NAME, "made-up-exported")
    _project_env(f"{NAME}=p\nANTHROPIC_API_KEY=made-up-project\n")
    _home_env(f"{NAME}=h\nANTHROPIC_API_KEY=h\nOPENAI_API_KEY=made-up-home\n")
    load_env_layers()
    assert [env_origin(n) for n in (NAME, "ANTHROPIC_API_KEY", "OPENAI_API_KEY")] == ["exported", "project", "home"]
    monkeypatch.delenv(NAME)
    assert env_origin(NAME) is None
    monkeypatch.setenv("OPENAI_API_KEY", "made-up-other")  # the record is only for the value that was loaded
    assert env_origin("OPENAI_API_KEY") == "exported"


def test_the_homes_env_found_from_inside_the_home_is_not_a_project(monkeypatch: pytest.MonkeyPatch) -> None:
    _home_env(f"{NAME}=made-up-home\n")
    monkeypatch.chdir(user_env_path().parent)
    load_env_layers()
    assert env_origin(NAME) == "home"


def test_loading_twice_keeps_the_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    _project_env("ANTHROPIC_API_KEY=made-up-project\n")
    _home_env("OPENAI_API_KEY=made-up-home\n")
    monkeypatch.setenv(NAME, "made-up-exported")
    for _ in range(3):
        load_env_layers()
    assert [env_origin(n) for n in (NAME, "ANTHROPIC_API_KEY", "OPENAI_API_KEY")] == ["exported", "project", "home"]


def test_inherited_home_value_is_not_exported(monkeypatch: pytest.MonkeyPatch) -> None:
    _home_env(f"{NAME}=made-up-home\n")
    monkeypatch.setenv(NAME, "made-up-home")  # a ziro started by ziro
    assert env_origin(NAME) == "home"
    load_env_layers()
    _home_env(f"{NAME}=made-up-newer\n")  # the key changes while the child still runs
    assert env_origin(NAME) == "home" and get_secret(NAME) == "made-up-newer"


def test_home_wins_over_a_trusted_project() -> None:
    _project_env(f"{NAME}=made-up-project\n")
    _home_env(f"{NAME}=made-up-home\n")
    load_env_layers()
    assert os.environ[NAME] == "made-up-project"
    assert get_secret(NAME) == "made-up-home" and credential_source(NAME) == Credential("home")


def test_credential_source_names_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    assert credential_source(NAME) is None
    _project_env(f"{NAME}=made-up-project\n")
    load_env_layers()
    assert credential_source(NAME) == Credential("project")
    monkeypatch.setenv(NAME, "made-up-exported")
    assert credential_source(NAME) == Credential("exported")
    default_store().set(NAME, "made-up-stored")
    assert credential_source(NAME) == Credential("stored", "file")
    _vault(monkeypatch, {NAME: "made-up-vault"}, "vault,file")
    assert credential_source(NAME) == Credential("stored", "vault")


def test_two_homes_at_the_same_time(tmp_path: Path) -> None:
    code = ("import sys; from ziro_cli.secrets_store import install; install();"
            "from ziro.secrets import get_secret; sys.stdin.readline(); print(get_secret('OPENROUTER_API_KEY'))")
    procs = []
    for home in ("work", "own"):
        env = {**os.environ, "ZIRO_HOME": str(tmp_path / home), NAME: "made-up-exported",
               "LOCALAPPDATA": str(tmp_path), cs.KEY_ENV: base64.urlsafe_b64encode(b"k" * 32).decode()}
        store = cs.EncryptedFileStore(tmp_path / home)
        store._key = b"k" * 32
        store.set(NAME, f"made-up-{home}")
        procs.append(subprocess.Popen([sys.executable, "-c", code], env=env, text=True,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE))
    assert [p.communicate("go\n", timeout=60)[0].strip() for p in procs] == ["made-up-work", "made-up-own"]


def test_write_env_file_leaves_the_environment_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("A_KEY", "env")
    assert write_env_file({"A_KEY": "file"}) == user_env_path()
    assert os.environ["A_KEY"] == "env" and read_env_file() == {"A_KEY": "file"}
    write_env_file({"A_KEY": ""})
    assert os.environ["A_KEY"] == "env" and read_env_file() == {}
    threads = [threading.Thread(target=lambda n=n: [write_env_file({f"{n}_{i}": "v"}) for i in range(10)])
               for n in ("X", "Y")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(read_env_file()) == 20  # no writer lost the other's names


def test_a_broken_line_prints_nothing_when_a_key_is_read(capfd: pytest.CaptureFixture[str]) -> None:
    _home_env(f"this is = = not ' valid\n'broken\n{NAME}=made-up-home\n")
    assert home_env_value(NAME) == "made-up-home"  # read on the graph thread: stderr would freeze the TUI
    assert capfd.readouterr() == ("", "")


def test_home_env_value_follows_the_file() -> None:
    assert home_env_value(NAME) == ""
    _home_env(f"{NAME}=one\n")
    assert home_env_value(NAME) == "one"
    _home_env(f"{NAME}=three\n")
    assert home_env_value(NAME) == "three"
    assert NAME not in os.environ
    assert env_store.home_env_value("") == ""


# -- the stored login cannot be read ------------------------------------------------------------------


def test_unreadable_store_falls_back_to_the_exported_key_and_says_so(
        monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    from loguru import logger

    default_store().set(NAME, "made-up-stored-1")
    monkeypatch.setenv(NAME, "made-up-exported-2")
    default_store().path.write_text("garbage")
    logged: list[str] = []
    logger.remove()
    sink = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        worker = threading.Thread(target=lambda: [get_secret(NAME) for _ in range(3)])
        worker.start()
        worker.join()
    finally:
        logger.remove(sink)
        assert sys.__stderr__ is not None
        logger.add(sys.__stderr__)  # never closed, unlike the stream pytest puts in sys.stderr
    text = (f"OpenRouter: ziro could not read the stored login from `file` ({default_store().path} is corrupt), "
            f"so it uses the exported `{NAME}`.")
    assert sum(text in line for line in logged) == 1 and "made-up" not in "".join(logged)
    assert capfd.readouterr() == ("", "")
    assert cs.take_fallback_notices() == [text] and cs.take_fallback_notices() == []
    default_store().path.unlink()
    default_store().set(NAME, "made-up-stored-1")
    assert get_secret(NAME) == "made-up-stored-1"
    default_store().path.write_text("garbage again")
    assert get_secret(NAME) == "made-up-exported-2" and cs.take_fallback_notices() == [text]  # a new failure


def test_a_project_key_used_because_the_store_is_unreadable_is_named() -> None:
    _project_env(f"{NAME}=made-up-project\n")
    load_env_layers()
    default_store().path.parent.mkdir(parents=True, exist_ok=True)
    default_store().path.write_text("garbage")
    assert get_secret(NAME) == "made-up-project"
    assert "so it uses `OPENROUTER_API_KEY` from the project's `.env`." in cs.take_fallback_notices()[0]


def test_no_fallback_notice_when_the_store_reads_fine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(NAME, "made-up-exported")
    assert get_secret(NAME) == "made-up-exported"
    assert cs.take_fallback_notices() == []


def test_passphrase_is_asked_once_and_never_from_another_thread_or_a_running_loop(
        monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.setenv(cs.KEY_SOURCE_ENV, "passphrase")
    monkeypatch.setattr(cs, "_passphrase", "made-up-phrase")
    default_store().set(NAME, "made-up-stored")
    cs._STORES.clear()  # a new process: the passphrase was not entered yet
    monkeypatch.setattr(cs, "_passphrase", "")
    monkeypatch.setenv(NAME, "made-up-exported")
    asked: list[str] = []

    def enter(prompt: str) -> str:
        asked.append(prompt)
        return ""

    monkeypatch.setattr("getpass.getpass", enter)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    got: list[str] = []
    worker = threading.Thread(target=lambda: got.append(get_secret(NAME)))
    worker.start()
    worker.join()

    async def inside() -> None:
        got.append(get_secret(NAME))

    asyncio.run(inside())
    assert got == ["made-up-exported"] * 2 and asked == []
    assert "passphrase" in cs.take_fallback_notices()[0]
    assert get_secret(NAME) == "made-up-exported" and get_secret(NAME) == "made-up-exported"
    assert len(asked) == 1  # Enter means no: not asked again on every key read
