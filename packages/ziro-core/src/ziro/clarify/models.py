"""Ask-user-question models — mirrors ziro/webfetch/models.py / ziro/handoff/models.py.

Loaded by ``load_clarify_config()`` (per-file root fallback via ``AgentProfile``).
A missing ``clarify_policy.yaml`` yields these defaults (feature on).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class QuestionOption(BaseModel):
    label: str
    description: str = ""


class Question(BaseModel):
    header: str  # short chip label shown in the UI, e.g. "Auth method"
    question: str
    options: list[QuestionOption] = Field(min_length=2, max_length=4)
    multi_select: bool = False


class ClarifyConfig(BaseModel):
    enabled: bool = True  # master flag — off → ask_user_question tool not registered
    non_interactive_default: Literal["first_option"] = "first_option"
    max_questions: int = 4  # may only tighten below the schema ceiling (4), never widen it
    max_options: int = 4
