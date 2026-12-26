"""Command rules: what a shell command does, and what to do about it (F06 overlay).

``permissions.commands`` lets any agent run routine commands freely and stop before
sensitive ones. :func:`judge` sorts every part of a command line into a category
(``read``, ``write``, ``delete``, ``install``, ``network``, ``secrets``, ``system``,
``outside``, ``other``), maps each to its configured action and returns the riskiest.
:func:`command_verdict` is the one entry point every path that starts a shell command
uses. The rules are fixed on purpose: a model judging commands could be talked round
by the same injected text that asked for the command.

This is a BACKSTOP, NOT A BOUNDARY. It reads text; it does not run or contain
anything. Code can be hidden from it (a string built at run time, a module a script
imports, a build file, a program it does not know), so ``other`` is sandboxed by
default and a real boundary needs ``shell.mode: sandbox``. When unsure it asks.

The git overlay (``git.py``) is separate and unchanged; its word splitter, git
classifier and script reader are reused here. :func:`_scan` runs first because that
splitter does not know redirects, here-documents, comments or nested ``$(...)``.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from ziro.permissions.git import (
    _SAFE_SUBCOMMANDS,
    _SCRIPT_SUFFIXES,
    _WIN_BACKSLASH,
    _classify_argv,
    _git_argv,
    _segments,
    script_reader,
)
from ziro.permissions.models import CommandAction, CommandRule, CommandRules, PermissionPolicy

if TYPE_CHECKING:
    from ziro.modes.models import ModeSpec
    from ziro.tools.shell_models import ShellConfig

ReadScript = Callable[[str], "str | None"]

RANK: dict[CommandAction, int] = {"allow": 0, "sandbox": 1, "ask_once": 2, "ask": 3, "deny": 4}
# Mildest first: of two parts with the same action, the prompt names the later one.
_SEVERITY = ("read", "write", "rule", "other", "install", "network", "outside", "delete", "system", "secrets")
SENSITIVE = ("delete", "install", "network", "secrets", "system", "outside")
WHY = {
    "read": "This command only reads files",
    "write": "This command changes files in the project",
    "delete": "This command deletes or overwrites files",
    "install": "This command installs or runs packages",
    "network": "This command connects to the network",
    "secrets": "This command reads passwords, keys or other secrets",
    "system": "This command changes the system or controls other programs",
    "outside": "This command writes outside the project",
    "other": "This is not a command Ziro recognises",
    "rule": "One of your command rules covers this command",
}
# Config keys of a child run and of one shell call (plain data in ``configurable``).
PARENT_COMMANDS_KEY = "parent_command_rules"
FORCE_SANDBOX_KEY = "shell_force_sandbox"
# Grant key suffix of an ``ask_once`` approval, one per category (or user rule), so it
# never approves a sensitive command or the shell tool itself.
COMMAND_GRANT_SUFFIX = "#command-"

_MAX_DEPTH = 4
_MAX_COMMANDS = 3000  # simple commands judged per call: a script that calls itself must end
_PART_MAX = 200


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


_READ = _names("""
ls ll dir vdir cat bat head tail less more wc nl tac rev cut paste join column fold fmt expand unexpand tr comm cmp
diff sdiff colordiff od hexdump strings file stat du df tree pwd dirs echo printf true false test [ [[ : sleep wait
date cal uname hostname whoami id groups who w uptime ps top free lscpu lsblk nproc locale tty arch which where
whereis type basename dirname realpath readlink seq expr factor md5sum sha1sum sha256sum sha512sum shasum cksum b2sum
base64 base32 jq grep egrep fgrep ag ack man help clear cls tput getconf ldd nm size pdfinfo pdffonts mediainfo ffprobe
exit return break continue shift unset let shopt umask jobs read popd dirs ver tasklist systeminfo findstr fc
get-childitem gci get-content gc select-string sls get-item gi get-itemproperty gp get-location gl test-path
resolve-path measure-object measure select-object select where-object ? foreach-object % sort-object group-object
group format-table ft format-list fl format-wide write-output write write-host write-error write-verbose get-process
gps get-command gcm get-help get-date get-member gm convertto-json convertfrom-json convertto-csv convertfrom-csv
import-csv compare-object compare out-string out-null out-host get-filehash join-path split-path get-service get-host
get-random get-unique start-sleep get-acl get-psdrive set-location sl push-location pop-location
""")
# Writers whose every path is an output (or may become one).
_WRITE_ALL = _names("""
mkdir md touch tee ln mkfifo split csplit patch gzip gunzip bzip2 bunzip2 xz unxz zstd zip unzip tar 7z cpio pandoc
pdftotext pdftoppm pdfimages pdftohtml pdfunite pdfseparate pdfcrop qpdf convert magick mogrify ffmpeg dot xxd iconv
uniq new-item ni expand-archive compress-archive
""")
_WRITE_LAST = _names("cp copy copy-item cpi xcopy robocopy rsync")
_WRITE_PS = _names("set-content add-content ac out-file tee-object export-csv")
# Options that make a file tool run a program. GNU tools accept any unambiguous abbreviation of a long option.
_RUNS_PROGRAM = {name: re.compile(rx) for name, rx in {
    "split": r"--f", "zip": r"-\w*T|--unz", "pandoc": r"-[FLd]|--fi|--lu|--def|--pdf-engine=.*[/\\]",
    "tar": r"-?[A-Za-z]*[IF]|--to-c|--checkpoint-a|--us|--inf|--new|--rs|--rm",
    "rsync": r"-[A-Za-z]*e|--rs", "sort": r"--comp", "bat": r"--pager", "ack": r"--pager", "ag": r"--pager",
}.items()}
_CMD_NAMES = _names("copy xcopy robocopy move ren rename")
_MOVE = _names("mv move move-item mi ren rename rename-item rni")
_DELETE = _names("""
rm rmdir unlink shred srm truncate wipe trash trash-put del erase rd remove-item ri rimraf clear-content clc
clear-item clear-recyclebin remove-itemproperty
""")
_NETWORK = _names("""
curl wget ssh scp sftp ftp tftp telnet nc ncat netcat socat nmap ping dig nslookup host whois traceroute tracert
mosh gh glab aws gcloud gsutil az kubectl helm terraform heroku vercel netlify psql mysql mongosh redis-cli
http https xh aria2c axel yt-dlp youtube-dl lynx w3m links rclone s3cmd ngrok cloudflared wkhtmltopdf mail sendmail
invoke-webrequest iwr invoke-restmethod irm start-bitstransfer test-netconnection test-connection
resolve-dnsname bitsadmin certutil send-mailmessage enter-pssession new-pssession ssh-copy-id openssl
""")
_SYSTEM = _names("""
sudo doas su runas systemctl service launchctl sc net netsh useradd userdel usermod groupadd adduser deluser passwd
chsh visudo chmod chown chgrp chattr setfacl icacls cacls takeown kill pkill killall taskkill stop-process spps reg
regedit regsvr32 rundll32 mshta wmic schtasks at batch crontab shutdown reboot halt poweroff mount umount mkfs fdisk
diskpart format bcdedit vssadmin dd sysctl iptables ufw modprobe insmod setx defaults osascript nsenter chroot unshare
docker podman nerdctl loginctl cmdkey register-scheduledtask unregister-scheduledtask new-service set-service
start-service stop-service restart-service set-executionpolicy set-itemproperty new-itemproperty restart-computer
stop-computer new-localuser set-acl add-type gpasswd pg_ctl swapoff swapon
""")
_INSTALL = _names("""
npx uvx pnpx bunx pipx easy_install apt apt-get aptitude dnf yum pacman zypper apk brew choco winget scoop snap
flatpak install-module install-package install-script update-module dpkg rpm msiexec ensurepip gem
""")
_SECRETS = _names("pass security secret-tool")
_BY_NAME: dict[str, str] = {
    **dict.fromkeys(_SECRETS, "secrets"),
    **dict.fromkeys(_READ, "read"), **dict.fromkeys(_DELETE, "delete"), **dict.fromkeys(_NETWORK, "network"),
    **dict.fromkeys(_SYSTEM, "system"), **dict.fromkeys(_INSTALL, "install")}
# Everyday words that are also command names: not evidence when seen in unknown text.
_AMBIGUOUS = _names("host http https links service format mount at batch net sc ri rd reg mail halt gem trash wipe "
                    "defaults docker dot openssl snap aws az truncate su pass security")
_MENTION = {n: c for n, c in _BY_NAME.items() if c != "read" and n not in _AMBIGUOUS}

# Package managers judged by subcommand. The first set reads, the second installs; the rest is ``other``.
_PACKAGE = {
    "pip": ("list show freeze check help config debug inspect", "install uninstall download wheel"),
    "npm": ("ls list ll root prefix bin help explain", "install i ci add exec x update up upgrade uninstall un rm "
            "remove create init link rebuild install-test it dedupe prune"),
    "uv": ("tree version help", "add remove sync pip tool x lock python self venv"),
    "poetry": ("show check env version", "add remove install update lock self"),
    "conda": ("list info env search", "install create update remove run upgrade"),
    "cargo": ("tree metadata", "install add update remove uninstall fetch"),
    "go": ("version env list doc vet", "install get mod"),
    "composer": ("show", "install require update remove global create-project"),
    "bundle": ("list show", "install update add exec"),
    "dotnet": ("--info", "add tool restore workload nuget"),
    "deno": ("info", "install add cache"),
}
_PACKAGE_ALIAS = {"pip3": "pip", "pnpm": "npm", "yarn": "npm", "bun": "npm", "mamba": "conda", "micromamba": "conda",
                  "pdm": "poetry", "rye": "poetry", "bundler": "bundle"}
_PACKAGE_NETWORK = _names("view info search publish login audit outdated whoami owner token adduser")
_INSTALL_READ = _names("list search show info status policy depends -l -qa -q outdated leaves ls")

# Commands that run the rest of the line: their options that take a value, then how many words to skip.
_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "sudo": (_names("-u -g -h -p -C -T -r -t -U -D -R --user --group"), 0), "doas": (_names("-u -C"), 0),
    "env": (_names("-u -C --unset --chdir"), 0), "command": (frozenset(), 0), "builtin": (frozenset(), 0),
    "nohup": (frozenset(), 0), "time": (_names("-f -o"), 0), "exec": (_names("-a"), 0), "nice": (_names("-n"), 0),
    "ionice": (_names("-c -n -p"), 0), "timeout": (_names("-s -k --signal --kill-after"), 1),
    "gtimeout": (_names("-s -k"), 1), "stdbuf": (_names("-i -o -e"), 0), "setsid": (frozenset(), 0),
    "xargs": (_names("-I -n -P -d -L -s -E -a --max-args --max-procs --delimiter --arg-file"), 0),
    "watch": (_names("-n --interval"), 0), "strace": (_names("-e -o -p -s -u -E"), 0), "ltrace": (_names("-e -o"), 0),
    "chronic": (frozenset(), 0), "unbuffer": (frozenset(), 0), "winpty": (frozenset(), 0),
    "busybox": (frozenset(), 0), "toybox": (frozenset(), 0), "flock": (_names("-w -E"), 1),
    "caffeinate": (_names("-t -w"), 0), "coproc": (frozenset(), 0), "parallel": (_names("-j -a -S"), 0),
    "call": (frozenset(), 0), "start": (frozenset(), 0), "start-process": (_names("-WorkingDirectory"), 0),
    "saps": (frozenset(), 0), "catchsegv": (frozenset(), 0), "script": (_names("-c"), 0),
    "ld.so": (frozenset(), 0),
}
_SHELLS = _names("bash sh zsh dash fish ksh ash mksh tcsh csh rbash")
_POWERSHELL = _names("powershell pwsh")
_LANGUAGES = _names("python py pypy node nodejs perl ruby php rscript r lua deno bun osascript tclsh julia groovy ts-node tsx")
_KEYWORDS = _names("then do else elif if while until ! { } fi done esac time @")
_SCRIPTS = _SCRIPT_SUFFIXES | {".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php", ".r", ".lua", ".ksh", ".awk", ".sed"}
_SYSTEM_BINS = re.compile(
    r"^(/usr(/local)?|/mingw64|/opt/homebrew)?/s?bin/$|^([a-z]:|/[a-z])/(windows/(system32|syswow64)"
    r"(/windowspowershell/v1\.0)?|program files( \(x86\))?/git/(usr/|mingw64/)?bin)/$", re.IGNORECASE)
_DEVICES = _names("/dev/null /dev/stdout /dev/stderr /dev/stdin /dev/tty nul nul: con $null -")
_CONTROL_DIRS = {".git", ".ziro", ".claude"}  # files here decide what runs later
# Environment variables that change which program a later "safe" command is.
_LOADER_VARS = re.compile(
    r"^(PATH|IFS|ENV|BASH_ENV|SHELLOPTS|PROMPT_COMMAND|PAGER|EDITOR|VISUAL|\w*_PAGER|LD_\w+|DYLD_\w+|PYTHON\w+"
    r"|NODE_OPTIONS|NODE_PATH|PERL5\w+|RUBY\w+|GIT_\w+|LESSOPEN|LESSCLOSE)$")
_ASSIGN = re.compile(r"^([A-Za-z_]\w*)(\+?)=(.*)$", re.DOTALL)
_URL = re.compile(r"\b(?:https?|ftps?|wss?|sftp|ssh)://", re.IGNORECASE)

_SECRET_PATH = re.compile(
    r"(?:^|[/\\:=@'\"\s(])(?:\.env(?:\.(?!example|sample|template|dist)[\w-]+)?|id_(?:rsa|dsa|ecdsa|ed25519)"
    r"|[._]netrc|\.npmrc|\.pypirc|\.pgpass|\.git-credentials|\.htpasswd|credentials(?:\.(?:json|ya?ml|ini|csv|toml))?"
    r"|secrets?\.(?:ya?ml|json|toml|enc|env|ini)|custom_providers\.json"
    r"|[\w.-]+\.(?:pem|key|p12|pfx|kdbx|ppk|jks|keystore))(?=$|[/\\'\"\s):,;])"
    r"|(?:^|[/\\~])\.(?:ssh|aws|gnupg|kube|azure)(?:[/\\]|$)|\.docker[/\\]config\.json|\.config[/\\](?:gh|gcloud)\b"
    r"|/etc/(?:shadow|gshadow|sudoers|master\.passwd)|/proc/[^/\s]+/environ|^env:", re.IGNORECASE)
_SECRET_GLOBS = (".env", ".env.local", "id_rsa", "id_ed25519", ".netrc", ".npmrc", ".git-credentials", "credentials")
_SECRET_NAME = r"[A-Z0-9_]*(?:API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|PRIVATE_KEY|ACCESS_KEY|CREDENTIAL)[A-Z0-9_]*"
_SECRET_VAR = re.compile(rf"\$(?:\{{)?(?:(?i:env):)?{_SECRET_NAME}\b|%{_SECRET_NAME}%")
# Commands that name files without reading them.
_NAMES_ONLY = _names("ls ll dir vdir test [ [[ stat basename dirname realpath readlink echo printf touch mkdir "
                     "which where get-childitem gci test-path write-host write-output tree")
# Commands whose first plain argument is a program or a pattern, not a file.
_PROGRAM_FIRST = _names("grep egrep fgrep rg ag ack sed awk gawk mawk jq yq select-string sls findstr")

# Repeats are bounded: a hostile script must not stall the check. Best-effort signs inside inline code and script files, any language.
_NET_LIBS = (r"socket|requests|urllib(?!\.parse)(?:\.request|3|2)?|httpx|aiohttp|http\.client|ftplib|smtplib|poplib"
             r"|imaplib|telnetlib|paramiko|websockets?|socketserver|http\.server|xmlrpc|boto3|huggingface_hub|yt_dlp"
             r"|axios|node-fetch|undici|net/http|open-uri|LWP")
_MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("network", re.compile(
        rf"\b(?:import|from|use)\b[^\n;]{{0,300}}?(?<![\w.])(?:{_NET_LIBS})\b"
        rf"|(?:require|import|__import__|import_module)\s*\(\s*['\"](?:node:)?(?:{_NET_LIBS}|https?|net|dgram|tls|http2)['\"]"
        r"|\burlopen\b|\burlretrieve\b|(?<![.\w])fetch\s*\(|\bXMLHttpRequest\b|\bNet::HTTP\b|\bWebClient\b|\bHttpClient\b"
        r"|\bTcpClient\b|\bIO::Socket\b|\bfsockopen\b|\bcurl_exec\b|\brequests\.(?:get|post|put|request|Session)\b"
        r"|\bread_\w+\(\s*r?['\"]https?://|/dev/tcp/")),
    ("delete", re.compile(
        r"\bos\.(?:remove|unlink|rmdir|removedirs|truncate|rename|replace)\b|\bshutil\.(?:rmtree|move)\b|\brmtree\b"
        r"|\bfrom\s+os\s+import\b[^\n;]{0,300}\b(?:remove|unlink|rmdir|rename|replace)\b|\.unlink\s*\(|\.rmdir\s*\("
        r"|\bunlink(?:Sync)?\b|\brmSync\b|\brmdirSync\b|\bfs(?:\.promises)?\.(?:rm|truncate)\b|\brimraf\b|\bsend2trash\b"
        r"|\bFile\.delete\b|\bFileUtils\.(?:rm|mv)|::Delete\b|\bRemove-Item\b", re.IGNORECASE)),
    ("install", re.compile(
        r"\bpip3?\b['\",\s]{1,6}(?:install|download)\b|\bimport\s+pip\b|\bensurepip\b|\bpip\.main\b"
        r"|\bnpm\b['\",\s]{1,6}(?:install|i|ci|exec)\b|\bnpx\b|\buvx\b")),
    ("secrets", re.compile(
        r"\b(?:dict|print|list|str|repr|sorted|dumps|items)\s*\(\s*(?:dict\s*\(\s*)?os\.environ\s*[),]"
        r"|\bos\.environ\.(?:items|copy|values)\b|\bprocess\.env\b(?!\s*[.\[])|\bfor\b[^\n]{0,100}\bin\s+os\.environ\b"
        r"|\bkeyring\b|\bgetpass\b|\bENV\.(?:each|to_h|inspect)\b|%ENV\b"
        rf"|\benviron(?:\.get\(|\[)\s*['\"]{_SECRET_NAME}['\"]|\bgetenv\(\s*['\"]{_SECRET_NAME}['\"]"
        rf"|\bprocess\.env(?:\.|\[['\"]){_SECRET_NAME}")),
    ("system", re.compile(
        r"\bsubprocess\b|\bos\.(?:system|popen|exec\w+|spawn\w+|posix_spawn\w*|kill\w*|chmod|chown|fork|setuid)\b"
        r"|\bfrom\s+os\s+import\b[^\n;]{0,300}(?:\bsystem\b|\bpopen\b|\bexec|\bkill\b|\*)|\bchild_process\b|\bcreate_subprocess"
        r"|\bPopen\b|\bpty\.spawn\b|\bctypes\b|\bwinreg\b|(?<![.\w])system\s*\(|\.system\s*\(|\bshell_exec\b|\bproc_open\b"
        r"|\bpassthru\b|(?<![.\w])(?:exec|eval)\s*\(|\bgetattr\s*\(\s*(?:os|shutil|subprocess|__\w+)\b|\b__import__\s*\("
        r"|\bimport_module\s*\(|\bb(?:ase)?64_?decode\b[^\n]{0,300}\bexec\b|\bInvoke-Expression\b|\bdo shell script\b"
        r"|\bBun\.spawn\b|\bDeno\.(?:run|Command)\b")),
)
_QUOTED_TEXT = re.compile(r"""["']([^"'\n]{1,300})["']""")
_CODE_WRITE = re.compile(r"""\bopen\(\s*[rbf]?["']([^"'\n]+)["']\s*,\s*["'][waxr]b?\+?["']""")
_WORD = re.compile(r"[A-Za-z][\w-]*")

# Private-use characters carry what the word splitter must not see.
_SUB_L, _SUB_R, _TO, _FROM, _HERE = "\ue000", "\ue001", "\ue002", "\ue003", "\ue004"
_SUB = re.compile(f"{_SUB_L}(\\d+){_SUB_R}")
_HIDE_BASE = 0xE100
_HIDDEN = re.compile("[\ue100-\ue17f]")


def _hide(text: str, chars: str = ";&|\n#") -> str:
    return "".join(chr(_HIDE_BASE + ord(c)) if c in chars else c for c in text)


def _show(text: str) -> str:
    return _HIDDEN.sub(lambda m: chr(ord(m[0]) - _HIDE_BASE), text)


class _Scanned(NamedTuple):
    text: str  # the command for the word splitter: redirects marked, substitutions numbered
    code: list[str]  # the bodies of $(...), `...`, <(...) and >(...)
    stdin: list[str]  # here-document bodies


_ARITHMETIC = re.compile(r"[\w\s+\-*/%<>=!&|^~?:,()$\[\]{}.]*\Z")
_REDIRECT = re.compile(r"<<<|<<|<>|<&|<|>>|>\||>&|>")
_DUP = re.compile(r"\s*(?:\d+-?|-)(?=[\s;&|()<>]|\Z)")
_HEREDOC = re.compile(r"(-?)[ \t]*(\\?)(['\"]?)([\w.+-]+)\3")


def _substitution(s: str, i: int) -> tuple[str, int]:
    """The body of a ``(...)`` whose content starts at ``i``, and the index after it."""
    depth, start, quote = 1, i, ""
    while i < len(s):
        c = s[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return s[start:i], i + 1
        i += 1
    raise ValueError("unbalanced substitution")


def _is_arithmetic(body: str) -> bool:
    """Whether ``$(body)`` is ``$((...))`` arithmetic rather than a subshell."""
    if not (body.startswith("(") and body.endswith(")") and _ARITHMETIC.match(body)):
        return False
    depth = 0
    for c in body[1:-1]:
        depth += (c == "(") - (c == ")")
        if depth < 0:
            return False
    return depth == 0


def _scan(s: str) -> _Scanned:
    """Take out what the word splitter cannot read. Raises ValueError on an unbalanced command."""
    out: list[str] = []
    code: list[str] = []
    stdin: list[str] = []
    heredocs: list[tuple[str, bool, bool]] = []
    i, n = 0, len(s)

    def sub(body: str) -> str:
        code.append(body)
        return f"{_SUB_L}{len(code) - 1}{_SUB_R}"

    def dollar(i: int) -> tuple[str, int]:
        body, end = _substitution(s, i + 2)
        if _is_arithmetic(body):
            code.extend(_scan(body[1:-1].replace("<", " ").replace(">", " ")).code)
            return "0", end
        return sub(body), end

    def at_word_start() -> bool:
        return not out or out[-1][-1:].isspace() or out[-1][-1:] in (";", "&", "|", "")

    while i < n:
        c, two = s[i], s[i:i + 2]
        if c == "\\":
            if two == "\\\n":
                i += 2
                continue
            if two == "\\":
                raise ValueError("trailing backslash")
            out.append(_hide(two[1], ";&|\n#$`") if two[1] in ";&|\n#$`<>()" else two)
            i += 2
        elif c == "'":
            end = s.index("'", i + 1)
            out.append("'" + _hide(s[i + 1:end], ";&|\n#$`%") + "'")
            i = end + 1
        elif c == '"':
            i += 1
            out.append('"')
            while True:
                if i >= n:
                    raise ValueError("unbalanced quote")
                c, two = s[i], s[i:i + 2]
                if c == '"':
                    break
                if two == "\\\n":
                    i += 2
                elif c == "\\" and len(two) == 2:
                    out.append(_hide(two[1], "$`") if two[1] in "$`" else two if two[1] in '"\\' else "\\\\" + _hide(two[1]))
                    i += 2
                elif two == "$(":
                    text, i = dollar(i)
                    out.append(text)
                elif c == "`":
                    end = s.find("`", i + 1)
                    if end < 0:  # a PowerShell escape
                        i += 1
                        continue
                    out.append(sub(s[i + 1:end]))
                    i = end + 1
                else:
                    out.append(_hide(c))
                    i += 1
            out.append('"')
            i += 1
        elif two == "$(":
            text, i = dollar(i)
            out.append(text)
        elif c == "`":
            end = s.find("`", i + 1)
            if end < 0:
                i += 1  # a PowerShell escape: r`m is rm
                continue
            out.append(sub(s[i + 1:end]))
            i = end + 1
        elif two in ("<(", ">("):
            body, i = _substitution(s, i + 2)
            out.append(f"/dev/fd/{sub(body)}")
        elif c in "<>" or (c == "&" and s[i + 1:i + 2] == ">"):
            i += c == "&"
            while out and out[-1].isdigit() and len(out[-1]) == 1 and (  # the fd of `2>`
                    len(out) == 1 or out[-2][-1:].isspace() or out[-2].isdigit() or out[-2] in ";&|"):
                out.pop()
            m = _REDIRECT.match(s, i)
            assert m is not None
            op, i = m[0], m.end()
            if op == "<<":
                h = _HEREDOC.match(s, i)
                if h is None:
                    raise ValueError("unreadable here-document")
                heredocs.append((h[4], bool(h[1]), bool(h[2] or h[3])))
                i = h.end()
                out.append(" ")
                continue
            if op in (">&", "<&") and (d := _DUP.match(s, i)):
                i = d.end()
                out.append(" ")
                continue
            rest = s[i:].lstrip(" \t")
            if rest[:2] in (">(", "<("):
                out.append(" ")
                continue
            out.append(f" {_HERE if op == '<<<' else _FROM if op == '<' or op == '<&' else _TO} ")
            i = n - len(rest)
        elif c == "\n":
            i += 1
            for delim, tabs, quoted in heredocs:
                lines: list[str] = []
                while i < n:
                    end = s.find("\n", i)
                    end = n if end < 0 else end
                    line, i = s[i:end], end + 1
                    if (line.lstrip("\t") if tabs else line).rstrip("\r") == delim:
                        break
                    lines.append(line)
                body = "\n".join(lines)
                stdin.append(body)
                if not quoted:  # the shell runs substitutions inside the text
                    code.extend(_scan('"' + body.replace('"', " ") + '"').code)
            heredocs.clear()
            out.append("\n")
        elif c == "#":
            if at_word_start():
                end = s.find("\n", i)
                i = n if end < 0 else end
            else:
                out.append(_hide("#"))
                i += 1
        elif c in "()":
            out.append(" ; ")
            i += 1
        elif c in "{}" and at_word_start() and re.match(r"[{}](?=\s|;|\Z)|\{(?=[\w$-][^\s},]*\s)", s[i:i + 200]):
            out.append(" ; ")
            i += 1
        else:
            out.append(c)
            i += 1
    if heredocs:
        raise ValueError("unfinished here-document")
    return _Scanned("".join(out), code, stdin)


def _join(words: Iterable[str]) -> str:
    """Words as one line; a word holding spaces is quoted, so `npm "run x"` is not `npm run x`."""
    return " ".join(f'"{w}"' if not w or re.search(r"\s", w) else w for w in words)


def _name(word: str) -> str:
    """The command name of a head word: no folder, no ``.exe``, no cmd escapes, lower case."""
    name = re.split(r"[/\\]", word.strip("\"'").replace("^", ""))[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".com"):
        name = name.removesuffix(ext)
    return "python" if re.fullmatch(r"(python|pypy)[\d.]*w?", name) else name


class CommandJudgement(NamedTuple):
    """The verdict on one command line. ``part`` is the piece that decided it."""

    action: CommandAction
    category: str
    categories: frozenset[str]
    part: str
    grants: tuple[str, ...] = ()  # the categories (or rules) an `ask_once` approval covers
    rule: str = ""
    sandboxed: bool = False  # some part is to run in the sandbox, even if another part decided

    @property
    def why(self) -> str:
        return WHY[self.category] + (f" ({self.rule})" if self.rule else "")


class _Part(NamedTuple):
    category: str
    action: CommandAction
    text: str
    rule: str = ""


class _Judge:
    def __init__(self, rules: CommandRules, workspace: Path, scratch: Path | None, cwd: Path, read: ReadScript | None,
                 persistent: bool) -> None:
        self.rules, self.read, self.persistent = rules, read, persistent
        self.actions: dict[str, CommandAction] = rules.categories.model_dump()
        self.workspace = workspace.resolve()
        self.roots = [r.resolve() for r in (scratch, workspace) if r is not None]  # scratch may sit in a control dir
        self.base: Path | None = cwd
        self.strays: list[Path | None] = []  # folders outside the project an earlier `cd` went to
        self.env = {"ZIRO_PROJECT_ROOT": str(workspace), "HOME": str(Path.home()), "USERPROFILE": str(Path.home()),
                    **({"ZIRO_SCRATCH": str(scratch)} if scratch is not None else {}),
                    **{k: v for k in ("TMPDIR", "TEMP", "TMP") if (v := os.environ.get(k))}}
        self.vars: dict[str, str | None] = {}  # assigned in this command; None = more than one value
        self.parts: list[_Part] = []
        self.seen: set[tuple[str, str]] = set()
        self.left = _MAX_COMMANDS
        self.whole = ""

    # --- results ---

    def add(self, category: str, text: str) -> None:
        self.parts.append(_Part(category, self.actions[category], text))

    def result(self) -> CommandJudgement:
        parts = self.parts or [_Part("read", self.actions["read"], self.whole)]
        top = max(parts, key=lambda p: (RANK[p.action], _SEVERITY.index(p.category)))
        # A `sandbox` part counts too: approving the line runs all of it on the host.
        grants = dict.fromkeys(f"rule:{p.rule}" if p.rule else p.category
                               for p in parts if p.action in ("sandbox", "ask_once"))
        text = " ".join(_show(top.text).split())
        return CommandJudgement(
            top.action, top.category, frozenset(p.category for p in parts),
            text if len(text) <= _PART_MAX else text[:_PART_MAX] + "...", tuple(grants), top.rule,
            any(p.action == "sandbox" for p in parts))

    # --- text that cannot be read as commands ---

    def mention(self, text: str, shown: str) -> None:
        """Raise ``text`` (code, or something unreadable) to every sensitive category it shows signs of."""
        for w in _WORD.findall(text.replace("^", "")):
            if (cat := _MENTION.get(w.lower())) is not None:
                self.add(cat, shown)
        self.markers(text, shown)
        self.secret([text], shown)

    def markers(self, text: str, shown: str) -> None:
        for cat, rx in _MARKERS:
            if m := rx.search(text):
                self.add(cat, f"{shown} [{m[0][:60]}]")
        for quoted in _QUOTED_TEXT.findall(text):
            if _SECRET_PATH.search(quoted):
                self.add("secrets", f"{shown} [{quoted[:60]}]")
                break
        for target in _CODE_WRITE.findall(text):
            if (cat := self.target(target)) != "write":
                self.add(cat, f"{shown} [{target[:60]}]")

    def unknown(self, text: str, shown: str) -> None:
        self.add("other", shown)
        self.mention(text, shown)

    def secret(self, words: Sequence[str], shown: str, *, names_only: bool = False) -> None:
        for w in words:
            if _SECRET_VAR.search(w) and not any(f"${v}" in w or f"${{{v}" in w for v in self.vars):
                self.add("secrets", shown)
                return
            if names_only and not w.lower().startswith("env:"):
                continue
            leaf = re.split(r"[/\\:=]", w)[-1]
            globbed = re.search(r"[*?\[]", leaf) and len(re.sub(r"\[[^\]]*\]|[*?]", "", leaf)) >= 2
            if _SECRET_PATH.search(w) or (globbed and any(fnmatch.fnmatchcase(s, leaf) for s in _SECRET_GLOBS)):
                self.add("secrets", shown)
                return

    # --- paths ---

    def expand(self, word: str) -> str:
        def value(m: re.Match[str]) -> str:
            name = m[1] or m[2] or m[3] or m[4]
            if name in self.vars:
                got = self.vars[name] if name not in self.env else None  # reassigned: could be either
            else:
                got = str(self.base) if name == "PWD" and self.base else self.env.get(name) or self.env.get(name.upper())
            return m[0] if got is None else got

        word = re.sub(r"\$env:(\w+)|\$\{(\w+)\}|\$(\w+)|%(\w+)%", value, word)
        return re.sub(r"^~(?=$|[/\\])", lambda _: self.env["HOME"], word)

    def target(self, word: str) -> str:
        """The category of writing to ``word``: ``write``, ``outside``, ``system``, ``network`` or ``read`` (a device)."""
        w = _show(word).strip("\"'")
        low = w.lower()
        if low in _DEVICES or low.startswith("/dev/fd/"):
            return "read"
        if low.startswith(("/dev/tcp/", "/dev/udp/")):
            return "network"
        if low.startswith(("/dev/", "\\\\.\\", "hklm:", "hkcu:", "registry::")):
            return "system"
        w = w.replace("\\", "/")
        if m := re.search(rf"[$`%{_SUB_L}]", w):  # an unknown value: only its fixed start can be judged
            if not m.start() or ".." in w:
                return "outside"
            w = w[:m.start()]
        if re.match(r"[A-Za-z]:(?!/)", w):
            w = w[2:] or "."
        elif os.name == "nt" and (m := re.match(r"/([A-Za-z])(/|$)", w)):  # Git Bash: /c/x
            w = f"{m[1]}:/{w[3:]}"
        elif os.name != "nt" and re.match(r"[A-Za-z]:/", w):
            return "outside"
        if w.startswith("~"):
            return "outside"
        bases = [self.base] if w.startswith("/") or re.match(r"[A-Za-z]:/", w) else [self.base, *self.strays]
        worst = "write"
        for base in bases:
            where = self.where(base, w)
            if where != "write":
                worst = where
        return worst

    def where(self, base: Path | None, path: str) -> str:
        try:
            if base is None and not Path(path).is_absolute() and not path.startswith("/"):
                return "outside"
            full = ((base or self.workspace) / path).resolve()
        except (OSError, ValueError, RuntimeError):
            return "outside"
        for root in self.roots:
            if full == root or full.is_relative_to(root):
                inner = {p.lower() for p in full.relative_to(root).parts}
                return "system" if root == self.workspace and inner & _CONTROL_DIRS else "write"
        return "outside"

    def exists(self, word: str) -> bool:
        try:
            return ((self.base or self.workspace) / _show(word)).is_file()
        except (OSError, ValueError):
            return False

    def writes(self, words: Iterable[str], shown: str) -> None:
        self.add("write", shown)
        for w in words:
            value = re.sub(r"^--?[\w-]+=", "", w)
            if value.startswith("-") or _URL.match(value):
                continue  # an option, or a URL (judged as network)
            if (cat := self.target(value)) not in ("read", "write"):
                self.add(cat, shown)

    def chdir(self, args: list[str], shown: str) -> None:
        dest = next((a for a in args if a == "-" or not a.startswith("-") and a.lower() != "/d"), "~")
        dest = self.expand(dest)
        self.add("read", shown)
        inside = dest != "-" and self.target(dest) in ("write", "system")
        if not inside:
            self.strays.append(self.base if dest == "-" else None)
            if self.persistent:  # the next call would start there
                self.add("outside", shown)
        if dest == "-" or re.search(rf"[$`%{_SUB_L}]", dest):
            self.base = None
        elif self.base is not None or Path(dest).is_absolute():
            self.base = (self.base or self.workspace) / dest.replace("\\", "/")
            if not inside:
                self.strays[-1] = self.base

    # --- a command line ---

    def line(self, command: str, depth: int = 0) -> None:
        """Judge every simple command of ``command``, however it is joined or nested."""
        if not command.strip() or (key := (command, str(self.base))) in self.seen:
            return
        self.seen.add(key)
        if depth > _MAX_DEPTH or self.left <= 0:
            self.unknown(command, command)
            return
        command = re.sub("[\ue000-\uf8ff]", "?", command)
        spaced = re.sub(r"\$\{IFS[^}]*\}|\$IFS\b", " ", command).replace("\r\n", "\n")
        # Twice, like the git overlay: bash drops a backslash, a Windows shell keeps it as a folder separator.
        texts = dict.fromkeys((spaced, _WIN_BACKSLASH.sub(r"\\\\", spaced)))
        start = (self.base, list(self.strays), dict(self.vars))
        for text in texts:
            self.base, self.strays, self.vars = start[0], list(start[1]), dict(start[2])
            try:
                scanned = _scan(text)
                segments = _segments(scanned.text, posix=True)
            except ValueError:
                self.unknown(command, command)
                continue
            used: set[int] = set()
            for words in segments:
                for w in words:
                    for m in _SUB.finditer(w):
                        used.add(int(m[1]))
                        self.line(scanned.code[int(m[1])], depth + 1)
                self.segment(words, scanned, command, depth)
            for i, body in enumerate(scanned.code):  # inside a here-document or arithmetic
                if i not in used:
                    self.line(body, depth + 1)

    def segment(self, words: list[str], scanned: _Scanned, line: str, depth: int) -> None:
        plain: list[str] = []
        outputs: list[str] = []
        stdin = list(scanned.stdin)
        it = iter(words)
        for w in it:
            if w in (_TO, _FROM, _HERE):
                nxt = next(it, None)
                if nxt is None:
                    continue
                nxt = _show(self.expand(nxt))
                if w == _TO:
                    outputs.append(nxt)
                elif w == _FROM:
                    self.secret([nxt], f"< {nxt}")
                    if self.read is not None and (body := self.read(nxt)):
                        stdin.append(body)  # `bash < x.sh`, `python - < x.py`
                else:
                    stdin.append(nxt)
            else:
                plain.append(w)
        while plain and plain[0].lower() in _KEYWORDS:
            plain = plain[1:]
        shown = _SUB.sub("$(...)", _show(_join([*plain, *(x for o in outputs for x in (">", o))])))
        for o in outputs:
            cat = self.target(o)
            self.add(cat, shown)
            self.secret([o], shown)
            if (not plain or plain[0] in (":", "true")) and self.exists(o):
                self.add("delete", shown)
        if plain:
            self.simple(plain, stdin, line, depth)

    def assign(self, name: str, value: str | None) -> None:
        self.vars[name] = value if name not in self.vars or self.vars[name] == value else None

    def simple(self, raw: list[str], stdin: list[str], line: str, depth: int) -> None:
        """One simple command: assignments, then the user's rules, then what it is."""
        self.left -= 1
        if self.left < 0:
            return
        shown = _SUB.sub("$(...)", _show(_join(raw)))
        while raw and (m := _ASSIGN.match(raw[0])):
            value = self.expand(m[3])
            self.assign(m[1], None if m[2] or re.search(rf"[$`{_SUB_L}]", value) else _show(value))
            self.secret([_show(value)], shown, names_only=True)
            if _LOADER_VARS.match(m[1]):
                self.unknown(shown, shown)
            raw = raw[1:]
        if not raw:
            self.add("read", shown)
            return
        head = self.expand(raw[0])
        words = [*(head.split() if raw[0].startswith("$") and head != raw[0] else [head]), *map(self.expand, raw[1:])]
        words = [_show(w) for w in words]
        if not words:
            return
        shown = _SUB.sub("$(...)", _join(words))
        name = _name(words[0])
        rule = self.rule(words, name, shown)
        before = len(self.parts)
        if rule is not None:
            self.parts.append(_Part("rule", rule.action, shown, rule.match))
            before += 1
        own = self.classify(name, words, stdin, line, shown, depth)
        for category in own or ():
            if rule is None:
                self.add(category, shown)
        if rule is not None and own is not None:  # nothing nested: the rule answers for the whole of this command
            del self.parts[before:]

    def rule(self, words: list[str], name: str, shown: str) -> CommandRule | None:
        folded = _join([name, *words[1:]]).lower()
        for r in self.rules.rules:
            # A stricter rule also sees `/usr/bin/curl` and `CURL.exe`; a looser one must match as typed.
            if fnmatch.fnmatchcase(shown, r.match) or (
                    RANK[r.action] >= RANK["ask_once"] and fnmatch.fnmatchcase(folded, r.match.lower())):
                return r
        return None

    def classify(self, name: str, words: list[str], stdin: list[str], line: str, shown: str,
                 depth: int) -> list[str] | None:
        """The categories of one command. None when it only carried other commands, which were
        judged on their own (a user rule for the carrier never covers those)."""
        head, args = words[0], words[1:]
        low = [a.lower() for a in args]
        if re.fullmatch(r"\$_(\.\w+)+", head):  # PowerShell: a property inside a script block
            return ["read"]
        if head not in ("[", "[[", "?", "%") and re.search(rf"[$`*?\[\]{{}}%!{_SUB_L}]", head):
            self.unknown(f"{_join(words)} {line}", shown)
            return []
        folder = re.split(r"[^/\\]*$", head.replace("\\", "/"))[0]
        trusted = not folder or bool(_SYSTEM_BINS.match(folder))
        if name not in _WRAPPERS and name not in _SHELLS and low in (["--version"], ["-v"], ["--help"], ["-h"]) and trusted:
            return ["read"]
        if name in _WRAPPERS:
            self.wrapper(name, words, stdin, line, shown, depth)
            return None
        if name in _SHELLS or name in _POWERSHELL or name == "cmd":
            self.shell(name, args, stdin, line, shown, depth)
            return None
        if name in ("eval", "invoke-expression", "iex"):
            self.unknown(line, shown) if not args else self.line(" ".join(args), depth + 1)
            return None
        if name in ("trap", "alias"):
            for a in args[:1] if name == "trap" else args:
                self.line(a.split("=", 1)[-1], depth + 1)
            self.add("read", shown)
            return None
        if name in ("find", "fd", "fdfind"):
            self.find(name, args, stdin, line, shown, depth)
            return None
        if name in ("cd", "chdir", "pushd", "sl", "set-location", "push-location"):
            self.chdir(args, shown)
            return []
        if name in ("for", "select", "case", "function", "foreach"):
            if args and name in ("for", "select"):
                self.vars[args[0]] = None
            return ["read"]
        if name in _LANGUAGES:
            return self.language(name, args, stdin, line, shown, depth)
        if name in ("source", ".") or not trusted and name not in _MENTION or Path(name).suffix in _SCRIPTS:
            path = args[0] if name in ("source", ".") and args else head
            self.script(path, shown, depth)
            self.secret(args, shown)
            return ["other"]
        if _URL.search(shown) and name not in _READ and name != "git":
            self.add("network", shown)
        if name == "git":
            return self.git(words, stdin, line, shown, depth)
        files = args
        if name in _PROGRAM_FIRST and not any(a in ("-e", "-f") or a.startswith("--file") for a in args):
            first = next((i for i, a in enumerate(args) if not a.startswith("-")), len(args))
            files = args[:first] + args[first + 1:]
        self.secret(files, shown, names_only=name in _NAMES_ONLY)
        if name in _PROGRAM_FIRST:
            self.secret([a for a in args if _SECRET_VAR.search(a)], shown, names_only=True)
        return self.by_name(name, args, low, line, shown, depth)

    def by_name(self, name: str, args: list[str], low: list[str], line: str, shown: str, depth: int) -> list[str]:
        paths = [a for a in args if not a.startswith("-")]
        if name in _CMD_NAMES:  # `copy /y a b`; but in `cp a /etc` that is a folder
            paths = [p for p in paths if not re.fullmatch(r"/[A-Za-z-]{1,5}(:\S*)?", p)]
        if (runs := _RUNS_PROGRAM.get(name)) is not None:
            # Without its dash (`tar cIf`) only the first word is options.
            hit = [a for i, a in enumerate(args) if (a.startswith("-") or name == "tar" and i == 0) and runs.match(a)]
            if hit or (name == "pandoc" and re.search(r"--pdf-engine \S*[/\\]", shown)):
                self.unknown(" ".join(args), shown)
        package = _PACKAGE_ALIAS.get(name, name)
        if package in _PACKAGE:
            return self.package(package, args, line, shown, depth)
        if name in _INSTALL:
            return ["read"] if low and low[0] in _INSTALL_READ else ["install"]
        if name in ("docker", "podman", "nerdctl"):
            read = {"ps", "images", "logs", "inspect", "version", "info", "stats", "top", "diff", "port", "history"}
            return ["read"] if low and low[0] in read else ["system"]
        if name in ("export", "declare", "typeset", "readonly", "local", "set", "printenv"):
            pairs = [m for a in args if (m := _ASSIGN.match(a))]
            for m in pairs:
                self.assign(m[1], None if m[2] or re.search(rf"[$`{_SUB_L}]", m[3]) else m[3])
                if _LOADER_VARS.match(m[1]):
                    self.unknown(shown, shown)
            dump = not args or (name not in ("set", "printenv") and not pairs and any(a.startswith("-") for a in args))
            named = name in ("printenv", "set") and any(re.fullmatch(_SECRET_NAME, a) for a in args)
            return ["secrets"] if dump or named else ["read"]
        if name in _MOVE:
            moved = self.ps_paths(args) if name in ("move-item", "mi", "rename-item", "rni") else paths
            self.writes(moved, shown)
            dest = moved[-1] if moved else ""
            source = re.split(r"[/\\]", moved[0])[-1] if moved else ""
            risky = (len(moved) != 2 or re.search(rf"[$*?`%{_SUB_L}]", dest) or self.base is None
                     or self.exists(dest) or self.exists(f"{dest}/{source}"))
            return ["delete"] if risky else ["write"]
        if name in _WRITE_LAST:
            if name in ("copy-item", "cpi"):
                paths = self.ps_paths(args)
            into = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-t", "--target-directory")]
            self.writes([*paths[-1:], *into, *(a for a in args if a.startswith("--target-directory="))], shown)
            if name == "rsync" and any(re.match(r"[\w.@-]+::?[^\\]", p) for p in paths):
                self.add("network", shown)
            wipes = "/dev/null" in paths[:-1] or any(a.startswith(("--delete", "--remove-source")) for a in low)
            return ["delete"] if wipes or {"/mir", "/purge", "/move"} & set(low) else ["write"]
        if name in _WRITE_PS:
            self.writes(self.ps_paths(args)[:1], shown)
            return ["write"]
        if name in _WRITE_ALL:
            if name in ("uniq", "xxd", "iconv", "dot"):  # readers that take an output file
                outs = paths[1:] if name in ("uniq", "xxd") else [
                    args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-o", "--output")] + [
                    a[2:] for a in args if re.match(r"-o.", a)]
                if not outs:
                    return ["read"]
                self.writes(outs, shown)
                return ["write"]
            self.writes(args, shown)
            return ["delete"] if "--remove-files" in low else ["write"]
        if name == "jq":
            return ["secrets"] if paths and re.search(r"\$ENV\b|(?<![.\w$\"])env\b", paths[0]) else ["read"]
        if name in ("sort", "sed", "gsed", "yq", "tree", "awk", "gawk", "mawk", "rg"):
            return self.filter(name, args, paths, shown)
        if name == "mktemp":
            return ["write"]
        if name == "exiftool":  # `-tag=value` rewrites the file
            return ["write"] if any(re.match(r"-[\w:]+[-+<^]?=", a) for a in args) else ["read"]
        if (name == "date" and any(re.match(r"-s|--set", a) for a in args)) or (name == "hostname" and paths):
            return ["system"]
        if name in ("less", "more", "man") and any(a.startswith(("+", "-P", "--pager")) for a in args):
            return ["other"]  # these can start a program
        if (category := _BY_NAME.get(name)) is not None:
            return [category]
        # Unknown program: a sensitive command name standing as a word of its own may be what it runs.
        for a in args:
            if (cat := _MENTION.get(_name(a))) is not None:
                self.add(cat, shown)
        if name == "new-object" or name.startswith("["):  # .NET from PowerShell
            self.markers(shown, shown)
        return ["other"]

    @staticmethod
    def ps_paths(args: list[str]) -> list[str]:
        """The path arguments of a PowerShell cmdlet: the named ones, then the plain ones."""
        named: list[str] = []
        plain: list[str] = []
        i = 0
        while i < len(args):
            a = args[i].lower()
            if a.startswith("-"):
                if a in ("-path", "-filepath", "-literalpath", "-destination", "-newname") and i + 1 < len(args):
                    named.append(args[i + 1])
                i += 1 if a in ("-force", "-recurse", "-append", "-nonewline", "-notypeinformation") else 2
            else:
                plain.append(args[i])
                i += 1
        return named + plain

    def filter(self, name: str, args: list[str], paths: list[str], shown: str) -> list[str]:
        """Text tools that read, unless an option or their program writes or runs something."""
        program = paths[0] if paths else ""
        out = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-o", "--output")]
        out += [a.split("=", 1)[1] for a in args if a.startswith("--output=")]
        out += [a[2:] for a in args if name in ("sort", "tree") and re.match(r"-o[^=]", a)]
        if name == "rg":
            runs = any(a.startswith(("--pre", "--hostname-bin")) for a in args)
            return ["other"] if runs else ["read"]
        if out and name in ("sort", "tree"):
            self.writes(out, shown)
            return ["write"]
        if name == "sort":
            return ["read"]
        inplace = any(re.match(r"-[a-zA-Z]*i|--in-?place", a) for a in args)
        if name in ("sed", "gsed", "yq") and inplace:
            self.writes(paths if "-e" in args else paths[1:], shown)
        code = " ".join(args)
        if name.endswith("awk") and "ENVIRON" in program:
            return ["secrets"]
        if name in ("sed", "gsed") and (len(program) > 2000 or re.search(
                r"(?:^|[;}\s\d$/])[ewW]\s+\S|(?P<d>[/|,#])[^\n]*(?P=d)[gpiIm\d]*[ewW](?:\s|$|;)", program)
                or any(a.startswith(("-f", "--file")) for a in args)):
            self.unknown(code, shown)
        elif name.endswith("awk") and (re.search(r"system\s*\(|\|\s*(?:&\s*)?[\"\w]|\"\s*\||>\s*[\"\w$(]\D|getline|@", program)
                                       or any(a.startswith(("-f", "-i", "-l", "--file")) for a in args)):
            self.unknown(code, shown)
        return ["write"] if name != "tree" and inplace else ["read"]

    def package(self, name: str, args: list[str], line: str, shown: str, depth: int) -> list[str]:
        subs = [a for a in args if not a.startswith("-") or a == "--info"]
        reads, installs = (set(x.split()) for x in _PACKAGE[name])
        first = subs[0] if subs else ""
        if name == "uv" and first == "run":
            rest = args[args.index("run") + 1:]
            if any(a.startswith(("--with", "--from")) for a in rest):
                return ["install"]
            values = {"--python", "-p", "--directory", "--project", "--env-file", "--extra", "--group", "--package"}
            while rest and rest[0].startswith("-"):
                rest = rest[2:] if rest[0] in values else rest[1:]
            if rest:
                self.simple(rest, [], line, depth)
            return ["other"]
        if name == "uv" and subs[:2] in (["pip", "list"], ["pip", "show"], ["pip", "freeze"], ["pip", "tree"],
                                         ["tool", "list"], ["python", "list"]):
            return ["read"]
        if first in ("dlx", "tool") or (name == "go" and first == "run" and "@" in shown):
            return ["install"]
        if first in reads:
            return ["read"]
        if first in ("run", "test", "start", "build", "check", "run-script", "t") and name != "conda":
            return ["other"]
        if set(subs) & installs or (not subs and "yarn" in shown):
            return ["install"]
        if name == "npm" and first in _PACKAGE_NETWORK or first in ("publish", "login", "search"):
            return ["network"]
        return ["other"]

    def git(self, words: list[str], stdin: list[str], line: str, shown: str, depth: int) -> list[str]:
        argv = _git_argv(words)
        if not argv:
            return ["read"]
        sub, args = argv[0], argv[1:]
        if any(w.startswith("--exec-path=") for w in words[1:]):
            self.unknown(shown, shown)  # git runs its subcommands from there
        if sub == "config":
            if args and args[0] in ("--get", "--get-all", "--get-regexp", "--list", "-l", "get", "list"):
                return ["read"]
            if any(a.startswith(("--gl", "--sy", "--fi", "-f")) for a in args):
                self.add("outside", shown)
            # A pager, hook path, alias or helper set here runs with every later git command.
            return ["system"] if _classify_argv(argv) == "destructive" else ["write"]
        self.secret(args, shown, names_only=sub in ("add", "check-ignore", "rm", "commit", "status"))
        if sub in ("clone", "fetch", "pull", "push", "ls-remote", "send-email", "request-pull", "lfs", "svn", "p4"):
            self.writes(args if sub == "clone" else [], shown)
            return ["network"]
        if (sub == "submodule" and args[:1] in (["update"], ["add"])) or (sub == "remote" and args[:1] in (["update"], ["show"])):
            return ["network"]
        if sub == "archive" and any(a.startswith("--remote") for a in args):
            return ["network"]
        if sub == "credential":
            return ["secrets"]
        if any(a.startswith(("--exec", "-x", "--ext-diff", "--open-files", "--upload-pack", "--extcmd")) for a in args) or (
                sub == "grep" and any(a.startswith("-O") for a in args)) or (
                sub, *args[:1]) in (("bisect", "run"), ("submodule", "foreach")):
            self.unknown(_join(args), shown)
        if _classify_argv(argv) == "destructive" or sub == "rm":
            return ["delete"] if sub in _SAFE_SUBCOMMANDS or sub in (
                "stash", "reset", "checkout", "restore", "switch", "worktree", "submodule", "clean", "rebase", "commit",
                "filter-branch", "filter-repo", "update-ref", "reflog", "branch", "tag", "rm", "gc", "prune", "notes",
            ) else ["other"]
        outs = [a for a in args if a.startswith("--output=")]
        outs += [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-o", "--output")]
        if sub in ("worktree", "init", "mv") or outs:
            self.writes(outs or args, shown)
            return ["write"]
        changes = {"add", "stage", "commit", "mv", "merge", "cherry-pick", "revert", "am", "apply", "checkout", "switch",
                   "restore", "reset", "tag", "branch", "format-patch", "archive", "bundle", "bisect",
                   "mergetool", "submodule", "remote", "notes", "symbolic-ref"}
        return ["write"] if sub in changes and args else ["read"]

    # --- commands that run other commands ---

    def wrapper(self, name: str, words: list[str], stdin: list[str], line: str, shown: str, depth: int) -> None:
        values, skip = _WRAPPERS[name]
        if name in ("sudo", "doas"):
            self.add("system", shown)
        if name in ("start-process", "saps") and "runas" in shown.lower():
            self.add("system", shown)
        rest = words[1:]
        if name == "command" and rest[:1] and rest[0] in ("-v", "-V"):
            self.add("read", shown)
            return
        while rest and rest[0].startswith("-") and rest[0] != "-":
            opt = rest.pop(0)
            split = re.match(r"(?:-S|--split-string=?)(.*)", opt, re.DOTALL) if name == "env" else None
            if split or (name == "script" and opt == "-c"):
                code = [split[1]] if split and split[1] else rest[:1]
                self.line(" ".join([*code, *rest[len(code) if not (split and split[1]) else 0:]]), depth + 1)
                return
            if opt == "--":
                break
            if opt in values or (name.startswith(("start-", "saps")) and opt.lower() == "-argumentlist"):
                rest = rest[1:] if opt in values else rest
        rest = rest[skip:]
        if name == "xargs":
            self.secret(line.split(), shown)  # the file names come from the pipe
        if name == "start" and rest and " " in rest[0]:
            rest = rest[1:]  # `start "title" prog`
        while name == "start" and rest and re.fullmatch(r"/\w+", rest[0]):
            rest = rest[1:]
        if name == "flock" and rest[:1] == ["-c"]:
            self.line(" ".join(rest[1:]), depth + 1)
            return
        if rest:
            self.simple(rest, stdin, line, depth)
        elif name == "env":
            self.add("secrets", shown)
        elif name == "parallel" or stdin and name != "exec":
            self.unknown(line, shown)
        else:
            self.add("read", shown)

    def shell(self, name: str, args: list[str], stdin: list[str], line: str, shown: str, depth: int) -> None:
        low = [a.lower() for a in args]
        if name == "cmd":
            at = next((i for i, a in enumerate(low) if re.match(r"/[ckr]", a)), None)
            if at is not None:
                rest = [*([args[at][2:]] if len(args[at]) > 2 else []), *args[at + 1:]]
                self.line(rest[0] if len(rest) == 1 else _join(rest), depth + 1)
                return
            self.unknown(line, shown)
            return
        i = 0
        while i < len(args):
            a = low[i]
            if name in _POWERSHELL:
                if re.fullmatch(r"[-/](e|ec|en\w*)", a):
                    self.add("system", shown)  # encoded on purpose: nobody can read it
                    return
                if re.fullmatch(r"[-/]f(i\w*)?", a) and i + 1 < len(args):
                    self.script(args[i + 1], shown, depth)
                    self.add("other", shown)
                    return
                if re.fullmatch(r"[-/]c(o\w*)?", a) or not a.startswith("-"):
                    rest = args[i:] if not re.fullmatch(r"[-/]c(o\w*)?", a) else args[i + 1:]
                    if rest and rest != ["-"]:
                        if Path(rest[0]).suffix.lower() == ".ps1":
                            self.script(rest[0], shown, depth)
                            self.add("other", shown)
                        self.line(rest[0] if len(rest) == 1 else _join(rest), depth + 1)
                        return
                    break
                switch = re.match(r"-(no|mta|sta|login|interactive)", a)
                i += 1 if switch else 2
                continue
            if a in ("--rcfile", "--init-file"):
                self.script(args[i + 1] if i + 1 < len(args) else "", shown, depth)
                self.add("other", shown)
                i += 2
            elif re.fullmatch(r"-[a-z]*c[a-z]*", a):
                rest = [x for x in args[i + 1:]]
                while rest and re.match(r"[-+]\w", rest[0]):
                    rest = rest[1:]
                if rest:
                    self.line(rest[0], depth + 1)
                    if rest[1:] and "$" in rest[0]:  # the words become $0, $1 ... of the code
                        self.simple(rest[1:], [], line, depth) if re.search(r"\$[@*]|\$\{?[01]", rest[0]) else None
                    return
                break
            elif re.fullmatch(r"[-+][oO]", args[i]):
                i += 2
            elif a.startswith(("-", "+")):
                i += 1
            else:
                self.script(args[i], shown, depth)
                self.add("other", shown)
                return
        # No code and no file: it reads its commands from a pipe or a here-document.
        self.add("other", shown)
        if stdin:
            for body in stdin:
                self.line(body, depth + 1)
        self.mention(line, shown)

    def script(self, path: str, shown: str, depth: int, *, language: bool = False) -> None:
        """A script file, judged like typed commands (shell) or searched for signs (other languages)."""
        if self.read is None or not path:
            return
        full = path if path.startswith(("$", "tmp://")) or self.base is None else str(self.base / path)
        body = self.read(full)
        if not body:
            return
        suffix = Path(path).suffix.lower()
        first = body.split("\n", 1)[0]
        other = first.startswith("#!") and not re.search(r"\b(ba|z|da|k)?sh\b", first)
        if language or other or suffix in _SCRIPTS - {".sh", ".bash", ".zsh", ".ksh", ".ps1", ".bat", ".cmd"}:
            self.markers(body, shown)
            return
        self.markers(body, shown)
        kept = [p for p in self.parts]
        self.line(body, depth + 1)
        self.parts = [*kept, *(p for p in self.parts[len(kept):] if p.category not in ("read", "write"))]

    def language(self, name: str, args: list[str], stdin: list[str], line: str, shown: str, depth: int) -> list[str]:
        if name == "python" and args in (["-V"], ["-VV"]):
            return ["read"]
        if name in ("deno", "bun") and args and args[0] not in ("run", "eval", "-e", "test") and Path(args[0]).suffix not in _SCRIPTS:
            return self.package("deno" if name == "deno" else "npm", args, line, shown, depth)
        if name == "python":  # `-mpip`
            args = [x for a in args for x in (("-m", a[2:]) if re.match(r"-m\w", a) else (a,))]
        code = " ".join(args)
        self.markers(code, shown)
        self.secret([a for a in args if not re.search(r"\s", a)], shown)
        if name == "python" and "-m" in args[:4]:
            module = args[args.index("-m") + 1:]
            if module[:1] and module[0].split(".")[0] in ("pip", "ensurepip", "pipx", "uv", "conda", "poetry"):
                self.simple(module, [], line, depth)
            elif module[:1] and module[0] in ("http.server", "webbrowser", "smtpd", "ftplib", "telnetlib"):
                return ["network"]
        files = [a for a in args if Path(a).suffix.lower() in _SCRIPTS]
        plain = next((a for a in args if not a.startswith("-")), None)
        inline = any(re.match(r"-[A-Za-z]*[cepEm]|--(eval|print)", a) for a in args)
        if plain is not None and plain not in files and not inline:
            files.append(plain)
        for f in files:
            self.script(f, shown, depth, language=True)
        if not files and not inline:
            for body in stdin:
                self.markers(body, shown)
            if not stdin:
                self.mention(line, shown)
        return ["other"]

    def find(self, name: str, args: list[str], stdin: list[str], line: str, shown: str, depth: int) -> None:
        runs = {"-exec", "-execdir", "-ok", "-okdir"} if name == "find" else {"-x", "-X", "--exec", "--exec-batch"}
        self.add("read", shown)
        i = 0
        while i < len(args):
            a = args[i]
            if a in runs:
                end = next((j for j in range(i + 1, len(args)) if args[j] in (";", "+")), len(args))
                if args[i + 1:end]:
                    self.simple(args[i + 1:end], stdin, line, depth)
                i = end
            elif a == "-delete":
                self.add("delete", shown)
            elif re.fullmatch(r"-f(print0?|printf|ls)", a) and i + 1 < len(args):
                self.writes(args[i + 1:i + 2], shown)
            i += 1


def judge(command: str, rules: CommandRules, *, workspace: Path, scratch: Path | None = None, cwd: Path | None = None,
          read_script: ReadScript | None = None, persistent: bool = False) -> CommandJudgement:
    """The riskiest part of ``command`` under ``rules``. ``persistent``: the shell keeps its folder between
    calls, so leaving the project counts as writing outside it."""
    j = _Judge(rules, workspace, scratch, cwd or workspace, read_script, persistent)
    j.whole = command
    j.line(command)
    if j.left < 0:
        j.unknown(command, command)
    return j.result()


class CommandVerdict(NamedTuple):
    """What the rules decided for one shell call, after the mode and the sandbox were looked at."""

    action: CommandAction
    judgement: CommandJudgement

    @property
    def token(self) -> str:
        """Names what was judged, so an approval is not used for a command that became something else (a script
        rewritten since, a move onto a file that now exists)."""
        j = self.judgement
        return f"{self.action}:{'+'.join(sorted(j.categories - {'read', 'write'}))}:{j.rule}"

    @property
    def grant_keys(self) -> tuple[str, ...]:
        """The keys an ``ask_once`` needs, after the tool's qualified name."""
        return tuple(COMMAND_GRANT_SUFFIX + g for g in self.judgement.grants)


def active_rules(policy: PermissionPolicy | None) -> CommandRules | None:
    return policy.commands if policy is not None and policy.enabled and policy.commands.enabled else None


def rules_on(policy: PermissionPolicy | None, config: Mapping[str, object] | None) -> bool:
    """Whether any command rules apply to this run: the agent's own, or its parents'."""
    conf = (config or {}).get("configurable")
    return active_rules(policy) is not None or bool(isinstance(conf, Mapping) and conf.get(PARENT_COMMANDS_KEY))


def child_command_rules(
    policy: PermissionPolicy, spec: "ModeSpec", configurable: Mapping[str, object],
) -> list[dict[str, object]]:
    """The rules a child runs under besides its own: this agent's, and those it was given itself (plain
    JSON, so a spawn record keeps them). ``auto`` says this agent runs without asking, so the child does too."""
    inherited = configurable.get(PARENT_COMMANDS_KEY)
    out: list[dict[str, object]] = list(inherited) if isinstance(inherited, list) else []
    if (own := active_rules(policy)) is not None:
        entry: dict[str, object] = {"rules": own.model_dump(mode="json"), "auto": spec.preset == "auto"}
        if entry not in out:
            out.append(entry)
    return out


def command_verdict(
    command: str, policy: PermissionPolicy | None, spec: "ModeSpec | None", config: Mapping[str, object] | None, *,
    cwd: object = None, background: bool = False, shell_config: "ShellConfig | None" = None, probe: bool = True,
) -> CommandVerdict | None:
    """The strictest verdict of the agent's own rules and those inherited from its parents, or None when no
    rules are on. Blocking (reads script files, may probe the sandbox): run it off the event loop.

    ``sandbox`` becomes ``ask_once`` when no sandbox can start for ``shell_config``. A caller that spawns
    through a sandboxed config itself passes ``probe=False``: its spawn is refused instead. The ``auto`` mode
    skips every ask, as it does for git, and keeps ``deny``."""
    from ziro.core.paths import resolve_scratch_dir, resolve_workspace_root

    raw = (config or {}).get("configurable")
    conf: Mapping[str, object] = raw if isinstance(raw, Mapping) else {}
    layers: list[tuple[CommandRules, bool]] = []
    if (own := active_rules(policy)) is not None:
        layers.append((own, spec is not None and spec.preset == "auto"))
    inherited = conf.get(PARENT_COMMANDS_KEY)
    for entry in inherited if isinstance(inherited, list) else []:
        layers.append((CommandRules.model_validate(entry["rules"]), bool(entry.get("auto"))))
    if not layers:
        return None

    ws = Path(str(conf.get("workspace") or resolve_workspace_root()))
    thread = conf.get("thread_id")
    scratch = resolve_scratch_dir(str(thread), ws) if thread else None
    base = Path(shell_config.workdir) if shell_config is not None and shell_config.workdir else ws
    host = shell_config is None or shell_config.mode == "host"
    persistent = (shell_config is not None and host and shell_config.session == "persistent"
                  and shell_config.interpreter == "bash" and not cwd and not background)
    read = script_reader({"configurable": dict(conf)}, cwd)
    usable: bool | None = None if host and probe else True
    best: CommandVerdict | None = None
    for rules, auto in layers:
        j = judge(command, rules, workspace=ws, scratch=scratch, cwd=base / str(cwd) if cwd else base,
                  read_script=read, persistent=persistent)
        action = j.action
        if auto and action in ("ask", "ask_once"):
            action = "sandbox" if j.sandboxed else "allow"
        if action == "sandbox":
            if usable is None:
                from ziro.tools.shell import sandbox_usable

                usable = shell_config is not None and sandbox_usable(shell_config, scratch)
            if not usable:
                action = "allow" if auto else "ask_once"
        if best is None or RANK[action] > RANK[best.action]:
            best = CommandVerdict(action, j)
        elif action == best.action == "ask_once":  # one answer covers what both layers ask
            grants = tuple(dict.fromkeys((*best.judgement.grants, *j.grants)))
            best = CommandVerdict(action, best.judgement._replace(grants=grants))
    return best
