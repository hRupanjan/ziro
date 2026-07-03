"""Tests for the ask_user_question clarifying-question tool (app/clarify/)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.clarify.models import ClarifyConfig, Question, QuestionOption


def test_clarify_config_defaults():
    cfg = ClarifyConfig()
    assert cfg.enabled is True
    assert cfg.non_interactive_default == "first_option"
    assert cfg.max_questions == 4
    assert cfg.max_options == 4


def test_clarify_config_override():
    cfg = ClarifyConfig(enabled=False, max_questions=2, max_options=3)
    assert cfg.enabled is False
    assert cfg.max_questions == 2
    assert cfg.max_options == 3


def test_question_option_defaults_to_empty_description():
    opt = QuestionOption(label="OAuth")
    assert opt.label == "OAuth"
    assert opt.description == ""


def test_question_requires_two_to_four_options():
    with pytest.raises(ValidationError):
        Question(header="Auth", question="Which auth method?", options=[QuestionOption(label="OAuth")])
    with pytest.raises(ValidationError):
        Question(
            header="Auth",
            question="Which auth method?",
            options=[QuestionOption(label=f"opt{i}") for i in range(5)],
        )


def test_question_multi_select_defaults_false():
    q = Question(
        header="Deploy targets",
        question="Which environments?",
        options=[QuestionOption(label="staging"), QuestionOption(label="prod")],
    )
    assert q.multi_select is False
