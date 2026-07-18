"""AnthropicAdapter.build forwards Connection.base_url/headers to ChatAnthropic."""

from __future__ import annotations


def test_anthropic_build_forwards_base_url(monkeypatch):
    captured = {}

    class FakeChat:
        def __init__(self, **kw):
            captured.update(kw)

        def with_retry(self, **kw):
            # AnthropicAdapter.__init__ wraps the client in apply_retry(), which
            # calls with_retry() by default (RetryConfig(enabled=True)); the fake
            # needs a no-op so build() doesn't crash before returning.
            return self

    import langchain_anthropic

    monkeypatch.setattr(langchain_anthropic, "ChatAnthropic", FakeChat)

    from ziro.llm.models import Connection, GenParams
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    AnthropicAdapter.build(
        model="claude-sonnet-5",
        connection=Connection(
            api_key="k", base_url="https://proxy/v1", headers={"X-Org": "foo"}
        ),
        params=GenParams(max_tokens=1024),
    )
    assert captured.get("base_url") == "https://proxy/v1"
    assert captured.get("default_headers") == {"X-Org": "foo"}


def test_anthropic_build_omits_empty_base_url(monkeypatch):
    captured = {}

    class FakeChat:
        def __init__(self, **kw):
            captured.update(kw)

        def with_retry(self, **kw):
            return self

    import langchain_anthropic

    monkeypatch.setattr(langchain_anthropic, "ChatAnthropic", FakeChat)
    from ziro.llm.models import Connection, GenParams
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    AnthropicAdapter.build(
        model="claude-sonnet-5",
        connection=Connection(api_key="k"),
        params=GenParams(max_tokens=1024),
    )
    assert "base_url" not in captured
    assert captured.get("default_headers") in (None, {})
