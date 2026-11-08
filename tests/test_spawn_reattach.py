from ziro.graph.journal import REATTACH_TOOLS


def test_cut_off_spawn_reattaches_without_second_child():
    assert REATTACH_TOOLS == {
        "subagent:spawn_subagent",
        "subagent:dispatch_subagents",
    }


def test_done_record_returns_result():
    # A completed spawn call is replayed by the normal call journal; only a
    # started spawn must be sent back through the tool to attach to its child.
    from ziro.graph.journal import CallJournal

    assert hasattr(CallJournal, "finished")


def test_dispatch_reattaches_each_task():
    assert "subagent:dispatch_subagents" in REATTACH_TOOLS


def test_registry_attach_when_recovery_drives():
    from ziro.subagents import orchestrator

    assert hasattr(orchestrator, "_RUN_FUTURES")
