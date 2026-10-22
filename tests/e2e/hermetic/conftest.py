"""Fixtures for the hermetic PTY e2e layer (see README.md in this directory)."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.hermetic.harness import KNOWN_REFUSED_HOSTS, Sandbox
from tests.e2e.hermetic.scripted_model import ScriptedModel


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if "e2e/hermetic/" in item.nodeid.replace("\\", "/"):
            item.add_marker(pytest.mark.e2e_hermetic)


@pytest.fixture()
def model() -> Iterator[ScriptedModel]:
    """An empty scripted model; add steps with `model.add(...)` before the child needs them."""
    with ScriptedModel() as m:
        yield m


@pytest.fixture()
def sandbox(tmp_path: Path, model: ScriptedModel) -> Iterator[Sandbox]:
    """A throwaway HOME, ZIRO_HOME, workspace and fake `bin/`, pointed at `model`. Teardown ends the
    sandbox's processes and FAILS the test when one outlived its session, when the model got a request
    nobody scripted, or when anything tried to leave the machine."""
    sb = Sandbox(root=tmp_path, model=model)
    try:
        yield sb
    finally:
        survivors = sb.reap()
    assert not survivors, "processes outlived the session (killed by the harness):\n" + "\n".join(survivors)
    model.assert_clean(allow_stray=KNOWN_REFUSED_HOSTS)
