"""The steer record and the seam the graph takes steers through.

A steer is a correction the user (or, later, a parent or a peer agent) sends
while a turn is already running, so it is delivered into that turn instead of
waiting for the next one. ``SteerSource`` is the seam: ``agent_node`` reads
steers only through ``take``/``drop`` and knows nothing about the session queue,
the front-end or the sender.

This module holds the record and the protocol only, and imports nothing from
``ziro.graph.state``: the front-ends import the queue (and so this module) at
boot, long before the graph stack is built.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class Steer:
    """One correction taken from the queue for a single turn.

    ``id`` is the short display id the user sees in ``/queue``; ``token`` is the
    uuid4 hex that rides in the persisted message tag, so delivery is confirmed
    by token and a resumed or compacted thread never matches an old steer.
    ``source`` says who sent it, which picks the note the model reads.
    """

    id: int
    token: str
    text: str
    source: Literal["user", "parent", "peer"] = "user"


class SteerSource(Protocol):
    """What ``agent_node`` needs from whoever holds the turn's steers.

    ``take`` returns the steers waiting for this turn, oldest first, and marks
    them in flight. ``drop`` discards one of them (the guard blocked its text),
    so it is neither delivered nor restored.
    """

    def take(self) -> list[Steer]:
        """The waiting steers, now in flight, oldest first."""
        ...

    def drop(self, steer_id: int) -> None:
        """Discard one steer this source handed out; never raised for an unknown id."""
        ...
