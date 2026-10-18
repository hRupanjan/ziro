import json
import types

from langchain_core.messages import HumanMessage
from rich.console import Console


def _messages():
    return [HumanMessage("hello"), HumanMessage("<ziro-context>\nSECRET-CTX\n</ziro-context>",
            additional_kwargs={"ziro_context": "full"})]


def test_repl_save_skips_context_message(tmp_path):
    from ziro_cli.commands.builtins import _save

    target = tmp_path / "transcript.json"
    session = types.SimpleNamespace(
        thread_id="t1", graph=types.SimpleNamespace(get_state=lambda config: types.SimpleNamespace(values={"messages": _messages()})),
        config={},
    )
    _save(session, str(target), Console(record=True))
    rows = json.loads(target.read_text())
    assert [row["content"] for row in rows] == ["hello"]


async def test_tui_save_skips_context_message(tmp_path, monkeypatch):
    import ziro_cli.tui.app as app_mod

    class Log:
        def write(self, *args):
            pass

    tui = object.__new__(app_mod.ZiroTUI)
    async def messages():
        return _messages()
    tui.runner = types.SimpleNamespace(thread_id="t1", get_state_messages=messages)
    async def submit(coro):
        return await coro
    tui._submit = submit
    tui.query_one = lambda widget: Log()
    target = tmp_path / "transcript.json"
    await tui._save_transcript(str(target))
    rows = json.loads(target.read_text())
    assert [row["content"] for row in rows] == ["hello"]
