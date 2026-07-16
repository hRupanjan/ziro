from ziro.memory.models import MemoryConfig


def test_defaults():
    c = MemoryConfig()
    assert c.project_memory_enabled is True
    assert c.max_index_tokens == 2000
    assert c.inherit_from_parent is True


def test_max_index_tokens_must_be_positive():
    import pytest

    with pytest.raises(ValueError):
        MemoryConfig(max_index_tokens=0)
