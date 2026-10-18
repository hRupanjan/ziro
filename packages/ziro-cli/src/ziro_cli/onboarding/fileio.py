"""Moved to ziro.state.fileio — this shim keeps `ziro_cli.onboarding.fileio` imports alive."""
import sys

from ziro.state import fileio as _m

sys.modules[__name__] = _m
