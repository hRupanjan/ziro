"""Git-aware confirmation for shell commands (F06 overlay).

An agent allowed to run the shell can also run git, and some git commands lose
work: a probe coder ran ``git stash`` / ``git stash pop`` on the user's tree
unprompted, and committed under the user's identity without showing a diff
(docs/planning/31). The permission gate classifies every ``run_shell`` command:

- ``destructive``: can discard or rewrite work (stash, reset --hard, checkout of
  paths, restore, clean, rebase, commit --amend, branch -D, push --force, ...).
  Asks EVERY time; an approval is never remembered.
- ``commit``: a plain commit. Asks once per thread (or always, via
  allow_always) with a summary of the uncommitted changes.

The ``auto`` execution mode (no confirmation) skips both, in the TUI and in
``-p --mode auto`` alike. Classification is a backstop, not a parser: it splits
the command on shell separators and matches each ``git`` invocation.
"""

from __future__ import annotations

import re
import shlex
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

GitKind = Literal["destructive", "commit"]

# Thread/durable grant key for "commits approved", distinct from the tool's own
# qualified name so approving one commit never approves arbitrary shell.
COMMIT_GRANT_SUFFIX = "#git-commit"

_SEPARATORS = ";&|\n"
# Options git takes before the subcommand (`git -C dir status`, `git -c k=v ...`).
_GLOBAL_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
# Script files a command may run; their contents are classified too, since git
# moved into `bash "$ZIRO_SCRATCH/commit.sh"` is otherwise invisible here.
_SCRIPT_SUFFIXES = {".sh", ".bash", ".zsh", ".py", ".ps1", ".bat", ".cmd"}
_QUOTED_GIT = re.compile(r"""["'](git\s[^"'\n]+)["']""")
_GIT_LIST = re.compile(r"""\[\s*["']git["']\s*,([^\]]*)\]""")
_QUOTED = re.compile(r"""["']([^"']*)["']""")


def _segments(command: str, *, posix: bool) -> list[list[str]]:
    """Split ``command`` into the word lists of its simple commands, honoring
    quotes: separators (``;`` ``&&`` ``||`` ``|`` newline) inside a quoted
    commit message do not split it. Raises ValueError on unbalanced quotes."""
    lex = shlex.shlex(command, posix=posix, punctuation_chars=_SEPARATORS)
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    out: list[list[str]] = []
    cur: list[str] = []
    for tok in lex:
        if tok and set(tok) <= set(_SEPARATORS):
            out.append(cur)
            cur = []
        else:
            cur.append(tok)
    out.append(cur)
    return [s for s in out if s]


def _git_argv(words: list[str]) -> list[str] | None:
    """The argv after ``git`` and its global options, or None if ``words`` is
    not a git invocation."""
    # Skip env assignments and wrappers (`GIT_X=1 git ...`, `command git ...`).
    while words and ("=" in words[0] and not words[0].startswith("-") or words[0] in {"command", "env", "sudo"}):
        words = words[1:]
    if not words or Path(words[0]).name.lower() not in {"git", "git.exe"}:
        return None
    rest = words[1:]
    while rest and rest[0].startswith("-"):
        opt = rest.pop(0)
        if opt in _GLOBAL_OPTS_WITH_VALUE and rest:
            rest.pop(0)
    return rest


def _classify_argv(argv: list[str]) -> GitKind | None:
    if not argv:
        return None
    sub, args = argv[0], argv[1:]
    flags = set(args)
    if sub == "stash":
        # Listing/inspecting stashes is safe; everything else moves work around.
        return None if args[:1] in (["list"], ["show"]) else "destructive"
    if sub == "reset":
        return "destructive" if flags & {"--hard", "--merge", "--keep"} else None
    if sub == "checkout":
        # Creating a branch or detaching is safe. Any other positional may be a
        # path (`git checkout file.py` restores it from the index, discarding
        # edits) and a branch name cannot be told apart from a path here, so it
        # asks: over-asking on a plain branch switch is the safe direction.
        if flags & {"-b", "-B", "--orphan", "--detach"} or args == ["-"]:
            return None
        if flags & {"-f", "--force", "-p", "--patch"} or any(not a.startswith("-") for a in args):
            return "destructive"
        return None
    if sub == "restore":
        # `restore --staged` only unstages; restoring the worktree discards edits.
        return None if flags & {"--staged", "-S"} and not flags & {"--worktree", "-W"} else "destructive"
    if sub == "clean":
        return "destructive" if any(a.startswith("-") and "n" not in a.lstrip("-") and a != "--dry-run" for a in args) else None
    if sub in {"rebase", "filter-branch", "filter-repo", "update-ref"}:
        return "destructive"
    if sub == "reflog":
        return "destructive" if args[:1] in (["expire"], ["delete"]) else None
    if sub == "branch":
        # -d refuses an unmerged branch, so only the forcing forms lose work.
        return "destructive" if flags & {"-D", "-M", "-f", "--force"} else None
    if sub == "tag":
        return "destructive" if flags & {"-d", "--delete", "-f", "--force"} else None
    if sub == "push":
        return "destructive"
    if sub == "commit":
        return "destructive" if "--amend" in flags else "commit"
    return None


def _riskiest(kinds: set[GitKind]) -> GitKind | None:
    if "destructive" in kinds:
        return "destructive"
    return "commit" if "commit" in kinds else None


def _script_kinds(text: str) -> set[GitKind]:
    """Git kinds inside a script body: shell lines, quoted ``"git ..."``
    strings (``subprocess.run("git stash", shell=True)``) and argv lists
    (``["git", "commit", "-m", msg]``)."""
    kinds: set[GitKind] = set()
    if (k := classify_git(text)) is not None:
        kinds.add(k)
    for s in _QUOTED_GIT.findall(text):
        if (k := classify_git(s)) is not None:
            kinds.add(k)
    for body in _GIT_LIST.findall(text):
        if (k := _classify_argv(_QUOTED.findall(body))) is not None:
            kinds.add(k)
    return kinds


def classify_git(
    command: str, read_script: "Callable[[str], str | None] | None" = None
) -> GitKind | None:
    """The riskiest git kind in ``command`` (destructive > commit), or None.

    ``read_script`` maps a word of the command to a script file's text (or
    None); every word ending in a script suffix is looked up, and git inside
    the script counts as if typed on the command line. A backstop, not a
    boundary: git reached some other way (an alias, a binary) is not seen.
    """
    kinds: set[GitKind] = set()
    # Tokenize both ways and keep the riskier verdict: bash (the coder's
    # interpreter) treats a backslash as an escape, a Windows shell keeps it as
    # a path separator (`git checkout src\new\file.py`).
    for posix in (True, False):
        try:
            segments = _segments(command or "", posix=posix)
        except ValueError:
            # Unbalanced quotes: no reliable argv. Asking is the safe answer.
            if re.search(r"\bgit\b", command or ""):
                return "destructive"
            continue
        for words in segments:
            argv = _git_argv(words)
            if argv is not None and (kind := _classify_argv(argv)) is not None:
                kinds.add(kind)
            if read_script is not None:
                for w in words:
                    if Path(w.strip("\"'")).suffix.lower() in _SCRIPT_SUFFIXES:
                        text = read_script(w.strip("\"'"))
                        if text:
                            kinds |= _script_kinds(text)
    return _riskiest(kinds)


_SCRIPT_MAX_BYTES = 256_000


def script_reader(config: "Mapping[str, Any] | None", cwd: object = None) -> Callable[[str], str | None]:
    """A ``read_script`` for :func:`classify_git` bound to one tool call: resolves
    a word against the call's cwd (the workspace by default), and ``tmp://`` /
    ``$ZIRO_SCRATCH`` against the thread's scratch dir. Unreadable, missing or
    oversized files read as None."""
    from ziro.core.paths import resolve_scratch_dir, resolve_workspace_root

    conf = (config or {}).get("configurable", {}) or {}
    ws = Path(conf.get("workspace") or resolve_workspace_root())
    base = ws / str(cwd) if cwd else ws
    scratch = resolve_scratch_dir(str(conf.get("thread_id") or "_default"), ws)

    def read(word: str) -> str | None:
        for var in ("${ZIRO_SCRATCH}", "$ZIRO_SCRATCH"):
            word = word.replace(var, str(scratch))
        if word.startswith("tmp://"):
            word = str(scratch / word[len("tmp://"):])
        path = Path(word)
        path = path if path.is_absolute() else base / path
        try:
            if path.stat().st_size > _SCRIPT_MAX_BYTES:
                return None
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    return read


def change_summary(cwd: Path, *, max_chars: int = 600) -> str:
    """``git status --short`` plus ``git diff --stat HEAD`` for the approval
    prompt, so the user sees what a commit or discard would touch. Best effort:
    any failure yields a short note instead of raising."""
    def _run(*args: str) -> str:
        try:
            cp = subprocess.run(
                ["git", *args], cwd=cwd, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return cp.stdout.strip() if cp.returncode == 0 else ""

    status = _run("status", "--short")
    stat = _run("diff", "--stat", "HEAD")
    text = "\n".join(p for p in (status, stat) if p) or "(no uncommitted changes found)"
    if len(text) > max_chars:
        text = text[:max_chars] + "\n[...truncated]"
    return text
