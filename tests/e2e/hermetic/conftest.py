"""Fixtures for the hermetic PTY e2e layer (see README.md in this directory)."""
from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.hermetic.scripted_model import ScriptedModel

WINDOWS_REASON = ("the hermetic PTY layer needs a POSIX pseudo terminal, psutil process trees and "
                  "tui-test sessions; it is skipped on Windows")

if sys.platform != "win32":
    from tests.e2e.hermetic.harness import KNOWN_REFUSED_HOSTS, Sandbox


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if "e2e/hermetic/" in item.nodeid.replace("\\", "/"):
            item.add_marker(pytest.mark.e2e_hermetic)
            if sys.platform == "win32":  # skipped before any fixture runs: the harness is not imported here
                item.add_marker(pytest.mark.skip(reason=WINDOWS_REASON))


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
