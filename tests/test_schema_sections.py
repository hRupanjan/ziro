"""section_model: one lazily imported model per settings.yaml section."""
from __future__ import annotations

import typing

import pytest

from ziro.core.settings_io import SECTION_MAP
from ziro.schemas.sections import section_model
from ziro.schemas.settings import AgentSettings


@pytest.mark.parametrize("section", sorted(SECTION_MAP.values()))
def test_matches_agent_settings(section: str) -> None:
    annotation = AgentSettings.model_fields[section].annotation
    expected = next(a for a in typing.get_args(annotation) if a is not type(None))
    assert section_model(section) is expected


def test_unknown_section() -> None:
    with pytest.raises(KeyError):
        section_model("nope")
