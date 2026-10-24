"""D66: one run-config key carries 'no human can answer'; missing means headless."""
import types


def _stub_runner(**attrs):
    from ziro.runtime.runner import TurnRunner

    r = object.__new__(TurnRunner)
    base = dict(thread_id="t", user_id="u", flavour=None, active_provider="openrouter",
                plugin_gate=None, _extra_callbacks=[], _mode_override=None,
                profile=types.SimpleNamespace(agent_id="coder"))
    for k, v in {**base, **attrs}.items():
        setattr(r, k, v)
    return r


def test_runner_config_carries_plugins_headless(monkeypatch):
    import ziro.runtime.runner as R

    monkeypatch.setattr(R, "get_langfuse_handler", lambda: None)
    assert _stub_runner(interactive=True, tui_parity=False)._build_config()["configurable"]["plugins_headless"] is False
    assert _stub_runner(interactive=False, tui_parity=True)._build_config()["configurable"]["plugins_headless"] is False
    assert _stub_runner(interactive=False, tui_parity=False)._build_config()["configurable"]["plugins_headless"] is True


def test_repl_config_is_not_headless():
    from ziro_cli.commands.session import ChatSession

    s = object.__new__(ChatSession)
    for k, v in dict(thread_id="t", user_id="u", profile=types.SimpleNamespace(agent_id="coder"),
                     flavour=None, active_provider="openrouter", plugin_gate=None,
                     langfuse_handler=None).items():
        setattr(s, k, v)
    assert s._make_config()["configurable"]["plugins_headless"] is False
