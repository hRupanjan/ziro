import pytest

from ziro.config_doctor import effects as E
from ziro.memory.models import MemoryConfig


def test_new_field_defaults():
    config = MemoryConfig()
    assert (
        config.extract,
        config.extract_every_k,
        config.extract_model,
        config.scopes,
        config.write_scopes,
        config.max_body_chars,
    ) == (False, 3, None, None, None, 4000)
    assert (config.top_n, config.reflect_every_k, config.reflect_record_threshold, config.max_index_tokens) == (
        12,
        6,
        20,
        2000,
    )


def test_extract_model_is_one_pair():
    from ziro.memory.models import ModelRef

    config = MemoryConfig(extract_model={"provider": "anthropic", "model": "claude-x"})
    assert config.extract_model == ModelRef(provider="anthropic", model="claude-x")


def test_validators():
    with pytest.raises(ValueError):
        MemoryConfig(extract_every_k=0)
    with pytest.raises(ValueError):
        MemoryConfig(max_body_chars=0)
    with pytest.raises(ValueError):
        MemoryConfig(scopes=["team"])


def test_doctor_effect_for_bad_new_field_is_fails():
    assert E.section_effect("memory", ("extract_every_k",), unknown_key=False) == E.FAILS
