"""F57 completion: redaction, child-process grants, --home, key sources, migration offer, /secrets."""
from __future__ import annotations

import pytest
import ziro.secrets as secrets_mod
from ziro.secrets import EnvSecretStore


class DictStore:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def names(self) -> list[str]:
        return sorted(self.values)


# -- 1. redaction -----------------------------------------------------------------------------------


def test_known_values_and_key_shapes_are_redacted() -> None:
    from ziro.redact import Redactor

    r = Redactor(DictStore({"OPENROUTER_API_KEY": "tenant-key-123456", "MY_TOKEN": "short"}))
    out = r("key=tenant-key-123456 gh=ghp_" + "a" * 36 + " tiny=short")
    assert out == "key=[secret:OPENROUTER_API_KEY] gh=[secret:redacted] tiny=short"


def test_the_longer_value_wins_when_one_contains_another() -> None:
    from ziro.redact import Redactor

    r = Redactor(DictStore({"A_API_KEY": "abcdefgh", "B_API_KEY": "abcdefgh-longer"}))
    assert r("x abcdefgh-longer y") == "x [secret:B_API_KEY] y"


def test_langfuse_mask_walks_nested_data(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core.config import _langfuse_mask

    monkeypatch.setattr(secrets_mod, "_default", EnvSecretStore())
    data = {"a": ["sk-or-v1-" + "x" * 40, 3], "b": "plain"}
    assert _langfuse_mask(data=data) == {"a": ["[secret:redacted]", 3], "b": "plain"}


def test_the_tool_node_redacts_before_the_cap() -> None:
    import inspect

    from ziro.graph import nodes

    src = inspect.getsource(nodes.make_dynamic_tool_node)
    assert "redactor(text) if redactor is not None else text" in src
