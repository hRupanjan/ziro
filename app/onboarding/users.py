"""Moved to ziro.state.users — shim."""
import sys

from ziro.state import users as _m

sys.modules[__name__] = _m
