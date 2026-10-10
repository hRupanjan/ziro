from ziro_cli.tui.widgets import SidePane


def test_update_state_renders_active_plugins():
    pane = SidePane()
    pane.update = lambda text: setattr(pane, "last_text", text)  # avoid mount
    pane.update_state([], [], ["ralph-loop", "caveman"])
    assert "Active plugins" in pane.last_text
    assert "ralph-loop" in pane.last_text
    assert "caveman" in pane.last_text


def test_update_state_plugins_none():
    pane = SidePane()
    pane.update = lambda text: setattr(pane, "last_text", text)
    pane.update_state([], [], [])
    # the section header exists with a (none) placeholder
    assert "Active plugins" in pane.last_text
    assert pane.last_text.count("(none)") >= 1
