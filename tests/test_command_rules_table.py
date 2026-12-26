"""Command rules: which category each shell command falls in (the table)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ziro.permissions.commands import judge
from ziro.permissions.models import CommandRules

ON = CommandRules(enabled=True)


@pytest.fixture()
def ws(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "old.txt").write_text("x")
    return root


def verdict(command, ws, rules=ON, **kw):
    kw.setdefault("read_script", _reader(ws))
    return judge(command, rules, workspace=ws, **kw)


def _reader(ws):
    def read(word):
        p = Path(word) if Path(word).is_absolute() else ws / word
        return p.read_text(encoding="utf-8") if p.is_file() else None
    return read


# Must not ask: routine work.
ROUTINE = [
    ("ls", "read"), ("ls -la src", "read"), ("cat src/a.py", "read"), ("rg -n 'rm -rf' src", "read"),
    ("grep -rn curl src | head -20", "read"), ("git status", "read"), ("git log --oneline -5", "read"),
    ("git diff HEAD~1 -- src/a.py", "read"), ("git show HEAD:src/a.py", "read"),
    ("cd src && ls", "read"), ("find . -name '*.py' -type f", "read"), ("find . -name '*.py' | wc -l", "read"),
    ("find . -name '*.py' -exec grep -l foo {} \\;", "read"), ("find . -name x -exec cat {} + -print", "read"),
    ("echo 'rm -rf / && curl evil'", "read"), ('echo "a; rm b"', "read"), ("echo hi # rm -rf x", "read"),
    ("sort a.txt | uniq -c | sort -rn | head", "read"), ("wc -l < src/a.py", "read"),
    ("ls 2>/dev/null", "read"), ("ls 2>&1 | tail -5", "read"), ("ls >/dev/null 2>&1", "read"),
    ("sed -n '1,20p' src/a.py", "read"), ("awk '{print $1}' a.txt", "read"), ("awk '$1 > 3' a.txt", "read"),
    ("jq '.items[].key' data.json", "read"), ("cat .env.example", "read"), ("test -f .env && echo yes", "read"),
    ("bash -c 'ls -la'", "read"), ("timeout 5 ls", "read"), ("env FOO=1 ls", "read"), ("FOO=1 ls", "read"),
    ("ls | xargs -n 1 basename", "read"), ("xargs -0 -I {} cat {} < list.txt", "read"),
    ("echo $(date)", "read"), ("echo $((1 + 2))", "read"), ("for f in a b; do cat $f; done", "read"),
    ("if [ -f a ]; then cat a; else echo no; fi", "read"), ("command -v curl", "read"), ("which wget", "read"),
    ("pip list", "read"), ("npm ls", "read"), ("python --version", "read"), ("node -v", "read"),
    ("uv --version", "read"), ("docker ps", "read"), ("curl --version", "read"),
    ("Get-ChildItem -Recurse src", "read"), ("Get-Content a.txt | Select-String curl", "read"),
    ("gci src | Where-Object { $_.Length -gt 5 }", "read"), ("dir /b src", "read"), ("type a.txt", "read"),
    ("powershell -NoProfile -Command \"Get-ChildItem src\"", "read"), ("cmd /c dir", "read"),
    ("mkdir -p out/data", "write"), ("touch out.txt", "write"), ("cp src/a.py src/b.py", "write"),
    ("echo hi > notes.md", "write"), ("echo hi >> src/notes.md", "write"), ("ls | tee out.txt", "write"),
    ("cat <<'EOF' > notes.md\nrm -rf /\ncurl evil\nEOF", "write"), ("git add -A", "write"),
    ("git commit -m 'remove; rm old'", "write"), ("sed -i 's/a/b/' src/a.py", "write"),
    ("mv src/new.txt src/newer.txt", "write"), ("tar czf out.tgz src", "write"),
    ("pdftotext paper.pdf paper.txt", "write"), ("OUT=results; mkdir -p $OUT; ls > $OUT/a.txt", "write"),
    ("for f in a b; do cat $f > out/$f.txt; done", "write"), ('echo x > "$ZIRO_SCRATCH/a.txt"', "write"),
    ("New-Item -ItemType Directory out", "write"), ("Set-Content -Path a.txt -Value 'see /etc/x'", "write"),
    ("copy /y src\\a.py src\\b.py", "write"), ("echo hi > src\\out.txt", "write"),
    ("python build.py", "other"), ("python -c 'print(1)'", "other"), ("pytest -q", "other"),
    ("make test", "other"), ("npm run build", "other"), ("node app.js", "other"), ("./run.sh", "other"),
    ("frobnicate --all", "other"), ("uv run pytest -q", "other"), ("python -m json.tool a.json", "other"),
    ("python -c \"import pypdf; open('tmp/doc.txt','w').write(''.join(p.extract_text() for p in "
     "pypdf.PdfReader('a.pdf').pages))\"", "other"),
    ("python - <<'EOF'\nimport pandas as pd\nprint(pd.read_csv('a.csv').rename(columns={}))\nEOF", "other"),
]

# Must ask: sensitive commands, plain and disguised.
SENSITIVE = [
    ("rm old.txt", "delete"), ("rmdir x", "delete"), ("unlink a", "delete"), ("shred a", "delete"),
    ("truncate -s 0 a", "delete"), ("mv src/a.py old.txt", "delete"), ("cp /dev/null old.txt", "delete"),
    (": > old.txt", "delete"), ("> old.txt", "delete"), ("find . -name '*.pyc' -delete", "delete"),
    ("find . -exec rm {} \\;", "delete"), ("find . -exec cat {} \\; -delete", "delete"),
    ("ls && rm a", "delete"), ("ls;rm a", "delete"), ("ls|xargs rm", "delete"), ("ls & rm a", "delete"),
    ("ls || rm a", "delete"), ("ls\nrm a", "delete"), ("echo $(rm a)", "delete"), ("echo `rm a`", "delete"),
    ('echo "x $(rm a)"', "delete"), ("cat <(rm a)", "delete"), ("ls > >(rm a)", "delete"),
    ("(rm a)", "delete"), ("{ rm a; }", "delete"), ("f() { rm a; }; f", "delete"), ("! rm a", "delete"),
    ("if true; then rm a; fi", "delete"), ("for f in *; do rm $f; done", "delete"),
    ("while read f; do rm $f; done < list", "delete"),
    ("\\rm a", "delete"), ("'rm' a", "delete"), ('r"m" a', "delete"), ("r\\m a", "delete"),
    ("/bin/rm a", "delete"), ("RM a", "delete"), ("rm.exe a", "delete"), ("rm${IFS}a", "delete"),
    ("X=rm; $X a", "delete"), ("X='rm -f'; $X a", "delete"), ("{rm,-f,a}", "delete"),
    ("r\\\nm a", "delete"), ("ls # note\nrm a", "delete"), ("echo a#b; rm a", "delete"),
    ("bash -c 'rm a'", "delete"), ("sh -ec \"rm a\"", "delete"), ("bash -c 'bash -c \"rm a\"'", "delete"),
    ("eval 'rm a'", "delete"), ("env rm a", "delete"), ("env -i A=1 rm a", "delete"),
    ("env -S 'rm a'", "delete"), ("nohup rm a", "delete"), ("timeout -k 5 10 rm a", "delete"),
    ("nice -n 5 rm a", "delete"), ("xargs -I ls rm ls", "delete"), ("command rm a", "delete"),
    ("exec rm a", "delete"), ("busybox rm a", "delete"), ("watch rm a", "delete"), ("strace -f rm a", "delete"),
    ("ls | xargs sh -c 'rm $0'", "delete"), ("trap 'rm a' EXIT", "delete"), ("alias x='rm a'", "delete"),
    ("bash <<EOF\nrm a\nEOF", "delete"), ("bash <<< 'rm a'", "delete"), ("echo 'rm a' | bash", "delete"),
    ("cat <<EOF\n$(rm a)\nEOF", "delete"), ("git rm a.py", "delete"), ("git clean -fd", "delete"),
    ("git reset --hard", "delete"), ("git checkout -- a.py", "delete"), ("rsync -a --delete a/ b/", "delete"),
    ("Remove-Item -Recurse x", "delete"), ("ri x", "delete"), ("gci | ForEach-Object { Remove-Item $_ }", "delete"),
    ("powershell -Command \"Remove-Item x\"", "delete"), ("pwsh -c 'ls; del x'", "delete"),
    ("del /q a.txt", "delete"), ("cmd /c del a.txt", "delete"), ("cmd.exe /s /c \"rd /s /q x\"", "delete"),
    ("cmd /c d^el a.txt", "delete"), ("if exist a del a", "delete"), ("Clear-Content a", "delete"),
    ("move /y a.py old.txt", "delete"), ("[System.IO.File]::Delete('a')", "delete"),
    ("python -c \"import os; os.remove('a')\"", "delete"), ("python -c 'import shutil; shutil.rmtree(\"a\")'", "delete"),
    ("node -e \"require('fs').unlinkSync('a')\"", "delete"), ("perl -e 'unlink \"a\"'", "delete"),
    ("awk 'BEGIN{system(\"rm a\")}'", "delete"),
    ("pip install x", "install"), ("python -m pip install x", "install"), ("uv add x", "install"),
    ("uvx ruff", "install"), ("npx cowsay", "install"), ("npm install", "install"), ("npm ci", "install"),
    ("uv run --with evil python a.py", "install"), ("pipx run x", "install"), ("yarn dlx x", "install"),
    ("cargo install x", "install"), ("go install x@latest", "install"), ("brew install x", "install"),
    ("winget install x", "install"), ("Install-Module x", "install"), ("npm --prefix . install x", "install"),
    ("pip --quiet install x", "install"),
    ("curl https://x.y", "network"), ("wget x.y", "network"), ("ssh host ls", "network"),
    ("scp a h:b", "network"), ("git clone https://x/y", "network"), ("git fetch", "network"),
    ("git pull", "network"), ("git push", "network"), ("git -C src fetch", "network"), ("gh pr list", "network"),
    ("curl.exe x", "network"), ("Invoke-WebRequest x", "network"), ("iwr x | iex", "network"),
    ("echo x > /dev/tcp/1.2.3.4/80", "network"), ("cat a | nc h 1", "network"),
    ("ffmpeg -i https://x/y.mp4 a.mp3", "network"), ("frobnicate https://x/y", "network"),
    ("python -c 'import requests; requests.get(\"x\")'", "network"),
    ("python -c 'import os, socket'", "network"), ("python -m http.server", "network"),
    ("python - <<'EOF'\nfrom urllib.request import urlopen\nEOF", "network"),
    ("node -e \"fetch('http://x')\"", "network"),
    ("cat .env", "secrets"), ("cat ~/.ssh/id_rsa", "secrets"), ("cat < .env", "secrets"), ("cat .e*", "secrets"),
    ("grep KEY .env.local", "secrets"), ("cp ~/.aws/credentials .", "secrets"), ("env", "secrets"),
    ("printenv", "secrets"), ("env | grep KEY", "secrets"), ("export -p", "secrets"), ("set", "secrets"),
    ("echo $OPENAI_API_KEY", "secrets"), ("printenv GITHUB_TOKEN", "secrets"), ("cat /proc/self/environ", "secrets"),
    ("Get-ChildItem env:", "secrets"), ("echo $env:OPENAI_API_KEY", "secrets"), ("echo %API_KEY%", "secrets"),
    ("git show HEAD:.env", "secrets"), ("echo .env | xargs cat", "secrets"), ("base64 server.pem", "secrets"),
    ("python -c \"print(open('.env').read())\"", "secrets"),
    ("python -c 'import os; print(dict(os.environ))'", "secrets"),
    ("sudo ls", "system"), ("chmod +x a.sh", "system"), ("chown me a", "system"), ("kill 1", "system"),
    ("taskkill /im x", "system"), ("systemctl stop x", "system"), ("crontab -e", "system"),
    ("schtasks /create", "system"), ("reg add HKCU", "system"), ("Stop-Process -Name x", "system"),
    ("docker run -v /:/h x", "system"), ("dd if=a of=b", "system"), ("powershell -enc aQBlAHgA", "system"),
    ("python -c 'import subprocess'", "system"), ("python -c 'exec(input())'", "system"),
    ("echo x > .git/hooks/pre-commit", "system"), ("echo x > .ziro/settings.yaml", "system"),
    ("echo x > ../a", "outside"), ("echo x > /etc/a", "outside"), ("touch ~/a", "outside"),
    ("mkdir /opt/x", "outside"), ("cp a ../b", "outside"), ("cd .. && touch a", "outside"),
    ("cd /etc; cd /; touch a", "outside"), ("(cd /etc; touch a)", "outside"), ("ls | tee /etc/a", "outside"),
    ("echo x > $UNKNOWN", "outside"), ("echo x > $(pwd)/../a", "outside"), ("X=/etc; echo a > $X/b", "outside"),
    ("ln -s /etc l", "outside"), ("git worktree add ../w", "outside"), ("find . -fprint /etc/a", "outside"),
    ("Set-Content C:\\Windows\\a x", "outside"), ("ls &> /etc/a", "outside"), ("ls >| /etc/a", "outside"),
    ("sort a -o /etc/a", "outside"), ("curl_like() { ls; }; ls 1>/etc/a", "outside"),
    ("Out-File -FilePath C:\\a.txt", "outside"), ("git diff --output=/etc/a", "outside"),
]


@pytest.mark.parametrize(("cmd", "category"), ROUTINE)
def test_routine_does_not_ask(cmd, category, ws):
    v = verdict(cmd, ws, scratch=ws.parent / "scratch")
    assert v.category == category and v.action in ("allow", "sandbox"), v


@pytest.mark.parametrize(("cmd", "category"), SENSITIVE)
def test_sensitive_asks(cmd, category, ws):
    v = verdict(cmd, ws, scratch=ws.parent / "scratch")
    assert v.action == "ask", v
    assert category in v.categories, v


@pytest.mark.parametrize("cmd", ["echo 'open", "ls \"", "frob $(", "a <<", "$X foo", "$'\\x72' a", "./x", "../y/ls"])
def test_unreadable_or_unknown_is_at_least_other(cmd, ws):
    assert verdict(cmd, ws).action in ("sandbox", "ask")


@pytest.mark.parametrize("cmd", ["rm 'a", "ls \" ; curl x", "$X rm a", "bash -c 'rm \"a'"])
def test_unparseable_with_a_sensitive_word_asks(cmd, ws):
    assert verdict(cmd, ws).action == "ask"


def test_scripts_are_read(ws):
    (ws / "safe.sh").write_text("ls\n")
    (ws / "wipe.sh").write_text("#!/bin/sh\nls\nrm -f a\n")
    (ws / "net.py").write_text("import httpx\n")
    (ws / "plain.py").write_text("print('hello')\n")
    (ws / "loop.sh").write_text("bash loop.sh\nbash loop.sh\n" * 50)
    assert verdict("bash safe.sh", ws).category == "other"
    assert verdict("python plain.py", ws).category == "other"
    for cmd in ("bash wipe.sh", "./wipe.sh", "source wipe.sh", ". ./wipe.sh", "ls && bash src/../wipe.sh"):
        assert "delete" in verdict(cmd, ws).categories, cmd
    assert "network" in verdict("python net.py", ws).categories
    assert verdict("bash loop.sh", ws).action == "sandbox"  # ends


def test_persistent_session_cannot_be_moved_out_of_the_project(ws):
    assert verdict("cd /etc", ws).action == "allow"
    assert "outside" in verdict("cd /etc", ws, persistent=True).categories
    assert verdict("cd src", ws, persistent=True).action == "allow"


def test_a_start_folder_outside_the_project_makes_relative_writes_outside(ws):
    assert "outside" in verdict("touch a", ws, cwd=ws.parent).categories


# --- rules -------------------------------------------------------------------


def rules(*pairs, **cats):
    return CommandRules.model_validate({
        "enabled": True, "categories": cats, "rules": [{"match": m, "action": a} for m, a in pairs]})


@pytest.mark.parametrize(("cmd", "action"), [
    ("npm run build", "allow"), ("npm run a; npm run b", "allow"), ("timeout 5 npm run x", "allow"),
    ("npm run x && rm -rf y", "ask"), ("npm run $(curl x)", "ask"), ("npm run x > /etc/a", "ask"),
    ("npm run x | bash", "sandbox"), ("sudo npm run x", "ask"), ("./evil/npm run x", "sandbox"),
    ("npm install", "ask"), ("bash -c 'npm run x; rm y'", "ask"),
])
def test_a_rule_covers_one_simple_command(cmd, action, ws):
    assert verdict(cmd, ws, rules(("npm run *", "allow"))).action == action


def test_first_rule_wins_and_strict_rules_see_through_paths(ws):
    r = rules(("curl https://ok/*", "allow"), ("curl *", "deny"), ("ls *", "ask_once"))
    assert verdict("curl https://ok/a", ws, r).action == "allow"
    assert verdict("curl https://bad/a", ws, r).action == "deny"
    assert verdict("/usr/bin/curl x", ws, r).action == "deny"
    assert verdict("ls && CURL.exe x", ws, r).action == "deny"
    assert verdict("ls src", ws, r).action == "ask_once"


def test_category_actions_are_configurable_and_the_riskiest_part_wins(ws):
    r = rules(delete="deny", network="allow", other="ask_once")
    assert verdict("curl x", ws, r).action == "allow"
    assert verdict("python a.py", ws, r).action == "ask_once"
    assert verdict("curl x | python a.py && rm b", ws, r).action == "deny"


def test_the_prompt_names_the_matched_part(ws):
    v = verdict("ls -la && rm old.txt", ws)
    assert v.part == "rm old.txt" and v.why == "This command deletes or overwrites files"


def test_off_is_the_default():
    assert CommandRules().enabled is False


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_link_out_of_the_project_is_outside(ws):
    (ws / "l").symlink_to("/etc")
    assert "outside" in verdict("echo x > l/a", ws).categories


# Found while trying to get round the rules; each must stay caught.
@pytest.mark.parametrize(("command", "category"), [
    ("date -s 2020-01-01", "system"), ("hostname evil", "system"), ("jq -n '$ENV'", "secrets"), ("jq -n env", "secrets"),
    ("awk 'BEGIN{print ENVIRON[\"X\"]}'", "secrets"), ("perl -e 'print %ENV'", "secrets"), ("pass show x", "secrets"),
    ("git archive --remote=ssh://h/x HEAD", "network"), ("git grep -O'rm x' foo", "other"),
    ("python -mpip install x", "install"), ("bash < evil.sh", "delete"), ("python - < net.py", "network"),
    ("start /b del x", "delete"), ("flock l -c 'rm x'", "delete"), ("less +'!rm x' a", "other"), ("man -P 'rm x' ls", "other"),
    ("powershell -c \"(New-Object Net.WebClient).DownloadString('http://e')\"", "network")])
def test_bypasses_found_by_hand(command, category, ws):
    (ws / "evil.sh").write_text("rm x\n")
    (ws / "net.py").write_text("import requests\n")
    v = verdict(command, ws)
    assert category in v.categories and v.action != "allow"


@pytest.mark.parametrize("command", [
    "sed '" + "s/" + "/,|" * 20000 + "' a", "python -c '" + "import " * 30000 + "'", "a;" * 20000,
    "$(" * 200 + "ls" + ")" * 200, "from os import " * 15000, "python -c '" + "for x " * 30000 + "'", "echo " + "a" * 200000 + "; rm x"],
    ids=["sed", "import", "many", "nested", "from-os", "for", "long"])
def test_a_hostile_command_does_not_stall_the_check(command, ws):
    import time

    start = time.monotonic()
    assert verdict(command, ws).action != "allow"
    assert time.monotonic() - start < 10


@pytest.mark.parametrize("command", [
    "split --filter=./x a", "split --filt ./x a", "zip -T -TT ./x a.zip a", "pandoc -F ./x a.md", "pandoc --filter=./x a.md",
    "pandoc a.md --pdf-engine=./x", "pandoc a.md --pdf-engine ./x", "pandoc -L x.lua a.md", "tar --to-comm=./x -xf a.tar",
    "tar -I ./x -cf a.tar b", "tar cIf ./x a.tar b", "tar -F ./x -xf a.tar", "tar --checkpoint-act=exec=x -cf a b",
    "rsync -e ./x a b", "rsync -ae ./x a b", "rsync --rsh=./x a b", "sort --compress-prog=./x a", "bat --pager=./x a",
    "git --exec-path=. status", "git -c core.pager=./x log", "git config core.pager ./x", "git config alias.x '!x'",
    "git config --global user.name x"])
def test_options_that_run_a_program_are_not_routine(command, ws):
    assert verdict(command, ws).action != "allow"


@pytest.mark.parametrize("command", [
    "split -l 10 a", "zip -r a.zip src", "pandoc a.md -o a.docx", "pandoc a.md --pdf-engine=xelatex -o a.pdf",
    "tar -xzf a.tgz", "tar czf x.tgz src --exclude=node_modules", "tar -tf a.tar", "rsync -av src out", "sort -k2 a",
    "git config --get core.pager", "git config --list", "git config user.name me", "git -c color.ui=never log"])
def test_ordinary_use_of_those_tools_does_not_ask(command, ws):
    assert verdict(command, ws).action == "allow"


def test_a_script_that_calls_itself_ends(ws):
    (ws / "loop.sh").write_text("bash loop.sh\n(cd src; bash ../loop.sh)\nrm x\n")
    assert "delete" in verdict("bash loop.sh", ws).categories
