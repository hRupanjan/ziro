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
import stat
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
# Subcommands with no destructive form handled above. Anything else (an alias
# from the user's .gitconfig, gc/prune, an unlisted plumbing command) asks.
_SAFE_SUBCOMMANDS = {
    "status", "log", "show", "diff", "add", "mv", "fetch", "pull", "merge",
    "cherry-pick", "revert", "am", "apply", "blame", "grep", "ls-files", "ls-tree",
    "ls-remote", "rev-parse", "rev-list", "describe", "shortlog", 
    "init", "clone", "bisect", "format-patch", "archive", "help", "version",
    "cat-file", "hash-object", "check-ignore", "check-attr", 
    "mergetool", "difftool", "var", "whatchanged", "count-objects", "fsck",
    "for-each-ref", "symbolic-ref", "name-rev", "merge-base", "range-diff", "show-ref",
    "show-branch", "stage", "annotate", "verify-commit", "verify-tag", "request-pull",
    "credential", "bundle",
}
# Subcommands with a destructive form (classified above, or always asking).
_RISKY_SUBCOMMANDS = {
    "stash", "reset", "checkout", "restore", "switch", "worktree", "submodule",
    "clean", "rebase", "filter-branch", "filter-repo", "update-ref", "reflog",
    "branch", "tag", "push", "commit", "rm", "gc", "prune", "config", "remote", "notes",
    "fetch", "pull", "mv",
}
_UNKNOWN = "\x00unknown"
# Config keys that cannot make git run a command or rewrite data. Any other key
# set with `git config` or `git -c` asks: core.hooksPath, core.fsmonitor,
# core.pager, core.sshCommand, diff.external, alias.* and friends turn a later
# "safe" `git status` into arbitrary command execution.
_BENIGN_CONFIG = re.compile(
    r"(user\.(name|email|signingkey)|author\.(name|email)|committer\.(name|email)"
    r"|color\..*|advice\..*|init\.defaultbranch|core\.(autocrlf|safecrlf|quotepath|eol"
    r"|ignorecase|filemode)|commit\.gpgsign|tag\.gpgsign|pull\.(rebase|ff)"
    r"|push\.(default|autosetupremote)|fetch\.prune|merge\.conflictstyle"
    r"|log\..*|format\.pretty|i18n\..*|safe\.directory)",
    re.IGNORECASE,
)
# Environment variables that point git at other config, commands or repos.
_RISKY_GIT_ENV = re.compile(
    r"\bGIT_(CONFIG\w*|SSH\w*|PAGER|EXTERNAL_DIFF|EXEC_PATH|EDITOR|SEQUENCE_EDITOR"
    r"|ASKPASS|PROXY_COMMAND|DIR|WORK_TREE|INDEX_FILE|OBJECT_DIRECTORY|TEMPLATE_DIR)\b"
)
_CONFIG_READ_FLAGS = {
    "--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list",
    "--show-origin", "--show-scope", "--name-only", "-e", "--edit",
}
# A backslash used as a Windows path separator (followed by a path character),
# as opposed to an escape of a quote, `$`, a backtick or another backslash.
_WIN_BACKSLASH = re.compile(r"\\(?=[\w.-])")
# A git command word inside an argument of some other command.
_GIT_WORD = re.compile(r"(?<![\w.-])git(?:\.exe)?(?![\w.-])", re.IGNORECASE)
# Commands that treat a `git` word as data, not as something to run: text
# tools, navigation, and package managers (`pip install git+https://...`).
# Their arguments are still scanned for `git <subcommand>` (`uv run git stash`),
# but a bare mention does not ask.
_DATA_COMMANDS = {
    "echo", "printf", "write-host", "write-output", "grep", "egrep", "fgrep", "rg",
    "ag", "ack", "select-string", "cat", "type", "less", "more", "head", "tail", "wc",
    "ls", "dir", "tree", "stat", "file", "which", "where", "cd", "pushd", "popd",
    "mkdir", "touch", "pip", "pip3", "uv", "pipx", "poetry", "npm", "pnpm", "yarn",
    "bun", "cargo", "go", "gem", "brew", "apt", "apt-get", "choco", "winget", "scoop",
}
# Commands that only print their arguments.
_PRINTERS = {"echo", "printf", "write-host", "write-output"}
# Recursion bound for nested inline code (a token re-split into tokens).
_MAX_DEPTH = 3
# Words that run the rest of the command line (stripped before classifying).
_WRAPPERS = {
    "command", "env", "sudo", "doas", "nohup", "time", "exec", "nice", "ionice",
    "xargs", "stdbuf", "timeout", "builtin", "chronic", "unbuffer",
}
# `$(...)`, `<(...)`, `>(...)` and backticks run their contents.
_SUBSTITUTION = re.compile(r"[$<>]\(([^()]*)\)|`([^`]*)`")
# Interpreters whose inline code (`bash -c "..."`, `pwsh -Command "..."`,
# `python -c "..."`) is classified like a script body.
_INTERPRETERS = {
    "bash", "sh", "zsh", "dash", "fish", "pwsh", "powershell", "cmd",
    "python", "python3", "py", "node", "perl", "ruby",
}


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


def _runs_code(word: str) -> bool:
    name = Path(word.strip("\"'")).name.lower()
    for ext in (".exe", ".cmd", ".bat"):
        name = name.removesuffix(ext)
    return (name in {"git", "eval"} or name in _INTERPRETERS or name in _WRAPPERS
            or bool(re.fullmatch(r"python3(\.\d+)?", name)))


def _strip_wrappers(words: list[str]) -> list[str]:
    """Drop leading env assignments and command wrappers (``GIT_X=1``, ``env``,
    ``sudo -u x``, ``nohup``, ``timeout 10``, ``xargs -0``...) with their
    options, so the command they run is what gets classified."""
    while words:
        head = words[0]
        if "=" in head and not head.startswith("-"):
            words = words[1:]
        elif Path(head).name.lower() in _WRAPPERS:
            # A wrapper's options may take values (`sudo -u bob`, `nice -n 5`),
            # so jump to the next word that runs something we classify. Over-
            # matching (`xargs echo git stash`) only over-asks.
            rest = words[1:]
            nxt = next((i for i, w in enumerate(rest) if _runs_code(w)), None)
            words = rest[nxt:] if nxt is not None else []
        else:
            break
    return words


def _git_argv(words: list[str]) -> list[str] | None:
    """The argv after ``git`` and its global options, or None if ``words`` is
    not a git invocation."""
    words = _strip_wrappers(words)
    if not words or Path(words[0]).name.lower() not in {"git", "git.exe"}:
        return None
    rest = words[1:]
    while rest and rest[0].startswith("-"):
        opt = rest.pop(0)
        value = opt.split("=", 1)[1] if "=" in opt else ""
        if opt in _GLOBAL_OPTS_WITH_VALUE and rest:
            value = rest.pop(0)
        if opt.startswith(("-c", "--config-env")):
            key = value.split("=", 1)[0]
            if not _BENIGN_CONFIG.fullmatch(key):
                # A config set right here (an alias, core.pager, core.fsmonitor,
                # core.sshCommand, ...) can make this git run anything.
                return [_UNKNOWN]
    return rest


def _classify_argv(
    argv: list[str], is_branch: "Callable[[str], bool] | None" = None
) -> GitKind | None:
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
        # Creating a branch or detaching is safe, and so is switching to an
        # existing local branch (git refuses to clobber local edits). Any other
        # positional may be a path (`git checkout file.py` restores it from the
        # index, discarding edits), so it asks.
        if flags & {"-b", "-B", "--orphan", "--detach"} or args == ["-"]:
            return None
        if (len(args) == 1 and not args[0].startswith("-")
                and is_branch is not None and is_branch(args[0])):
            return None
        if flags & {"-f", "--force", "-p", "--patch"} or any(not a.startswith("-") for a in args):
            return "destructive"
        return None
    if sub == "restore":
        # `restore --staged` only unstages; restoring the worktree discards edits.
        return None if flags & {"--staged", "-S"} and not flags & {"--worktree", "-W"} else "destructive"
    if sub == "switch":
        # Unlike checkout, switch never takes paths and refuses to clobber local
        # edits unless forced.
        return "destructive" if flags & {"-f", "--force", "--discard-changes"} else None
    if sub == "worktree":
        return "destructive" if args[:1] == ["remove"] and flags & {"-f", "--force"} else None
    if sub == "submodule":
        return "destructive" if args[:1] == ["deinit"] and flags & {"-f", "--force"} else None
    if sub == "clean":
        return "destructive" if any(a.startswith("-") and "n" not in a.lstrip("-") and a != "--dry-run" for a in args) else None
    if sub == "rebase":
        # Abandoning a rebase restores the pre-rebase state, like merge --abort.
        return None if flags & {"--abort", "--quit"} else "destructive"
    if sub in {"filter-branch", "filter-repo", "update-ref"}:
        return "destructive"
    if sub == "reflog":
        return "destructive" if args[:1] in (["expire"], ["delete"]) else None
    if sub == "branch":
        # -d refuses an unmerged branch, so only the forcing forms lose work.
        return "destructive" if flags & {"-D", "-M", "-f", "--force"} else None
    if sub == "tag":
        return "destructive" if flags & {"-d", "--delete", "-f", "--force"} else None
    if sub == "push":
        return None if flags & {"--dry-run", "-n"} else "destructive"
    if sub == "commit":
        return "destructive" if "--amend" in flags else "commit"
    if sub == "rm":
        return "destructive" if flags & {"-f", "--force"} else None
    if sub == "config":
        # Reads are safe; setting or unsetting a key that can run commands
        # (hooksPath, fsmonitor, pager, aliases ...) asks.
        if flags & {"-e", "--edit"}:
            return "destructive"
        if flags & _CONFIG_READ_FLAGS:
            return None
        positional = [a for a in args if not a.startswith("-")]
        writes = len(positional) >= 2 or flags & {
            "--unset", "--unset-all", "--add", "--replace-all", "--rename-section",
            "--remove-section"}
        if not writes:
            return None
        key = positional[0] if positional else ""
        return None if _BENIGN_CONFIG.fullmatch(key) else "destructive"
    if sub == "remote":
        return "destructive" if args[:1] in (
            ["remove"], ["rm"], ["set-url"], ["rename"], ["prune"], ["set-head"]) else None
    if sub == "notes":
        return "destructive" if args[:1] in (["remove"], ["prune"], ["edit"], ["add"]) and (
            args[:1] != ["add"] or flags & {"-f", "--force"}) else None
    if sub == "mv":
        # -f overwrites an existing destination file.
        return "destructive" if flags & {"-f", "--force"} else None
    if sub in {"fetch", "pull"}:
        # A refspec with a destination (`+main:main`, `HEAD~5:main`) or a
        # forced fetch rewrites local branches; a plain fetch/pull does not.
        positional = [a for a in args if not a.startswith("-")]
        if flags & {"-f", "--force"} or any(":" in a or a.startswith("+") for a in positional[1:]):
            return "destructive"
        return None
    if sub in _SAFE_SUBCOMMANDS or sub.startswith("-"):
        return None  # `git --version`, `git -h`
    return "destructive"


def _riskiest(kinds: set[GitKind]) -> GitKind | None:
    if "destructive" in kinds:
        return "destructive"
    return "commit" if "commit" in kinds else None


def _script_kinds(text: str, _depth: int = 0) -> set[GitKind]:
    """Git kinds inside a script body: shell lines, quoted ``"git ..."``
    strings (``subprocess.run("git stash", shell=True)``) and argv lists
    (``["git", "commit", "-m", msg]``)."""
    kinds: set[GitKind] = set()
    if (k := classify_git(text, _depth=_depth)) is not None:
        kinds.add(k)
    for s in _QUOTED_GIT.findall(text):
        if (k := classify_git(s, _depth=_depth)) is not None:
            kinds.add(k)
    for body in _GIT_LIST.findall(text):
        if (k := _classify_argv(_QUOTED.findall(body))) is not None:
            kinds.add(k)
    return kinds


def _interpreter(words: list[str]) -> bool:
    words = _strip_wrappers(words)
    name = Path(words[0].strip("\"'")).name.lower() if words else ""
    if name == "eval":
        return True
    for ext in (".exe", ".cmd", ".bat"):
        name = name.removesuffix(ext)
    return name in _INTERPRETERS or bool(re.fullmatch(r"python3(\.\d+)?", name))


def _scan_other(words: list[str], command: str, depth: int) -> set[GitKind]:
    """Git reached through a command this module does not model (``watch``,
    ``find -exec``, ``strace``, ``ksh -c "..."``, ``$G stash``). Rather than
    list every runner, any ``git`` word in such a command is classified from
    where it appears; a variable used as the command asks if git is mentioned."""
    words = _strip_wrappers(words)
    if not words:
        return set()
    head = words[0].strip("\"'")
    if head.startswith("$") or head.startswith("${"):
        return {"destructive"} if _GIT_WORD.search(command) else set()
    if Path(head).name.lower() in _PRINTERS:
        return set()
    kinds: set[GitKind] = set()
    for i, tok in enumerate(words[1:], 1):
        if Path(tok.strip("\"'")).name.lower() in {"git", "git.exe"}:
            argv = _git_argv(words[i:])
            # Only a real subcommand counts here: `grep -rn git README.md`
            # searches for the word, it does not run git. (An alias run through
            # another command is not caught; a direct `git <alias>` is.)
            if argv and (argv[0] in _RISKY_SUBCOMMANDS or argv[0] == _UNKNOWN):
                kind = _classify_argv(argv)
                if kind is not None:
                    kinds.add(kind)
        elif _GIT_WORD.search(tok) and any(c in tok for c in " '\";\n"):
            # Only a multi-word token is inline code worth reading; a single
            # word (`git+https://...` for pip) is data.
            if depth >= _MAX_DEPTH:
                # Too deeply nested to read reliably: a git mention asks.
                kinds.add("destructive")
            else:
                kinds |= _script_kinds(tok, depth + 1)
    return kinds


def _unexplained_git(words: list[str]) -> bool:
    """Whether a non-git command mentions git in a way nothing above parsed.
    A data command (grep, echo, pip ...) may mention git freely unless the
    segment also substitutes a command, whose contents run."""
    text = " ".join(words)
    if not _GIT_WORD.search(text):
        return False
    stripped = _strip_wrappers(words)
    head = Path(stripped[0].strip("\"'")).name.lower() if stripped else ""
    for ext in (".exe", ".cmd", ".bat"):
        head = head.removesuffix(ext)
    substitutes = any(m in text for m in ("$(", "<(", ">(", "`"))
    if substitutes:
        return True
    if head in _DATA_COMMANDS:
        return False
    # A git word followed by a real subcommand was classified by _scan_other
    # (`watch git status` is a parsed, safe invocation).
    # Every mention must be a parsed invocation; look inside inline code too
    # (`bash -c "git status"`). One unexplained mention asks.
    flat = " ".join(stripped).split()
    parsed = 0
    for i, w in enumerate(flat):
        if Path(w.strip("\"'")).name.lower() in {"git", "git.exe"}:
            argv = _git_argv(flat[i:])
            if not (argv and (argv[0] in _SAFE_SUBCOMMANDS or argv[0] in _RISKY_SUBCOMMANDS)):
                return True
            parsed += 1
    return parsed < len(_GIT_WORD.findall(text))


def classify_git(
    command: str,
    read_script: "Callable[[str], str | None] | None" = None,
    is_branch: "Callable[[str], bool] | None" = None,
    *,
    _depth: int = 0,
) -> GitKind | None:
    """The riskiest git kind in ``command`` (destructive > commit), or None.

    ``read_script`` maps a word of the command to a script file's text (or
    None); every word ending in a script suffix is looked up, and git inside
    the script counts as if typed on the command line. ``is_branch`` tells a
    local branch from a path for ``git checkout <name>``. A backstop, not a
    boundary: git reached some other way (an alias, a binary) is not seen.
    """
    kinds: set[GitKind] = set()
    if _RISKY_GIT_ENV.search(command or "") and _GIT_WORD.search(command or ""):
        return "destructive"
    if _depth > _MAX_DEPTH:
        return "destructive" if _GIT_WORD.search(command or "") else None
    for a, b in _SUBSTITUTION.findall(command or ""):
        if (k := classify_git(a or b, read_script, _depth=_depth + 1)) is not None:
            kinds.add(k)
    # Tokenize twice and keep the riskier verdict: bash (the coder's
    # interpreter) treats a backslash as an escape, a Windows shell keeps it as
    # a path separator (`git checkout src\new\file.py`). The second pass keeps
    # path-style backslashes literal but still honors quotes (a full non-POSIX
    # split mis-read `-c user.name="Ziro Coder"` and over-asked).
    for text in (command or "", _WIN_BACKSLASH.sub(r"\\\\", command or "")):
        try:
            segments = _segments(text, posix=True)
        except ValueError:
            # Unbalanced quotes: no reliable argv. Asking is the safe answer.
            if re.search(r"\bgit\b", command or ""):
                return "destructive"
            continue
        # The branch exemption (`git checkout <branch>` is safe) holds only for a
        # command that is exactly `git checkout <name>`: anything before it (a
        # `cd`, `git branch -m`, a wrapper) or a repo-redirecting option or env
        # var (`-C`, `--git-dir`, `GIT_DIR=`) can change what `<name>` means by
        # the time git runs, so there the checkout asks.
        lone = len(segments) == 1 and len(segments[0]) >= 2 and (
            Path(segments[0][0]).name.lower() in {"git", "git.exe"}
            and segments[0][1] == "checkout")
        for words in segments:
            argv = _git_argv(words)
            if argv is not None and (
                kind := _classify_argv(argv, is_branch if lone else None)
            ) is not None:
                kinds.add(kind)
            if _interpreter(words):
                # Scoped to interpreters: `echo "git stash"` stays safe.
                kinds |= _script_kinds(" ".join(_strip_wrappers(words)[1:]), _depth + 1)
            if argv is None:
                seg_kinds = _scan_other(words, command, _depth)
                kinds |= seg_kinds
                if not seg_kinds and _unexplained_git(words):
                    # Fail closed: the line mentions git in a way this module
                    # did not account for (an unmodeled runner, nested
                    # substitution, a split-off subcommand). Ask.
                    kinds.add("destructive")
            if read_script is not None:
                for w in words:
                    if Path(w.strip("\"'")).suffix.lower() in _SCRIPT_SUFFIXES:
                        body = read_script(w.strip("\"'"))
                        if body:
                            kinds |= _script_kinds(body, _depth + 1)
    return _riskiest(kinds)


_SCRIPT_MAX_BYTES = 256_000


def script_reader(config: "Mapping[str, Any] | None", cwd: object = None) -> Callable[[str], str | None]:
    """A ``read_script`` for :func:`classify_git` bound to one tool call: resolves
    a word against the call's cwd (the workspace by default), and ``tmp://`` /
    ``$ZIRO_SCRATCH`` against the thread's scratch dir. Unreadable, missing or
    oversized files read as None, and so do a network path (looking at one connects
    to its host) and anything but a regular file (a device or a pipe never ends)."""
    from ziro.core.paths import resolve_scratch_dir, resolve_workspace_root
    from ziro.fs.tools import is_network_path, links_to_network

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
            if is_network_path(str(path)) or links_to_network(path) or not stat.S_ISREG(path.stat().st_mode):
                return None
            with path.open("rb") as f:
                data = f.read(_SCRIPT_MAX_BYTES + 1)
            return None if len(data) > _SCRIPT_MAX_BYTES else data.decode("utf-8", errors="replace").replace("\r\n", "\n")
        except (OSError, ValueError):
            return None

    return read


def _git(cwd: Path, *args: str) -> str | None:
    """stdout of ``git <args>`` in ``cwd``, or None when git failed (missing
    git, not a repo, a held index lock, a timeout)."""
    try:
        cp = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", *args], cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return cp.stdout.strip() if cp.returncode == 0 else None


def branch_checker(cwd: Path) -> Callable[[str], bool]:
    """An ``is_branch`` for :func:`classify_git`: whether ``name`` is a local
    branch of the repo at ``cwd``. Any failure reads as "not a branch", so the
    checkout still asks."""
    def is_branch(name: str) -> bool:
        if name.startswith("-"):
            return False
        return _git(cwd, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}") is not None

    return is_branch


def change_summary(cwd: Path, *, max_chars: int = 600) -> str:
    """``git status --short`` plus ``git diff --stat HEAD`` for the approval
    prompt, so the user sees what a commit or discard would touch. A failed
    ``git status`` says so instead of looking like a clean tree."""
    status = _git(cwd, "status", "--short")
    if status is None:
        return "(git status unavailable: not a repository, git missing, or the index is locked)"
    stat = _git(cwd, "diff", "--no-ext-diff", "--no-textconv", "--stat", "HEAD") or ""
    text = "\n".join(p for p in (status, stat) if p) or "(no uncommitted changes)"
    if len(text) > max_chars:
        text = text[:max_chars] + "\n[...truncated]"
    return text
