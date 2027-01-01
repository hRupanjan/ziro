from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from langchain_core.messages import HumanMessage

from ziro.graph.state import CONTEXT_TAG

SECTION_TITLES: dict[str, str] = {
    "agents_md": "Project instructions (AGENTS.md)",
    "mode": "Mode",
    "skills": "Skills",
    "memory": "Memory",
    "todos": "Current task plan",
    "hooks": "Hook context",
    "monitors": "Plugin monitors",
    "env": "Environment",
}


def escape_context(text: str) -> str:
    return re.sub(r"<(/?ziro-context)", r"&lt;\1", text, flags=re.IGNORECASE)


# Every control character (C0, DEL, C1) and every break str.splitlines() honours: a raw one would
# forge an extra ``<env>`` line or reach the model as an invisible byte.
_CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def escape_env(text: str) -> str:
    text = _CONTROLS.sub(lambda m: m.group().encode("unicode_escape").decode(), text)
    return re.sub(r"<(/?env\b)", r"&lt;\1", escape_context(text), flags=re.IGNORECASE)


# measured on Langfuse test-181 ("hi" in the ziro repo, 60 replays each): 17/60 replies recited the project, 7/60 with this
SECTION_LEADS: dict[str, str] = {
    "agents_md": "Rules for working in this project. Apply them when a task touches it; they are not a topic to bring up.",
}


def _title(key: str) -> str:
    return escape_context(SECTION_TITLES.get(key, key))


def _body(key: str, text: str) -> str:
    lead = SECTION_LEADS.get(key)
    return f"{lead}\n{escape_context(text)}" if lead else escape_context(text)


def render_full(sections: Sequence[tuple[str, str]], summary: str) -> str:
    blocks = []
    if summary:
        blocks.append("## Summary of earlier conversation\n" + escape_context(summary))
    blocks.extend(f"## {_title(key)}\n{_body(key, text)}" for key, text in sections)
    return "\n\n".join(blocks)


def render_changes(changes: Sequence[tuple[str, str | None]]) -> str:
    return "\n\n".join(
        f"## {_title(key)} (removed)" if text is None else f"## {_title(key)} (changed)\n{_body(key, text)}"
        for key, text in changes
    )


def context_message(body: str, kind: Literal["full", "changes"]) -> HumanMessage:
    return HumanMessage(
        content=f"<ziro-context>\n{body}\n</ziro-context>",
        additional_kwargs={CONTEXT_TAG: kind},
    )
