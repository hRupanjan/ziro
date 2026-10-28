"""F54 cache routing hints: the per-thread key (root of the fork chain), the
``models.yaml`` opt-out, OpenAI ``prompt_cache_key`` and OpenRouter
``x-session-id``."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ziro.llm.adapter import cache_routing_key, routing_hints_enabled
from ziro.state import threads_index as ti
from ziro.state.threads_index import fork_root

_CHAIN = {
    "C": {"forked_from": {"thread": "B", "message_id": "m2"}},
    "B": {"forked_from": {"thread": "A", "message_id": "m1"}},
    "A": {},
}


@pytest.fixture
def index(tmp_path, monkeypatch):
    path = tmp_path / "threads.json"
    monkeypatch.setattr(ti, "index_path", lambda: path)

    def write(data: dict) -> None:
        path.write_text(json.dumps(data))

    return write


def test_fork_root_without_forked_from_is_thread_id(index):
    assert fork_root("T") == "T"
    index({"T": {"user": "u"}})
    assert fork_root("T") == "T"


def test_fork_of_fork_resolves_to_root(index):
    index(_CHAIN)
    assert fork_root("C") == "A"


def test_fork_root_cycle_guard(index):
    index({"A": {"forked_from": {"thread": "B"}}, "B": {"forked_from": {"thread": "A"}}})
    assert fork_root("A") == "B"


def test_cache_routing_key(index):
    index(_CHAIN)
    assert cache_routing_key({"configurable": {"thread_id": "C"}}, "fb") == "A"
    assert cache_routing_key(None, "fb") == "fb"
    assert cache_routing_key({"configurable": {"thread_id": "run1::m0"}}, "fb") == "run1::m0"


def test_routing_hints_opt_out_from_models_yaml():
    assert routing_hints_enabled() is True
    home = Path(os.environ["ZIRO_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "models.yaml").write_text("cache:\n  routing_hints: false\n")
    assert routing_hints_enabled() is False
