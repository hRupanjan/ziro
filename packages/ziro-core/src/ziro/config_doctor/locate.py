"""Parse a config file keeping YAML node positions, and map a validation error
location back to a line."""
from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

import yaml
from yaml.nodes import MappingNode, Node, SequenceNode

from ziro.schemas.lenient import _format


class Parsed(NamedTuple):
    data: object
    root: Node | None


def parse(text: str) -> Parsed:
    """Raises ``yaml.YAMLError`` on a syntax error."""
    return Parsed(yaml.safe_load(text), yaml.compose(text, Loader=yaml.SafeLoader))


def error_line(exc: yaml.YAMLError) -> int | None:
    mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
    return mark.line + 1 if mark is not None else None


def resolve(parsed: Parsed, loc: Sequence[str | int]) -> tuple[int | None, str]:
    """``(line, dotted path)`` for a validation error location. Segments that are
    not in the data (a pydantic union tag, a missing field) are skipped, so the
    line is the deepest part of the location that the file actually contains."""
    node: Node | None = parsed.root
    value: object = parsed.data
    line = node.start_mark.line + 1 if node is not None else None
    walked: list[str | int] = []
    for seg in loc:
        if isinstance(value, dict) and seg in value:
            value = value[seg]
            nxt: Node | None = None
            if isinstance(node, MappingNode):
                # The last of duplicate keys is the one PyYAML keeps.
                for key_node, value_node in node.value:
                    if key_node.value == str(seg):
                        line, nxt = key_node.start_mark.line + 1, value_node
            node = nxt
            walked.append(str(seg))  # a mapping key, even an int one, is not an index
        elif isinstance(value, list) and isinstance(seg, int) and 0 <= seg < len(value):
            value = value[seg]
            if isinstance(node, SequenceNode) and seg < len(node.value):
                node = node.value[seg]
                line = node.start_mark.line + 1
            else:
                node = None
            walked.append(seg)
    return line, _format(walked)


def duplicate_keys(root: Node | None) -> list[tuple[list[str | int], int, int]]:
    """``(path, first line, later line)`` for every key written twice in the same
    mapping. PyYAML keeps the later value without a word."""
    out: list[tuple[list[str | int], int, int]] = []

    def walk(node: Node | None, path: list[str | int]) -> None:
        if isinstance(node, MappingNode):
            seen: dict[str, int] = {}
            for key_node, value_node in node.value:
                key = str(key_node.value)
                line = key_node.start_mark.line + 1
                if key in seen:
                    out.append(([*path, key], seen[key], line))
                seen[key] = line
                walk(value_node, [*path, key])
        elif isinstance(node, SequenceNode):
            for i, item in enumerate(node.value):
                walk(item, [*path, i])

    walk(root, [])
    return out
