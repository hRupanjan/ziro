"""Model usage at the SDK boundary."""
import dataclasses
import functools
import subprocess
import sys

import pytest

from ziro import AgentSpec, create_agent
from ziro.usage import UsageEvent, default_usage_listener, set_default_usage_listener


def test_event_is_read_only():
    event = UsageEvent(10, None, None, "background", "p", "m", 2, None, None, 1, None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        event.model = "other"  # type: ignore[misc]


async def _async_listener(event):
    pass


class _AsyncListener:
    __call__ = staticmethod(_async_listener)


@pytest.mark.parametrize("bad", [_async_listener, functools.partial(_async_listener), _AsyncListener(), 42])
def test_bad_listeners_are_refused(bad):
    for install in (create_agent, AgentSpec):
        with pytest.raises(TypeError, match="on_usage"):
            install(on_usage=bad)
    with pytest.raises(TypeError, match="on_usage"):
        set_default_usage_listener(bad)
    with pytest.raises(TypeError, match="on_usage"):
        dataclasses.replace(AgentSpec(), on_usage=bad)


def test_spec_and_on_usage_together_are_refused():
    with pytest.raises(ValueError, match="spec"):
        create_agent(spec=AgentSpec(), on_usage=list().append)


def test_default_can_be_set_and_removed():
    listener = list().append
    set_default_usage_listener(listener)
    assert default_usage_listener() is listener
    set_default_usage_listener(None)
    assert default_usage_listener() is None


def test_usage_module_loads_no_langchain():
    subprocess.run([sys.executable, "-c",
                    "import sys, ziro.usage; assert 'langchain_core' not in sys.modules"], check=True)
