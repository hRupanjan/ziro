"""Moved to ziro.state.env_store — shim."""
import sys

from ziro.state import env_store as _m

sys.modules[__name__] = _m
