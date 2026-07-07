"""Deprecated shim — the provider registry moved to ``ziro.llm.registry``.
Import ``build_adapter`` from there in new code."""

from ziro.llm.registry import DEFAULT_PROVIDER, build_adapter  # noqa: F401

__all__ = ["build_adapter", "DEFAULT_PROVIDER"]
