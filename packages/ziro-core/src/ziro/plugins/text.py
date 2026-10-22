"""Make plugin-controlled strings safe to show in a terminal or prompt."""

from __future__ import annotations

import re
import unicodedata

# C0, DEL and C1: ESC/CR/LF/BEL and friends would let a plugin repaint or forge lines.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_THEME_PART_MAX = 80

# A line that opens with '#' could forge a prompt section ('## Mode', '## Output
# style'), so a plugin-controlled line may not.
_HEADING = re.compile(r"(?m)^(\s*)#")

# The ANSI escape sequences: the CSI ones (colours, cursor moves, the screen
# clear), the OSC ones (the window title) and the other two-byte escapes. A
# monitor line that keeps them could repaint or retitle the user's terminal.
_ANSI = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"          # CSI: ESC [ params final
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC: ESC ] ... BEL (or ST)
    r"|\x1b[@-Z\\-_]"                   # the other two-byte escapes
    r"|\x9b[0-?]*[ -/]*[@-~]"           # the 8-bit CSI
)

# The control characters that are left after the ANSI sequences are gone: the
# C0 ones (TAB excepted: it is ordinary text in a log line), DEL and the C1
# ones. The printable text, including the non-ASCII letters, survives.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def printable_ascii(text: str) -> str:
    """Drop control characters, then escape non-ASCII (``\\xe9``, ``\\u202e``)."""
    return _CONTROL.sub("", text).encode("ascii", "backslashreplace").decode("ascii")


def has_control(text: str) -> bool:
    """Whether the text holds a C0, DEL or C1 control character."""
    return bool(_CONTROL.search(text))


def strip_control(text: str) -> str:
    """The text without its C0, DEL and C1 control characters (non-ASCII stays)."""
    return _CONTROL.sub("", text)


def theme_slug(stem: str) -> str:
    """The theme id part: the file stem, lowercased, with every character
    outside ``[a-z0-9_-]`` replaced by a dash."""
    return re.sub(r"[^a-z0-9_-]", "-", stem.lower())[:_THEME_PART_MAX]


def theme_id(plugin_id: str, component_path: str) -> str:
    """The id of a plugin theme, ``<plugin-seg>:<slug>``: the ONE function behind
    both what ``/theme`` accepts and what ``/plugins info`` shows.

    The plugin segment is the last part of the plugin id, printable ASCII, with a
    colon dropped (the id is ``<seg>:<slug>``, so a colon in the segment could
    forge another plugin's namespace)."""
    seg = printable_ascii(plugin_id.rsplit("/", 1)[-1] or plugin_id).replace(":", "-")
    stem = component_path.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return f"{seg[:_THEME_PART_MAX]}:{theme_slug(stem)}"


# Dropped from a line of plugin text: format characters (bidi marks and overrides, zero-width, BOM),
# surrogates and private use; the line and paragraph separators (U+2028/2029) become a space.
_INVISIBLE = frozenset({"Cf", "Cs", "Co"})
_LINE_SEPARATORS = frozenset({"Zl", "Zp"})


def strip_ansi(text: str) -> str:
    """The text without its ANSI escape sequences, its control characters, and the invisible
    characters that can hide or forge text (bidi overrides, zero-width, U+2028/2029).

    Unlike :func:`printable_ascii` the non-ASCII letters survive, so a legitimate log line keeps
    its accents. THE one sanitiser of plugin text (monitor lines, LSP text, hook notices)."""
    text = _CONTROL_CHARS.sub("", _ANSI.sub("", text))
    if text.isascii():
        return text
    out = []
    for c in text:
        cat = unicodedata.category(c)
        if cat in _LINE_SEPARATORS:
            out.append(" ")
        elif cat not in _INVISIBLE:
            out.append(c)
    return "".join(out)


def clean_text(text: object, limit: int = 500, *, keep_newlines: bool = False) -> str:
    """``text`` without ANSI sequences, control, bidi and invisible format characters. Whitespace
    runs collapse to one space (newlines stay with ``keep_newlines``), cut at ``limit``. The input
    is cut first (a hostile answer must not cost a pass over megabytes)."""
    raw = strip_ansi(str(text)[: limit * 8 + 256])
    kept = "".join(" " if c != "\n" and c != "\t" and unicodedata.category(c) == "Cc" else c for c in raw)
    if keep_newlines:
        kept = "\n".join(" ".join(line.split()) for line in kept.splitlines())
    else:
        kept = " ".join(kept.split())
    return kept[:limit]


def clean_notice(text: str) -> str:
    """Plugin text bound for a terminal or a log (a hook's message, stop reason or stderr): no escape
    sequence, no control or invisible character, no carriage return; lines and indentation stay."""
    return strip_ansi(text.replace("\r\n", "\n").replace("\r", "\n"))


def escape_headings(text: str) -> str:
    """Escape a leading '#' on every line, so plugin text cannot forge a section."""
    return _HEADING.sub(r"\1\\#", text)


def _fence(body: str) -> str:
    """A backtick fence longer than any backtick run inside ``body``.

    The body cannot close the fence, so it stays inside the block."""
    runs = [len(run) for run in re.findall(r"`+", body)]
    return "`" * max(3, max(runs, default=0) + 1)


def prompt_block(label: str, body: str) -> str:
    """Frame plugin-provided text for the model.

    The label says where the text comes from and what it is for; the body is
    FENCED (a fence longer than any backtick run inside it, so the body can
    neither close the fence nor break out of the block) and its headings are
    escaped, so it can neither forge a prompt section nor read as an
    instruction of its own. The same rule the hook text follows in
    ``ziro.context.providers``."""
    fence = _fence(body)
    return f"{label}\n{fence}\n{escape_headings(body)}\n{fence}"
