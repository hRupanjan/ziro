"""The ``ask_user_question`` core tool — LLM-initiated clarifying questions.

Registered like ``request_handoff`` (``ziro/tools/bootstrap.py``) under the
``clarify`` namespace. It raises the shared F02 HITL interrupt
(``kind="ask_user_question"``) and, on resume, formats the human's structured
answers as a plain-text summary so the ``DynamicToolNode`` wraps it as the
``ToolMessage`` — the next agent turn already has the answers in history.

Headless drivers (chat_once / queue worker, no human present) resolve to the
``__best_effort__`` sentinel; this tool then auto-picks each question's first
option rather than blocking automation.
"""

from __future__ import annotations

from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg
from langchain_core.tools import tool

from ziro.clarify.models import ClarifyConfig, Question


def _format_answer(value: list[str] | str | None) -> str:
    if value is None:
        return "(no answer)"
    if isinstance(value, list):
        return ", ".join(value)
    return value


def make_clarify_tools(cfg: ClarifyConfig | None = None) -> list:
    """Build the ``ask_user_question`` core tool bound to ``cfg``."""
    ccfg = cfg or ClarifyConfig()

    @tool
    def ask_user_question(questions: list[Question], config: Annotated[RunnableConfig, InjectedToolArg]) -> str:
        """Ask the user 1-4 clarifying questions with 2-4 options each when a
        task is ambiguous or underspecified. Use this before proceeding on
        unclear requirements — not for things you can infer from context.
        Each question may allow selecting multiple options (multi_select).
        A stricter per-agent policy may further limit these ranges; if your
        call is rejected, retry with fewer questions or options."""
        effective_max_questions = min(ccfg.max_questions, 4)
        if not (1 <= len(questions) <= effective_max_questions):
            return (
                f"Invalid ask_user_question call: expected 1-{effective_max_questions} "
                f"questions, got {len(questions)}. Retry with a valid number of questions."
            )
        for q in questions:
            if not (2 <= len(q.options) <= ccfg.max_options):
                return (
                    f"Invalid ask_user_question call: question '{q.header}' must have "
                    f"2-{ccfg.max_options} options, got {len(q.options)}. Retry with a "
                    "valid number of options."
                )

        # Imported lazily so a stubbed ``ziro.graph.interrupts.interrupt`` (tests /
        # monkeypatch) and the F02 contract stay the single source of truth.
        from ziro.graph.interrupts import request_ask_user_question as raise_ask

        resp = raise_ask([q.model_dump() for q in questions], config)
        action = (resp.action or "").strip()

        if not action or action == "__best_effort__":
            lines = [f"- {q.header}: {q.options[0].label}" for q in questions]
            return "No human responded, proceeding with recommended defaults:\n" + "\n".join(lines)

        answers = resp.payload.get("answers", {})
        lines = [f"- {q.header}: {_format_answer(answers.get(q.header))}" for q in questions]
        return "\n".join(lines)

    return [ask_user_question]
