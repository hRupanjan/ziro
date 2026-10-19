"""The canonical plugin frontmatter names, implemented by ``ziro.skills.frontmatter``."""

from ziro.skills.frontmatter import (
    CC_COLORS,
    OPEN_STANDARD_NAME,
    UNSUPPORTED_AGENT_KEYS,
    AgentFrontmatter,
    ShellKind,
    SkillFrontmatter,
    _substitute,
    parse_agent_frontmatter,
    parse_skill_frontmatter,
    read_frontmatter,
    split_args,
    split_frontmatter,
    substitute_arguments,
    tool_list,
    validate_open_standard,
)

__all__ = [
    "CC_COLORS", "OPEN_STANDARD_NAME", "UNSUPPORTED_AGENT_KEYS", "AgentFrontmatter", "ShellKind",
    "SkillFrontmatter", "_substitute", "parse_agent_frontmatter", "parse_skill_frontmatter",
    "read_frontmatter", "split_args", "split_frontmatter", "substitute_arguments", "tool_list",
    "validate_open_standard",
]
