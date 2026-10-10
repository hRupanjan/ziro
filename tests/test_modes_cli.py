"""Task 9 — REPL ``/mode`` + headless ``--mode``.

Fully offline: no real LLM, graph, or network.

Covered:
- ``_build_parser`` (main.py): ``--mode`` flag, default ``""``.
- ``_mode`` handler (ziro_cli/commands/builtins.py) — mirrors test_thinking.py's
  ``_think`` handler tests: bare prints current + list, valid switches (no
  rebuild — a plain ``set_mode``, unlike /think/model which queue
  ``pending_coro``), unknown errors, mode-free agent gets a one-line hint.
  Registered + ``interactive_only`` + in ``SAFE_WHILE_BUSY_COMMANDS``.
- ``_resolve_headless_mode`` (ziro/runtime/runner.py) — the headless
  ``--mode``/``print_once(mode=...)`` validation: empty -> None, valid ->
  passed through, unknown -> the agent's default + a stderr warning.
"""

from __future__ import annotations

from ziro.modes.models import ModeSpec, ModesConfig


def _modes(names: list[str], default: str | None = None, enabled: bool = True) -> ModesConfig:
    return ModesConfig(
        enabled=enabled,
        default=default or (names[0] if names else ""),
        modes=[ModeSpec(name=n) for n in names],
    )


# --------------------------------------------------------------------------- #
# main.py's _build_parser --mode flag
# --------------------------------------------------------------------------- #


def test_build_parser_mode_default_empty():
    from ziro_cli.main import _build_parser

    args = _build_parser().parse_args([])
    assert args.mode == ""


def test_build_parser_mode_flag_parses():
    from ziro_cli.main import _build_parser

    args = _build_parser().parse_args(["--mode", "plan"])
    assert args.mode == "plan"


# --------------------------------------------------------------------------- #
# _mode handler — a minimal fake session (mirrors test_thinking.py's
# _ThinkSession): only what _mode reads/calls (modes_config, mode, set_mode).
# --------------------------------------------------------------------------- #


class _FakeConsole:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def print(self, *args, **kwargs) -> None:
        self.lines.append(" ".join(str(a) for a in args))


class _ModeSession:
    def __init__(self, modes_config: ModesConfig, mode: str = "normal") -> None:
        self.modes_config = modes_config
        self.mode = mode
        self.set_calls: list[str] = []

    def set_mode(self, name: str) -> None:
        self.set_calls.append(name)
        self.mode = name


def test_mode_bare_no_modes_prints_hint():
    from ziro_cli.commands.builtins import _mode

    sess = _ModeSession(ModesConfig(enabled=False))
    console = _FakeConsole()
    res = _mode(sess, "", console)
    assert res.handled
    assert any("no execution modes" in line.lower() for line in console.lines)
    assert sess.set_calls == []


def test_mode_arg_rejected_when_no_modes():
    from ziro_cli.commands.builtins import _mode

    sess = _ModeSession(ModesConfig(enabled=False))
    console = _FakeConsole()
    _mode(sess, "plan", console)
    assert sess.set_calls == []
    assert any("no execution modes" in line.lower() for line in console.lines)


def test_mode_bare_prints_current_and_list():
    from ziro_cli.commands.builtins import _mode

    sess = _ModeSession(_modes(["normal", "plan", "auto"]), mode="plan")
    console = _FakeConsole()
    _mode(sess, "", console)
    text = " ".join(console.lines).lower()
    assert "plan" in text
    assert "normal" in text
    assert "auto" in text
    assert sess.set_calls == []


def test_mode_valid_switches_immediately_no_rebuild():
    from ziro_cli.commands.builtins import _mode

    sess = _ModeSession(_modes(["normal", "plan", "auto"]), mode="normal")
    console = _FakeConsole()
    res = _mode(sess, "plan", console)
    assert sess.set_calls == ["plan"]
    assert sess.mode == "plan"
    # unlike /think and /model, /mode never queues an async rebuild — it calls
    # set_mode synchronously, once, with exactly the requested name.
    assert sess.set_calls == ["plan"]
    assert res.handled


def test_mode_unknown_name_errors_and_does_not_switch():
    from ziro_cli.commands.builtins import _mode

    sess = _ModeSession(_modes(["normal", "plan"]), mode="normal")
    console = _FakeConsole()
    _mode(sess, "bogus", console)
    assert sess.set_calls == []
    assert sess.mode == "normal"
    text = " ".join(console.lines).lower()
    assert "bogus" in text or "unknown" in text


def test_mode_registered_interactive_only_and_safe_while_busy():
    from ziro_cli.commands.builtins import SAFE_WHILE_BUSY_COMMANDS, register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    reg = CommandRegistry()
    register_builtins(reg)
    cmd = reg.get("mode")
    assert cmd is not None
    assert cmd.interactive_only is True
    assert cmd.category == "config"
    assert "mode" in SAFE_WHILE_BUSY_COMMANDS


# --------------------------------------------------------------------------- #
# /mode against a real ChatSession (mirrors tests/test_modes_runner.py's
# _FakeProfile / _sandbox_index pattern) — end-to-end through set_mode's real
# threads_index persistence, not just the handler-level fake above.
# --------------------------------------------------------------------------- #


def _sandbox_index(monkeypatch, tmp_path) -> None:
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")


def test_mode_command_against_real_chat_session(monkeypatch, tmp_path):
    from dataclasses import dataclass

    from ziro_cli.commands.builtins import _mode
    from ziro_cli.commands.session import ChatSession

    _sandbox_index(monkeypatch, tmp_path)

    @dataclass
    class _Profile:
        agent_id: str = "a"
        model: str | None = None
        provider: str | None = None

        def load_modes_config(self) -> ModesConfig:
            return _modes(["normal", "plan", "auto"])

    sess = ChatSession(
        user_id="u1", profile=_Profile(), thread_id="t1",
        store=object(), checkpointer=object(),
    )
    console = _FakeConsole()
    assert sess.mode == "normal"

    _mode(sess, "plan", console)
    assert sess.mode == "plan"

    _mode(sess, "bogus", console)
    assert sess.mode == "plan"  # unchanged on an unknown name


# --------------------------------------------------------------------------- #
# _resolve_headless_mode (ziro/runtime/runner.py) — the --mode CLI validation
# both main.py's -p branch and chat_once.py's run() funnel through print_once.
# --------------------------------------------------------------------------- #


def _patch_profile(monkeypatch, modes_config: ModesConfig, agent_id: str = "a"):
    import ziro.runtime.runner as runner_mod

    class _Prof:
        def __init__(self) -> None:
            self.agent_id = agent_id

        def load_modes_config(self):
            return modes_config

    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: _Prof())


def test_resolve_headless_mode_empty_is_noop(monkeypatch):
    from ziro.runtime.runner import _resolve_headless_mode

    _patch_profile(monkeypatch, _modes(["normal", "plan"]))
    assert _resolve_headless_mode("a", "") is None
    assert _resolve_headless_mode("a", None) is None


def test_resolve_headless_mode_valid_passes_through(monkeypatch):
    from ziro.runtime.runner import _resolve_headless_mode

    _patch_profile(monkeypatch, _modes(["normal", "plan"]))
    assert _resolve_headless_mode("a", "plan") == "plan"


def test_resolve_headless_mode_unknown_falls_back_to_default_and_warns(monkeypatch, capsys):
    from ziro.runtime.runner import _resolve_headless_mode

    _patch_profile(monkeypatch, _modes(["normal", "plan"], default="normal"))
    result = _resolve_headless_mode("a", "bogus")
    assert result == "normal"
    captured = capsys.readouterr()
    assert "bogus" in captured.err
    assert "a" in captured.err  # agent id named in the warning


def test_resolve_headless_mode_unknown_on_mode_free_agent_returns_none(monkeypatch, capsys):
    from ziro.runtime.runner import _resolve_headless_mode

    _patch_profile(monkeypatch, ModesConfig(enabled=False))
    result = _resolve_headless_mode("a", "plan")
    assert result is None
    captured = capsys.readouterr()
    assert "plan" in captured.err
