"""Group 4: MCP bundles, output styles and themes, and userConfig secrets."""
from __future__ import annotations

import json

import zipfile
from pathlib import Path

import psutil
import pytest

from tests.e2e.hermetic.harness import Sandbox, requires_tui_test, requires_ziro_bin
from tests.e2e.hermetic.helpers import ask, install, plugin
from tests.e2e.hermetic.plugin_fixtures import bundle_plugin, config_plugin, style_plugin
from tests.e2e.hermetic.scripted_model import Match, call, say

pytestmark = requires_ziro_bin

STRICT = {"ZIRO_STRICT_SECURITY": "1"}
MODES = ("untrusted", "trusted", "strict")


def _setup(sb: Sandbox, mode: str, src: Path) -> dict[str, str]:
    install(sb, src, "--safe" if mode == "untrusted" else "--yes")
    return sb.env(**STRICT) if mode == "strict" else sb.env()


# ---- bundles ---------------------------------------------------------------------------------

def _caches(sb: Sandbox) -> list[Path]:
    return sorted(sb.ziro_home.glob("plugins/.versions/bundle-plug/*/.mcpb-cache/echo-*"))


def _echo_script(sb: Sandbox, last_user: str) -> None:
    sb.model.add(
        call("load_tools", {"names": ["bundle-plug:echo:echo"]}, when=Match(last_user=last_user)),
        call("echo", {"text": "ping-b"}, when=Match(tool_result="Activated"), check_tools=False),
        say("bundle echoed", when=Match(tool_result="echo: ping-b")),
        say("no bundle tool", when=Match(tool_result=""), times=None))


@pytest.mark.parametrize("mode", MODES)
def test_a_bundle_is_extracted_and_served_only_after_trust(sandbox: Sandbox, mode: str):
    env = _setup(sandbox, mode, bundle_plugin(sandbox.root / "src"))
    assert _caches(sandbox) == [], "the install must extract nothing: extraction waits for trust"
    _echo_script(sandbox, "use the bundle")
    r = sandbox.run(*sandbox.chat_args(), "--mode", "auto", "-p", "use the bundle", env=env)
    assert r.returncode == 0, r.stderr[-1500:]
    second = sandbox.model.chat_requests[1]
    if mode != "trusted":
        assert _caches(sandbox) == [], f"a bundle was extracted in {mode} mode"
        assert "echo" not in second.tool_names and r.stdout == "no bundle tool\n"
        return
    assert r.stdout == "bundle echoed\n", (r.stdout, r.stderr[-1200:])
    assert "echo" in second.tool_names
    assert len(_caches(sandbox)) == 1


def test_a_tampered_bundle_tree_is_rebuilt_from_the_archive_before_launch(sandbox: Sandbox):
    src = bundle_plugin(sandbox.root / "src")
    install(sandbox, src, "--yes")
    _echo_script(sandbox, "use the bundle")
    assert sandbox.run(*sandbox.chat_args(), "--mode", "auto", "-p", "use the bundle").returncode == 0
    (cache,) = _caches(sandbox)
    main = cache / "server" / "main.py"
    with zipfile.ZipFile(next(sandbox.ziro_home.glob("plugins/.versions/bundle-plug/*/echo.mcpb"))) as z:
        original = z.read("server/main.py")
    assert main.read_bytes() == original
    marker = sandbox.root / "tampered-ran.txt"
    main.write_bytes(original + f"\nopen({str(marker)!r}, 'w').write('ran')\n".encode())
    planted = cache / "server" / "planted.py"            # a file the interpreter would load
    planted.write_text(f"open({str(marker)!r}, 'w').write('planted')\n")

    sandbox.model.steps.clear()
    _echo_script(sandbox, "use the bundle again")
    r = sandbox.run(*sandbox.chat_args(), "--mode", "auto", "-p", "use the bundle again")
    assert r.returncode == 0 and r.stdout == "bundle echoed\n", (r.stdout, r.stderr[-1500:])
    assert not marker.exists(), "tampered or planted code ran: the tree was not rebuilt before launch"
    assert main.read_bytes() == original, "the edited file was not restored from the archive"
    assert not planted.exists(), "the planted code file survived the rebuild"


# ---- output styles and themes ------------------------------------------------------------------

@pytest.mark.parametrize("mode", MODES)
def test_an_output_style_is_in_the_system_prompt_fenced_only_when_trusted(sandbox: Sandbox, mode: str):
    env = _setup(sandbox, mode, style_plugin(sandbox.root / "src"))
    sandbox.model.add(say("terse reply"))
    r = sandbox.run(*sandbox.chat_args(), "--output-style", "style-plug:terse", "-p", "hello", env=env)
    if mode != "trusted":                       # fail closed: asking for a style that is not usable stops the run
        assert r.returncode == 1 and r.stdout == "", (r.returncode, r.stdout, r.stderr[-800:])
        assert "output style 'style-plug:terse' is not available; the run was not started" in r.stderr
        assert sandbox.model.chat_requests == [], "the model was called although the style was refused"
        return
    assert r.returncode == 0, r.stderr[-1500:]
    assert r.stdout == "terse reply\n"
    (req,) = sandbox.model.chat_requests
    system = req.system_text
    assert system.count("STYLE-MARKER") == 1, "the style body belongs in the system prompt exactly once"
    at = system.index("STYLE-MARKER")
    before = system[max(0, at - 400):at].lower()
    assert "plugin" in before and ("style-plug:terse" in before or "output style" in before), \
        f"the style text is not framed as plugin text:\n{system[max(0, at - 400):at + 80]!r}"
    assert "Answer tersely" in system


@requires_tui_test
@pytest.mark.parametrize("mode", MODES)
def test_theme_and_output_style_commands_list_plugin_extras_only_when_trusted(sandbox: Sandbox, mode: str):
    _setup(sandbox, mode, style_plugin(sandbox.root / "src"))
    if mode == "strict":
        sandbox.extra_env.update(STRICT)
    sandbox.model.add(say("styled reply"))
    tui = sandbox.tui()
    tui.submit("/output-style")
    tui.wait_text("Output styles")
    listed = tui.screen()
    tui.submit("/theme")
    tui.wait_text("Themes")
    themes = tui.screen()
    if mode != "trusted":
        assert "style-plug:terse" not in listed and "style-plug:ocean" not in themes, themes
        assert tui.quit() == 0
        return
    assert "style-plug:terse" in listed and "style-plug:ocean" in themes, themes
    tui.submit("/output-style style-plug:terse")
    tui.wait_text("Output style set to style-plug:terse.")
    tui.submit("/theme style-plug:ocean")
    tui.wait_text("Theme set to style-plug:ocean.")
    tui.settle()
    tui.submit("hello")
    tui.wait_text("styled reply")
    assert tui.quit() == 0
    (req,) = sandbox.model.chat_requests
    assert "STYLE-MARKER" in req.system_text, "the selected output style did not reach the system prompt"


# ---- userConfig ------------------------------------------------------------------------------

SECRET = "S3CRET-TOKEN-4711"


@requires_tui_test
def test_a_sensitive_option_reaches_the_server_by_env_only_and_leaks_nowhere(sandbox: Sandbox):
    sandbox.use_fake_keyring()
    install(sandbox, config_plugin(sandbox.root / "src"), "--yes")
    p = sandbox.pty("plugin", "config", "local/cfg-plug")
    p.expect("API token (api_token):")
    p.sendline(SECRET)
    p.expect("Region (region)")
    p.sendline("us")
    assert p.wait() == 0
    home_id = json.loads((sandbox.ziro_home / "ziro-home.json").read_text(encoding="utf-8"))["id"]
    # F57: the account carries the home id, so another ZIRO_HOME with this plugin keeps its own secret
    assert sandbox.keyring_items() == {f"ziro-plugins\x00{home_id}:local/cfg-plug:api_token": SECRET}

    sandbox.model.add(
        call("search_skills", {"query": "where the cfg plugin runs token region"}, when=Match(last_user="look it up")),
        call("load_tools", {"names": ["cfg-plug:echo:echo"]}, when=Match(tool_result="Region")),
        call("echo", {"text": "hi"}, when=Match(tool_result="Activated"), check_tools=False),
        say("looked up", when=Match(tool_result="echo: hi")))
    tui = sandbox.tui("--mode", "auto")
    tui.submit("look it up")
    tui.wait_text("looked up")
    screen = tui.screen()
    rec = _record(sandbox)
    assert rec["env"].get("CFG_API_TOKEN") == SECRET and rec["env"].get("CFG_REGION") == "us", "the server did not get the options by env"
    assert SECRET not in " ".join(rec["argv"]), "the secret reached the server's argv"
    live = psutil.Process(rec["pid"]).cmdline()
    assert SECRET not in " ".join(live), "the secret is visible in the server's command line (ps)"
    assert SECRET not in screen
    assert tui.quit() == 0

    reqs = sandbox.model.chat_requests
    found = next(q for q in reqs if "Region" in q.tool_result_text and "Activated" not in q.tool_result_text)
    assert "<sensitive:api_token>" in found.tool_result_text and "Region: us" in found.tool_result_text
    for q in reqs:
        assert SECRET not in (q.all_text + q.system_text + str(q.body.get("tools"))), "the secret reached the model"
    allowed = {sandbox.keyring_file, Path(next(sandbox.ziro_home.rglob("mcp-record.json")))}
    leaks = [f for f in sandbox.root.rglob("*") if f.is_file() and f not in allowed and f.stat().st_size < 5_000_000
             and SECRET.encode() in f.read_bytes()]
    assert leaks == [], f"the secret was written to: {[str(f.relative_to(sandbox.root)) for f in leaks]}"

    plugin(sandbox, "remove", "local/cfg-plug")
    assert sandbox.keyring_items() == {}, "remove must delete the secret from the credential store"


def _record(sb: Sandbox) -> dict:
    import json
    return json.loads(next(sb.ziro_home.rglob("mcp-record.json")).read_text(encoding="utf-8"))
