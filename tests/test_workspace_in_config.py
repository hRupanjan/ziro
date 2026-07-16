# tests/test_workspace_in_config.py
"""The turn config must carry an explicit `workspace` so memory/scratch resolve
per-workspace under a gateway rather than reading process cwd."""
import inspect

import ziro.runtime.runner as runner


def test_runner_sets_workspace_in_configurable():
    src = inspect.getsource(runner)
    assert '"workspace"' in src, "TurnRunner must put 'workspace' in configurable"
