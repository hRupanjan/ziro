"""The version ziro names itself with to other programs."""

from __future__ import annotations


def ziro_version() -> str:
    try:
        from ziro._version import __version__

        return __version__
    except ImportError:
        return "0"
