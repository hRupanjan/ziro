"""Read-only render widgets for the DeepAgent TUI (F12).

None of these mutate ``AgentState`` — they only *paint* what the stream/result
already produced:

- :class:`TranscriptLog` — the scrollback (user lines + assistant markdown + a
  best-effort token stream).
- :class:`SidePane` — bound to ``AgentState.todos`` + ``AgentState.active_tools``.
- :class:`StatusFooter` — agent · thread · model · token usage.
"""

from __future__ import annotations

from typing import Any

from rich.markdown import Markdown
from textual.widgets import RichLog, Static


class TranscriptLog(RichLog):
    """Scrollback. Assistant turns render as markdown; streamed tokens accumulate
    into an in-progress buffer that is flushed on turn end (or explicitly)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("markup", True)
        kwargs.setdefault("wrap", True)
        super().__init__(*args, **kwargs)
        self._stream_buffer: str = ""

    def add_user(self, text: str) -> None:
        self.write(f"[bold green]You:[/bold green] {text}")

    def add_agent(self, text: str) -> None:
        # A turn ended: drop any half-streamed buffer and render the final reply.
        self._stream_buffer = ""
        self.write("[bold cyan]Agent:[/bold cyan]")
        self.write(Markdown(text))

    def stream_token(self, chunk: Any) -> None:
        """Append a streamed token delta to the in-progress assistant line.

        ``chunk`` is the ``("messages", (msg, metadata))`` payload value — i.e. a
        ``(message, metadata)`` tuple — or a bare message/str. We extract text
        defensively and accumulate; the final ``add_agent`` paints the clean reply.
        """
        text = self._extract_chunk_text(chunk)
        if not text:
            return
        self._stream_buffer += text

    @staticmethod
    def _extract_chunk_text(chunk: Any) -> str:
        msg: Any = chunk
        # astream "messages" mode yields (message, metadata) tuples.
        if isinstance(chunk, tuple) and chunk:
            msg = chunk[0]
        content = getattr(msg, "content", msg)
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and isinstance(block.get("text"), str):
                    parts.append(block["text"])
            return "".join(parts)
        return ""


class SidePane(Static):
    """Bound to ``AgentState.todos`` + ``AgentState.active_tools`` (read-only)."""

    #: Last text passed to ``update`` — exposed for tests/inspection.
    last_text: str = ""

    def update_state(self, todos: list, active_tools: list[str]) -> None:
        lines: list[str] = ["[b]Todos[/b]"]
        if todos:
            for t in todos:
                status = t.get("status") if isinstance(t, dict) else None
                mark = {"completed": "x", "in_progress": "~"}.get(status or "", " ")
                content = t.get("content", "") if isinstance(t, dict) else str(t)
                lines.append(f"  [{mark}] {content}")
        else:
            lines.append("  [dim](none)[/dim]")
        lines += ["", "[b]Active tools[/b]"]
        if active_tools:
            lines += [f"  - {n}" for n in active_tools]
        else:
            lines.append("  [dim](none)[/dim]")
        text = "\n".join(lines)
        self.last_text = text
        self.update(text)


class StatusFooter(Static):
    """``agent · thread · model · tokens``. Usage read from stream ``values`` if
    present; otherwise the static session line is shown."""

    #: Last text passed to ``update`` — exposed for tests/inspection.
    last_text: str = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._session_line: str = ""

    def _set(self, text: str) -> None:
        self.last_text = text
        self.update(text)

    def set_session(self, *, agent: str, thread: str, model: str) -> None:
        self._session_line = f"agent: {agent}  |  thread: {thread}  |  model: {model}"
        self._set(self._session_line)

    def update_usage(self, values: dict) -> None:
        usage = self._read_usage(values)
        if usage is None:
            # Nothing to add — keep the static session line.
            self._set(self._session_line)
            return
        self._set(f"{self._session_line}  |  tokens: {usage}")

    @staticmethod
    def _read_usage(values: dict) -> Any:
        if not isinstance(values, dict):
            return None
        # Tolerate a few shapes the graph/stream metadata may carry.
        for key in ("usage", "token_usage", "usage_metadata"):
            u = values.get(key)
            if isinstance(u, dict):
                total = u.get("total_tokens") or u.get("total")
                if total is not None:
                    return total
                return ", ".join(f"{k}={v}" for k, v in u.items())
            if isinstance(u, int):
                return u
        total = values.get("total_tokens")
        if total is not None:
            return total
        return None
