from ziro.memory.provider import (
    Accepted,
    MaintainableMemoryProvider,
    MemoryEntry,
    Merged,
    Rejected,
    Scope,
    qualify,
    render_entry,
    split_id,
)


def test_qualified_ids_roundtrip():
    assert qualify("agent", "k1") == "agent:k1"
    assert split_id("project:pytest-flags") == ("project", "pytest-flags")
    assert split_id("agent:") is None
    assert split_id("bogus:x") is None and split_id("nocolon") is None


def test_render_entry_prefers_description():
    entry = MemoryEntry("agent:k", Scope("agent", "coder"), "Title", "Longer description")
    assert render_entry(entry) == "- agent:k: Longer description"
    assert render_entry(MemoryEntry("user:k", Scope("user", "u"), "T", "")) == "- user:k: T"


def test_maintainable_is_runtime_checkable():
    class Provider:
        async def index(self, scopes, budget_tokens): ...
        async def search(self, scopes, query, k): ...
        async def get(self, scope, id): ...
        async def save(self, scope, draft, *, origin): ...
        async def forget(self, scope, id): ...
        async def maintain(self, scopes): ...

    assert isinstance(Provider(), MaintainableMemoryProvider)


def test_save_results_are_distinct_types():
    assert {type(Accepted("a")), type(Merged("b")), type(Rejected("c"))} == {
        Accepted,
        Merged,
        Rejected,
    }
