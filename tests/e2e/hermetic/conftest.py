"""Fixtures for the hermetic PTY e2e layer (see README.md in this directory)."""
from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.hermetic.scripted_model import ScriptedModel

WINDOWS_REASON = ("the hermetic PTY layer needs a POSIX pseudo terminal, psutil process trees and "
                  "tui-test sessions; it is skipped on Windows")

if sys.platform == "win32":
    class _SkipItem(pytest.Item):
        def runtest(self) -> None:
            pytest.skip(WINDOWS_REASON)

        def reportinfo(self) -> tuple[Path, int, str]:
            return self.path, 0, self.name

    class _SkipFile(pytest.File):
        def collect(self) -> Iterator[pytest.Item]:
            yield _SkipItem.from_parent(self, name=f"hermetic::{self.path.stem}")

    def pytest_collect_file(parent: pytest.Collector, file_path: Path) -> pytest.File | None:
        if file_path.suffix == ".py" and file_path.name.startswith("test_"):
            return _SkipFile.from_parent(parent, path=file_path)
        return None
else:
    from tests.e2e.hermetic.harness import KNOWN_REFUSED_HOSTS, Sandbox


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
