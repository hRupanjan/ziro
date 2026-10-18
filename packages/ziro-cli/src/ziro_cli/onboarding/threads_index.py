"""Moved to ziro.state.threads_index — shim."""
import sys

from ziro.state import threads_index as _m

sys.modules[__name__] = _m
