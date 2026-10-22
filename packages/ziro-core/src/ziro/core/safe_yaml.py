"""YAML loading for files a plugin, a skill or an agent folder controls.

``yaml.safe_load`` accepts anchors and aliases, so a few hundred bytes expand into 10^9 nodes
("billion laughs") and freeze the validator and plugin discovery. Frontmatter never needs an
alias, so this loader refuses one, and it stops after ``MAX_NODES`` composed nodes. A refused
document raises ``yaml.YAMLError`` like any other broken YAML, which every caller already handles.
"""

from __future__ import annotations

import yaml
from yaml.nodes import Node

MAX_NODES = 10_000


class _BoundedLoader(yaml.SafeLoader):
    nodes = 0

    def compose_node(self, parent: Node | None, index: int) -> Node | None:
        if self.check_event(yaml.events.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not allowed here")
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise yaml.YAMLError(f"YAML document has more than {MAX_NODES} nodes")
        return super().compose_node(parent, index)  # type: ignore[no-untyped-call,no-any-return]


def safe_load(text: str) -> object:
    """``yaml.safe_load`` that refuses aliases and bounds the node count."""
    return yaml.load(text, Loader=_BoundedLoader)  # noqa: S506 - SafeLoader subclass
