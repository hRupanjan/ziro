"""Detailed multi-step conversation e2e: shell-use drives real ziro over a PTY for
several turns; assertions land on BOTH layers -- langfuse traces (agent movement,
generations, tool spans) and the visible screen (rendered-answer correctness, no raw
think-tag leak). Shares tests/e2e/harness.py; read its docstring for the gotchas
(env isolation, prompt-echo trap, langfuse polling).

Opt-in, self-skipping, LOCAL-ONLY (see tests/e2e/conftest.py). Real model turns, so
these are slow (each is a fresh multi-turn session) and spend tokens. Run deliberately:
    uv run pytest tests/e2e/test_multistep_conversations.py

Design notes that keep a real-model e2e stable:
  * Every `turn(prompt, answer)` waits on an `answer` the PROMPT does not contain, so
    it is a true completion signal (never the echoed prompt). Arithmetic results and
    random tokens are used precisely because they cannot appear in their own prompt.
  * Screen checks assert a SUBSTRING is present (not string-equality), tolerating a
    little model verbosity while still proving the value was produced.
  * langfuse generation COUNT is a soft/warn gate (ziro's live-TUI drops a turn's span
    intermittently); the hard proof of correctness/memory/tools is on the screen.
  * Tool use is proven on-screen by a RANDOM token that only exists inside a file the
    agent must read -- the agent cannot produce it without actually using a tool. The
    trace-side tool-span check stays soft (used_a_tool), since span taxonomy varies.
"""
from __future__ import annotations

import uuid

from harness import (  # type: ignore[import-not-found]  # sibling module, on sys.path via pytest
    assert_movement,
    fetch_observations,
    requires_langfuse,
    requires_shelluse,
    used_a_tool,
)


@requires_shelluse
@requires_langfuse
def test_deep_memory_chain(ziro):
    """Five dependent turns: a running accumulator where each answer feeds the next.
    Proves conversational memory carries across a LONG chain, not just one hop."""
    # Seed 100, then +11, +22, +33, +44 -> 100,111,133,166,210. Each answer is a
    # distinct number absent from its own prompt (no echo trap), so each wait is a
    # true completion signal AND each correct value proves the prior state carried.
    steps = [
        # Turn 1's starting value is spelled in words so the answer "100" is not in the
        # prompt (echo trap): the wait must key on the model's reply, not the echo.
        ("Set a running total to the number one hundred. Reply with only that total as digits.", "100"),
        ("Add 11 to the running total. Reply with only the new total.", "111"),
        ("Add 22 to the running total. Reply with only the new total.", "133"),
        ("Add 33 to the running total. Reply with only the new total.", "166"),
        ("Add 44 to the running total. Reply with only the new total.", "210"),
    ]
    for prompt, answer in steps:
        ziro.turn(prompt, answer)
        ziro.assert_clean()                        # no raw think tag on screen, per turn

    # Final state carried the whole chain: 210 is on screen after five hops.
    assert "210" in ziro.screen(), "final accumulator wrong -> memory broke mid-chain"

    ziro.settle()
    obs = fetch_observations(ziro.thread, want_generations=len(steps))
    assert_movement(obs, ziro.thread, turns=len(steps))


@requires_shelluse
@requires_langfuse
def test_topic_switch_then_recall(ziro):
    """Establish a fact, run unrelated turns in between, then recall it. Proves memory
    survives INTERVENING off-topic turns, not just an immediately-prior answer."""
    # Establish: lucky number = 273 (= 173 + 100), a value absent from its prompt.
    ziro.turn("My lucky number is 173 plus 100. Reply with only that sum.", "273")
    ziro.assert_clean()

    # Distractors: unrelated arithmetic, each a non-echo completion signal. These push
    # the fact several turns back so recall cannot be "just the last message".
    for prompt, answer in [
        ("Ignore that for a moment. What is 12 times 4? Reply with only the number.", "48"),
        ("What is 90 minus 7? Reply with only the number.", "83"),
        ("What is 15 plus 6? Reply with only the number.", "21"),
    ]:
        ziro.turn(prompt, answer)
        ziro.assert_clean()

    # Recall: 273 is not in this prompt, so waiting on it proves a true recall (not an
    # echo) of a fact established four turns earlier.
    ziro.turn("What was my lucky number from earlier? Reply with only that number.", "273")
    ziro.assert_clean()
    assert "273" in ziro.screen(), "failed to recall the fact across intervening turns"

    ziro.settle()
    obs = fetch_observations(ziro.thread, want_generations=5)
    assert_movement(obs, ziro.thread, turns=5)


@requires_shelluse
@requires_langfuse
def test_tool_use_carries_across_turns(ziro, tmp_path):
    """Turn 1 reads a file whose content is a RANDOM token (the agent cannot know it
    without using a file tool); turn 2 transforms that token. Proves a tool result is
    produced AND carried across a turn. Tool reads are allow-listed, so no approval
    prompt blocks the headless PTY (writes/shell are ask-gated and deliberately avoided).
    """
    # A random token the agent can only produce by actually reading the file. The
    # filename uses a DIFFERENT random id so the content token never appears in the
    # prompt (that would trip the echo trap and false-pass the wait). Written under the
    # repo (fs confine + gitignore honoring) at a non-ignored path.
    import pathlib
    token = uuid.uuid4().hex[:10]
    fixture = pathlib.Path("tests") / "e2e" / f"_toolfixture_{uuid.uuid4().hex[:8]}.txt"
    fixture.write_text(token, encoding="utf-8")
    try:
        rel = fixture.as_posix()
        # Turn 1: only way to answer with `token` is to read the file -> proves tool use.
        ziro.turn(
            f"Use your file tools to read the file {rel} and reply with only its exact contents.",
            token,
        )
        ziro.assert_clean()

        # Turn 2: transform the just-read value -> proves the tool result carried across
        # the turn. Reversed token is absent from the prompt (non-echo completion signal).
        reversed_token = token[::-1]
        ziro.turn("Reply with only that text reversed, no spaces.", reversed_token)
        ziro.assert_clean()
        assert reversed_token in ziro.screen(), "tool result did not carry across the turn"

        ziro.settle()
        obs = fetch_observations(ziro.thread, want_generations=2)
        assert_movement(obs, ziro.thread, turns=2)
        # Trace-side tool evidence is soft: the random token on screen already proves a
        # tool ran; ziro's tool-span taxonomy varies, so only warn if none is visible.
        if not used_a_tool(obs):
            import warnings
            warnings.warn(
                "no tool span found in trace though the random token proves a read ran "
                "(span taxonomy gap, not a drive failure)", stacklevel=2)
    finally:
        fixture.unlink(missing_ok=True)


@requires_shelluse
@requires_langfuse
def test_no_think_tag_leak_across_turns(ziro):
    """Dedicated guard for the minimax-m3 think-tag leak (packages/ziro-core/src/ziro/io/turn_stream.py): the
    model reasons before answering, and the raw <mm:think>/</mm:think> delimiters must
    NEVER reach the visible transcript across multiple turns. Correct answers confirm
    the reasoning was stripped to the reasoning pane, not that the reply was swallowed."""
    for prompt, answer in [
        ("Think step by step, then answer: what is 128 plus 256? Reply with only the number.", "384"),
        ("Now think it through and answer: what is 384 minus 100? Reply with only the number.", "284"),
        ("Reason first, then answer: what is 284 times 2? Reply with only the number.", "568"),
    ]:
        ziro.turn(prompt, answer)
        ziro.assert_clean()                        # the whole point: no raw tag visible
        assert answer in ziro.screen(), "answer missing -> tags may have swallowed the reply"

    ziro.settle()
    obs = fetch_observations(ziro.thread, want_generations=3)
    assert_movement(obs, ziro.thread, turns=3)
