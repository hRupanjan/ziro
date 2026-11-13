from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.graph.nodes import repeat_note


def _call(name, args, i):
    return [AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"c{i}"}]),
            ToolMessage(content="out", tool_call_id=f"c{i}")]


def test_a_chat_turn_never_gets_a_note():
    assert repeat_note([HumanMessage("hi"), AIMessage("hello")]) is None


def test_third_identical_call_gets_a_note():
    msgs = [HumanMessage("fix it")]
    for i in range(2):
        msgs += _call("read_subagent", {"handle": "sub_1", "wait_s": 60}, i)
    assert repeat_note(msgs) is None
    msgs += _call("read_subagent", {"handle": "sub_1", "wait_s": 60}, 2)
    note = repeat_note(msgs)
    assert note and "3 times in a row" in note and "read_subagent" in note


def test_different_args_or_a_new_user_turn_reset_it():
    msgs = [HumanMessage("a")]
    for i in range(3):
        msgs += _call("run_shell", {"command": f"ls {i}"}, i)
    assert repeat_note(msgs) is None
    msgs = [HumanMessage("a")]
    for i in range(3):
        msgs += _call("run_shell", {"command": "ls"}, i)
    msgs += [HumanMessage("next question")] + _call("run_shell", {"command": "ls"}, 9)
    assert repeat_note(msgs) is None


def test_note_stops_once_the_model_changes_course():
    msgs = [HumanMessage("a")]
    for i in range(3):
        msgs += _call("run_shell", {"command": "pip download django==3.1"}, i)
    msgs += _call("read_file", {"path": "x.py"}, 5)
    assert repeat_note(msgs) is None


def test_rerunning_a_check_between_edits_is_not_a_repeat():
    msgs = [HumanMessage("a")]
    for i in range(4):
        msgs += _call("edit_file", {"path": "x.py", "n": i}, 10 + i)
        msgs += _call("run_shell", {"command": "python repro.py"}, i)
    assert repeat_note(msgs) is None
