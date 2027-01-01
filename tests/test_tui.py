"""Tests for the F12 Textual TUI (``ziro_cli/tui/``).

Offline + headless via Textual's ``run_test()`` harness (no real terminal). A
*fake* runner (not a real :class:`TurnRunner`) drives the app so there is no LLM
or graph. We assert: the layout mounts, a submitted turn paints the agent reply +
refreshes the side pane, and the approval modal dismisses with the chosen
:class:`InterruptResponse`.

The conftest hook runs plain ``async def test_*`` via ``asyncio.run``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import pytest

from ziro.graph.approvals import ApprovalQueue
from ziro.runtime.runner import TurnResult
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
from ziro.modes.models import ModeSpec, ModesConfig
from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.modals import ApprovalModal
from ziro_cli.tui.widgets import ChatInput, SidePane, StatusFooter, TranscriptLog


def _default_modes_config() -> ModesConfig:
    """Mirrors the shipped ``default`` agent's ``modes_policy.yaml`` (4 modes,
    enabled) — the config a mode-aware ``_FakeRunner`` carries by default."""
    return ModesConfig(
        enabled=True, default="normal",
        modes=[
            ModeSpec(name="normal", preset="passthrough"),
            ModeSpec(name="plan", preset="readonly", plan_gate=True,
                     exec_mode="ask", badge_color="steel"),
            ModeSpec(name="auto", preset="auto", badge_color="red"),
            ModeSpec(name="ask", preset="confirm", badge_color="amber"),
        ],
    )


# ---------------------------------------------------------------------------
# Fake runner
# ---------------------------------------------------------------------------


@dataclass
class _FakeProfile:
    agent_id: str = "fake"
    name: str | None = None  # meta.yaml display name; None ⇒ falls back to agent_id
    model: str | None = None
    description: str = "a fake agent"
    enabled: bool = True
    voice_enabled: bool = False

    def load_voice_config(self):
        from ziro.voice.models import VoiceConfig

        return VoiceConfig(enabled=self.voice_enabled)

    def load_compaction_config(self):
        # F16: a fixed window so the ContextBadge denominator is deterministic offline.
        from ziro.compaction.models import CompactionConfig

        return CompactionConfig(
            model_context_window=10000, reserved_output_tokens=1000,
            schema_headroom_pct=0.05, trigger_pct=0.75,
        )


class _FakeHuman:
    def __init__(self, text: str) -> None:
        self.content = text
        self.additional_kwargs: dict = {}


@dataclass
class _FakeAddResult:
    """Stand-in for ``ziro.capabilities.models.AddResult`` — only the fields
    ``_toggle_voice``'s setup worker reads (B4)."""

    deps_pending: bool = False
    steps: list = field(default_factory=list)


@dataclass
class _FakeCapabilityManager:
    """Stand-in for the F21 ``CapabilityManager`` surface the B4 voice-setup
    path reads: ``describe_missing`` (what to show on the setup screen) and
    ``add`` (what "Download & enable" runs). Set ``add_raises`` to an exception
    instance to simulate a mid-install failure (the real manager RAISES
    ``CapabilityInstallError`` from ``_install`` when e.g. pip fails)."""

    missing: list = field(default_factory=lambda: ["voice_policy.yaml disabled"])
    add_result: Any = None
    add_raises: Exception | None = None
    add_calls: list = field(default_factory=list)

    def describe_missing(self, cap_id: str) -> list:
        return list(self.missing)

    def add(self, cap_id: str, *, mode: str = "auto") -> _FakeAddResult:
        self.add_calls.append(cap_id)
        if self.add_raises is not None:
            raise self.add_raises
        return self.add_result if self.add_result is not None else _FakeAddResult()


def _shown(cls, req, **kw):
    """A modal built the way the app builds one: from a queued Pending and its queue."""
    q = ApprovalQueue()
    q.attach_consumer()
    q.push(req, scope="session")
    pending = q.next()
    assert pending is not None
    return cls(pending, q, **kw)


@dataclass
class _FakeRunner:
    """Minimal stand-in exposing the surface ``ZiroTUI`` reads."""

    profile: _FakeProfile = field(default_factory=_FakeProfile)
    queue: ApprovalQueue = field(default_factory=ApprovalQueue)
    thread_id: str = "t1"
    user_id: str = "u1"
    active_model: str = "fake-model"
    active_provider: str | None = None
    reasoning_effort: str | None = None
    reply: str = "hi there"
    shown: str | None = None  # MessageDisplay: what display_reply returns (None: the reply itself)
    emit_state: bool = False
    runs: list = field(default_factory=list)
    switches: list = field(default_factory=list)
    # F22/F23: the flavour/capability surface the shared CommandRegistry handlers read.
    pending_coro: Any = None
    # F33.3: a prompt-macro command queues its expanded turn here.
    pending_human: Any = None
    active_flavour: str | None = None
    # B4: the capability-manager surface _toggle_voice's guided-setup path reads.
    capabilities: Any = field(default_factory=_FakeCapabilityManager)
    # flavour-core (Phase C): the CURRENT flavour (chosen at launch; read by the
    # footer + threads_for — NOT switchable mid-chat). Distinct from the F22
    # active_flavour property above.
    flavour: str | None = None
    # Command consolidation: call-recording so a test can assert /thread new
    # actually triggered a fresh thread exactly once (vs. the retired /clear
    # merely falling through to a no-op hint).
    new_thread_calls: int = 0
    clear_conversation_calls: int = 0
    compact_calls: list = field(default_factory=list)
    # Thread deletion (Batch 2): call-recording + a configurable result so a
    # test can simulate a missing entry (delete_result=False).
    delete_calls: list = field(default_factory=list)
    delete_result: bool = True
    # Task 8: modes (mirrors TurnRunner.mode/modes_config/cycle_mode). Defaults to
    # the default-agent-style 4-mode config so cycle tests exercise a real cycle;
    # a mode-free test overrides with ``ModesConfig(enabled=False)``.
    mode: str = "normal"
    modes_config: Any = field(default_factory=_default_modes_config)
    # Mirrors TurnRunner.sync_mode_from_thread: the thread's persisted mode,
    # which exit_plan_mode writes directly (bypassing runner.mode). A test sets
    # this to simulate a mid-turn plan-approval transition.
    stored_mode: str | None = None

    def cycle_mode(self) -> str:
        if not self.modes_config.enabled or not self.modes_config.modes:
            return self.mode
        self.mode = self.modes_config.next_name(self.mode)
        return self.mode

    def set_mode(self, name: str) -> None:
        self.mode = name

    def sync_mode_from_thread(self) -> bool:
        if self.stored_mode and self.stored_mode != self.mode:
            self.mode = self.stored_mode
            return True
        return False

    def make_human(
        self,
        text: str,
        attach: Any,
        *,
        outside_media: bool = False,
        parse_refs: bool = True,
        synthetic_tag: str | None = None,
    ) -> tuple[_FakeHuman, list]:
        self.outside_media = outside_media
        self.parse_refs = parse_refs
        human = _FakeHuman(text)
        if synthetic_tag:
            human.additional_kwargs[synthetic_tag] = True
        return human, []

    async def run_turn(self, human, *, renderer, on_event=None) -> TurnResult:
        self.runs.append(human)
        if self.emit_state and on_event is not None:
            on_event(
                {
                    "type": "state",
                    "values": {
                        "todos": [{"content": "do X", "status": "in_progress"}],
                        "active_tools": ["rag:search_rag"],
                    },
                }
            )
        return TurnResult(thread_id=self.thread_id, agent_id="fake", reply=self.reply)

    async def display_reply(self, res) -> str:
        return res.reply if self.shown is None else self.shown

    # session-control surface used by the TUI command handlers
    async def switch_agent(self, agent_id: str) -> None:
        self.switches.append(("agent", agent_id))
        self.profile = _FakeProfile(agent_id=agent_id)
        self.thread_id = f"{agent_id}-thread"

    async def switch_model(
        self, model: str, provider: str | None = None, *, source: str | None = None, approve: object = None,
    ) -> None:
        self.switches.append(("model", model))
        self.active_provider = provider or self.active_provider
        self.active_model = model

    async def switch_provider(self, provider: str, model: str | None = None) -> None:
        self.switches.append(("provider", provider, model))
        self.active_provider = provider
        if model is not None:
            self.active_model = model

    async def switch_effort(self, effort: str) -> None:
        self.switches.append(("effort", effort))
        self.reasoning_effort = effort

    def switch_thread(self, thread_id: str) -> None:
        self.switches.append(("thread", thread_id))
        self.thread_id = thread_id

    def new_thread(self) -> None:
        self.new_thread_calls += 1
        self.thread_id = "fresh-thread"

    async def clear_conversation(self) -> None:
        self.clear_conversation_calls += 1
        self.thread_id = "fresh-conversation"

    async def compact_now(self, instructions: str = "") -> list[str]:
        self.compact_calls.append(instructions)
        return ["Compacted 3 messages."]

    async def delete_thread(self, thread_id: str) -> bool:
        """Mirrors TurnRunner.delete_thread's contract: records the call,
        mints a fresh thread if ``thread_id`` was the current one."""
        self.delete_calls.append(thread_id)
        if not self.delete_result:
            return False
        if thread_id == self.thread_id:
            self.new_thread()
        return True

    async def rebuild_for_user(self, user_id: str) -> None:
        self.switches.append(("user", user_id))
        self.user_id = user_id
        self.thread_id = f"{user_id}-thread"

    async def get_state_messages(self) -> list:
        return []

    def reset_langfuse(self) -> None:
        self.switches.append(("reset_langfuse", None))

    async def _resync_plugin_mcp(self) -> None:
        # Mirrors TurnRunner._resync_plugin_mcp (Task C3): best-effort,
        # awaited inline by the TUI after every thread switch (Task D3).
        self.switches.append(("resync_plugin_mcp", None))


@dataclass
class _HistoryRunner(_FakeRunner):
    """A ``_FakeRunner`` whose thread carries checkpointed history — for the
    A3 resumed-thread replay tests (attach / /thread / /threads)."""

    history: list = field(default_factory=list)

    async def get_state_messages(self) -> list:
        return self.history


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_app_mounts_core_widgets(monkeypatch):
    from ziro_cli.tui import widgets as W

    # thread id in the footer is an opt-in pref (default off) — turn it on to
    # exercise the full session-line contract this test checks.
    monkeypatch.setattr(W, "get_show_thread_in_footer", lambda: True, raising=False)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        # all core widgets present
        app.query_one(TranscriptLog)
        app.query_one(SidePane)
        app.query_one(StatusFooter)
        from ziro_cli.tui.widgets import ChatInput

        app.query_one(ChatInput)
        # footer carries the session line
        footer = app.query_one(StatusFooter)
        assert "fake" in footer.last_text
        assert "t1" in footer.last_text


async def test_footer_and_header_show_meta_name():
    """The agent's display name (meta.yaml) is the source of truth in the header +
    footer; the id is not shown when a name is present."""
    runner = _FakeRunner(profile=_FakeProfile(agent_id="researcher", name="Researcher"))
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import HeaderBar

        footer = app.query_one(StatusFooter)
        header = app.query_one(HeaderBar)
        assert "Researcher" in footer.last_text   # meta.yaml name
        assert "agent: researcher" not in footer.last_text  # not the bare id
        assert "Researcher" in header.last_text


async def test_footer_shows_provider_header_omits_model():
    """The active LLM model + provider render in the StatusFooter. The two-stage
    HeaderBar deliberately omits them (they'd only duplicate the footer) — its
    upper row is identity only (ZIRO · version · flavour › agent)."""
    from ziro_cli.tui.widgets import HeaderBar

    hb = HeaderBar()
    hb.set_session(agent="researcher", model="claude-sonnet-5", provider="anthropic")
    assert "researcher" in hb.last_text
    assert "claude-sonnet-5" not in hb.last_text   # model lives in the footer now
    assert "anthropic" not in hb.last_text          # provider too

    sf = StatusFooter()
    sf.set_session(agent="researcher", thread="t1", model="claude-sonnet-5",
                    provider="anthropic")
    assert "claude-sonnet-5" in sf.last_text
    assert "anthropic" in sf.last_text


async def test_header_and_footer_omit_provider_when_falsy():
    """A missing/falsy provider renders exactly as before — no stray ``()``."""
    from ziro_cli.tui.widgets import HeaderBar

    hb = HeaderBar()
    hb.set_session(agent="researcher", model="claude-sonnet-5", provider=None)
    assert "()" not in hb.last_text
    assert "anthropic" not in hb.last_text

    sf = StatusFooter()
    sf.set_session(agent="researcher", thread="t1", model="claude-sonnet-5",
                    provider="")
    assert "()" not in sf.last_text


async def test_footer_shows_generated_thread_title(tmp_path, monkeypatch):
    """F28 N1: once the threads index has a generated title for the thread,
    the footer shows it instead of the raw thread_id."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.state.fileio import atomic_write_json
    from ziro.state.threads_index import index_path

    atomic_write_json(index_path(), {
        "u_default_deadbeef": {
            "user": "u", "agent": "default", "title": "Weekly Plan",
        },
    })
    runner = _FakeRunner(thread_id="u_default_deadbeef")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._refresh_footer()
        await pilot.pause()
        assert app.store.thread == "Weekly Plan"


async def test_footer_falls_back_to_id_suffix_when_no_title(tmp_path, monkeypatch):
    """No index entry (or no title yet) → the footer shows an id-suffix, never
    the full raw thread_id (a fresh thread has no generated title yet)."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    runner = _FakeRunner(thread_id="u_default_deadbeef")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._refresh_footer()
        await pilot.pause()
        assert app.store.thread.endswith("deadbeef")
        assert app.store.thread != "u_default_deadbeef"


def test_sidepane_glyphs_match_todo_status_vocabulary():
    """The side pane must render the canonical status set (pending/in_progress/
    done/cancelled). Repro of the test-63 bug: the widget keyed on 'completed',
    a status that never exists, so 'done' todos rendered as blank '[ ]' —
    indistinguishable from pending even though the backend marked them done."""
    pane = SidePane()
    pane.update_state(
        [
            {"content": "pend", "status": "pending"},
            {"content": "doing", "status": "in_progress"},
            {"content": "finished", "status": "done"},
            {"content": "dropped", "status": "cancelled"},
        ],
        [],
    )
    text = pane.last_text
    assert "[✓] finished" in text  # done -> tick (was blank)
    assert "[~] doing" in text
    assert "[-] dropped" in text  # cancelled -> - (was blank)
    assert "[ ] pend" in text


async def test_submitting_input_runs_turn_and_paints_reply():
    runner = _FakeRunner(reply="the agent reply", emit_state=True)
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import ChatInput

        inp = app.query_one(ChatInput)
        inp.value = "hello agent"
        await pilot.press("enter")
        # let the worker run to completion
        await app.workers.wait_for_complete()
        await pilot.pause()

        # the turn ran once
        assert len(runner.runs) == 1
        assert runner.outside_media is True  # typed by the local user
        # the state event updated the side pane
        side = app.query_one(SidePane)
        assert "do X" in side.last_text
        assert "rag:search_rag" in side.last_text


async def test_message_display_replaces_committed_answer_only():
    runner = _FakeRunner(reply="ORIGINAL", shown="SHOWN")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import ChatInput

        app.query_one(ChatInput).value = "hello agent"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        text = _transcript_text(app)
        assert "SHOWN" in text and "ORIGINAL" not in text
        assert len(runner.runs) == 1 and runner.runs[0].content == "hello agent"  # the graph got the user's text unchanged


async def test_prompt_macro_command_expands_and_runs_turn(monkeypatch):
    """A plugin prompt-macro runs under '#': it expands its template into a user
    message and drives a normal turn (via runner.pending_human)."""
    from ziro_cli.commands.prompt_macros import make_prompt_command
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"mp/mp"})
    runner = _FakeRunner(reply="macro reply")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.commands is not None
        app.commands.register(make_prompt_command("mp:greet", "Hi $ARGUMENTS", "greeter", "mp/mp"))

        from ziro_cli.tui.widgets import ChatInput

        inp = app.query_one(ChatInput)
        inp.value = "#mp:greet there"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert len(runner.runs) == 1
        assert runner.runs[0].content == "Hi there"  # expanded template (no injected note)
        assert runner.pending_human is None  # consumed


async def test_plugin_command_single_enter_and_labeled(monkeypatch):
    """A fully-typed '#' plugin command fires on the FIRST Enter (even with the
    suggestion popup open) and is labeled in the transcript, not dumped raw."""
    from ziro_cli.commands.prompt_macros import make_prompt_command
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"mp/mp"})
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.commands is not None
        app.commands.register(make_prompt_command("mp:go", "DO IT", "go", "mp/mp"))
        from ziro_cli.tui.widgets import ChatInput, CommandSuggestions, TranscriptLog

        inp = app.query_one(ChatInput)
        sug = app.query_one(CommandSuggestions)
        sug.set_commands(app.commands.all())
        inp.value = "#mp:go"
        sug.update_for("#mp:go")           # popup open, row highlighted
        assert sug.display is True
        await pilot.press("enter")          # ONE enter
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert len(runner.runs) == 1        # fired on first Enter
        assert runner.runs[0].content == "DO IT"  # expanded template (no injected note)
        transcript = app.query_one(TranscriptLog)
        # labeled, not the raw expanded template shown as a user line
        text = " ".join(str(line) for line in transcript.lines)
        assert "plugin" in text.lower()


async def test_slash_plugin_command_redirects_in_tui():
    from ziro_cli.commands.prompt_macros import make_prompt_command

    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.commands is not None
        app.commands.register(make_prompt_command("mp:greet", "Hi", "greeter", "mp/mp"))
        from ziro_cli.tui.widgets import ChatInput, TranscriptLog

        inp = app.query_one(ChatInput)
        inp.value = "/mp:greet"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert len(runner.runs) == 0  # did NOT run a turn
        transcript = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "use #mp:greet" in transcript


async def test_shift_enter_and_ctrl_j_insert_newline_enter_submits():
    """Multiline input: Shift+Enter / Ctrl+J add a newline (never submit); a plain
    Enter sends the whole buffer and clears the box."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.focus()
        await pilot.press("h", "i")
        await pilot.press("shift+enter")          # newline, not submit
        await pilot.press("t", "h", "e", "r", "e")
        assert inp.value == "hi\nthere"
        assert len(runner.runs) == 0
        await pilot.press("ctrl+j")               # terminal-agnostic newline
        await pilot.press("x")
        assert inp.value == "hi\nthere\nx"
        assert len(runner.runs) == 0
        await pilot.press("enter")                # submit the multiline buffer
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert len(runner.runs) == 1
        assert runner.runs[0].content == "hi\nthere\nx"
        assert inp.value == ""                    # cleared after submit


async def test_up_arrow_moves_cursor_between_lines_when_no_popup():
    """With the suggestion popup hidden, Up/Down navigate the input's lines instead
    of being swallowed by the (priority) suggestion bindings."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.focus()
        await pilot.press("a")
        await pilot.press("shift+enter")
        await pilot.press("b")                    # cursor now on row 1
        await pilot.press("up")
        assert inp.cursor_location[0] == 0        # moved up to row 0


async def test_transcript_follows_bottom_but_not_when_scrolled_up():
    """Smart follow: a write sticks to the bottom only when the reader is already
    there. After the user scrolls up, a late write must NOT yank them down — the
    'lost control of scroll' bug."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        log = app.query_one(TranscriptLog)
        # Fill well past one screen so there is something to scroll.
        for i in range(200):
            log.write(f"line {i}")
        await pilot.pause()
        assert log._at_bottom()                 # auto-followed to the bottom
        bottom = log.scroll_offset.y

        # User scrolls up to read history.
        log.scroll_home(animate=False)
        await pilot.pause()
        assert not log._at_bottom()
        parked = log.scroll_offset.y

        # A late write (e.g. the final reply of a long turn) must NOT move them.
        log.write("a late line while scrolled up")
        await pilot.pause()
        assert log.scroll_offset.y == parked    # stayed put — no yank
        assert not log._at_bottom()

        # Scrolling back to the bottom resumes following.
        log.scroll_end(animate=False)
        await pilot.pause()
        log.write("now following again")
        await pilot.pause()
        assert log._at_bottom()


async def test_reply_followed_after_viewport_shrinks():
    """The live tail growing below the log shrinks its viewport without moving
    scroll_y. That must not count as the reader scrolling up: the final reply
    still lands in view (e2e repro: reply checkpointed but never on screen)."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        log = app.query_one(TranscriptLog)
        for i in range(200):
            log.write(f"line {i}")
        await pilot.pause()
        assert log._at_bottom()
        log.styles.height = log.size.height - 5   # what a growing live tail does
        await pilot.pause()
        log.add_agent("21")
        await pilot.pause()
        assert log.scroll_offset.y >= log.max_scroll_y - 1   # reply in view


async def test_add_user_always_jumps_to_bottom():
    """A new user turn returns to the bottom even if the user had scrolled up."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        log = app.query_one(TranscriptLog)
        for i in range(200):
            log.write(f"line {i}")
        await pilot.pause()                      # let layout compute max_scroll_y
        log.scroll_home(animate=False)
        await pilot.pause()
        assert not log._at_bottom()
        log.add_user("my new message")
        await pilot.pause()
        assert log._at_bottom()                 # sending jumps to the bottom


async def test_pageup_scrolls_transcript_even_while_busy():
    """PageUp/PageDown scroll the transcript regardless of focus or a busy turn —
    the input holds focus, so the RichLog's own scroll keys never fire. Repro of
    'during a long task I lost scroll/up-down control'."""
    runner = _BlockingRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        log = app.query_one(TranscriptLog)
        for i in range(200):
            log.write(f"line {i}")
        await pilot.pause()
        assert log._at_bottom()

        # Start a long (hanging) turn so the app is busy.
        from ziro_cli.tui.widgets import ChatInput

        app.query_one(ChatInput).value = "hang please"
        await pilot.press("enter")
        for _ in range(50):
            if app._turn_active:
                break
            await pilot.pause()
        assert app._busy is True

        # PageUp must scroll the transcript up even though a turn is running and the
        # input is focused.
        before = log.scroll_offset.y
        await pilot.press("pageup")
        await pilot.pause()
        assert log.scroll_offset.y < before     # scrolled up

        # Ctrl+End jumps back to the bottom.
        await pilot.press("ctrl+end")
        await pilot.pause()
        assert log._at_bottom()

        # Clean teardown (stop the hanging turn while widgets are still mounted).
        app.action_stop_turn()
        await app.workers.wait_for_complete()
        await pilot.pause()


async def test_up_down_scroll_transcript_when_input_empty():
    """With the input empty and no popup, Up/Down scroll the transcript (the keys a
    user instinctively reaches for) instead of doing nothing in the empty input."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        log = app.query_one(TranscriptLog)
        for i in range(200):
            log.write(f"line {i}")
        await pilot.pause()
        assert log._at_bottom()
        # empty input → Up scrolls the transcript up
        await pilot.press("up")
        await pilot.pause()
        assert not log._at_bottom()
        # Down scrolls back toward the bottom
        for _ in range(400):
            await pilot.press("down")
            await pilot.pause()
            if log._at_bottom():
                break
        assert log._at_bottom()


async def test_up_down_scroll_with_single_line_input():
    """Up/Down scroll the transcript even with a single-line draft in the input (no
    newline = no cursor job for the arrows) — fixes 'leftover command text blocks
    scroll after a modal'."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        log = app.query_one(TranscriptLog)
        for i in range(200):
            log.write(f"line {i}")
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.value = "a draft message"   # single line; popup hides (non-slash)
        await pilot.pause()
        assert log._at_bottom()
        await pilot.press("up")
        await pilot.pause()
        assert not log._at_bottom()      # scrolled despite text in the input


async def test_popup_open_then_modal_keeps_control():
    """The user's exact repro: slash-popup open, then a modal opens automatically.
    The popup must hide (so it can't capture Up/Down after), the modal must be
    arrow-navigable + Esc-deniable, and focus returns to the input afterward."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import CommandSuggestions

        sug = app.query_one(CommandSuggestions)
        inp = app.query_one(ChatInput)
        inp.value = "/agent "
        await pilot.pause()                   # flush the input Changed event first
        sug.update_for("/agent ")
        assert sug.display is True            # popup open

        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: shell:run_shell",
            options=["allow", "deny", "allow_always"],
            default_action="deny",
        )
        result: dict = {}

        async def push_and_wait():
            result["value"] = await app._approve(req)

        app.run_worker(push_and_wait())

        from textual.widgets import Button

        from ziro_cli.tui.modals import ApprovalModal

        for _ in range(20):
            if isinstance(app.screen, ApprovalModal) and isinstance(app.focused, Button):
                break
            await pilot.pause()
        assert isinstance(app.screen, ApprovalModal)
        assert sug.display is False           # popup hidden behind the modal
        # arrows navigate the modal buttons (control NOT lost)
        assert isinstance(app.focused, Button) and app.focused.id == "opt-allow"
        await pilot.press("right")
        assert app.focused is app.screen.query_one("#opt-deny", Button)
        await pilot.press("escape")           # Esc → deny
        await pilot.pause()
        assert result["value"] == InterruptResponse(action="deny", source="human")
        assert app.focused is app.query_one(ChatInput)  # focus restored


async def test_up_down_still_move_cursor_when_typing():
    """When the input has text, Up/Down move the editing cursor (not scroll) — the
    empty-input scroll must not break multiline editing."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.focus()
        await pilot.press("a")
        await pilot.press("shift+enter")
        await pilot.press("b")              # cursor on row 1, input non-empty
        await pilot.press("up")
        assert inp.cursor_location[0] == 0  # moved the cursor, did not scroll


async def test_input_typed_while_busy_is_queued_not_dropped():
    """Typing + Enter during a turn must be QUEUED (captured + cleared + acknowledged),
    not silently dropped — the 'can't type while the agent works' bug."""
    runner = _BlockingRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.value = "first message"
        await pilot.press("enter")
        for _ in range(50):
            if app._turn_active:
                break
            await pilot.pause()
        assert app._busy is True

        # Type a second message while busy → queued, not dropped.
        inp.value = "second while busy"
        await pilot.press("enter")
        await pilot.pause()
        assert [item.payload for item in app._queue.items()] == ["second while busy"]  # captured, not discarded
        assert inp.value == ""                             # input cleared (feedback)
        assert "queued" in _transcript_text(app).lower()

        # Clean teardown: clear the queue so the stop doesn't drain into another
        # (hanging) blocking turn, then stop the in-flight one.
        app._queue.clear({"message"})
        app.action_stop_turn()
        await app.workers.wait_for_complete()
        await pilot.pause()


async def test_queued_input_drains_after_turn():
    """A message queued during a turn runs once the turn finishes (drain on idle)."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._queue.put("message", "queued msg")  # as if typed mid-turn
        inp = app.query_one(ChatInput)
        inp.value = "trigger turn"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        await app.workers.wait_for_complete()     # the drained turn
        await pilot.pause()
        # both the trigger and the queued message ran, in order
        assert len(runner.runs) == 2
        assert runner.runs[0].content == "trigger turn"
        assert runner.runs[1].content == "queued msg"


async def test_a_raising_queue_item_keeps_the_items_behind_it():
    """A queued item that raises never loses the items behind it.

    The drain runs the lines the user typed, then the re-invokes, then the
    wakes: a slash command that raises must not drop the lines queued behind
    it. The remainder goes back into the queue and runs in the next drain.
    The failure never leaves the worker: a worker that raises ends the
    Textual application, and the requeued items would be dropped with it.
    """
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    ran: list[str] = []

    async def _dispatch(text: str, *, await_turn: bool = False) -> None:
        if text == "boom":
            raise RuntimeError("the slash command failed")
        ran.append(text)

    async with app.run_test() as pilot:
        await pilot.pause()
        app._dispatch_line = _dispatch  # type: ignore[method-assign]
        app._queue.put("message", "boom")
        app._queue.put("message", "behind")
        await app._drain_seq(app._queue.begin_drain())  # the failure never leaves the worker
        # the item behind the failing one is queued again, not lost
        assert [item.payload for item in app._queue.items()] == ["behind"]
        for _ in range(10):
            await pilot.pause()
            await asyncio.sleep(0.05)
        assert ran == ["behind"], "the line behind the failing one was lost"
        assert app.is_running, "the app died with the failing queue item"


async def test_a_raising_queue_item_does_not_end_the_real_tui():
    """The requeue survives an exception in the REAL TUI.

    The drain runs in a Textual worker, and a worker that raises ends the
    application (``exit_on_error`` is the default), so the items the requeue
    put back would be dropped with it. The failure is caught inside the
    worker: the app lives and the items behind the failing one still run.
    """
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    ran: list[str] = []

    async def _dispatch(text: str, *, await_turn: bool = False) -> None:
        if text == "boom":
            raise RuntimeError("the slash command failed")
        ran.append(text)

    async with app.run_test() as pilot:
        await pilot.pause()
        app._dispatch_line = _dispatch  # type: ignore[method-assign]
        app._queue.put("message", "boom")
        app._queue.put("message", "behind")
        app._drain_pending()
        for _ in range(20):
            await pilot.pause()
            await asyncio.sleep(0.05)
        assert app.is_running, "the app died with the failing queue item"
        assert ran == ["behind"], "the line behind the failing one was lost"


async def test_scroll_binding_disabled_under_modal():
    """When a modal is on top, the transcript-scroll bindings step aside so PageUp/
    PageDown scroll the modal's own content."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        # No modal → scroll binding active.
        assert app.check_action("scroll_transcript", ("pageup",)) is True
        from ziro_cli.tui.skills_panel import SkillsModal

        app.push_screen(SkillsModal([]))
        await pilot.pause()
        # Modal on top → binding steps aside (False lets the key reach the modal).
        assert app.check_action("scroll_transcript", ("pageup",)) is False


async def test_approval_modal_button_dismisses_with_response():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: run_shell",
            payload={"tool": "run_shell"},
            options=["allow", "deny"],
            default_action="deny",
        )

        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(_shown(ApprovalModal, req))

        app.run_worker(push_and_wait())
        await pilot.pause()
        # Wait for the modal button to be mounted AND laid out (non-zero region)
        # before pressing it — a coordinate click on an un-laid-out widget raises
        # OutOfBounds. Press the button via its widget reference, which is robust to
        # the exact on-screen offset.
        from textual.widgets import Button

        button = app.screen.query_one("#opt-allow", Button)
        for _ in range(10):
            if button.region:
                break
            await pilot.pause()
        button.press()
        await pilot.pause()

        assert result["value"] == InterruptResponse(action="allow", source="human")


async def test_approval_modal_shows_plugin_command_chip():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()

        def _req(**extra):
            return InterruptRequest(
                kind=InterruptKind.TOOL_PERMISSION, reason="r",
                payload={"tool": "shell:run_shell", **extra},
                options=["allow", "deny"], default_action="deny")

        app.run_worker(app.push_screen_wait(_shown(
            ApprovalModal, _req(chip="plugin [b]command", plugin_id="local/mp", args={"command": "echo [/oops]"}))))
        await pilot.pause()
        assert "[/oops]" in str(app.screen.query_one("#detail").render())
        assert "PLUGIN [B]COMMAND" in str(app.screen.query_one("#chip").render())
        app.screen.action_cancel()
        await pilot.pause()

        app.run_worker(app.push_screen_wait(_shown(ApprovalModal, _req())))
        await pilot.pause()
        assert len(app.screen.query("#chip")) == 0


async def test_approval_modal_arrow_keys_reach_other_options():
    """The modal must be fully keyboard-operable: arrows move between options so the
    user can reach deny / allow_always without a mouse, and Enter confirms it.
    (Repro: mouse clicks didn't register; only the auto-focused 'allow' was reachable.)"""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: shell:run_shell",
            payload={"tool": "shell:run_shell"},
            options=["allow", "deny", "allow_always"],
            default_action="deny",
        )
        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(_shown(ApprovalModal, req))

        app.run_worker(push_and_wait())
        from textual.widgets import Button

        # First option ('allow') is focused on open (wait for mount + auto-focus).
        for _ in range(20):
            if isinstance(app.screen, ApprovalModal) and isinstance(app.focused, Button):
                break
            await pilot.pause()
        assert isinstance(app.focused, Button) and app.focused.id == "opt-allow"
        # Right twice → 'allow_always' is focused, then Enter selects it.
        await pilot.press("right")
        await pilot.press("right")
        assert app.focused is app.screen.query_one("#opt-allow_always", Button)
        await pilot.press("enter")
        await pilot.pause()
        assert result["value"] == InterruptResponse(action="allow_always", source="human")


async def test_approval_modal_escape_denies():
    """Esc is the safe way out of a permission modal (dismisses with 'deny')."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: shell:run_shell",
            options=["allow", "deny", "allow_always"],
            default_action="deny",
        )
        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(_shown(ApprovalModal, req))

        app.run_worker(push_and_wait())
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert result["value"] == InterruptResponse(action="deny", source="human")


async def test_approval_modal_labels_session_grant():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: custom:deploy",
            options=["allow", "allow_session", "deny"],
            default_action="deny",
        )
        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(_shown(ApprovalModal, req))

        app.run_worker(push_and_wait())
        await pilot.pause()
        from textual.widgets import Button, Static

        button = app.screen.query_one("#opt-allow_session", Button)
        assert str(button.label) == "Allow for session"
        assert any("Lasts until this thread is deleted." in str(widget.render())
                   for widget in app.screen.query(Static))
        app.screen.action_cancel()
        await pilot.pause()


async def test_working_indicator_toggles_display():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import WorkingIndicator

        wi = app.query_one(WorkingIndicator)
        assert wi.display is False  # idle by default
        wi.start()
        assert wi.display is True
        assert wi.FRAMES[0] in "".join(wi.FRAMES)  # animates braille frames
        wi.stop()
        assert wi.display is False


async def test_busy_change_keeps_the_started_label():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import WorkingIndicator

        wi = app.query_one(WorkingIndicator)
        wi.start("Agent working…  ·  Ctrl+S to stop")
        app.store.busy = True  # what the BusyChanged that _drive posts does
        await pilot.pause()
        assert "Ctrl+S to stop" in str(wi.render())


async def test_slash_suggestions_show_and_tab_completes():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import ChatInput

        from ziro_cli.tui.widgets import CommandSuggestions

        inp = app.query_one(ChatInput)
        sug = app.query_one(CommandSuggestions)

        # non-slash text → no suggestions
        sug.update_for("hello")
        assert sug.display is False
        assert sug.matches == []

        # typing "/a" → suggestions visible; "agent" matches; insert text is "/agent "
        inp.value = "/a"
        sug.update_for("/a")
        assert sug.display is True
        assert "/agent " in sug.matches
        assert sug.selected_insert == "/agent "

        # Tab completes the input to the highlighted command (trailing space)
        app.action_complete_command()
        assert inp.value == "/agent "

        # a bare "/" lists every command
        sug.update_for("/")
        names = {m.strip().lstrip("/") for m in sug.matches}
        assert {"help", "agent", "thread", "model", "quit"} <= names


async def test_hash_palette_shows_plugin_commands_grouped():
    from ziro_cli.commands.registry import Command

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import CommandSuggestions

        assert app.commands is not None
        app.commands.register(
            Command("ralph-loop:cancel-ralph", "Cancel active Ralph Loop",
                    lambda s, a, c: None, source="plugin"))  # type: ignore[arg-type]
        app.commands.register(
            Command("ralph-loop:ralph-loop", "Start Ralph Loop",
                    lambda s, a, c: None, source="plugin"))  # type: ignore[arg-type]
        sug = app.query_one(CommandSuggestions)
        sug.set_commands(app.commands.all())

        # '#' → plugin commands only, as #-prefixed inserts
        sug.update_for("#")
        assert sug.display is True
        assert "#ralph-loop:cancel-ralph " in sug.matches
        assert "#ralph-loop:ralph-loop " in sug.matches
        # a dim plugin-id header is painted
        assert "ralph-loop" in sug.last_text
        # NO core command leaks into the # palette
        assert not any(m.startswith("#help") for m in sug.matches)


async def test_hash_palette_windows_and_scrolls_with_many_commands():
    """Many plugin commands across plugins: the '#' palette must stay bounded
    (rows + injected headers fit the box, so it never clips) and expose a '↓ N more'
    scroll affordance + arrow navigation to reach commands past the first window."""
    from ziro_cli.commands.registry import Command

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import CommandSuggestions

        assert app.commands is not None
        # 24 commands across 6 plugins (4 each) → far more than fits one window.
        for pi in range(6):
            for ci in range(4):
                app.commands.register(Command(
                    f"plug{pi}:cmd{ci}", f"help {pi}.{ci}",
                    lambda s, a, c: None, source="plugin"))  # type: ignore[arg-type]
        sug = app.query_one(CommandSuggestions)
        sug.set_commands(app.commands.all())

        sug.update_for("#")
        assert len(sug.matches) == 24              # full list kept, not truncated
        # Rendered content is bounded (rows + headers + hints ≤ ~14 lines) — no clip.
        assert sug.last_text.count("\n") + 1 <= 14
        assert "↓" in sug.last_text                # scroll affordance for the rest
        assert "#plug0:cmd0 " in sug.matches        # inserts are #-prefixed

        # Arrow down past the first window reaches later commands; the window slides.
        for _ in range(20):
            sug.move(1)
        assert sug.selected == 20
        assert sug.selected_insert == "#plug5:cmd0 "
        assert "↑" in sug.last_text                # overflow hint above now
        assert sug.last_text.count("\n") + 1 <= 14  # still bounded after scrolling


async def test_slash_palette_excludes_plugin_commands():
    from ziro_cli.commands.registry import Command

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import CommandSuggestions

        assert app.commands is not None
        app.commands.register(
            Command("mp:greet", "greet", lambda s, a, c: None, source="plugin"))  # type: ignore[arg-type]
        sug = app.query_one(CommandSuggestions)
        sug.set_commands(app.commands.all())

        sug.update_for("/")
        names = {m.strip().lstrip("/") for m in sug.matches}
        assert "help" in names            # core still present
        assert "mp:greet" not in names    # plugin excluded from /


async def test_suggestions_arg_mode_and_arrow_navigation():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import CommandSuggestions

        sug = app.query_one(CommandSuggestions)

        # "/agent " → ARGUMENT mode: real agent ids from the codebase.
        sug.update_for("/agent ")
        assert sug.display is True
        assert all(m.startswith("/agent ") for m in sug.matches)
        ids = [m.split(" ", 1)[1] for m in sug.matches]
        assert "researcher" in ids  # shipped agent
        first = sug.selected_insert

        # Down moves the highlight to the next row.
        sug.move(1)
        assert sug.selected == 1
        assert sug.selected_insert != first
        # Up clamps at the top.
        sug.move(-1)
        sug.move(-1)
        assert sug.selected == 0

        # filtering by prefix narrows the argument list.
        sug.update_for("/agent research")
        assert sug.matches
        assert all("research" in m.lower() for m in sug.matches)


async def test_agent_suggestions_show_names_insert_ids():
    """The /agent dropdown displays the meta.yaml names but inserts the stable id;
    typing either the id or the name still finds the agent."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import CommandSuggestions

        sug = app.query_one(CommandSuggestions)
        sug.update_for("/agent ")
        # inserts use the stable id (no spaces) …
        assert "/agent default" in sug.matches
        assert "/agent researcher" in sug.matches
        # … while the rendered list shows the friendly meta.yaml names.
        assert "Generalist" in sug.last_text
        assert "Researcher" in sug.last_text
        # typing the id narrows correctly
        sug.update_for("/agent researcher")
        assert sug.matches == ["/agent researcher"]
        # and typing the NAME resolves to the right id
        sug.update_for("/agent generalist")
        assert sug.matches == ["/agent default"]


async def test_down_arrow_key_moves_selection():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import CommandSuggestions

        sug = app.query_one(CommandSuggestions)
        sug.update_for("/agent ")  # arg mode, multiple agents
        assert sug.selected == 0
        await pilot.press("down")  # exercises the real priority keybinding
        await pilot.pause()
        assert sug.selected == 1


async def test_long_arg_list_scrolls_past_window(monkeypatch):
    # 30 models — more than MAX_ROWS (12). Navigation must reach all of them and the
    # rendered window must slide so the selection stays visible.
    models = [f"vendor/model-{i:02d}" for i in range(30)]
    monkeypatch.setattr(
        ZiroTUI, "_model_ids", staticmethod(lambda: list(models))
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import CommandSuggestions

        sug = app.query_one(CommandSuggestions)
        sug.update_for("/model ")
        assert len(sug.matches) == 30  # full list kept, not truncated
        # arrow down past the first window
        for _ in range(20):
            sug.move(1)
        assert sug.selected == 20
        assert sug.selected_insert == "/model vendor/model-20"
        # the rendered window followed the selection (row 20 is visible)
        assert "model-20" in sug.last_text
        assert "model-00" not in sug.last_text  # scrolled off the top
        assert "↑" in sug.last_text  # overflow hint above
        # clamps at the end
        for _ in range(100):
            sug.move(1)
        assert sug.selected == 29
        assert "model-29" in sug.last_text


async def test_model_arg_mode_uses_catalog(monkeypatch):
    # Offline catalog → stub the provider so the picker is deterministic.
    monkeypatch.setattr(
        ZiroTUI, "_model_ids",
        staticmethod(lambda: ["anthropic/claude-x", "openai/gpt-z", "google/gemini-q"]),
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import CommandSuggestions

        sug = app.query_one(CommandSuggestions)
        sug.update_for("/model anthropic")
        assert sug.matches == ["/model anthropic/claude-x"]


async def test_help_command_lists_without_running_a_turn():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import ChatInput

        inp = app.query_one(ChatInput)
        inp.focus()
        inp.value = "/help"
        await pilot.press("enter")
        await pilot.pause()
        # /help is intercepted before the model — no turn ran.
        assert runner.runs == []


async def test_skills_modal_box_is_centered_on_screen():
    """Bug fix (A): the skills popup — like the other legacy modals — used to
    render flush top-left. Its CSS (#skills-panel) only centers CONTENT inside
    the box; nothing ever centered the box itself on the screen. A wide
    terminal makes an off-center box obvious."""
    from ziro_cli.tui.skills_panel import SkillsModal

    app = ZiroTUI(_FakeRunner())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.push_screen(SkillsModal([]))
        await pilot.pause()
        box = app.screen.query_one("#skills-panel")
        region = box.region
        assert region.x > 0
        expected_x = (120 - region.width) // 2
        assert abs(region.x - expected_x) <= 2


async def test_skills_command_opens_popup(monkeypatch):
    from ziro.core.skills_catalog import SkillInfo

    fake = [
        SkillInfo(name="Deep Research", description="Multi-source research.",
                  skill_id="deep-research", path=None),  # type: ignore[arg-type]
    ]
    monkeypatch.setattr("ziro.core.skills_catalog.list_skills", lambda **kw: fake)
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/skills")
        assert handled is True
        await pilot.pause()
        from ziro_cli.tui.skills_panel import SkillsModal

        assert isinstance(app.screen, SkillsModal)  # the popup is on top
        assert runner.runs == []                    # opening a popup is not a turn


async def test_skills_popup_loads_off_the_ui_thread_with_a_loader(monkeypatch):
    """/skills froze the TUI while a large plugin library was read on the UI thread.
    The popup now opens at once with a loader and fills in from a worker thread."""
    import threading

    from textual.widgets import LoadingIndicator, Static

    from ziro.core.skills_catalog import SkillInfo
    from ziro_cli.tui.skills_panel import SkillsModal

    release, loader_thread = threading.Event(), []

    def slow_list_skills(**kw):
        loader_thread.append(threading.current_thread())
        release.wait(10)
        return [SkillInfo(name="Deep Research", description="d", skill_id="deep-research", path=None)]  # type: ignore[arg-type]

    monkeypatch.setattr("ziro.core.skills_catalog.list_skills", slow_list_skills)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_open_skills()
        await pilot.pause()
        assert isinstance(app.screen, SkillsModal)  # open before the library finished loading
        assert app.screen.query(LoadingIndicator)
        assert "loading" in str(app.screen.query_one("#skills-title", Static).render())
        release.set()
        await app.screen.workers.wait_for_complete()
        await pilot.pause()
        assert loader_thread and loader_thread[0] is not threading.main_thread()
        assert not app.screen.query(LoadingIndicator)
        assert "1 available" in str(app.screen.query_one("#skills-title", Static).render())
        entry = app.screen.query_one(".skill-entry", Static)
        drawn = "\n".join(entry.render_line(y).text for y in range(entry.size.height))
        assert "Deep Research" in drawn


async def test_skills_popup_entry_renders_markdown_and_literal_names(monkeypatch):
    """One Static per entry (layout cost): the description still renders as Markdown,
    and a plugin-supplied name with brackets is shown as is, never parsed as markup."""
    from textual.widgets import Static

    from ziro.core.skills_catalog import SkillInfo

    monkeypatch.setattr(
        "ziro.core.skills_catalog.list_skills",
        lambda **kw: [SkillInfo(name="pdf [beta]", description="Use **bold** and `code`.",
                                skill_id="pdf", path=None)],  # type: ignore[arg-type]
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.action_open_skills()
        await pilot.pause()
        modal = app.screen
        await modal.workers.wait_for_complete()
        await pilot.pause()
        entry = modal.query_one(".skill-entry", Static)
        drawn = "\n".join(entry.render_line(y).text for y in range(entry.size.height))
        assert "pdf [beta]" in drawn
        assert "Use bold and code." in drawn  # Markdown syntax consumed, not shown raw


async def test_skills_popup_code_uses_the_theme_not_rich_defaults(monkeypatch):
    """Rich drew inline code cyan on black and code blocks on Monokai's background,
    black boxes on a light theme. Code now sits on the entry's own background."""
    from rich.color import Color
    from textual.widgets import Static

    from ziro.core.skills_catalog import SkillInfo
    from ziro_cli.tui.theme import active

    monkeypatch.setattr(
        "ziro.core.skills_catalog.list_skills",
        lambda **kw: [SkillInfo(name="pdf", description="Run `make pdf`.\n\n```\nblock line\n```",
                                skill_id="pdf", path=None)],  # type: ignore[arg-type]
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.action_open_skills()
        await pilot.pause()
        modal = app.screen
        await modal.workers.wait_for_complete()
        await pilot.pause()
        entry = modal.query_one(".skill-entry", Static)
        segs = {s.text.strip(): s.style for y in range(entry.size.height)
                for s in entry.render_line(y) if s.text.strip() and s.style}
        backdrop = segs["Run"].bgcolor
        assert segs["make pdf"].bgcolor == backdrop
        assert segs["block line"].bgcolor == backdrop
        assert segs["make pdf"].color == Color.parse(active().foreground)


async def test_skills_popup_shows_a_load_error_instead_of_spinning(monkeypatch):
    from textual.widgets import LoadingIndicator, Static

    def broken(**kw):
        raise OSError("disk gone")

    monkeypatch.setattr("ziro.core.skills_catalog.list_skills", broken)
    from ziro_cli.tui.skills_panel import SkillsModal

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_open_skills()
        await pilot.pause()
        modal = app.screen  # the modal's own workers, not the chat screen's
        assert isinstance(modal, SkillsModal)
        await modal.workers.wait_for_complete()
        await pilot.pause()
        assert not modal.query(LoadingIndicator)
        assert "unavailable" in str(modal.query_one("#skills-title", Static).render())
        assert any("disk gone" in str(s.render()) for s in modal.query("#skills-list Static"))


async def test_skills_popup_closed_while_loading_is_harmless(monkeypatch):
    import threading

    from ziro_cli.tui.skills_panel import SkillsModal

    release = threading.Event()
    monkeypatch.setattr("ziro.core.skills_catalog.list_skills", lambda **kw: (release.wait(10), [])[1])
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_open_skills()
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, SkillsModal)
        app.pop_screen()  # closed before the worker returns
        await pilot.pause()
        release.set()
        await modal.workers.wait_for_complete()
        await pilot.pause()
        assert not isinstance(app.screen, SkillsModal)


async def test_skills_popup_closed_while_entries_mount_is_harmless(monkeypatch):
    """Windows CI caught the race: the popup closed between the worker's awaits and
    its title update raised NoMatches, which fails the worker and the whole app."""
    from ziro.core.skills_catalog import SkillInfo
    from ziro_cli.tui.skills_panel import SkillsModal

    monkeypatch.setattr(
        "ziro.core.skills_catalog.list_skills",
        lambda **kw: [SkillInfo(name="X", description="d", skill_id="x", path=None)],  # type: ignore[arg-type]
    )
    real_entries, modals = SkillsModal._entries, []

    def entries_then_close(self, skills):
        modals.append(self)
        self.app.pop_screen()  # lands while the worker awaits the mount
        return real_entries(self, skills)

    monkeypatch.setattr(SkillsModal, "_entries", entries_then_close)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_open_skills()
        for _ in range(50):
            if modals:
                break
            await pilot.pause()
        [modal] = modals
        await modal.workers.wait_for_complete()
        await pilot.pause()
        assert not isinstance(app.screen, SkillsModal)
        assert app.is_running  # a failed worker would have exited the app


async def test_skills_modal_close_button_dismisses(monkeypatch):
    """The skills popup has a clear Close button that returns to the chat."""
    from ziro.core.skills_catalog import SkillInfo

    monkeypatch.setattr(
        "ziro.core.skills_catalog.list_skills",
        lambda **kw: [SkillInfo(name="X", description="d", skill_id="x", path=None)],  # type: ignore[arg-type]
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_open_skills()
        await pilot.pause()
        from textual.widgets import Button

        from ziro_cli.tui.skills_panel import SkillsModal

        assert isinstance(app.screen, SkillsModal)
        btn = app.screen.query_one("#skills-close", Button)
        assert "Close" in str(btn.label)
        btn.press()
        await pilot.pause()
        assert not isinstance(app.screen, SkillsModal)  # dismissed → back to chat


async def test_ctrl_c_quits_from_a_pushed_screen(monkeypatch):
    """Bug fix: Ctrl+C used to die whenever ANY screen was pushed on top (the
    mandatory API-key wizard included) — a non-priority app binding is excluded
    from a pushed screen's binding chain. priority=True (mirroring the ctrl+s
    stop precedent) reaches quit from anywhere, e.g. the wizard's key section,
    which otherwise has no other way out. Quit is now a double-tap (a single
    Ctrl+C only warns); both presses must reach the app from the pushed screen."""
    from ziro_cli.tui.screens.wizard import WizardScreen

    # two taps a loaded machine stalls apart are still "in quick succession"; the slow-tap test pins the window
    monkeypatch.setattr("ziro_cli.tui.app._QUIT_DOUBLE_TAP_SECONDS", 60.0)
    app = ZiroTUI(_FakeRunner())
    exited = {"n": 0}
    app.exit = lambda *a, **k: exited.__setitem__("n", exited["n"] + 1)  # type: ignore[method-assign]
    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(WizardScreen())
        await pilot.pause()
        assert app.screen is not app.screen_stack[0]  # the wizard really is on top

        await pilot.press("ctrl+c")
        await pilot.pause()
        assert exited["n"] == 0  # first tap only warns
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert exited["n"] == 1  # second tap (quick succession) quits


async def test_ctrl_c_with_selection_copies_instead_of_quitting():
    """Critical (popup-polish review): Textual's base Screen binds ctrl+c
    (NON-priority) to ``screen.copy_text`` — our ``priority=True`` quit binding
    would win unconditionally, so selecting text anywhere and pressing Ctrl+C
    to COPY instantly quit the app. With a selection active, quit must step
    aside (``check_action`` → False, so the key falls through the binding
    chain) and the screen's own copy binding fires instead."""
    app = ZiroTUI(_FakeRunner())
    exited = {"n": 0}
    app.exit = lambda *a, **k: exited.__setitem__("n", exited["n"] + 1)  # type: ignore[method-assign]
    copied: list[str] = []
    app.copy_to_clipboard = lambda text: copied.append(text)  # type: ignore[method-assign]
    async with app.run_test() as pilot:
        await pilot.pause()
        # Cheapest honest selection: report selected text exactly as the screen
        # would after a real mouse drag (instance-level override) — the REAL
        # binding chain, check_action gate, and copy action all still run.
        app.screen.get_selected_text = lambda: "hello world"  # type: ignore[method-assign]
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert exited["n"] == 0                 # still running — NOT quit
        assert copied == ["hello world"]        # the screen copy binding fired


async def test_ctrl_c_without_selection_still_quits_from_base_screen(monkeypatch):
    """The selection gate must not cost the normal quit: no selection anywhere
    → a double-tap ctrl+c exits (the pushed-screen case is pinned by
    test_ctrl_c_quits_from_a_pushed_screen above)."""
    # two taps a loaded machine stalls apart are still "in quick succession"; the slow-tap test pins the window
    monkeypatch.setattr("ziro_cli.tui.app._QUIT_DOUBLE_TAP_SECONDS", 60.0)
    app = ZiroTUI(_FakeRunner())
    exited = {"n": 0}
    app.exit = lambda *a, **k: exited.__setitem__("n", exited["n"] + 1)  # type: ignore[method-assign]
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.screen.get_selected_text() is None  # sanity: nothing selected
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert exited["n"] == 0  # first tap only warns
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert exited["n"] == 1  # second tap quits


async def test_ctrl_c_slow_second_tap_does_not_quit():
    """The double-tap must be in QUICK succession: a second Ctrl+C after the
    window has lapsed is treated as a fresh first tap (warns again), not a quit."""
    app = ZiroTUI(_FakeRunner())
    exited = {"n": 0}
    app.exit = lambda *a, **k: exited.__setitem__("n", exited["n"] + 1)  # type: ignore[method-assign]
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert exited["n"] == 0  # first tap warns
        # Simulate the window lapsing: push the last-tap time into the past.
        app._last_ctrl_c -= 10.0
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert exited["n"] == 0  # too slow → warns again, does NOT quit


async def test_handoff_send_button_dismisses_with_text():
    """The handoff modal exposes a Send button (not just Enter) for discoverability."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.HANDOFF, reason="Need human input",
            options=[], default_action="__queue__",
        )
        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(_shown(ApprovalModal, req))

        app.run_worker(push_and_wait())
        await pilot.pause()
        from textual.widgets import Button, Input

        app.screen.query_one("#handoff-reply", Input).value = "ship it"
        btn = app.screen.query_one("#handoff-send", Button)
        for _ in range(10):
            if btn.region:
                break
            await pilot.pause()
        btn.press()
        await pilot.pause()
        assert result["value"] == InterruptResponse(action="ship it", source="human")


async def test_agent_switch_executes_in_tui():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/agent researcher")
        assert handled is True
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert ("agent", "researcher") in runner.switches
        assert runner.runs == []  # a switch is not a model turn


async def test_turn_runs_on_background_graph_loop_and_paints():
    # The fix: the graph runs on a DEDICATED loop (not the UI loop). Drive a turn
    # through that path and assert the reply is painted + the state event marshalled
    # back to the UI side pane via call_from_thread.
    import threading

    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    try:
        runner = _FakeRunner(reply="cross-loop reply", emit_state=True)
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            from ziro_cli.tui.widgets import ChatInput

            inp = app.query_one(ChatInput)
            inp.value = "hello"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert len(runner.runs) == 1
            side = app.query_one(SidePane)
            assert "do X" in side.last_text  # state event crossed loops to the UI
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=5)


async def test_cross_loop_approval_modal_shows_and_resolves():
    """HITL approval during a REAL (cross-loop) turn must show the modal and resolve.

    Root cause repro: the graph runs on a background loop, so the interrupt renderer
    is _approve_cross, which must run push_screen_wait inside a Textual worker. The
    old code used run_coroutine_threadsafe (no worker) → Textual pushed the modal onto
    the stack and THEN raised NoActiveWorker, orphaning an invisible modal that
    captured all input (the "can't type / can't scroll" freeze during shell/write
    turns). This test fails on the old path and passes once the modal runs in a worker.
    """
    import threading

    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    try:
        @dataclass
        class _ApprovingRunner(_FakeRunner):
            async def run_turn(self, human, *, renderer, on_event=None) -> TurnResult:
                self.runs.append(human)
                req = InterruptRequest(
                    kind=InterruptKind.TOOL_PERMISSION,
                    reason="Approve tool call: run_shell",
                    payload={"tool": "run_shell"},
                    options=["allow", "deny"],
                    default_action="deny",
                )
                resp = renderer(req)
                if hasattr(resp, "__await__"):
                    resp = await resp
                return TurnResult(thread_id=self.thread_id, agent_id="fake",
                                  reply=f"approved={resp.action}")

        runner = _ApprovingRunner()
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one(ChatInput).value = "use the shell"
            await pilot.press("enter")

            from textual.widgets import Button

            from ziro_cli.tui.modals import ApprovalModal

            for _ in range(100):  # the modal must actually mount on the UI loop
                if isinstance(app.screen, ApprovalModal):
                    break
                await pilot.pause()
            assert isinstance(app.screen, ApprovalModal), \
                "approval modal never shown (orphaned modal / NoActiveWorker)"

            button = app.screen.query_one("#opt-allow", Button)
            for _ in range(10):
                if button.region:
                    break
                await pilot.pause()
            button.press()
            await app.workers.wait_for_complete()
            await pilot.pause()
            # the approval resolved and the turn finished (input is usable again)
            assert "approved=allow" in _transcript_text(app)
            assert not isinstance(app.screen, ApprovalModal)
            assert app._busy is False
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=5)


async def test_voice_command_reports_disabled():
    # Default voice_policy is OFF → /voice now offers the B4 guided setup screen
    # instead of a dead-end message; voice stays off until the user opts in.
    runner = _FakeRunner()  # profile.voice_enabled = False
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/voice on")
        assert handled is True
        # the pushed VoiceSetupScreen needs a beat to mount (push_screen schedules
        # it) before the test's `async with` block tears the app down.
        await pilot.pause()
        assert app._voice_on is False  # stayed off (policy disabled)


async def test_voice_disabled_offers_setup_screen():
    """B4: cfg.enabled False → VoiceSetupScreen (not a dead-end message),
    listing what the F21 capability manager reports as missing."""
    from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

    runner = _FakeRunner()  # profile.voice_enabled = False
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/voice on")
        await pilot.pause()
        assert isinstance(app.screen, VoiceSetupScreen)
        assert "voice_policy.yaml disabled" in app.screen._missing


async def test_voice_setup_accept_installs_and_turns_voice_on(monkeypatch):
    """B4: policy already enabled but the first VoiceSession.build fails (deps/
    model missing) → setup screen appears; accepting runs the capability add
    (exactly once) and, once the retried build succeeds, turns voice ON."""
    import ziro.voice.pipeline as voice_pipeline
    from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

    calls = {"n": 0}
    real_build = voice_pipeline.VoiceSession.build

    def _flaky_build(cfg):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("faster_whisper missing")
        return real_build(cfg)

    monkeypatch.setattr(voice_pipeline.VoiceSession, "build", staticmethod(_flaky_build))

    runner = _FakeRunner(profile=_FakeProfile(voice_enabled=True))
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/voice on")
        await pilot.pause()
        assert isinstance(app.screen, VoiceSetupScreen)
        await pilot.press("enter")  # "Download & enable" is default-focused
        await app.workers.wait_for_complete()
        await pilot.pause()
    assert runner.capabilities.add_calls == ["voice-local"]
    assert app._voice_on is True
    assert app._voice_session is not None
    assert calls["n"] == 2  # first attempt failed, retry after add() succeeded


async def test_voice_setup_not_now_leaves_voice_off_and_skips_add():
    """B4: declining the setup screen never calls capability add and leaves
    voice off — "leave it" per the user report."""
    from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

    runner = _FakeRunner()  # profile.voice_enabled = False
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/voice on")
        await pilot.pause()
        assert isinstance(app.screen, VoiceSetupScreen)
        await pilot.press("escape")  # "Not now"
        await pilot.pause()
    assert runner.capabilities.add_calls == []
    assert app._voice_on is False
    assert app._voice_session is None


async def test_voice_setup_deps_pending_does_not_turn_voice_on():
    """B4: when add() reports deps still pending (e.g. no pip / offline), the
    setup worker must not claim success — voice stays off."""
    from ziro.capabilities.models import Step

    runner = _FakeRunner()
    runner.capabilities.add_result = _FakeAddResult(
        deps_pending=True, steps=[Step.guided("pip install ziro[voice-local]")],
    )
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/voice on")
        await pilot.pause()
        await pilot.press("enter")  # "Download & enable"
        await app.workers.wait_for_complete()
        await pilot.pause()
        text = _transcript_text(app)
    assert runner.capabilities.add_calls == ["voice-local"]
    assert app._voice_on is False
    assert "pip install ziro[voice-local]" in text


async def test_voice_setup_install_error_reports_and_does_not_crash():
    """B4 review fix: a mid-install failure (network drop, resolver error)
    RAISES CapabilityInstallError out of manager.add(); the setup worker must
    catch it and report in the transcript — an uncaught raise in a Textual
    worker (default exit_on_error=True) would crash the whole app, exactly the
    dead-end this feature exists to prevent."""
    from ziro.capabilities import CapabilityInstallError

    runner = _FakeRunner()
    runner.capabilities.add_raises = CapabilityInstallError("pip failed")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/voice on")
        await pilot.pause()
        await pilot.press("enter")  # "Download & enable"
        await app.workers.wait_for_complete()
        await pilot.pause()
        # the app is still alive: its widgets are queryable and no exception
        # escaped the worker (run_test re-raises any app crash on exit).
        text = _transcript_text(app)
    assert runner.capabilities.add_calls == ["voice-local"]
    assert app._voice_on is False
    assert "voice setup failed" in text
    assert "pip failed" in text


async def test_capability_routes_through_registry():
    # Regression: /capability (+ its /cap alias) has no bespoke branch in
    # _handle_command; it must be delegated to the shared CommandRegistry, NOT
    # reported as "Unknown command" (the drift bug where a REPL command
    # silently 404s in the TUI).
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        for line in ("/capability", "/cap"):
            handled = await app._handle_command(line)
            assert handled is True, line
        text = _transcript_text(app)
        assert "Unknown command" not in text


async def test_flavour_command_is_not_recognised_in_chat():
    """Flavour is chosen once at launch and cannot be switched mid-chat: the
    /flavour command was removed. It falls through to the retired-command
    redirect hint rather than opening a picker or rebuilding the session."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        for line in ("/flavour", "/flavour research"):
            assert await app._handle_command(line) is True
        text = _transcript_text(app)
        assert "/flavour was removed" in text
        assert runner.flavour is None  # never switched


async def test_voice_command_toggles_when_enabled():
    runner = _FakeRunner(profile=_FakeProfile(voice_enabled=True))
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/voice on")
        assert app._voice_on is True
        assert app._voice_session is not None  # built lazily from the config
        await app._handle_command("/voice off")
        assert app._voice_on is False


class _FakeRecorder:
    def __init__(self) -> None:
        self.recording = False
        self.starts = 0
        self.stops = 0
        self.cancels = 0

    def start(self) -> None:
        self.recording = True
        self.starts += 1

    def stop(self) -> bytes:
        self.recording = False
        self.stops += 1
        return b"wavbytes"

    def cancel(self) -> None:
        self.recording = False
        self.cancels += 1


class _FakeVoice:
    def __init__(self, recorder: _FakeRecorder) -> None:
        from types import SimpleNamespace

        self.cfg = SimpleNamespace(max_record_seconds=60.0)
        self._rec = recorder
        self.spoke: list = []

    def make_recorder(self) -> _FakeRecorder:
        return self._rec

    def transcribe(self, audio: bytes) -> str:
        return "hello from voice"

    def speak(self, text: str) -> None:
        self.spoke.append(text)


async def test_record_toggle_does_not_block_ui_then_runs_turn():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        rec = _FakeRecorder()
        app._voice_session = _FakeVoice(rec)
        app._voice_on = True

        # First Ctrl+R → START. Recording must NOT mark the app busy (so the stop
        # key still works — this is the freeze fix).
        app.action_record()
        assert rec.recording is True
        assert rec.starts == 1
        assert app._busy is False

        # Second Ctrl+R → STOP → transcribe (worker) → run the turn.
        app.action_record()
        assert rec.recording is False
        assert rec.stops == 1
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert len(runner.runs) == 1  # transcription became a turn


async def test_escape_cancels_recording_without_a_turn():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        rec = _FakeRecorder()
        app._voice_session = _FakeVoice(rec)
        app._voice_on = True

        app.action_record()  # start
        assert rec.recording is True
        app.action_cancel_record()  # Esc
        assert rec.recording is False
        assert rec.cancels == 1
        assert app._busy is False
        assert runner.runs == []  # cancelled → no turn


def _transcript_text(app) -> str:
    """Flatten the RichLog scrollback to plain text (markup stripped) for asserts."""
    log = app.query_one(TranscriptLog)
    return "\n".join(getattr(s, "text", "") for s in log.lines)


@dataclass
class _BlockingRunner(_FakeRunner):
    """A runner whose turn hangs until cancelled — to exercise the stop path."""

    started: asyncio.Event = field(default_factory=asyncio.Event)

    async def run_turn(self, human, *, renderer, on_event=None) -> TurnResult:
        self.runs.append(human)
        self.started.set()
        await asyncio.sleep(60)  # never completes on its own; cancelled by /stop
        return TurnResult(thread_id=self.thread_id, agent_id="fake", reply="late")


async def test_ctrl_s_stops_an_inflight_turn():
    runner = _BlockingRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import ChatInput

        app.query_one(ChatInput).value = "hang please"
        await pilot.press("enter")
        # wait until the turn is actually running
        for _ in range(50):
            if app._turn_active:
                break
            await pilot.pause()
        assert app._turn_active is True

        await pilot.press("ctrl+s")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert app._busy is False
        assert app._turn_active is False
        assert "stopped" in _transcript_text(app).lower()
        # the langfuse tracer is reset after a stop (cancel leaks span state)
        assert ("reset_langfuse", None) in runner.switches


async def test_slash_stop_works_while_busy():
    runner = _BlockingRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import ChatInput

        inp = app.query_one(ChatInput)
        inp.value = "hang please"
        await pilot.press("enter")
        for _ in range(50):
            if app._turn_active:
                break
            await pilot.pause()
        assert app._busy is True

        # Submitting /stop while busy must still reach the cancel path.
        inp.value = "/stop"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert app._turn_active is False
        assert "stopped" in _transcript_text(app).lower()


async def test_popup_command_opens_while_busy(monkeypatch):
    """A popup command (/skills, /mcp) typed mid-turn must still open — the _busy
    guard drops normal turns but NOT popup/read-only commands (they can't harm the
    running turn). Repro of: '/mcp and such popup commands do nothing while busy'."""
    from ziro.core.skills_catalog import SkillInfo

    monkeypatch.setattr(
        "ziro.core.skills_catalog.list_skills",
        lambda **kw: [SkillInfo(name="X", description="d", skill_id="x", path=None)],  # type: ignore[arg-type]
    )
    runner = _BlockingRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import ChatInput

        inp = app.query_one(ChatInput)
        inp.value = "hang please"
        await pilot.press("enter")
        for _ in range(50):
            if app._turn_active:
                break
            await pilot.pause()
        assert app._busy is True

        # Type /skills while the turn is running. A fully-typed command now fires
        # on the FIRST Enter (single-Enter fix). The popup must open despite
        # _busy (the bypass under test).
        inp.value = "/skills"
        await pilot.pause()
        await pilot.press("enter")   # submits "/skills" on the first Enter
        await pilot.pause()

        from ziro_cli.tui.skills_panel import SkillsModal

        assert isinstance(app.screen, SkillsModal)  # popup opened mid-turn
        assert app._busy is True                    # the turn is still running underneath

        # Clean shutdown: close the popup and stop the turn so _drive's finally runs
        # while the widgets are still mounted (else the cancelled worker races teardown).
        app.pop_screen()
        app.action_stop_turn()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app._turn_active is False


async def test_stop_is_a_noop_when_idle():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_stop_turn()  # nothing running → must not raise
        await pilot.pause()
        assert app._turn_active is False


async def test_tui_thread_new_and_retired_hints():
    """/thread new starts a fresh thread; /clear starts a fresh conversation (D96); /theme lists the themes (D91)."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()

        handled = await app._handle_command("/thread new")
        # /thread new now routes through action_new_thread(), which runs the
        # switch as a fire-and-forget worker (like /agent, /model, /thread <id>)
        # instead of a direct await — wait for it before asserting.
        await app.workers.wait_for_complete()
        assert handled is True
        assert runner.new_thread_calls == 1
        assert "fresh thread" in _transcript_text(app).lower()

        handled = await app._handle_command("/clear")
        await app.workers.wait_for_complete()
        assert handled is True
        assert runner.clear_conversation_calls == 1 and runner.new_thread_calls == 1
        assert "fresh conversation" in _transcript_text(app).lower()

        assert await app._handle_command("/theme") is True
        assert "Themes (-> = active):" in _transcript_text(app)


async def test_tui_compact_writes_notices():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert await app._handle_command("/compact keep the API names") is True
        await app.workers.wait_for_complete()
        assert runner.compact_calls == ["keep the API names"]
        assert "Compacted 3 messages." in _transcript_text(app)


async def test_tui_compact_holds_busy_and_queues_typed_lines():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    seen: dict = {}
    real = runner.compact_now

    async def compact_now(instructions: str = "") -> list[str]:
        seen["busy"] = app._busy
        return await real(instructions)

    runner.compact_now = compact_now
    async with app.run_test() as pilot:
        await pilot.pause()
        assert await app._handle_command("/compact") is True
        assert app._busy is True  # set before the worker runs: a line typed now is queued, not started
        await app.workers.wait_for_complete()
        assert seen["busy"] is True and app._busy is False


async def test_tui_compact_replayed_from_the_queue_runs_inline():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert await app._handle_command("/compact keep", await_turn=True) is True
        assert runner.compact_calls == ["keep"] and app._busy is False  # done on return: the drain worker is not cancelled


async def test_tui_compact_refused_while_busy():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True
        assert await app._handle_command("/compact") is True
        await app.workers.wait_for_complete()
        assert runner.compact_calls == [] and app._busy is True
        assert "Wait for the current turn" in _transcript_text(app)


async def test_tui_compact_failure_resets_busy():
    runner = _FakeRunner()
    app = ZiroTUI(runner)

    async def boom(instructions: str = "") -> list[str]:
        raise RuntimeError("[/nope] bad")

    runner.compact_now = boom
    async with app.run_test() as pilot:
        await pilot.pause()
        assert await app._handle_command("/compact") is True
        await app.workers.wait_for_complete()
        assert app._busy is False and "compact failed" in _transcript_text(app)


async def test_tui_theme_command_applies_and_repaints(monkeypatch, tmp_path):
    """D91: /theme <name> in the TUI applies the palette live, persists it and
    posts ThemeChanged so the store-bound widgets repaint."""
    from ziro.core import ui_prefs
    import ziro_cli.tui.theme as theme_mod

    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        try:
            assert await app._handle_command("/theme carbon") is True
            await pilot.pause()
            await pilot.pause()
            assert theme_mod.active().name == "carbon" and app.store.theme == "carbon"
            assert ui_prefs.get_theme_pref() == "carbon"
            assert await app._handle_command("/theme") is True
            assert "-> carbon" in _transcript_text(app)
        finally:
            theme_mod.set_active("ziro")


async def test_settings_theme_edit_posts_theme_changed():
    """A /settings → theme edit must repaint the store-bound widgets
    (HeaderBar/SidePane re-bake literal hex on store.theme): the dismiss
    callback posts ThemeChanged with the now-active palette. The retired
    /theme branch was the only prior poster, so without this a settings
    theme change leaves them stale."""
    import ziro_cli.tui.theme as theme_mod

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.store.theme == "ziro"  # store default
        try:
            handled = await app._handle_command("/settings")
            assert handled is True
            theme_mod.set_active("nord")  # as if the wizard theme section applied it
            from ziro_cli.tui.screens.wizard import SettingsResult

            app.screen.dismiss(SettingsResult("theme", "openrouter"))
            await pilot.pause()
            await pilot.pause()
            assert app.store.theme == "nord"
        finally:
            theme_mod.set_active("ziro")


async def test_settings_footer_thread_edit_refreshes_footer(monkeypatch):
    """A /settings → footer_thread_id edit must repaint the footer live: the
    dismiss callback calls _refresh_footer() directly (pure UI, no runner/graph
    mutation) so the thread segment reflects the freshly toggled pref without a
    rebuild. Mirrors test_settings_theme_edit_posts_theme_changed's shape — an
    "as if the wizard section applied it" step (toggling the pref, like
    theme_mod.set_active) followed by the SettingsResult dismiss."""
    from ziro_cli.tui import widgets as W

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        monkeypatch.setattr(W, "get_show_thread_in_footer", lambda: False, raising=False)
        footer = app.query_one(StatusFooter)
        footer.set_session(agent="fake", thread="t1", model="fake-model")
        assert "thread:" not in footer.last_text

        handled = await app._handle_command("/settings")
        assert handled is True
        from ziro_cli.tui.screens.wizard import SettingsResult

        monkeypatch.setattr(W, "get_show_thread_in_footer", lambda: True, raising=False)
        app.screen.dismiss(SettingsResult("footer_thread_id", "openrouter"))
        await pilot.pause()
        await pilot.pause()
        assert "thread:" in footer.last_text


async def test_settings_provider_edit_calls_switch_provider_with_compatible_model(
    monkeypatch,
):
    """Direct regression test for the reported 404: a /settings → provider
    edit must call ``runner.switch_provider(provider, model)`` where ``model``
    belongs to the NEWLY selected provider — never the old buggy
    ``runner.switch_agent(profile.agent_id)`` (which rebuilt the LLM off the
    CURRENT agent's own possibly-mismatched pin and could hand the previous
    provider's model to the new provider, 404-ing). The agent here pins an
    unrelated (openrouter) model to prove it is never reused verbatim for the
    switched-to (anthropic) provider."""

    def _fake_default_model(provider: str | None = None) -> str:
        if provider == "anthropic":
            return "anthropic/claude-sonnet-4"
        return "openrouter/x-ai/grok-4"  # wrong-provider control value

    # Global default provider is DIFFERENT from the one the wizard operated on, so a
    # revert to the old `get_default_provider()` re-read (the bug) would switch to the
    # wrong provider and fail the assertions below.
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda *_: "openrouter")
    monkeypatch.setattr("ziro.core.config.get_default_model", _fake_default_model)

    runner = _FakeRunner(profile=_FakeProfile(model="openrouter/some-pinned-model"))
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()

        assert await app._handle_command("/settings") is True
        await pilot.pause()
        from ziro_cli.tui.screens.wizard import SettingsScreen

        assert isinstance(app.screen, SettingsScreen)
        from ziro_cli.tui.screens.wizard import SettingsResult

        app.screen.dismiss(SettingsResult("provider", "anthropic"))
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert ("provider", "anthropic", "anthropic/claude-sonnet-4") in runner.switches
        # NOT the global default ("openrouter") — proves scoping to result.provider.
        assert not any(s[:2] == ("provider", "openrouter") for s in runner.switches)
        assert not any(s[0] == "agent" for s in runner.switches)  # NOT the old switch_agent bug


@pytest.mark.parametrize("current", ["anthropic/old-model", "anthropic/new-model"])
async def test_settings_model_edit_calls_switch_model_even_when_agent_pins_a_model(
    monkeypatch, current,
):
    """A /settings → model edit must call ``runner.switch_model`` even when
    the active agent pins its own model — the old code gated this branch on
    ``profile.model is None`` and silently no-op'd (just a transcript note)
    for a pinned agent. That guard was deliberately removed: a thread's
    chosen default model overrides the agent's pin. Only a change to the
    active provider or model needs a rebind. The model is
    resolved for the SELECTED provider (result.provider), NOT the global default —
    so a revert to the old ``get_default_model()`` (global) re-read is caught."""

    def _fake_default_model(provider: str | None = None) -> str:
        if provider == "anthropic":
            return "anthropic/new-model"
        return "openrouter/wrong-default"  # the global-default control value

    monkeypatch.setattr("ziro.core.config.get_default_model", _fake_default_model)
    # Global default provider differs from the wizard's selected provider ("anthropic").
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda *_: "openrouter")

    runner = _FakeRunner(
        profile=_FakeProfile(model="openrouter/pinned-model"),
        active_model=current, active_provider="openrouter",
    )
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()

        assert await app._handle_command("/settings") is True
        await pilot.pause()
        from ziro_cli.tui.screens.wizard import SettingsScreen

        assert isinstance(app.screen, SettingsScreen)
        from ziro_cli.tui.screens.wizard import SettingsResult

        app.screen.dismiss(SettingsResult("model", "anthropic"))
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert ("model", "anthropic/new-model") in runner.switches
        assert runner.active_provider == "anthropic"
        # NOT the global-default model — proves scoping to result.provider.
        assert not any(s == ("model", "openrouter/wrong-default") for s in runner.switches)


# ---------------------------------------------------------------------------
# P2 (instant popups): busy bypass + deferred actions
# ---------------------------------------------------------------------------


async def test_settings_thread_user_open_instantly_when_busy(monkeypatch):
    """/settings, /thread, /user must OPEN their popup instantly while a turn
    is running — only the MUTATION they might commit is deferred (see the
    drain tests below). Repro-guard for the old busy guard, which used to
    print 'queued (after current turn)' and never open the popup at all."""
    monkeypatch.setattr(
        "ziro.state.threads_index.threads_for",
        lambda user_id, flavour=None: [("t-other", {"title": "old chat", "agent": "fake"})],
    )
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True

        from ziro_cli.tui.screens.pickers import ThreadPickerScreen, UserPickerScreen
        from ziro_cli.tui.screens.wizard import SettingsScreen

        assert await app._handle_command("/settings") is True
        await pilot.pause()
        assert isinstance(app.screen, SettingsScreen)
        app.pop_screen()
        await pilot.pause()

        assert await app._handle_command("/thread") is True
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)
        app.pop_screen()
        await pilot.pause()

        assert await app._handle_command("/user") is True
        await pilot.pause()
        assert isinstance(app.screen, UserPickerScreen)
        app.pop_screen()
        await pilot.pause()

        text = _transcript_text(app).lower()
        assert "queued (" not in text          # the OLD busy-guard phrasing
        assert app._deferred_actions == []     # merely opening never defers anything


async def test_mid_busy_thread_pick_defers_then_applies_on_drain(monkeypatch):
    """A thread pick made WHILE a turn is running must not touch the runner
    immediately (the running turn may be mid-iteration over graph/tool state)
    — it defers to ``_deferred_actions`` with a queued notice, and only
    actually switches once ``_drain_deferred_actions`` runs (the turn-end
    boundary)."""
    monkeypatch.setattr(
        "ziro.state.threads_index.threads_for",
        lambda user_id, flavour=None: [("t-other", {"title": "old chat", "agent": "fake"})],
    )
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True

        await app._handle_command("/thread")
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import ThreadPickerScreen

        assert isinstance(app.screen, ThreadPickerScreen)
        app.screen.dismiss("t-other")  # simulate picking the (only) row
        await pilot.pause()

        assert runner.thread_id == "t1"                       # NOT switched yet
        assert not any(s[0] == "thread" for s in runner.switches)
        text = _transcript_text(app)
        assert "queued" in text.lower()
        assert "applies when this turn finishes" in text.lower()
        assert len(app._deferred_actions) == 1

        # Turn-end boundary.
        app._busy = False
        await app._drain_deferred_actions()
        await pilot.pause()

        assert runner.thread_id == "t-other"                  # applied now
        assert ("thread", "t-other") in runner.switches
        assert app._deferred_actions == []
        assert app._busy is False


async def test_mid_busy_thread_arg_path_defers_then_applies_on_drain(monkeypatch):
    """The `/thread <id>` ARG form (not just the picker) must defer too — it
    runs inline (not via `_switch`), so it needs its own busy gate."""
    monkeypatch.setattr(
        "ziro.state.threads_index.threads_for",
        lambda user_id, flavour=None: [("t-other", {"title": "old chat", "agent": "fake"})],
    )
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True

        handled = await app._handle_command("/thread t-other")
        assert handled is True
        assert runner.thread_id == "t1"                       # NOT switched yet
        text = _transcript_text(app)
        assert "queued" in text.lower()
        assert len(app._deferred_actions) == 1

        app._busy = False
        await app._drain_deferred_actions()
        await pilot.pause()

        assert runner.thread_id == "t-other"
        assert ("thread", "t-other") in runner.switches


async def test_mid_busy_user_pick_defers_then_applies_on_drain():
    """The /user picker's pick callback must defer its rebuild while busy."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True

        await app._handle_command("/user")
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import UserPickerScreen

        assert isinstance(app.screen, UserPickerScreen)
        app.screen.dismiss("u2")
        await pilot.pause()

        assert runner.user_id == "u1"                         # NOT switched yet
        assert not any(s[0] == "user" for s in runner.switches)
        assert "queued" in _transcript_text(app).lower()
        assert len(app._deferred_actions) == 1

        app._busy = False
        await app._drain_deferred_actions()
        await pilot.pause()

        assert runner.user_id == "u2"
        assert ("user", "u2") in runner.switches


async def test_mid_busy_settings_key_rebind_defers_then_applies_on_drain():
    """/settings → key edit must not rebind the model while a turn is running
    — it defers, and only rebinds once the drain runs."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True

        await app._handle_command("/settings")
        await pilot.pause()
        from ziro_cli.tui.screens.wizard import SettingsResult

        app.screen.dismiss(SettingsResult("key", "openrouter"))
        await pilot.pause()

        assert not any(s[0] == "model" for s in runner.switches)
        assert "queued" in _transcript_text(app).lower()
        assert len(app._deferred_actions) == 1

        app._busy = False
        await app._drain_deferred_actions()
        await pilot.pause()

        assert any(s == ("model", "fake-model") for s in runner.switches)


async def test_mid_busy_voice_install_defers_then_applies_on_drain(monkeypatch):
    """Voice's install-and-enable must defer WHOLESALE while busy: manager.add
    re-registers tools into the shared registry a running turn may be
    iterating, so it must not run concurrently with a turn. Mirrors
    test_voice_setup_accept_installs_and_turns_voice_on's flaky-build setup
    (policy enabled, first build fails) but confirms install-and-enable while
    busy first."""
    import ziro.voice.pipeline as voice_pipeline

    calls = {"n": 0}
    real_build = voice_pipeline.VoiceSession.build

    def _flaky_build(cfg):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("faster_whisper missing")
        return real_build(cfg)

    monkeypatch.setattr(voice_pipeline.VoiceSession, "build", staticmethod(_flaky_build))

    runner = _FakeRunner(profile=_FakeProfile(voice_enabled=True))
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/voice on")  # first build fails → offers setup
        await pilot.pause()
        from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

        assert isinstance(app.screen, VoiceSetupScreen)

        app._busy = True  # a turn starts running before the user confirms setup
        app.screen.dismiss(True)  # "Download & enable"
        await pilot.pause()

        assert runner.capabilities.add_calls == []            # NOT installed yet
        assert "queued" in _transcript_text(app).lower()
        assert len(app._deferred_actions) == 1

        app._busy = False
        await app._drain_deferred_actions()
        await pilot.pause()

        assert runner.capabilities.add_calls == ["voice-local"]
        assert app._voice_on is True
        assert calls["n"] == 2  # first attempt failed, retry after add() succeeded


async def test_deferred_action_drains_automatically_at_turn_end():
    """End-to-end: a mutation deferred mid-turn must apply on its OWN, via the
    real `_drive` finally boundary — no test-only manual drain call."""
    runner = _BlockingRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import ChatInput

        app.query_one(ChatInput).value = "hang please"
        await pilot.press("enter")
        for _ in range(50):
            if app._turn_active:
                break
            await pilot.pause()
        assert app._busy is True

        await app._handle_command("/settings")
        from ziro_cli.tui.screens.wizard import SettingsResult

        app.screen.dismiss(SettingsResult("key", "openrouter"))
        await pilot.pause()
        assert len(app._deferred_actions) == 1
        assert not any(s[0] == "model" for s in runner.switches)

        app.action_stop_turn()  # ends the turn → _drive's finally drains
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert app._deferred_actions == []
        assert any(s == ("model", "fake-model") for s in runner.switches)


async def test_deferred_action_drains_at_switch_end_without_a_turn(monkeypatch):
    """_busy is also True during /agent-/model-/think-style switches — a popup
    mutation committed MID-SWITCH must apply when the SWITCH finishes, not
    linger until some later typed message's turn ends (which would run on the
    old thread first: an ordering violation, under a misleading 'applies when
    this turn finishes' notice with no turn even running)."""
    monkeypatch.setattr(
        "ziro.state.threads_index.threads_for",
        lambda user_id, flavour=None: [("t-other", {"title": "old chat", "agent": "fake"})],
    )
    release = asyncio.Event()

    class _SlowSwitchRunner(_FakeRunner):
        async def switch_model(
            self, model: str, provider: str | None = None, *, source: str | None = None, approve: object = None,
        ) -> None:
            await release.wait()  # hold the switch open until the test releases it
            await super().switch_model(model, provider)

    runner = _SlowSwitchRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()

        # Start a slow model switch: busy, but NO turn is running.
        await app._handle_command("/model slow-model")
        assert app._busy is True          # _switch sets it before the worker runs
        assert app._turn_active is False  # ...and this is a switch, not a turn

        # Commit a thread mutation mid-switch → defers (arg path).
        handled = await app._handle_command("/thread t-other")
        assert handled is True
        assert len(app._deferred_actions) == 1
        assert not any(s[0] == "thread" for s in runner.switches)
        assert "queued" in _transcript_text(app).lower()

        release.set()  # let the model switch finish
        await app.workers.wait_for_complete()
        await pilot.pause()

        # The deferred pick applied at SWITCH end — no turn ever ran — and in
        # order: the model switch completed first, then the thread switch.
        assert runner.runs == []
        assert app._deferred_actions == []
        assert app._busy is False
        switches = runner.switches
        assert ("model", "slow-model") in switches
        assert ("thread", "t-other") in switches
        assert switches.index(("model", "slow-model")) \
            < switches.index(("thread", "t-other"))


async def test_idle_thread_and_user_picks_apply_immediately_unchanged():
    """Regression: with no turn running, picks must still apply right away
    (byte-identical to pre-P2 behavior) — not deferred."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()

        await app._handle_command("/user")
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import UserPickerScreen

        assert isinstance(app.screen, UserPickerScreen)
        app.screen.dismiss("u2")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert runner.user_id == "u2"                # applied immediately
        assert app._deferred_actions == []
        assert "queued" not in _transcript_text(app).lower()


# ---------------------------------------------------------------------------
# C (popup polish): /help, /agent, /capability, /model open modals instead of
# dumping transcript text. Opening is always read-only-safe (instant even
# mid-turn); a committed pick defers via _defer_or_run like /user's picker.
# ---------------------------------------------------------------------------


@dataclass
class _FakeCapState:
    deps_present: bool = True
    models_present: bool = True
    enabled: bool = True

    @property
    def ready(self) -> bool:
        return self.deps_present and self.models_present and self.enabled


@dataclass
class _FakeCapDescriptor:
    id: str
    summary: str


class _FakeCapRegistry:
    def __init__(self, caps: list) -> None:
        self._caps = caps

    def all(self):
        return self._caps


class _FakeRichCapabilityManager:
    """A capabilities manager shaped like the real F21 CapabilityManager (has
    both ``status()`` and ``registry.all()``) — richer than the shared
    ``_FakeCapabilityManager`` (which only backs the voice-setup probe)."""

    def __init__(self) -> None:
        self.registry = _FakeCapRegistry(
            [_FakeCapDescriptor("voice-local", "Local push-to-talk STT/TTS.")]
        )

    def status(self):
        return {"voice-local": _FakeCapState(deps_present=False, enabled=False)}


async def test_help_agent_model_capability_open_instantly_when_busy(monkeypatch):
    """All four popup commands must OPEN instantly while a turn is running —
    only a MUTATION they might commit defers (see the drain tests below).
    Mirrors test_settings_thread_user_open_instantly_when_busy for the new
    commands added to SAFE_WHILE_BUSY_COMMANDS in this batch."""
    monkeypatch.setattr(
        "ziro.llm.providers.openrouter.catalog.list_model_ids",
        lambda: ["anthropic/claude-x", "openai/gpt-z"],
    )
    runner = _FakeRunner(capabilities=_FakeRichCapabilityManager())
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True

        from ziro_cli.tui.screens.info_modals import (
            CapabilityListModal,
            HelpModal,
            ModelPickerModal,
        )
        from ziro_cli.tui.screens.pickers import AgentPickerScreen

        assert await app._handle_command("/help") is True
        await pilot.pause()
        assert isinstance(app.screen, HelpModal)
        app.pop_screen()
        await pilot.pause()

        assert await app._handle_command("/agent") is True
        await pilot.pause()
        assert isinstance(app.screen, AgentPickerScreen)
        app.pop_screen()
        await pilot.pause()

        assert await app._handle_command("/model") is True
        await pilot.pause()
        assert isinstance(app.screen, ModelPickerModal)
        app.pop_screen()
        await pilot.pause()

        assert await app._handle_command("/capability") is True
        await pilot.pause()
        assert isinstance(app.screen, CapabilityListModal)
        app.pop_screen()
        await pilot.pause()

        text = _transcript_text(app).lower()
        assert "queued (" not in text            # the OLD busy-guard phrasing
        assert app._deferred_actions == []        # merely opening never defers


async def test_agent_type_ahead_suggestions_filter_to_active_flavour():
    """Regression: the ``/agent <tab>`` type-ahead dropdown must list ONLY the
    active flavour's member agents — matching the AgentPickerScreen. It used to
    read a list cached at construction from the UNFILTERED ``list_agent_profiles()``,
    so it showed every agent regardless of flavour (the picker filtered, the
    suggestions didn't — they disagreed)."""
    from ziro.core.agent_profiles import get_flavour
    from ziro.core.flavour_runtime import set_active_flavour
    from ziro_cli.tui.widgets import CommandSuggestions

    set_active_flavour(get_flavour("research"))
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        # The method feeding the "agent" arg provider is flavour-scoped + dynamic.
        ids = {aid for _name, aid in app._agent_arg_choices()}
        assert ids == {"researcher", "analyst", "writer"}
        # And it is actually wired into the live suggestion widget: driving the
        # real "/agent " type-ahead yields only those three, never `default`.
        sugg = app.query_one(CommandSuggestions)
        matches = sugg.update_for("/agent ")
        assert set(matches) == {
            "/agent researcher",
            "/agent analyst",
            "/agent writer",
        }


async def test_help_modal_lists_grouped_commands_and_esc_closes():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.info_modals import HelpModal

        assert await app._handle_command("/help") is True
        await pilot.pause()
        assert isinstance(app.screen, HelpModal)
        from textual.widgets import Static

        joined = "\n".join(str(s.render()) for s in app.screen.query(Static))
        assert "/agent" in joined
        assert "/quit" in joined

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, HelpModal)


async def test_capability_modal_lists_id_summary_state_and_esc_closes():
    runner = _FakeRunner(capabilities=_FakeRichCapabilityManager())
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.info_modals import CapabilityListModal

        assert await app._handle_command("/capability") is True
        await pilot.pause()
        assert isinstance(app.screen, CapabilityListModal)
        from textual.widgets import Static

        joined = "\n".join(str(s.render()) for s in app.screen.query(Static))
        assert "voice-local" in joined
        assert "push-to-talk" in joined.lower()

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, CapabilityListModal)


async def test_capability_modal_opens_even_with_a_bare_status_only_manager():
    """A manager shaped like the shared voice-setup fake (no ``registry``
    attribute) must still open the popup — the summary enrichment is best
    effort, never a hard requirement."""
    runner = _FakeRunner()  # default .capabilities has no status()/registry
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.info_modals import CapabilityListModal

        assert await app._handle_command("/capability") is True
        await pilot.pause()
        assert isinstance(app.screen, CapabilityListModal)


async def test_tasks_opens_a_modal_instead_of_writing_to_the_transcript(monkeypatch):
    monkeypatch.setattr(
        "ziro.tools.shell.list_background_shells",
        lambda tid: [{"handle": "bg_1", "running": True, "pid": 42, "command": "sleep 5"}],
    )
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.list_background_subagents",
        lambda tid: [{"handle": "sub_1", "status": "running", "run_id": "r-9"}],
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.info_modals import TasksModal
        from textual.widgets import Static

        assert await app._handle_command("/tasks") is True
        await pilot.pause()
        assert isinstance(app.screen, TasksModal)
        body = str(app.screen.query_one("#tasks-body", Static).render())
        assert "bg_1" in body and "running" in body
        assert "sub_1" in body and "r-9" in body
        assert "bg_1" not in _transcript_text(app)

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, TasksModal)


async def test_model_picker_filters_and_lists_catalog_ids(monkeypatch):
    monkeypatch.setattr(
        "ziro.llm.providers.openrouter.catalog.list_model_ids",
        lambda: ["anthropic/claude-x", "openai/gpt-z", "google/gemini-q"],
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.info_modals import ModelPickerModal
        from textual.widgets import OptionList

        assert await app._handle_command("/model") is True
        await pilot.pause()
        assert isinstance(app.screen, ModelPickerModal)
        ol = app.screen.query_one("#model-list", OptionList)
        assert ol.option_count == 3

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ModelPickerModal)


async def test_agent_no_arg_opens_picker_and_pick_switches_when_idle():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import AgentPickerScreen

        assert await app._handle_command("/agent") is True
        await pilot.pause()
        assert isinstance(app.screen, AgentPickerScreen)
        app.screen.dismiss("researcher")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert ("agent", "researcher") in runner.switches   # applied immediately
        assert app._deferred_actions == []
        assert "queued" not in _transcript_text(app).lower()


async def test_model_no_arg_opens_picker_and_pick_switches_when_idle(monkeypatch):
    monkeypatch.setattr(
        "ziro.llm.providers.openrouter.catalog.list_model_ids",
        lambda: ["anthropic/claude-x", "openai/gpt-z"],
    )
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.info_modals import ModelPickerModal

        assert await app._handle_command("/model") is True
        await pilot.pause()
        assert isinstance(app.screen, ModelPickerModal)
        app.screen.dismiss("openai/gpt-z")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert ("model", "openai/gpt-z") in runner.switches  # applied immediately
        assert app._deferred_actions == []
        assert "queued" not in _transcript_text(app).lower()


async def test_mid_busy_agent_pick_defers_then_applies_on_drain():
    """An /agent picker pick made WHILE a turn is running must defer, exactly
    like the /user picker's pick (test_mid_busy_user_pick_defers_then_applies_on_drain)."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True

        await app._handle_command("/agent")
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import AgentPickerScreen

        assert isinstance(app.screen, AgentPickerScreen)
        app.screen.dismiss("researcher")
        await pilot.pause()

        assert not any(s[0] == "agent" for s in runner.switches)  # NOT switched yet
        text = _transcript_text(app)
        assert "queued" in text.lower()
        assert "applies when this turn finishes" in text.lower()
        assert len(app._deferred_actions) == 1

        app._busy = False
        await app._drain_deferred_actions()
        await pilot.pause()

        assert ("agent", "researcher") in runner.switches            # applied now
        assert app._deferred_actions == []
        assert app._busy is False


async def test_mid_busy_model_pick_defers_then_applies_on_drain(monkeypatch):
    monkeypatch.setattr(
        "ziro.llm.providers.openrouter.catalog.list_model_ids",
        lambda: ["anthropic/claude-x", "openai/gpt-z"],
    )
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True

        await app._handle_command("/model")
        await pilot.pause()
        from ziro_cli.tui.screens.info_modals import ModelPickerModal

        assert isinstance(app.screen, ModelPickerModal)
        app.screen.dismiss("openai/gpt-z")
        await pilot.pause()

        assert runner.active_model == "fake-model"        # NOT switched yet
        text = _transcript_text(app)
        assert "queued" in text.lower()
        assert "applies when this turn finishes" in text.lower()
        assert len(app._deferred_actions) == 1

        app._busy = False
        await app._drain_deferred_actions()
        await pilot.pause()

        assert ("model", "openai/gpt-z") in runner.switches          # applied now
        assert app._deferred_actions == []
        assert app._busy is False


async def test_capability_and_model_and_agent_are_safe_while_busy():
    """Direct guard-set assertion: the new commands must join
    SAFE_WHILE_BUSY_COMMANDS, not just happen to work via some other path."""
    from ziro_cli.commands.builtins import is_safe_while_busy

    for cmd in ("/agent", "/model", "/capability", "/cap"):
        assert is_safe_while_busy(cmd) is True


async def test_approval_modal_handoff_input_dismisses_with_text():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.HANDOFF,
            reason="Need human input",
            options=[],
            default_action="__queue__",
        )

        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(_shown(ApprovalModal, req))

        app.run_worker(push_and_wait())
        await pilot.pause()
        from textual.widgets import Input

        # The modal is the top screen; query it (not the base screen).
        reply = app.screen.query_one("#handoff-reply", Input)
        reply.value = "use option B"
        reply.focus()
        await pilot.press("enter")
        await pilot.pause()

        assert result["value"] == InterruptResponse(action="use option B", source="human")


@dataclass
class _HangingApprovalRunner(_FakeRunner):
    """A turn that asks for approval, then keeps running — so a stop arrives while the
    approval modal is the active screen (the orphaned-modal freeze repro)."""

    async def run_turn(self, human, *, renderer, on_event=None) -> TurnResult:
        self.runs.append(human)
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: run_shell",
            options=["allow", "deny"],
            default_action="deny",
        )
        resp = renderer(req)
        if hasattr(resp, "__await__"):
            resp = await resp
        await asyncio.sleep(30)  # keep the turn alive past the approval
        return TurnResult(thread_id=self.thread_id, agent_id="fake",
                          reply=f"approved={resp.action}")


async def test_ctrl_s_recovers_a_turn_stuck_on_an_approval_modal():
    """Repro of 'after some time arrows AND scroll stopped working': a turn paused on
    an approval modal is blocked inside push_screen_wait's asyncio.shield, so the
    cancellation can't land and the ModalScreen stays up — and check_action disables
    EVERY nav/scroll binding while a modal is active. Ctrl+S must dismiss the modal,
    stop the turn, and restore Up/Down + PageUp/PageDown. Needs the real cross-loop
    path (graph on a background loop) where the renderer is _approve_cross."""
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    try:
        app = ZiroTUI(_HangingApprovalRunner(), graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one(ChatInput).value = "use the shell"
            await pilot.press("enter")
            for _ in range(100):
                if isinstance(app.screen, ApprovalModal):
                    break
                await pilot.pause()
            assert isinstance(app.screen, ApprovalModal), "approval modal never shown"

            # Both nav families are (correctly) disabled while the modal is up.
            assert app.check_action("scroll_transcript", ("pageup",)) is False
            assert app.check_action("suggest_move", (1,)) is False

            await pilot.press("ctrl+s")
            for _ in range(100):
                await pilot.pause()
                if not app._turn_active and not isinstance(app.screen, ApprovalModal):
                    break

            assert app._turn_active is False, "Ctrl+S did not stop the turn"
            assert not isinstance(app.screen, ApprovalModal), "modal left orphaned"
            assert app.check_action("scroll_transcript", ("pageup",)) is True
            assert app.check_action("suggest_move", (1,)) is True

            app.workers.cancel_all()
            await pilot.pause()
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=5)


@dataclass
class _ErroringWhileModalOpenRunner(_FakeRunner):
    """A turn that opens an approval modal and then dies with an error while it is
    still on the stack — the modal must not be left orphaned.

    The turn errors only once ``modal_seen`` is set (the test sets it after it has
    observed the modal). A fixed sleep here instead would make the modal's presence a
    wall-clock window: on a loaded machine the test's poll — which shares the UI loop
    with the push AND the error-path pop — can be starved past it and never see the
    modal at all. A ``threading.Event`` because the runner runs on the graph loop's
    own thread."""

    modal_seen: threading.Event = field(default_factory=threading.Event)

    async def run_turn(self, human, *, renderer, on_event=None) -> TurnResult:
        self.runs.append(human)
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: run_shell",
            options=["allow", "deny"],
            default_action="deny",
        )
        # Like TurnRunner.run_turn: the prompt is a turn-scope queue item, cancelled when the turn ends.
        self.queue.push(req, scope="turn:t1")
        try:
            deadline = time.monotonic() + 5.0
            while not self.modal_seen.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)  # bounded: still errors if the modal never shows
            raise RuntimeError("boom while modal open")
        finally:
            self.queue.cancel_scope("turn:t1")


async def test_turn_error_while_modal_open_is_cleaned_up_automatically():
    """A turn that errors while an approval modal is open must not orphan it — the
    turn scope cancels its approval items, which closes the modal so nav recovers with no keypress."""
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    try:
        runner = _ErroringWhileModalOpenRunner()
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            # Wall-clock bounded waits: the turn errors in REAL time on the graph loop's
            # thread, so a fixed frame count (100 `pilot.pause()`s) can elapse before the
            # turn even errors on a fast machine — poll against a real deadline.
            async def _wait_until(pred, timeout: float = 5.0) -> bool:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    await pilot.pause()
                    if pred():
                        return True
                    await asyncio.sleep(0.02)
                return False

            await pilot.pause()
            app.query_one(ChatInput).value = "use the shell"
            await pilot.press("enter")
            assert await _wait_until(lambda: isinstance(app.screen, ApprovalModal)), \
                "approval modal never shown"
            runner.modal_seen.set()  # observed → let the turn error underneath it

            # Then the turn errors (mid-modal) and its scope's cancellation must close the modal.
            await _wait_until(
                lambda: not app._turn_active and not isinstance(app.screen, ApprovalModal)
            )

            assert not isinstance(app.screen, ApprovalModal), \
                "modal orphaned after the turn errored"
            assert app.check_action("scroll_transcript", ("pageup",)) is True

            app.workers.cancel_all()
            await pilot.pause()
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=5)


async def test_question_modal_single_select_submit_dismisses_with_answer():
    from ziro_cli.tui.modals import QuestionModal

    req = InterruptRequest(
        kind=InterruptKind.ASK_USER_QUESTION,
        reason="clarify",
        payload={
            "questions": [
                {
                    "header": "Auth method",
                    "question": "Which auth method?",
                    "options": [
                        {"label": "OAuth", "description": ""},
                        {"label": "API key", "description": ""},
                    ],
                    "multi_select": False,
                }
            ]
        },
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(_shown(QuestionModal, req))

        app.run_worker(push_and_wait())
        await pilot.pause()

        from textual.widgets import Button, RadioButton

        radio_button = app.screen.query_one(RadioButton)
        radio_button.toggle()  # select the first (focused) RadioButton
        await pilot.pause()
        submit = app.screen.query_one("#question-submit", Button)
        for _ in range(10):
            if submit.region:
                break
            await pilot.pause()
        submit.press()
        await pilot.pause()

        assert result["value"].action == "answered"
        assert result["value"].payload["answers"]["Auth method"] == ["OAuth"]


async def test_question_modal_single_select_toggling_second_option_deselects_first():
    """No RadioSet anymore (see QuestionModal's docstring) — exclusivity is
    now hand-rolled in on_radio_button_changed. Lock in that turning on the
    second option in a single-select question turns the first back off."""
    from ziro_cli.tui.modals import QuestionModal
    from textual.widgets import RadioButton

    req = InterruptRequest(
        kind=InterruptKind.ASK_USER_QUESTION,
        reason="clarify",
        payload={
            "questions": [
                {
                    "header": "Auth method",
                    "question": "Which auth method?",
                    "options": [
                        {"label": "OAuth", "description": ""},
                        {"label": "API key", "description": ""},
                    ],
                    "multi_select": False,
                }
            ]
        },
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()

        async def push_and_wait():
            await app.push_screen_wait(_shown(QuestionModal, req))

        app.run_worker(push_and_wait())
        await pilot.pause()

        first, second = app.screen.query(RadioButton)
        first.toggle()
        await pilot.pause()
        assert first.value is True
        assert second.value is False

        second.toggle()
        await pilot.pause()
        assert second.value is True
        assert first.value is False, "selecting the second option must deselect the first"


async def test_question_modal_escape_answers_with_first_options():
    from ziro_cli.tui.modals import QuestionModal

    req = InterruptRequest(
        kind=InterruptKind.ASK_USER_QUESTION,
        reason="clarify",
        payload={
            "questions": [
                {
                    "header": "Auth method",
                    "question": "Which auth method?",
                    "options": [
                        {"label": "OAuth", "description": ""},
                        {"label": "API key", "description": ""},
                    ],
                    "multi_select": False,
                }
            ]
        },
    )
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(_shown(QuestionModal, req))

        app.run_worker(push_and_wait())
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()

        assert result["value"].action == "answered"
        assert result["value"].payload["answers"]["Auth method"] == ["OAuth"]


# ---------------------------------------------------------------------------
# A3 — resuming a thread must replay its checkpointed history into the
# transcript (currently nothing does; a resumed thread looks brand-new empty).
# ---------------------------------------------------------------------------


async def test_attach_runner_replays_resumed_thread_history():
    """attach_runner (launch-flow resume / --thread) must replay whatever
    history the attached runner's thread already carries."""
    from langchain_core.messages import AIMessage, HumanMessage

    runner = _HistoryRunner(
        thread_id="resumed-thread",
        history=[HumanMessage(content="hello"), AIMessage(content="world")],
    )
    app = ZiroTUI()  # boot mode — no runner yet
    async with app.run_test() as pilot:
        await pilot.pause()
        app.attach_runner(runner)
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()

        text = _transcript_text(app)
        assert "hello" in text
        assert "world" in text


async def test_attach_runner_with_empty_thread_writes_nothing():
    """A brand-new thread (no history) must NOT print a replay header — only
    non-empty history triggers it (keeps the SVG snapshot baselines stable)."""
    runner = _HistoryRunner(thread_id="fresh-thread", history=[])
    app = ZiroTUI()
    async with app.run_test() as pilot:
        await pilot.pause()
        app.attach_runner(runner)
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert _transcript_text(app).strip() == ""


async def test_thread_command_replays_history():
    """/thread <id> must replay the resumed thread's history, not just print a
    bare 'Resumed thread' line."""
    from langchain_core.messages import AIMessage, HumanMessage

    runner = _HistoryRunner(
        history=[HumanMessage(content="hello"), AIMessage(content="world")],
    )
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/thread other-thread")
        assert handled is True
        await pilot.pause()

        text = _transcript_text(app)
        assert "hello" in text
        assert "world" in text


async def test_threads_no_arg_scopes_picker_to_runner_flavour(monkeypatch):
    """flavour-core (Phase C): the in-chat /threads picker is built from
    threads_for(user_id, runner.flavour) — the runner's CURRENT flavour, not
    the unfiltered full list."""
    calls: list = []

    def fake_threads_for(user_id, flavour=None):
        calls.append((user_id, flavour))
        return []

    monkeypatch.setattr("ziro.state.threads_index.threads_for", fake_threads_for)
    runner = _FakeRunner(flavour="research")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/threads")
        await pilot.pause()
        assert ("u1", "research") in calls


async def test_threads_picker_resume_replays_history(monkeypatch):
    """The /threads picker's resume callback (_go) must replay history too."""
    from langchain_core.messages import AIMessage, HumanMessage

    runner = _HistoryRunner(
        history=[HumanMessage(content="hello"), AIMessage(content="world")],
    )
    monkeypatch.setattr(
        "ziro.state.threads_index.threads_for",
        lambda user_id, flavour=None: [("other-thread", {"title": "old chat", "agent": "fake"})],
    )
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/threads")
        assert handled is True
        await pilot.pause()

        from ziro_cli.tui.screens.pickers import ThreadPickerScreen

        assert isinstance(app.screen, ThreadPickerScreen)
        # "+ New thread" is now row 0 (allow_new=True in-chat) — move off it onto
        # the only real thread row before resuming.
        await pilot.press("down")
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        text = _transcript_text(app)
        assert "hello" in text
        assert "world" in text


# ---------------------------------------------------------------------------
# Popup-polish review fixes: picker Esc/BACK gaps in the in-chat wiring
# ---------------------------------------------------------------------------


async def test_agent_picker_esc_closes_without_switching():
    """In-chat /agent → Esc must close the picker with NO agent switch:
    AgentPickerScreen needs its own escape binding (the other pickers have
    one; it had none, so Esc was dead there)."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import AgentPickerScreen

        assert await app._handle_command("/agent") is True
        await pilot.pause()
        assert isinstance(app.screen, AgentPickerScreen)

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, AgentPickerScreen)   # closed
        assert not any(s[0] == "agent" for s in runner.switches)
        assert app._deferred_actions == []


async def test_agent_picker_ctrl_b_closes_without_switching():
    """In-chat /agent → Ctrl+B used to leak the BACK sentinel straight into
    switch_agent("__back__") — the callback must ignore it (BACK only means
    something to the launch flow's controller)."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import AgentPickerScreen

        assert await app._handle_command("/agent") is True
        await pilot.pause()
        assert isinstance(app.screen, AgentPickerScreen)

        await pilot.press("ctrl+b")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert not isinstance(app.screen, AgentPickerScreen)   # closed
        assert not any(s[0] == "agent" for s in runner.switches)
        assert "__back__" not in _transcript_text(app)          # no error/notice line
        assert app._deferred_actions == []


async def test_user_picker_esc_closes_without_switching():
    """In-chat /user → Esc: the picker already binds escape → None; pin that
    the callback treats None as 'do nothing' (no rebuild, no notice)."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import UserPickerScreen

        assert await app._handle_command("/user") is True
        await pilot.pause()
        assert isinstance(app.screen, UserPickerScreen)

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, UserPickerScreen)    # closed
        assert not any(s[0] == "user" for s in runner.switches)
        assert app._deferred_actions == []


async def test_user_picker_ctrl_b_closes_without_switching():
    """In-chat /user → Ctrl+B used to leak BACK into rebuild_for_user("__back__")."""
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import UserPickerScreen

        assert await app._handle_command("/user") is True
        await pilot.pause()
        assert isinstance(app.screen, UserPickerScreen)

        await pilot.press("ctrl+b")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert not isinstance(app.screen, UserPickerScreen)    # closed
        assert not any(s[0] == "user" for s in runner.switches)
        assert "__back__" not in _transcript_text(app)          # no error/notice line
        assert app._deferred_actions == []


async def test_thread_picker_ctrl_b_closes_without_switching(monkeypatch):
    """Same sentinel leak, third picker: in-chat /thread → Ctrl+B used to fall
    into the raw-switch path and resume a thread literally named "__back__"."""
    monkeypatch.setattr(
        "ziro.state.threads_index.threads_for",
        lambda user_id, flavour=None: [("t-other", {"title": "old chat", "agent": "fake"})],
    )
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.screens.pickers import ThreadPickerScreen

        assert await app._handle_command("/thread") is True
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)

        await pilot.press("ctrl+b")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert not isinstance(app.screen, ThreadPickerScreen)  # closed
        assert not any(s[0] == "thread" for s in runner.switches)
        assert "__back__" not in _transcript_text(app)          # no error/notice line
        assert app._deferred_actions == []


# ---------------------------------------------------------------------------
# Thread deletion (Batch 2): /threads wires on_delete to runner.delete_thread.
# ---------------------------------------------------------------------------


async def test_threads_picker_delete_removes_row_and_calls_runner(monkeypatch):
    """Del on a highlighted row in the /threads picker confirms via
    ConfirmModal, calls runner.delete_thread(tid), and drops the row from the
    OptionList in place — the picker stays open."""
    monkeypatch.setattr(
        "ziro.state.threads_index.threads_for",
        lambda user_id, flavour=None: [
            ("t-other", {"title": "old chat", "agent": "fake"}),
            ("t-second", {"title": "another chat", "agent": "fake"}),
        ],
    )
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert await app._handle_command("/threads") is True
        await pilot.pause()

        from ziro_cli.tui.screens.info_modals import ConfirmModal
        from ziro_cli.tui.screens.pickers import ThreadPickerScreen
        from textual.widgets import Button, OptionList

        assert isinstance(app.screen, ThreadPickerScreen)
        ol = app.screen.query_one("#thread-list", OptionList)
        assert ol.option_count == 3  # "+ New thread" + 2 real rows

        from ziro_cli.onboarding.flow import NEW

        # Highlighted default is now "+ New thread" (row 0) — move onto the
        # first real thread row before deleting it.
        await pilot.press("down")
        await pilot.press("delete")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)
        app.screen.query_one("#confirm-delete", Button).focus()
        await pilot.pause()
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert runner.delete_calls == ["t-other"]
        assert isinstance(app.screen, ThreadPickerScreen)  # stayed open
        assert ol.option_count == 2
        remaining = [ol.get_option_at_index(i).id for i in range(ol.option_count)]
        assert remaining == [NEW, "t-second"]


async def test_threads_picker_delete_current_thread_clears_transcript_and_footer(monkeypatch):
    """Deleting the CURRENT thread mints a fresh one (runner.delete_thread's
    contract) — the /threads handler must clear the transcript + refresh the
    footer so the UI doesn't keep showing the purged thread's stale state."""
    from ziro_cli.tui import widgets as W

    # thread id in the footer is an opt-in pref (default off) — turn it on so
    # this test can check the footer reflects the fresh thread id.
    monkeypatch.setattr(W, "get_show_thread_in_footer", lambda: True, raising=False)
    monkeypatch.setattr(
        "ziro.state.threads_index.threads_for",
        lambda user_id, flavour=None: [("t1", {"title": "current chat", "agent": "fake"})],
    )
    runner = _FakeRunner(thread_id="t1")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one(TranscriptLog).write("stale content")
        await pilot.pause()

        assert await app._handle_command("/threads") is True
        await pilot.pause()

        from ziro_cli.tui.screens.info_modals import ConfirmModal
        from textual.widgets import Button

        # Highlighted default is now "+ New thread" (row 0), which Del
        # deliberately no-ops on — move onto the real "t1" row first.
        await pilot.press("down")
        await pilot.press("delete")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)
        app.screen.query_one("#confirm-delete", Button).focus()
        await pilot.pause()
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert runner.delete_calls == ["t1"]
        assert runner.thread_id == "fresh-thread"
        assert "stale content" not in _transcript_text(app)
        footer = app.query_one(StatusFooter)
        # _thread_display shows an untitled thread as "…" + its last 8 chars.
        assert runner.thread_id[-8:] in footer.last_text
        assert "t1" not in footer.last_text


async def test_model_picker_uses_active_provider(monkeypatch):
    from ziro_cli.tui.screens.info_modals import ModelPickerModal

    seen = {}

    def _fake_list_models(provider=None):
        seen["provider"] = provider
        return ["claude-sonnet-5"]

    monkeypatch.setattr("ziro.llm.capabilities.list_models", _fake_list_models)
    modal = ModelPickerModal(current="claude-sonnet-5", provider="anthropic")
    # simulate on_mount's catalog load without a full app run
    from ziro.llm.capabilities import list_models
    modal._all_models = list_models(modal._provider)
    assert seen["provider"] == "anthropic"
    assert modal._all_models == ["claude-sonnet-5"]


def test_context_badge_passes_active_provider(monkeypatch):
    from ziro_cli.tui.widgets import ContextBadge

    seen = {}

    def _fake_gauge(used, model, cfg, provider=None):
        seen["provider"] = provider
        from ziro.compaction.window import BudgetGauge

        return BudgetGauge(used=used, usable=100, trigger=80, window=200)

    monkeypatch.setattr("ziro.compaction.window.resolve_budget_gauge", _fake_gauge)

    from ziro.compaction.models import CompactionConfig

    m = ContextBadge()
    m.configure(model="claude-sonnet-5", cfg=CompactionConfig(), provider="anthropic")
    assert m._provider == "anthropic"
    # simulate update_usage's gauge call (update_usage imports resolve_budget_gauge
    # function-locally, so this exercises the same patched symbol it would use)
    m.update_usage(10)
    assert seen["provider"] == "anthropic"


class _FakeSt:
    def __init__(self, name, state, last_error=None):
        self.name, self.state, self.last_error = name, state, last_error


class _FakeMcpMgr:
    def __init__(self, statuses):
        self._s = statuses

    def status(self):
        return self._s


async def test_mcp_settle_summary_on_failure():
    from ziro_cli.tui.messages import StartupTicked
    from ziro_cli.tui.widgets import TranscriptLog

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.runner.mcp_manager = _FakeMcpMgr({  # type: ignore[attr-defined]
            "github": _FakeSt("github", "error", "timed out (15s)"),
            "fs": _FakeSt("fs", "connected"),
        })
        # connecting … then settled
        app.on_startup_ticked(StartupTicked(status={"mcp_done": False, "mcp_total": 2}))
        app.on_startup_ticked(StartupTicked(status={"mcp_done": True, "mcp_total": 2}))
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "MCP: 1/2 connected" in text
        assert "1 failed" in text
        assert "github: timed out (15s)" in text
        # a second settled tick must NOT re-post
        n_before = len(app.query_one(TranscriptLog).lines)
        app.on_startup_ticked(StartupTicked(status={"mcp_done": True, "mcp_total": 2}))
        await pilot.pause()
        assert len(app.query_one(TranscriptLog).lines) == n_before


async def test_mcp_settle_summary_silent_when_all_connected():
    from ziro_cli.tui.messages import StartupTicked
    from ziro_cli.tui.widgets import TranscriptLog

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.runner.mcp_manager = _FakeMcpMgr({  # type: ignore[attr-defined]
            "fs": _FakeSt("fs", "connected"), "gh": _FakeSt("gh", "connected"),
        })
        app.on_startup_ticked(StartupTicked(status={"mcp_done": False, "mcp_total": 2}))
        app.on_startup_ticked(StartupTicked(status={"mcp_done": True, "mcp_total": 2}))
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "MCP:" not in text  # clean run stays silent


async def test_plugin_chip_escapes_bracketed_args():
    """A plugin-command arg containing '[' (e.g. '#caveman [x]') must not crash the
    transcript chip — the label goes into a '[dim]…[/dim]' markup string, so its data
    must be escaped with escape_markup (rich/textual escape are insufficient)."""
    from langchain_core.messages import HumanMessage

    from ziro_cli.tui.widgets import TranscriptLog

    tagged = HumanMessage(
        content="[Context: ...]\n\nbody",
        additional_kwargs={"ziro_plugin_command": "caveman:cs-caveman",
                           "ziro_plugin_args": "[weird] arg [/dim]"})
    runner = _HistoryRunner(history=[tagged])
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._replay_history()  # renders the chip; MarkupError here without escaping
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "caveman:cs-caveman" in text and "weird" in text


async def test_replay_renders_plugin_chip_not_template():
    from langchain_core.messages import AIMessage, HumanMessage

    from ziro_cli.tui.widgets import TranscriptLog

    tagged = HumanMessage(
        content="[Context...]\n\nHUGE TEMPLATE BODY that must not be dumped",
        additional_kwargs={"ziro_plugin_command": "caveman:cs-caveman",
                           "ziro_plugin_args": "hi"})
    plain = HumanMessage(content="just a normal message")
    runner = _HistoryRunner(history=[tagged, AIMessage(content="ok"), plain])
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._replay_history()
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "▶ plugin · caveman:cs-caveman: hi" in text  # the chip
        assert "HUGE TEMPLATE BODY" not in text              # not the template dump
        assert "just a normal message" in text               # plain human still shown


def test_on_event_cross_is_non_blocking():
    """Regression (modes plan-approval TUI freeze): the graph-thread stream sink
    must marshal onto the UI loop WITHOUT blocking the graph thread. A blocking
    call_from_thread deadlocks with a UI thread stalled on Textual's bounded
    writer queue (output backpressure) → total freeze + stale mode badge. It must
    schedule via the UI loop's call_soon_threadsafe instead."""
    class _FakeLoop:
        def __init__(self): self.calls = []
        def call_soon_threadsafe(self, fn, *a): self.calls.append((fn, a))

    app = ZiroTUI(_FakeRunner())
    loop = _FakeLoop()
    app._ui_loop = loop
    # Would raise/deadlock if it tried real call_from_thread off a running app.
    app.call_from_thread = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("must not block via call_from_thread"))
    ev = {"type": "token", "chunk": "x"}
    app._on_event_cross(ev)
    assert loop.calls == [(app._on_event, (ev,))]


def test_on_event_cross_noop_before_ui_loop():
    """No UI loop captured yet (pre-mount / shutdown) → drop the event, never raise."""
    app = ZiroTUI(_FakeRunner())
    app._ui_loop = None
    app._on_event_cross({"type": "token", "chunk": "x"})  # must not raise


async def test_at_completion_replaces_only_token():
    from ziro_cli.tui.widgets import ChatInput, CommandSuggestions

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app._path_index = type("I", (), {"paths": ["src/ui/shot.png"], "stale": lambda s: False})()
        prompt = app.query_one(ChatInput)
        prompt.value = "compare  with x"
        prompt.cursor_location = (0, len("compare "))
        await pilot.press("@", "s", "h", "o")
        await pilot.press("tab")
        assert prompt.text == "compare @src/ui/shot.png  with x"
        assert app.query_one(CommandSuggestions).display is False


async def test_project_paths_uses_runner_fs_cfg_and_resets_on_attach(monkeypatch):
    from ziro_cli.tui.path_index import PathIndex
    from ziro.core.config import load_fs_config

    cfg = load_fs_config()
    runner = _FakeRunner()
    runner.fs_cfg = cfg
    monkeypatch.setattr(PathIndex, "stale", lambda self: False)
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._project_paths()
        assert app._path_index is not None and app._path_index.fs_cfg is runner.fs_cfg
        app.attach_runner(runner)
        assert app._path_index is None


async def test_picker_paths_exclude_denied_dir(tmp_path, monkeypatch):
    import subprocess

    from ziro_cli.tui import app as appmod
    from ziro_cli.tui.path_index import PathIndex
    from ziro.core.config import load_fs_config

    (tmp_path / "secret_dir").mkdir()
    (tmp_path / "secret_dir" / "x.txt").write_text("s")
    (tmp_path / "ok.txt").write_text("o")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    cfg = load_fs_config()
    cfg = cfg.model_copy(update={"deny_paths": [*cfg.deny_paths, "secret_dir"]})
    monkeypatch.setattr("ziro.core.paths.WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(PathIndex, "stale", lambda self: False)
    runner = _FakeRunner()
    runner.fs_cfg = cfg
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._project_paths()
        assert app._path_index is not None
        app._path_index.rebuild()
        assert "ok.txt" in app._path_index.paths
        assert not any(p.startswith("secret_dir") for p in app._path_index.paths)


async def test_path_rebuild_failure_does_not_crash(monkeypatch):
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()

        def boom():
            raise OSError("walk failed")

        app._path_index = type("I", (), {"paths": [], "stale": lambda s: True, "rebuild": staticmethod(boom)})()
        app._project_paths()  # app's own trigger (real run_worker settings)
        assert app._path_rebuild_running is True
        await pilot.pause(0.5)
        assert app._path_rebuild_running is False
        assert app.is_running


async def test_path_rebuild_tolerates_index_reset_before_worker_runs():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app._path_index = None
        app._path_rebuild_running = True
        app.run_worker(app._rebuild_paths, thread=True, exit_on_error=True)
        await pilot.pause(0.5)
        assert app._path_rebuild_running is False
        assert app.is_running


async def test_replay_shows_attached_line_and_skips_synthetic():
    from langchain_core.messages import AIMessage, HumanMessage

    from ziro_cli.tui.widgets import TranscriptLog

    real = HumanMessage(
        content=[{"type": "text", "text": "look @a.png @b.py"},
                 {"type": "image", "ziro_media": "k", "ziro_name": "a.png"}],
        additional_kwargs={"ziro_refs": [{"rel": "b.py", "kind": "text"}]})
    followup = HumanMessage(content="MEDIA FOLLOWUP BODY",
                            additional_kwargs={"ziro_media_followup": True})
    runner = _HistoryRunner(history=[real, followup, AIMessage(content="done")])
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._replay_history()
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "look @a.png @b.py" in text
        assert "attached: b.py, a.png" in text
        assert "done" in text
        assert "MEDIA FOLLOWUP BODY" not in text


async def test_dropped_file_path_becomes_at_reference(tmp_path, monkeypatch):
    from textual import events

    from ziro_cli.tui import widgets
    from ziro_cli.tui.widgets import ChatInput

    img = tmp_path / "shot.png"
    img.write_bytes(b"x")
    monkeypatch.setattr(widgets, "WORKSPACE_ROOT", tmp_path / "proj")
    app = ZiroTUI(_FakeRunner(reply="ok"))
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.value = "what is in"
        app.post_message(events.Paste(str(img)))
        await pilot.pause()
        assert inp.value == f"what is in @{img} "
        inp.value = ""
        app.post_message(events.Paste("plain words"))
        await pilot.pause()
        assert inp.value == "plain words"


async def test_ctrl_v_with_clipboard_image_inserts_at_reference(tmp_path, monkeypatch):
    from textual import events

    from ziro_cli.tui import clipboard
    from ziro_cli.tui.widgets import ChatInput

    img = tmp_path / "clip.png"
    img.write_bytes(b"x")
    monkeypatch.setattr(clipboard, "clipboard_paths", lambda: ([img], None))
    app = ZiroTUI(_FakeRunner(reply="ok"))
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.focus()
        inp.value = "what is this"
        await pilot.press("ctrl+v")
        await pilot.pause()
        assert inp.value == f"what is this @{img} "
        inp.value = ""
        await pilot.press("alt+v")  # for terminals that keep ctrl+v for themselves
        await pilot.pause()
        assert inp.value == f"@{img} "
        inp.value = ""
        app.post_message(events.Paste(""))  # VS Code: Ctrl+V with no text
        await pilot.pause()
        assert inp.value == f"@{img} "


async def test_ctrl_v_without_image_pastes_app_clipboard(monkeypatch):
    from ziro_cli.tui import clipboard
    from ziro_cli.tui.widgets import ChatInput

    monkeypatch.setattr(clipboard, "clipboard_paths", lambda: ([], None))
    app = ZiroTUI(_FakeRunner(reply="ok"))
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.focus()
        app.copy_to_clipboard("copied text")
        await pilot.press("ctrl+v")
        await pilot.pause()
        assert inp.value == "copied text"


def _shell_macro_app(monkeypatch):
    from pathlib import Path

    from ziro.core import trust
    from ziro.permissions.models import PermissionDecision
    from ziro.plugins import discovery, shell_blocks
    from ziro.plugins.frontmatter import SkillFrontmatter
    from ziro.plugins.invocables import PluginInvocable
    from ziro_cli.commands.prompt_macros import make_invocable_command

    async def verdict(session, command):
        return PermissionDecision(action="ask", reason="r")

    async def run(session, command):
        return "at @home"

    monkeypatch.setattr(trust, "plugin_dangerous_allowed", lambda *a, **k: True)
    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"local/mp"})
    monkeypatch.setattr(shell_blocks, "block_verdict", verdict)
    monkeypatch.setattr(shell_blocks, "run_block", run)
    inv = PluginInvocable(name="mp:x", kind="command", plugin_id="local/mp", plugin_root=Path("."),
                          body="X !`date`", frontmatter=SkillFrontmatter(), description="", argument_hint="",
                          skill_dir=None)
    return make_invocable_command(inv)


async def _press_option(app, pilot, option: str = "allow"):
    """Press an approval modal option once it is laid out: a coordinate click on a fresh modal
    misses under load (the macro then never runs)."""
    from textual.css.query import NoMatches
    from textual.widgets import Button

    button = None
    for _ in range(100):  # the modal is the active screen before its buttons are composed
        try:
            button = app.screen.query_one(f"#opt-{option}", Button)
            break
        except NoMatches:
            await pilot.pause()
    assert button is not None, f"approval option {option!r} never appeared on {app.screen!r}"
    for _ in range(100):
        if button.region:
            break
        await pilot.pause()
    button.press()


async def _type_macro(app, pilot):
    inp = app.query_one(ChatInput)
    inp.value = "#mp:x"
    await pilot.press("enter")
    for _ in range(400):  # the macro starts a shell first: seconds on Windows
        await pilot.pause(0.05)
        if isinstance(app.screen, ApprovalModal):
            break
    assert isinstance(app.screen, ApprovalModal)


async def test_trusted_shell_block_approved_runs_turn_with_output(monkeypatch):
    cmd = _shell_macro_app(monkeypatch)
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.commands.register(cmd)
        await _type_macro(app, pilot)
        await _press_option(app, pilot)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert [h.content for h in runner.runs] == [r"X at \@home"]


async def test_trusted_shell_block_denied_starts_no_turn(monkeypatch):
    cmd = _shell_macro_app(monkeypatch)
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.commands.register(cmd)
        await _type_macro(app, pilot)
        await _press_option(app, pilot, "deny")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert runner.runs == []
        assert "aborted" in "".join(str(line) for line in app.query_one(TranscriptLog).lines)


async def test_stop_cancels_a_running_macro_shell_step(monkeypatch):
    import asyncio

    from ziro.permissions.models import PermissionDecision
    from ziro.plugins import shell_blocks

    cmd = _shell_macro_app(monkeypatch)
    started = asyncio.Event()

    async def allow(session, command):
        return PermissionDecision(action="allow", reason="r")

    async def hang(session, command):
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(shell_blocks, "block_verdict", allow)
    monkeypatch.setattr(shell_blocks, "run_block", hang)
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.commands.register(cmd)
        app.query_one(ChatInput).value = "#mp:x"
        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), 5)
        assert app._busy and app._turn_active  # the macro phase counts as a running turn
        app.action_stop_turn()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert not app._busy and not app._turn_active and runner.runs == []
        assert "stopped" in "".join(str(line) for line in app.query_one(TranscriptLog).lines)


def _gated_macro_app(monkeypatch, *, fail: bool = False):
    """A macro whose shell step blocks on a gate the test opens (no approval modal in the way)."""
    import asyncio

    from ziro.permissions.models import PermissionDecision
    from ziro.plugins import shell_blocks

    cmd = _shell_macro_app(monkeypatch)
    gate, started = asyncio.Event(), asyncio.Event()

    async def allow(session, command):
        return PermissionDecision(action="allow", reason="r")

    async def run(session, command):
        started.set()
        await gate.wait()
        if fail:
            raise shell_blocks.MacroAborted("step failed")
        return "at @home"

    monkeypatch.setattr(shell_blocks, "block_verdict", allow)
    monkeypatch.setattr(shell_blocks, "run_block", run)
    return cmd, gate, started


async def _start_gated(app, pilot, cmd, started):
    import asyncio

    app.commands.register(cmd)
    app.query_one(ChatInput).value = "#mp:x"
    await pilot.press("enter")
    await asyncio.wait_for(started.wait(), 5)


async def _until_runs(app, pilot, runner, count):
    """The queued line is drained on a later turn of the loop than the macro: wait for it, not for one pause."""
    for _ in range(200):
        await pilot.pause(0.05)
        await app.workers.wait_for_complete()
        if len(runner.runs) >= count and not app._busy:
            return


async def test_line_typed_during_a_macro_is_queued_not_cancelling_it(monkeypatch):
    cmd, gate, started = _gated_macro_app(monkeypatch)
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _start_gated(app, pilot, cmd, started)
        app.query_one(ChatInput).value = "hello"
        await pilot.press("enter")
        await pilot.pause()
        assert [item.payload for item in app._queue.items()] == ["hello"]
        gate.set()
        await _until_runs(app, pilot, runner, 2)
        assert [h.content for h in runner.runs] == [r"X at \@home", "hello"]


async def test_aborted_macro_still_replays_a_queued_line(monkeypatch):
    cmd, gate, started = _gated_macro_app(monkeypatch, fail=True)
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _start_gated(app, pilot, cmd, started)
        app.query_one(ChatInput).value = "hello"
        await pilot.press("enter")
        await pilot.pause()
        gate.set()
        await _until_runs(app, pilot, runner, 1)
        assert [h.content for h in runner.runs] == ["hello"] and not app._busy
        assert "aborted" in "".join(str(line) for line in app.query_one(TranscriptLog).lines)


async def test_queued_macro_is_awaited_by_the_drain_not_a_new_worker(monkeypatch):
    cmd = _shell_macro_app(monkeypatch)
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.commands.register(cmd)
        app._queue.put("message", "#mp:x")
        app._queue.put("message", "second")
        drain = app.run_worker(app._drain_seq(app._queue.begin_drain()), exclusive=True)
        for _ in range(400):  # the macro starts a shell first: seconds on Windows
            await pilot.pause(0.05)
            if isinstance(app.screen, ApprovalModal):
                break
        assert isinstance(app.screen, ApprovalModal), f"no approval modal: {drain.state}, {runner.runs}"
        await _press_option(app, pilot)
        # a hang here once stalled a whole xdist run; bound every wait so it fails with what it saw
        await asyncio.wait_for(drain.wait(), 30)
        await asyncio.wait_for(app.workers.wait_for_complete(), 30)
        assert [h.content for h in runner.runs] == [r"X at \@home", "second"]



async def test_model_switch_refusal_reason_is_shown_literally():
    """A PreModelSwitch reason is plugin text: '[/nope]' must not crash the switch worker or render as markup."""
    from ziro.hooks.model_switch import ModelSwitchRefused

    class _RefusingRunner(_FakeRunner):
        async def switch_model(
            self, model: str, provider: str | None = None, *, source: str | None = None, approve: object = None,
        ) -> None:
            raise ModelSwitchRefused("no [/nope] [link=https://evil.example]x[/link] \x1b[31mred")

    runner = _RefusingRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/model other")
        await app.workers.wait_for_complete()
        await pilot.pause()
        text = _transcript_text(app)
        assert "no [/nope] [link=https://evil.example]x[/link]" in text
        assert "\x1b" not in text
        assert app._busy is False


async def test_message_display_content_with_markup_is_shown_literally():
    """MessageDisplay text goes through Markdown, never markup: '[/nope]' prints as written."""
    runner = _FakeRunner(shown="answer [/nope] [bold]x[/bold]")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one(ChatInput).text = "hello"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "[/nope]" in _transcript_text(app)


async def test_a_line_typed_during_a_utility_command_runs_when_it_ends_and_the_palette_refreshes():
    """`/plugins confirm` commits behind a utility worker: a line typed meanwhile is queued ("after current
    turn") and must run when the worker ends (nothing else drains it), and the new plugin `#` commands must
    reach the palette after the hot-load."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    refreshed: list[bool] = []
    async with app.run_test() as pilot:
        await pilot.pause()
        app._refresh_plugin_commands = lambda: refreshed.append(True)  # type: ignore[method-assign]
        release = asyncio.Event()

        async def _commit() -> None:
            await release.wait()

        app._run_utility(_commit(), "/plugins confirm")
        assert app._busy is True
        inp = app.query_one(ChatInput)
        inp.value = "typed during the commit"
        await pilot.press("enter")
        await pilot.pause()
        assert [item.payload for item in app._queue.items()] == ["typed during the commit"]
        release.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        await app.workers.wait_for_complete()   # the drained turn
        await pilot.pause()
        assert [r.content for r in runner.runs] == ["typed during the commit"]
        assert app._queue.items() == []
        assert refreshed == [True]


# ---- F45 task 0.5: one approval modal fed by the queue ----


def _perm(reason: str = "Approve tool call: run_shell") -> InterruptRequest:
    return InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION, reason=reason, payload={"tool": "run_shell"},
        options=["allow", "deny"], default_action="deny",
    )


def _stepping_clock():
    """Advances 1s per call: the unsolicited-Enter guard (0.5s) is always past."""
    ticks = iter(range(10**6))
    return lambda: float(next(ticks))


def _push_from_thread(queue, req, *, scope="turn:t1", depth=0, lineage=()):
    box: dict = {}

    def run():
        box["fut"] = queue.push(req, scope=scope, depth=depth, lineage=lineage)

    t = threading.Thread(target=run)
    t.start()
    t.join(5)
    return box["fut"]


async def _until(pilot, pred, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause()
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


def _on_modal(app):
    return isinstance(app.screen, ApprovalModal)


async def test_root_prompt_through_queue_modal():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    app._modal_clock = _stepping_clock()
    async with app.run_test() as pilot:
        await pilot.pause()
        fut = _push_from_thread(runner.queue, _perm())
        assert await _until(pilot, lambda: _on_modal(app))
        await _press_option(app, pilot, "allow")
        assert await _until(pilot, lambda: fut.done())
        assert fut.result() == InterruptResponse(action="allow", source="human")
        assert await _until(pilot, lambda: not _on_modal(app))
        assert len(runner.queue) == 0


async def test_modal_counter_updates_while_open():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        _push_from_thread(runner.queue, _perm("first"))
        assert await _until(pilot, lambda: _on_modal(app))
        counter = app.screen.query_one("#queue-count")
        assert counter.display is False  # a lone request shows no counter
        _push_from_thread(runner.queue, _perm("second"))
        assert await _until(pilot, lambda: counter.display and "1 of 2" in str(counter.content))
        assert "first" in str(app.screen.query_one("#reason").content)  # never replaced


async def test_new_request_waits_until_shown_one_is_answered():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    app._modal_clock = _stepping_clock()
    async with app.run_test() as pilot:
        await pilot.pause()
        _push_from_thread(runner.queue, _perm("first"))
        assert await _until(pilot, lambda: _on_modal(app))
        fut2 = _push_from_thread(runner.queue, _perm("second"), scope="run:r1", depth=1, lineage=("r1",))
        await pilot.pause()
        assert "first" in str(app.screen.query_one("#reason").content) and not fut2.done()
        await _press_option(app, pilot, "allow")
        assert await _until(pilot, lambda: _on_modal(app) and "second" in str(app.screen.query_one("#reason").content))
        await _press_option(app, pilot, "deny")
        assert await _until(pilot, lambda: fut2.done())
        assert fut2.result().action == "deny"


async def test_typed_answer_kept_when_request_arrives():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.value = "half a sentence"
        inp.focus()
        _push_from_thread(runner.queue, _perm())
        # While typing, the unsolicited request badges the footer instead of
        # stealing focus, so the typed answer is untouched.
        footer = app.query_one(StatusFooter)
        assert await _until(pilot, lambda: "requests (ctrl+r)" in footer.last_text)
        assert not _on_modal(app)
        await pilot.press("ctrl+r")
        assert await _until(pilot, lambda: _on_modal(app))
        await _press_option(app, pilot, "deny")
        assert await _until(pilot, lambda: not _on_modal(app))
        assert app.query_one(ChatInput).value == "half a sentence"


async def test_push_from_graph_thread_does_not_block():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        done = threading.Event()

        def graph():
            runner.queue.push(_perm(), scope="turn:t1")
            done.set()

        t = threading.Thread(target=graph)
        t.start()
        # the UI loop is not pumped here: a call_from_thread subscriber would block the push forever
        assert done.wait(2), "push blocked on the UI loop"
        t.join(2)
        assert await _until(pilot, lambda: _on_modal(app))


async def test_stop_closes_modal_of_cancelled_item_without_key_press():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        fut = _push_from_thread(runner.queue, _perm())
        assert await _until(pilot, lambda: _on_modal(app))
        runner.queue.cancel_scope("turn:t1")  # what a stopped turn's scope does
        assert await _until(pilot, lambda: not _on_modal(app))
        assert fut.cancelled()


async def test_two_notifications_open_one_modal():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        for i in range(2):
            _push_from_thread(runner.queue, _perm(f"r{i}"))
        app._on_queue_change()
        app._on_queue_change()
        assert await _until(pilot, lambda: _on_modal(app))
        await pilot.pause()
        assert sum(isinstance(sc, ApprovalModal) for sc in app.screen_stack) == 1
        assert len([w for w in app.workers if w.group == "approvals"]) == 1


async def test_cancelled_modal_worker_clears_opening_flag():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        _push_from_thread(runner.queue, _perm("first"))
        assert await _until(pilot, lambda: _on_modal(app))
        app.workers.cancel_group(app, "approvals")
        # the item is still queued, so a fresh worker shows it again: the flag did not stick
        assert await _until(pilot, lambda: _on_modal(app))
        assert sum(isinstance(sc, ApprovalModal) for sc in app.screen_stack) == 1
        _push_from_thread(runner.queue, _perm("second"))
        assert await _until(pilot, lambda: "1 of 2" in str(app.screen.query_one("#queue-count").content))


async def test_unsolicited_modal_focuses_deny_and_ignores_early_enter():
    from textual.widgets import Button

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    now = [100.0]
    app._modal_clock = lambda: now[0]
    async with app.run_test() as pilot:
        await pilot.pause()
        fut = _push_from_thread(runner.queue, _perm())
        assert await _until(pilot, lambda: _on_modal(app))
        assert isinstance(app.focused, Button) and app.focused.id == "opt-deny"
        await pilot.press("enter")  # early: ignored
        await pilot.pause()
        assert not fut.done() and _on_modal(app)
        now[0] += 0.6
        await pilot.press("enter")
        assert await _until(pilot, lambda: fut.done())
        assert fut.result().action == "deny"


async def test_unsolicited_plan_says_what_enter_does():
    """The plan opens on Reject, so its hint must not promise that Enter approves."""
    from textual.widgets import Button, Static

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    app._modal_clock = _stepping_clock()
    req = InterruptRequest(
        kind=InterruptKind.PLAN_APPROVAL, reason="plan", payload={"plan": "do it"},
        options=["approve", "reject"], default_action="reject",
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        fut = _push_from_thread(runner.queue, req)
        assert await _until(pilot, lambda: isinstance(app.focused, Button) and app.focused.id == "opt-reject")
        assert "Approve" not in str(app.screen.query_one(".modal-hint", Static).content)
        await pilot.press("tab", "enter")
        assert await _until(pilot, lambda: fut.done())
        assert fut.result().action == "approve"


def _macro_fake_approver(app, req):
    """What a model switch / macro does: a direct reply to the user's own key."""
    out: dict = {}

    async def go():
        out["resp"] = await app._approve(req)

    return out, go


async def test_model_switch_approval_waits_behind_shown_request():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    app._modal_clock = _stepping_clock()
    async with app.run_test() as pilot:
        await pilot.pause()
        _push_from_thread(runner.queue, _perm("first"))
        assert await _until(pilot, lambda: _on_modal(app))
        out, go = _macro_fake_approver(app, _perm("switch model"))
        app.run_worker(go())
        await pilot.pause()
        assert "first" in str(app.screen.query_one("#reason").content)  # not replaced
        await _press_option(app, pilot, "allow")
        assert await _until(pilot, lambda: _on_modal(app) and "switch model" in str(app.screen.query_one("#reason").content))
        await _press_option(app, pilot, "allow")
        assert await _until(pilot, lambda: "resp" in out)
        assert out["resp"].action == "allow"


async def test_macro_approval_goes_through_queue(monkeypatch):
    cmd = _shell_macro_app(monkeypatch)
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.commands.register(cmd)
        seen: list = []
        unsub = runner.queue.subscribe(lambda: seen.append(runner.queue.current()))
        await _type_macro(app, pilot)
        assert any(p is not None and p.scope == "session" for p in seen)
        unsub()
        await _press_option(app, pilot)
        await app.workers.wait_for_complete()
        assert len(runner.runs) == 1


async def test_stop_during_macro_approval_keeps_modal_worker_usable(monkeypatch):
    cmd = _shell_macro_app(monkeypatch)
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.commands.register(cmd)
        await _type_macro(app, pilot)
        app.action_stop_turn()  # a macro run has no turn future: cancels the default group only
        assert await _until(pilot, lambda: not _on_modal(app) and not app._turn_active)
        assert await _until(pilot, lambda: not app._opening)
        fut = _push_from_thread(runner.queue, _perm("later"))
        assert await _until(pilot, lambda: _on_modal(app))
        await _press_option(app, pilot, "deny")
        assert await _until(pilot, lambda: fut.done())


# ---- F45 task 3.1: typing badge ----

async def test_badge_while_typing():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.value = "drafting a reply"
        inp.focus()
        footer = app.query_one(StatusFooter)
        _push_from_thread(runner.queue, _perm())
        assert await _until(pilot, lambda: "requests (ctrl+r)" in footer.last_text)
        await pilot.pause()
        assert not _on_modal(app)  # the badge, not the modal, while the user is typing
        assert "1 requests (ctrl+r)" in footer.last_text


async def test_ctrl_r_opens_modal():
    runner = _FakeRunner()
    app = ZiroTUI(runner)
    app._modal_clock = _stepping_clock()
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.value = "drafting a reply"
        inp.focus()
        footer = app.query_one(StatusFooter)
        fut = _push_from_thread(runner.queue, _perm())
        assert await _until(pilot, lambda: "requests (ctrl+r)" in footer.last_text)
        assert not _on_modal(app)
        await pilot.press("ctrl+r")
        assert await _until(pilot, lambda: _on_modal(app))
        assert "requests (ctrl+r)" not in footer.last_text  # the badge cleared once shown
        await _press_option(app, pilot, "allow")
        assert await _until(pilot, lambda: fut.done())
        assert fut.result() == InterruptResponse(action="allow", source="human")


@pytest.mark.parametrize("cross", [False, True], ids=["inline", "graph-loop"])
async def test_continued_turn_streams_and_shows_its_reply(cross):
    """"Continue" on the cut-off-turn offer runs a turn that renders like any other: busy while it
    runs, streamed tool call, final reply in the transcript."""
    from types import SimpleNamespace

    from ziro_cli.tui.widgets import TranscriptLog

    seen: dict = {}

    @dataclass
    class _ResumingRunner(_FakeRunner):
        async def resume_pending(self, renderer=None, on_event=None, on_continue=None):
            assert on_event is not None and on_continue is not None
            await on_continue()
            ai = SimpleNamespace(type="ai", id="m1", tool_calls=[{"id": "c1", "name": "spawn_fetcher", "args": {}}])
            on_event({"type": "state", "values": {"messages": [ai], "todos": [], "active_tools": []}})
            await asyncio.sleep(0.05)  # let the UI loop paint the event
            seen["busy"] = app._busy
            return TurnResult(thread_id=self.thread_id, agent_id="fake", reply="continued reply")

    import threading

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        app = ZiroTUI(_ResumingRunner(), graph_loop=loop if cross else None)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
            assert "spawn_fetcher" in text and "continued reply" in text
            assert seen["busy"] is True and app._busy is False
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)


@pytest.mark.parametrize("options", [["allow", "allow_session", "deny"], ["allow", "allow_session", "deny", "allow_always"]])
@pytest.mark.parametrize("width", [80, 140])
async def test_approval_modal_shows_every_option_button_whole(width, options):
    from textual.widgets import Button

    app = ZiroTUI(_FakeRunner())
    async with app.run_test(size=(width, 30)) as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: web_fetch",
            options=options,
            default_action="deny",
        )
        app.run_worker(app.push_screen_wait(_shown(ApprovalModal, req)))
        await pilot.pause()
        inner = app.screen.query_one("#modal").content_region
        buttons = list(app.screen.query(Button))
        assert len(buttons) == len(options)
        for button in buttons:
            assert inner.contains_region(button.region), (button.id, button.region, inner)
            assert button.region.width >= len(str(button.label)) + 2  # not clipped to a stub
        app.screen.action_cancel()
        await pilot.pause()


async def test_resume_modal_is_centered_on_the_screen():
    from ziro_cli.tui.modals import ResumeTurnModal

    app = ZiroTUI(_FakeRunner())
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.RESUME_TURN,
            reason="The last turn on this thread was cut off. Continue it?",
            payload={"finished_calls": []},
            options=["continue", "leave"],
            default_action="leave",
        )
        app.run_worker(app.push_screen_wait(_shown(ResumeTurnModal, req)))
        await pilot.pause()
        box, screen = app.screen.query_one("#modal").region, app.screen.region
        assert abs((box.x - screen.x) - (screen.right - box.right)) <= 1
        assert abs((box.y - screen.y) - (screen.bottom - box.bottom)) <= 1
        app.screen.finish(InterruptResponse(action="leave", source="human"))
        await pilot.pause()


async def test_script_prompt_shows_a_call_after_character_120():
    """One answer covers a whole script (F60): the reader can get to its last line with the keyboard, on a small
    terminal, and the buttons stay in view."""
    from textual.containers import VerticalScroll

    code = "rows = []\n" + "\n".join(f"rows.append(items[{i}])  # [b] [/oops" for i in range(60)) + "\nawait one(text='far below')"
    req = InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION, reason="Approve this script: " + "why " * 40,
        payload={"tool": "custom:one", "args": {"text": "y" * 120 + "…"}, "origin": "called from code", "code": code,
                 "secrets granted": "DEPLOY_KEY"},
        options=["allow", "deny"], default_action="deny")
    app = ZiroTUI(_FakeRunner())
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        answers: list[InterruptResponse] = []
        app.push_screen(_shown(ApprovalModal, req), answers.append)
        await pilot.pause()
        box = app.screen.query_one("#script-code", VerticalScroll)
        shown = box.query_one("Static")
        assert str(shown.render()) == code
        assert "far below" not in str(app.screen.query_one("#detail").render())
        buttons = [app.screen.query_one(b) for b in ("#opt-allow", "#opt-deny")]
        for _ in range(100):  # on a loaded machine the layout settles a refresh later
            if all(app.screen.region.contains_region(b.region) for b in buttons):
                break
            await pilot.pause(0.02)
        assert all(app.screen.region.contains_region(b.region) for b in buttons)
        await pilot.press("up")
        assert app.focused is box
        await pilot.press("end")
        await pilot.pause(0.5)
        assert box.max_scroll_y > 0 and box.scroll_y == box.max_scroll_y
        await pilot.press("tab", "right", "enter")
        await pilot.pause()
        assert [a.action for a in answers] == ["deny"]


async def test_tui_usage_keys_and_click():
    from ziro_cli.tui.screens.info_modals import UsageModal
    from ziro_cli.usage_report import USAGE_LINE

    app = ZiroTUI(_FakeRunner())
    async with app.run_test(size=(50, 25)) as pilot:
        await pilot.pause()
        assert await app._handle_command("/usage week")
        assert USAGE_LINE in _transcript_text(app)
        assert not isinstance(app.screen, UsageModal)
        assert await app._handle_command("/usage 7d")
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UsageModal) and modal.period == "7d"
        await pilot.press("right", "right", "right")
        assert modal.period == "all"
        await pilot.click("#usage-today")
        assert modal.period == "today"
        await pilot.press("left", "left")
        assert modal.period == "chat"
        await pilot.press("escape")
        assert not isinstance(app.screen, UsageModal)


async def test_tui_usage_during_a_turn():
    from ziro_cli.tui.screens.info_modals import UsageModal

    runner = _BlockingRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one(ChatInput).value = "start"
        await pilot.press("enter")
        assert await _until(pilot, runner.started.is_set)
        app.query_one(ChatInput).value = "/usage"
        await pilot.press("enter")
        assert isinstance(app.screen, UsageModal) and app.screen.period == "chat"
        assert not app._queue.items() and app._turn_active
        await pilot.press("escape", "ctrl+s")
        await app.workers.wait_for_complete()


async def test_tui_usage_slow_read_and_refresh(monkeypatch):
    from textual.widgets import Static

    from tests.test_usage_report import sketch
    from ziro_cli import usage_report

    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    reads = []

    def read(period, *, thread_id):
        reads.append((period, thread_id))
        if period == "chat":
            started.set()
            release.wait(timeout=30)
            finished.set()
            return sketch()
        if len(reads) == 2:
            raise usage_report.UsageReadError("broken file")
        return original(period)

    original = usage_report.read_usage
    monkeypatch.setattr(usage_report, "read_usage", read)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/usage")

        def body():
            return str(app.screen.query_one("#usage-body", Static).render())

        try:
            assert await _until(pilot, started.is_set)
            assert "Reading" in body() and not finished.is_set()
            await pilot.press("right")
            assert await _until(pilot, lambda: "Usage cannot be read: broken file." in body())
            assert not finished.is_set()
        finally:
            release.set()
        assert await _until(pilot, finished.is_set)
        assert "broken file" in body()
        await pilot.press("r")
        assert await _until(pilot, lambda: "No usage recorded" in body())
        assert [p for p, _ in reads] == ["chat", "today", "today"]


async def test_tui_usage_reflows_on_resize(monkeypatch):
    from rich.cells import cell_len
    from textual.widgets import Static

    from tests.test_usage_report import sketch
    from ziro_cli import usage_report

    monkeypatch.setattr(usage_report, "read_usage", lambda *args, **kwargs: sketch())
    app = ZiroTUI(_FakeRunner())
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app._handle_command("/usage")
        await pilot.pause()
        body = app.screen.query_one("#usage-body", Static)
        assert await _until(pilot, lambda: "claude-haiku" in str(body.render()))
        for width in (50, 40, 100):
            await pilot.resize_terminal(width, 25)
            await pilot.pause()
            assert "356,000" in str(body.render())
            assert all(cell_len(line) <= body.content_size.width for line in str(body.render()).splitlines())
            hint = app.screen.query_one("#usage-hint", Static)
            assert cell_len(str(hint.render())) <= hint.content_size.width
            assert app.screen.query_one("#usage-periods").region.contains_region(
                app.screen.query_one("#usage-all").region)


async def test_tui_usage_bar_has_distinct_theme_colours(monkeypatch):
    from unittest.mock import Mock

    from tests.test_usage_report import sketch
    from ziro_cli import usage_report
    from ziro_cli.tui import theme
    from ziro_cli.tui.screens.info_modals import UsageModal

    render = Mock(wraps=usage_report.render_usage)
    monkeypatch.setattr(usage_report, "read_usage", lambda *args, **kwargs: sketch())
    monkeypatch.setattr(usage_report, "render_usage", render)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/usage")
        assert await _until(pilot, lambda: render.called)
        modal = app.screen
        assert isinstance(modal, UsageModal)
        bundled = [theme.load_palette(path) for path in theme.BUNDLED_THEMES.glob("*.yaml")]
        for palette in (theme.BUILTIN_ZIRO, theme.BUILTIN_CARBON, *bundled):
            colours = theme.to_textual_theme(palette)
            app.register_theme(colours)
            app.theme = colours.name
            modal._paint()
            styles = render.call_args.kwargs["styles"]
            assert len(set(styles)) == 3, palette.name
            assert styles == (colours.success, colours.accent, colours.foreground)
