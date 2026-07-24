"""Regression: get_store() must propagate an exception raised in its `with`
body, not swallow it via the index-retry `except` and yield a second time.

The bug: the retry `try/except Exception` in get_store() wrapped the `yield`,
so any exception thrown into the store at teardown (a turn timeout/cancel, or
any error escaping the `with get_store()` body) was caught, logged as
"retrying without index", and the generator yielded AGAIN -> contextlib raised
RuntimeError("generator didn't stop after throw()"), masking the real error and
crashing session teardown.
"""

import pytest

from ziro.memory.store import get_store


def test_get_store_propagates_body_exception():
    # index is armed by default (_build_index() -> non-None), so the retry
    # branch is live — exactly the condition that triggered the bug.
    with pytest.raises(TimeoutError):
        with get_store():
            raise TimeoutError("boom")
