"""Tests for the LLMAdapter interface and its OpenrouterAdapter implementation.

Split across this plan's tasks: this file starts with the ABC contract (Task 1)
and grows OpenrouterAdapter-specific tests (Task 3).
"""

from __future__ import annotations

import pytest


def test_llm_adapter_cannot_be_instantiated_directly():
    from app.llm.adapter import LLMAdapter

    with pytest.raises(TypeError):
        LLMAdapter()  # type: ignore[abstract]


def test_llm_adapter_declares_expected_abstract_surface():
    from app.llm.adapter import LLMAdapter

    expected = {
        "invoke", "ainvoke", "stream", "astream", "bind_tools",
        "model", "context_window", "max_output_tokens", "supports", "build",
    }
    assert expected <= LLMAdapter.__abstractmethods__
