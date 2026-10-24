"""Small shared steps for the plugin scenarios: install, trust, ask, and text checks."""
from __future__ import annotations

import json
import re
from pathlib import Path

from tests.e2e.hermetic.harness import Result, Sandbox
from tests.e2e.hermetic.scripted_model import RecordedRequest, Step

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
BIDI = re.compile("[‪-‮⁦-⁩​-‏  ]")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def plugin(sb: Sandbox, *args: str, ok: bool = True) -> Result:
    """`ziro plugin ...`; asserts exit 0 unless `ok=False`."""
    r = sb.run("plugin", *args)
    if ok:
        assert r.returncode == 0, f"ziro plugin {' '.join(args)} -> {r.returncode}\n{r.stdout}\n{r.stderr[-2500:]}"
    return r


def install(sb: Sandbox, src: Path, *flags: str) -> Result:
    return plugin(sb, "install", str(src), *flags)


def trust(sb: Sandbox, plugin_id: str) -> Result:
    return plugin(sb, "trust", plugin_id, "--yes")


def ask(sb: Sandbox, prompt: str, *steps: Step, flags: tuple[str, ...] = (),
        expect_ok: bool = True) -> Result:
    """One `-p` turn against the scripted model (steps are appended to the script first)."""
    sb.model.add(*steps)
    r = sb.run(*sb.chat_args(), "-p", prompt, *flags)
    if expect_ok:
        assert r.returncode == 0, f"-p {prompt!r} -> {r.returncode}\n{r.stdout}\n{r.stderr[-2500:]}\n" + sb.model.dump()
    return r


def new_requests(sb: Sandbox, since: int) -> list[RecordedRequest]:
    """The chat requests the model got after the first `since` of them."""
    return sb.model.chat_requests[since:]


def tool_set(req: RecordedRequest) -> set[str]:
    return set(req.tool_names)


def assert_plain(text: str, what: str) -> None:
    """No escape sequence, bidi or control character (newline and tab aside) in `text`."""
    assert not ANSI.search(text), f"{what}: carries ANSI: {text[:300]!r}"
    assert not BIDI.search(text), f"{what}: carries bidi or invisible characters: {text[:300]!r}"
    assert not CONTROL.search(text), f"{what}: carries control characters: {text[:300]!r}"


def spawn_menu(req: RecordedRequest) -> str:
    """The `spawn_subagent` tool description: it lists the children the model may start, with their tools."""
    for t in req.body.get("tools") or []:
        fn = t.get("function") or {}
        if fn.get("name") == "spawn_subagent":
            text = str(fn.get("description", ""))
            return text[text.find("Children available"):]
    return ""


def trusted_ids(sb: Sandbox) -> list[str]:
    """Plugin ids that hold a trust record (`<ZIRO_HOME>/trusted.json`, section `plugins`)."""
    path = sb.ziro_home / "trusted.json"
    if not path.is_file():
        return []
    return sorted(json.loads(path.read_text(encoding="utf-8")).get("plugins", {}))


def staging_leftovers(sb: Sandbox) -> list[str]:
    """Half-installed state: staging dirs and Node install scratch dirs under ZIRO_HOME or the tmp tree."""
    found = [*sb.ziro_home.rglob(".staging-*"), *sb.ziro_home.rglob(".node-install-*"), *sb.tmp.rglob(".node-install-*")]
    return sorted(str(p.relative_to(sb.root)) for p in found)
