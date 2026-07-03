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


import os
import tempfile


def test_load_clarify_config_missing_file_yields_defaults():
    from app.core.config import load_clarify_config

    cfg = load_clarify_config("definitely_missing_clarify_policy.yaml")
    assert isinstance(cfg, ClarifyConfig)
    assert cfg.enabled is True


def test_load_clarify_config_reads_file():
    from app.core.config import load_clarify_config

    with tempfile.NamedTemporaryFile(
        "w", suffix=".yaml", delete=False, encoding="utf-8"
    ) as f:
        f.write("enabled: false\nmax_questions: 2\n")
        path = f.name
    try:
        cfg = load_clarify_config(path)
        assert cfg.enabled is False
        assert cfg.max_questions == 2
    finally:
        os.unlink(path)


def test_profile_load_clarify_config():
    from app.core.agent_profiles import get_agent_profile

    profile = get_agent_profile("researcher")
    cfg = profile.load_clarify_config()
    assert isinstance(cfg, ClarifyConfig)
