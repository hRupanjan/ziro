"""DeepEval judge model backed by Claude Code sessions (`claude -p`).

Drop-in swap for judge.py's OpenRouterModel: instead of an HTTP call to
OpenRouter, each metric scoring spawns a headless Claude Code session
(`claude -p --output-format json`) on the local machine. Uses your existing
Claude Code auth (Pro/Max subscription or ANTHROPIC_API_KEY) — no eval-specific
key needed.

Wire it into metrics.py by swapping the judge factory:

    # from judge import make_judge
    from claude_session_model import make_claude_judge as make_judge

Env knobs:
    ZIRO_EVAL_CLAUDE_MODEL     model alias (default "sonnet"; "opus"/"haiku"/id)
    ZIRO_EVAL_CLAUDE_TIMEOUT   per-call timeout seconds (default 180)
    ZIRO_EVAL_CLAUDE_BIN       path to the claude binary (default: PATH lookup)
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from typing import Optional

from deepeval.models.base_model import DeepEvalBaseLLM
from pydantic import BaseModel

_DEFAULT_MODEL = os.getenv("ZIRO_EVAL_CLAUDE_MODEL", "sonnet")
_TIMEOUT = float(os.getenv("ZIRO_EVAL_CLAUDE_TIMEOUT", "180"))


def _resolve_bin() -> str:
    return os.getenv("ZIRO_EVAL_CLAUDE_BIN") or shutil.which("claude") or "claude"


# The agent-under-test's provider creds leak into this process (ziro_app calls
# load_env_layers()). If claude -p inherits them it authenticates as that key
# instead of your Claude Code login — and a keyed account with no balance fails
# every call with "Credit balance is too low" (HTTP 400 -> exit 1). Strip them
# so the judge always uses the local subscription/OAuth session.
_STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _STRIP_ENV}


def _schema_suffix(schema: Optional[type[BaseModel]]) -> str:
    """Instruction appended when a metric wants structured output."""
    if schema is None:
        return ""
    return (
        "\n\nReturn ONLY a single JSON object, no prose, no markdown fences, "
        "matching this JSON schema:\n"
        f"{json.dumps(schema.model_json_schema())}"
    )


def _extract_result(stdout: str) -> str:
    """Pull the assistant text out of `--output-format json` output.

    Falls back to raw stdout if the wrapper shape ever changes, so a CLI
    format bump degrades to trimAndLoadJson parsing instead of crashing.
    """
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return stdout.strip()
    if isinstance(payload, dict):
        return str(payload.get("result", stdout)).strip()
    return stdout.strip()


def _coerce(text: str, schema: Optional[type[BaseModel]]):
    """Return a validated schema instance, or the raw text for deepeval to parse."""
    if schema is None:
        return text
    try:
        return schema.model_validate_json(text)
    except Exception:
        # Let deepeval's trimAndLoadJson salvage it (strips fences, trailing prose).
        return text


class ClaudeSessionEvalModel(DeepEvalBaseLLM):
    """A DeepEval judge that runs each scoring prompt as a `claude -p` session."""

    def __init__(self, model: str = _DEFAULT_MODEL, timeout: float = _TIMEOUT):
        self._model = model
        self._timeout = timeout
        self._bin = _resolve_bin()
        # Judge is pure text scoring — run from a neutral cwd so the session
        # does NOT cold-load the project's (huge) CLAUDE.md/skills each call.
        self._cwd = tempfile.gettempdir()
        super().__init__(model=model)

    # DeepEvalBaseLLM contract ------------------------------------------------

    def load_model(self):
        return self  # nothing to load; the CLI is the model

    def get_model_name(self) -> str:
        return f"claude-code:{self._model}"

    def generate(self, prompt: str, schema: Optional[type[BaseModel]] = None):
        proc = subprocess.run(
            self._argv(),
            input=prompt + _schema_suffix(schema),
            capture_output=True,
            text=True,
            timeout=self._timeout,
            encoding="utf-8",
            cwd=self._cwd,
            env=_clean_env(),
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"claude -p exited {proc.returncode}: {proc.stderr.strip()[:500]}"
            )
        return _coerce(_extract_result(proc.stdout), schema)

    async def a_generate(self, prompt: str, schema: Optional[type[BaseModel]] = None):
        proc = await asyncio.create_subprocess_exec(
            *self._argv(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self._cwd,
            env=_clean_env(),
        )
        payload = (prompt + _schema_suffix(schema)).encode("utf-8")
        out, err = await asyncio.wait_for(
            proc.communicate(payload), timeout=self._timeout
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"claude -p exited {proc.returncode}: {err.decode('utf-8', 'replace')[:500]}"
            )
        return _coerce(_extract_result(out.decode("utf-8", "replace")), schema)

    # ------------------------------------------------------------------------

    def _argv(self) -> list[str]:
        # -p reads the prompt from stdin; json wrapper carries .result.
        # Scoring needs no tools/MCP: --strict-mcp-config (no --mcp-config given)
        # boots zero MCP servers; --disallowedTools "*" drops tool init. Together
        # with the neutral cwd this cuts each judge call from minutes to seconds.
        return [
            self._bin, "-p",
            "--output-format", "json",
            "--model", self._model,
            "--strict-mcp-config",
            "--disallowedTools", "*",
        ]


def make_claude_judge() -> ClaudeSessionEvalModel:
    return ClaudeSessionEvalModel()


if __name__ == "__main__":
    # Self-check: burns one real claude call. Verifies plain + schema paths.
    class _Score(BaseModel):
        score: int
        reason: str

    judge = make_claude_judge()
    print("model:", judge.get_model_name())
    plain = judge.generate("Reply with exactly the word: pong")
    assert isinstance(plain, str) and plain, plain
    print("plain ok:", repr(plain[:60]))

    out = judge.generate(
        "Rate the coffee 1-5 with a one-line reason.", schema=_Score
    )
    assert isinstance(out, _Score), f"schema path returned {type(out)}: {out!r}"
    print("schema ok:", out)
