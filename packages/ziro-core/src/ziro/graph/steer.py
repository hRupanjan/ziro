"""The steer record and the seam the graph takes steers through.

A steer is a correction the user (or, later, a parent or a peer agent) sends
while a turn is already running, so it is delivered into that turn instead of
waiting for the next one. ``SteerSource`` is the seam: ``agent_node`` reads
steers only through ``take``/``drop`` and knows nothing about the session queue,
the front-end or the sender.

This module holds the record, the protocol and the message a steer becomes,
and imports nothing from ``ziro.graph.state`` at module level (the tag and
``extract_text`` are imported inside the functions that need them): the
front-ends import the queue (and so this module) at boot, long before the graph
stack is built.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from langchain_core.messages import BaseMessage, HumanMessage

#: The fixed note in front of a steer's text, by the source that sent it. It
#: rides in the message, never in the system prompt, so the prompt stays
#: byte-identical and the cached prefix still holds. F47 adds "parent".
STEER_NOTES: dict[str, str] = {
    "user": (
        "[The user sent this while you were working. Take it into account and "
        "continue the current task. Do not start over.]"
    ),
}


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


def steer_message(s: Steer) -> HumanMessage:
    """The human-role message one steer becomes in the thread.

    ``content`` is the note for its source in front of the user's text, and the
    tag carries the steer's token so delivery is confirmed against state rather
    than by matching ids that compaction or a resume could have moved."""
    from ziro.graph.state import STEER  # local: this module's imports stay graph-free

    return HumanMessage(content=STEER_NOTES[s.source] + "\n\n" + s.text, additional_kwargs={STEER: s.token})


def strip_steer_note(m: BaseMessage) -> str:
    """The user's own text of a message, without the fixed steer note in front of it.

    Transcripts (``/save`` and the replayed history) show this, so the note the
    model reads does not read back as something the user typed."""
    from ziro.graph.state import extract_text  # local: this module's imports stay graph-free

    text = extract_text(m.content)
    for note in STEER_NOTES.values():
        if text.startswith(note):
            return text[len(note) :].removeprefix("\n\n")
    return text
