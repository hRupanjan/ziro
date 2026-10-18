from ziro.context import ContextPin, ContextProvider, ContextSnapshot, TurnContext


def test_diff_none_when_versions_equal():
    assert ContextSnapshot("memory", "v1", "a").diff(ContextSnapshot("memory", "v1", "old")) is None


def test_diff_full_text_when_changed_or_no_prev():
    snapshot = ContextSnapshot("memory", "v2", "new")
    assert snapshot.diff(ContextSnapshot("memory", "v1", "old")) == "new"
    assert snapshot.diff(None) == "new"


def test_snapshot_ids_default_none_and_frozen():
    snapshot = ContextSnapshot("skills", "v", "t", ids=("a",))
    assert ContextSnapshot("k", "v", "t").ids is None and snapshot.ids == ("a",)


def test_pin_shape():
    pin: ContextPin = {"version": "v", "text": "t", "ids": ["a"]}
    assert set(pin) == {"version", "text", "ids"}
