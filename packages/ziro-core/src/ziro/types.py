"""Public types for the ``ziro`` SDK. Consumers import these from ``ziro`` (or
``ziro.types``), never from the internal subpackages.

``StreamEvent`` is a pure alias (torch-free). ``TurnResult`` is the private core
object re-exported lazily so ``import ziro.types`` stays cheap until it is touched.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict

__all__ = ["TurnResult", "StreamEvent"]

# TurnRunner emits {"type": "token", "chunk": ...} and {"type": "state",
# "values": ...} dicts via its EventSink, and {"type": "custom", "data": ...} for
# what a script does (F60: ``ziro.code.config.CODE_EVENTS``). Aliased here so the public name is
# stable even if the internal shape grows.
StreamEvent = Dict[str, Any]

if TYPE_CHECKING:
    from ziro.runtime.runner import TurnResult


def __getattr__(name: str):
    if name == "TurnResult":
        from ziro.runtime.runner import TurnResult  # the chat_once JSON contract object

        return TurnResult
    raise AttributeError(f"module 'ziro.types' has no attribute {name!r}")
