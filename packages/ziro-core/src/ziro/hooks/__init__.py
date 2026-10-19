"""Hooks framework: declarative lifecycle interceptors around the agent loop.

A hook names an *event*, an optional *matcher*, and a *callable* returning an
``allow | deny | modify | interrupt`` decision. The ``HookRunner`` runs the
registered hooks for an event in order and short-circuits on ``deny``/
``interrupt``. When no hooks are registered for an event, the runner is a no-op
on the hot path.
"""

from ziro.hooks.events import EventChannel, LifecycleEvent
from ziro.hooks.models import (
    HONORED_VERBS,
    Hook,
    HookContext,
    HookDecision,
    HookEvent,
    HookOutcome,
    HooksConfig,
    HookSpec,
)
from ziro.hooks.registry import BuiltHook, HookRegistry
from ziro.hooks.runner import HookRunner

__all__ = [
    "HONORED_VERBS",
    "EventChannel",
    "Hook",
    "HookContext",
    "HookDecision",
    "HookEvent",
    "HookOutcome",
    "HookSpec",
    "HooksConfig",
    "BuiltHook",
    "HookRegistry",
    "HookRunner",
    "LifecycleEvent",
]
