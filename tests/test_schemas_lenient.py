"""validate_lenient: keep every valid value, drop only invalid ones, never raise."""
from __future__ import annotations

import logging
from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, Field, model_validator

from ziro.schemas import lenient
from ziro.schemas.lenient import validate_lenient


class _Retry(BaseModel):
    max_attempts: int = 3
    base_delay: float = 1.0


class _Meta(BaseModel):
    name: str = "x"
    retry: _Retry = _Retry()
    tags: list[int] = []


class _Checked(BaseModel):
    lo: int = 0
    hi: int = 10

    @model_validator(mode="after")
    def _order(self) -> "_Checked":
        if self.lo > self.hi:
            raise ValueError("lo must be <= hi")
        return self


class _OpenAI(BaseModel):
    type: Literal["openai"] = "openai"
    model: str = "m"


class _Presidio(BaseModel):
    type: Literal["presidio"] = "presidio"
    language: str = "en"


class _Backends(BaseModel):
    backends: dict[str, Annotated[_OpenAI | _Presidio, Field(discriminator="type")]] = {}


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def test_valid_input_is_kept() -> None:
    m = validate_lenient(_Meta, {"name": "n", "retry": {"max_attempts": 5}}, source="s")
    assert (m.name, m.retry.max_attempts) == ("n", 5)


def test_lax_coercion_still_applies(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, {"retry": {"max_attempts": "8"}}, source="s")
    assert m.retry.max_attempts == 8
    assert _messages(caplog) == []


def test_drops_only_the_deepest_invalid_key(caplog: pytest.LogCaptureFixture) -> None:
    data = {"name": "n", "retry": {"max_attempts": "lots", "base_delay": 2.5}}
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, data, source="settings.yaml[meta]")
    assert m.name == "n"
    assert m.retry.base_delay == 2.5
    assert m.retry.max_attempts == 3
    msgs = _messages(caplog)
    assert len(msgs) == 1
    assert msgs[0].startswith("ignoring invalid settings.yaml[meta].retry.max_attempts: ")


def test_drops_a_bad_list_item(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, {"tags": [1, "x", 3]}, source="s")
    assert m.tags == [1, 3]
    assert _messages(caplog)[0].startswith("ignoring invalid s.tags[1]: ")


def test_several_invalid_fields_each_fall_back() -> None:
    m = validate_lenient(_Meta, {"name": 5, "retry": {"max_attempts": "x"}, "tags": [2]}, source="s")
    assert (m.name, m.retry.max_attempts, m.tags) == ("x", 3, [2])


def test_union_tag_in_loc_is_skipped() -> None:
    # The error loc is ("backends", "pii", "presidio", "language"); "presidio" is
    # the union tag, not a key, so only "language" is dropped.
    data = {"backends": {"pii": {"type": "presidio", "language": 5}, "judge": {"type": "openai", "model": "g"}}}
    m = validate_lenient(_Backends, data, source="s")
    assert isinstance(m.backends["pii"], _Presidio)
    assert m.backends["pii"].language == "en"
    assert isinstance(m.backends["judge"], _OpenAI)
    assert m.backends["judge"].model == "g"


def test_model_level_error_gives_defaults(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Checked, {"lo": 5, "hi": 1}, source="s")
    assert (m.lo, m.hi) == (0, 10)
    assert _messages(caplog) == ["ignoring s: still invalid after dropping fields, using defaults"]


@pytest.mark.parametrize("data", [["a"], "text", 3])
def test_non_mapping_gives_defaults(data: object, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, data, source="s")
    assert m == _Meta()
    assert _messages(caplog) == [f"ignoring s: expected a mapping, got {type(data).__name__}"]


def test_none_gives_defaults_quietly(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert validate_lenient(_Meta, None, source="s") == _Meta()
    assert _messages(caplog) == []


def test_pass_bound(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(lenient, "MAX_PASSES", 2)
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, {"name": "n", "tags": ["a", "b", "c"]}, source="s")
    assert m == _Meta()
    assert _messages(caplog)[-1] == "ignoring s: still invalid after dropping fields, using defaults"


def test_input_not_mutated() -> None:
    data = {"retry": {"max_attempts": "lots"}}
    validate_lenient(_Meta, data, source="s")
    assert data == {"retry": {"max_attempts": "lots"}}


def test_logger_never_falls_back_to_stderr() -> None:
    # Without a handler of its own, Python's last-resort handler prints warnings
    # to stderr, which must never happen from the graph thread.
    log = logging.getLogger("ziro.config")
    assert any(isinstance(h, logging.NullHandler) for h in log.handlers)
    assert log.propagate


def test_reexported() -> None:
    import ziro.schemas

    assert ziro.schemas.validate_lenient is validate_lenient


class _Picky(BaseModel):
    n: int = 1

    @model_validator(mode="after")
    def _check(self) -> "_Picky":
        if self.n == 13:
            # Pydantic only wraps ValueError/AssertionError in ValidationError;
            # anything else escapes model_validate.
            raise TypeError("unlucky")
        return self


def test_non_validation_error_gives_defaults(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Picky, {"n": 13}, source="s")
    assert m.n == 1
    assert _messages(caplog) == ["ignoring s: unlucky; using defaults"]


def test_prune_returns_raw_dict_without_defaults(caplog: pytest.LogCaptureFixture) -> None:
    from ziro.schemas.lenient import prune_invalid
    from ziro.tools.shell_models import ShellConfig

    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        out = prune_invalid(ShellConfig, {"enabled": True, "timeout_s": "soon"}, source="f[shell]")
    assert out == {"enabled": True}
    assert len(_messages(caplog)) == 1


def test_prune_keeps_data_on_model_level_error() -> None:
    from ziro.schemas.lenient import prune_invalid

    class _Band(BaseModel):
        low: int = 1
        high: int = 2

        @model_validator(mode="after")
        def _order(self) -> "_Band":
            if self.low > self.high:
                raise ValueError("low > high")
            return self

    # Alone it fails against the default `high`; merged with the agent's own value it may not.
    assert prune_invalid(_Band, {"low": 5}, source="s") == {"low": 5}


def test_prune_does_not_mutate_input() -> None:
    from ziro.schemas.lenient import prune_invalid
    from ziro.tools.shell_models import ShellConfig

    data = {"timeout_s": "soon"}
    prune_invalid(ShellConfig, data, source="s")
    assert data == {"timeout_s": "soon"}


def test_prune_warns_when_giving_up(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    from ziro.schemas.lenient import prune_invalid
    from ziro.tools.shell_models import ShellConfig

    monkeypatch.setattr(lenient, "MAX_PASSES", 1)
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        prune_invalid(ShellConfig, {"timeout_s": "a", "max_output_bytes": "b"}, source="s")
    assert any("still invalid" in m for m in _messages(caplog))
