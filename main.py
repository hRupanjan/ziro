import argparse
import uuid

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from rich.console import Console
from rich.markdown import Markdown

from agent.graph import build_graph
from config import get_langfuse_handler, get_llm
from memory.checkpointer import get_checkpointer
from memory.store import get_store


def chat(user_id: str, thread_id: str | None = None) -> None:
    thread_id = thread_id or f"{user_id}_{uuid.uuid4().hex[:8]}"
    langfuse_handler = get_langfuse_handler()
    console = Console()

    config: RunnableConfig = {
        "configurable": {
            "thread_id": thread_id,
            "user_id": user_id,
        },
    }
    if langfuse_handler:
        config["callbacks"] = [langfuse_handler]
        config["metadata"] = {
            "langfuse_user_id": user_id,
            "langfuse_session_id": thread_id,
        }

    llm = get_llm()

    with get_store() as store, get_checkpointer() as checkpointer:
        graph = build_graph(llm, store, checkpointer)

        print(f"DeepAgent | user={user_id} | session={thread_id}")
        print(f"Resume:  python main.py --user {user_id} --thread {thread_id}")
        print("Type 'exit' to quit.\n")


        while True:
            try:
                user_input = console.input("[bold green]You:[/bold green] ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye.")
                break

            if not user_input:
                continue
            if user_input.lower() in ("exit", "quit"):
                print("Goodbye.")
                break

            result = graph.invoke(
                {"messages": [HumanMessage(content=user_input)]},
                config=config,
            )
            last_message = result["messages"][-1]
            console.print("\n[bold cyan]Agent:[/bold cyan]")
            console.print(Markdown(last_message.content))
            console.print()


def main() -> None:
    parser = argparse.ArgumentParser(description="DeepAgent — LangGraph conversational agent")
    parser.add_argument("--user", required=True, help="User ID (scopes long-term memory)")
    parser.add_argument("--thread", default=None, help="Thread ID to resume a previous session")
    args = parser.parse_args()
    chat(user_id=args.user, thread_id=args.thread)


if __name__ == "__main__":
    main()
