"""Visualize the compiled LangGraph agent graph.

Usage:
    python show_graph.py                          # ASCII to stdout
    python show_graph.py --format mermaid         # Mermaid to stdout
    python show_graph.py --format mermaid -o g.md # Mermaid to file
    python show_graph.py --format png -o g.png    # PNG (requires graphviz system pkg)
"""

import argparse
import sys
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.graph.graph import build_graph
from ziro.core.config import get_llm


def main() -> None:
    from ziro_cli.secrets_store import install

    install()  # the CLI's store, so a key held in secrets.enc is found
    parser = argparse.ArgumentParser(description="Show agent graph topology")
    parser.add_argument(
        "--format", "-f",
        choices=["ascii", "mermaid", "png"],
        default="ascii",
        help="Output format (default: ascii)",
    )
    parser.add_argument(
        "--output", "-o",
        metavar="FILE",
        help="Write output to FILE instead of stdout",
    )
    args = parser.parse_args()

    print("Building graph...", file=sys.stderr)
    graph = build_graph(get_llm(), InMemoryStore(), MemorySaver())
    drawable = graph.get_graph(xray=True)
    print("Done.", file=sys.stderr)

    if args.format == "ascii":
        try:
            result = drawable.draw_ascii()
        except ImportError:
            sys.exit(
                "ASCII rendering needs grandalf. Run: uv sync --group dev"
            )
        _output(result, args.output)

    elif args.format == "mermaid":
        result = drawable.draw_mermaid()
        _output(result, args.output)

    elif args.format == "png":
        out = args.output or "graph.png"
        try:
            drawable.draw_png(out)
            print(f"PNG saved to {out}", file=sys.stderr)
        except Exception as exc:
            sys.exit(
                f"PNG failed: {exc}\n"
                "Tip: install the graphviz system package (e.g. winget install graphviz)"
            )


def _output(text: str, path: str | None) -> None:
    if path:
        Path(path).write_text(text, encoding="utf-8")
        print(f"Written to {path}", file=sys.stderr)
    else:
        print(text)


if __name__ == "__main__":
    main()
