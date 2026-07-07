"""Deprecated shim — ``OpenrouterAdapter`` moved to
``ziro.llm.providers.openrouter.adapter``. Import from there in new code.
Kept so existing ``ziro.llm.openrouter_adapter`` importers (tests, ``app.*``
aliases) keep working.
"""

from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter  # noqa: F401

__all__ = ["OpenrouterAdapter"]
