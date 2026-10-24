"""Split a command string into an argv list the way the platform's own command line does.

``shlex.split`` follows POSIX shell rules: on Windows it eats the backslashes of a path such as
``C:/Program Files/x.exe`` written with backslashes, and ``posix=False`` keeps the quote characters in the
tokens (a quoted program path then fails to start with ``[WinError 2]``). Windows has no shell here:
``CreateProcess`` gets one command line and the program splits it with the ``CommandLineToArgvW`` rules,
which this module repeats."""

from __future__ import annotations

import os
import shlex

__all__ = ["split_command", "split_windows"]


def split_windows(command: str) -> list[str]:
    """The ``CommandLineToArgvW`` rules: space and tab split outside quotes; ``2n`` backslashes before a quote
    are ``n`` backslashes and the quote toggles; ``2n+1`` are ``n`` backslashes and a literal quote; backslashes
    anywhere else are literal. Raises ``ValueError`` on an unclosed quote, as ``shlex`` does."""
    args: list[str] = []
    cur: list[str] = []
    started = False  # an empty quoted argument ("") is still an argument
    in_quote = False
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if ch == "\\":
            j = i
            while j < n and command[j] == "\\":
                j += 1
            run = j - i
            if j < n and command[j] == '"':
                cur.append("\\" * (run // 2))
                started = True
                if run % 2:
                    cur.append('"')
                    i = j + 1
                else:
                    i = j  # the quote is the next character and toggles
                continue
            cur.append("\\" * run)
            started = True
            i = j
        elif ch == '"':
            in_quote = not in_quote
            started = True
            i += 1
        elif ch in " \t" and not in_quote:
            if started:
                args.append("".join(cur))
                cur, started = [], False
            i += 1
        else:
            cur.append(ch)
            started = True
            i += 1
    if in_quote:
        raise ValueError("No closing quotation")
    if started:
        args.append("".join(cur))
    return args


def split_command(command: str, *, windows: bool = os.name == "nt") -> list[str]:
    """``command`` as an argv list: Windows command-line rules on Windows, POSIX shell rules elsewhere."""
    return split_windows(command) if windows else shlex.split(command)
