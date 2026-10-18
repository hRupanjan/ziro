from rich.console import Console
from langchain_core.messages import AIMessage, HumanMessage


async def test_repl_resume_history_skips_context():
    from ziro_cli.commands.builtins import _print_resume_history
    class Session:
        thread_id = "t1"
        async def get_state_messages(self):
            return [HumanMessage("hi"), HumanMessage("<ziro-context>\nSECRET-CTX\n</ziro-context>",
                    additional_kwargs={"ziro_context": "full"}), AIMessage("hello")]
    console = Console(record=True, force_terminal=False)
    await _print_resume_history(Session(), console)
    output = console.export_text()
    assert "SECRET-CTX" not in output and "hello" in output
