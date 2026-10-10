"""Moved to ziro.runtime.runner — this shim keeps `ziro_cli.cli.runner` imports alive."""
import sys

from ziro.runtime import runner as _runner

sys.modules[__name__] = _runner
