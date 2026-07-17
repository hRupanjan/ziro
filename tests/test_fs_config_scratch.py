from ziro.fs.models import FsConfig


def test_scratch_defaults():
    c = FsConfig()
    assert c.scratch_enabled is True
    assert c.ttl_days == 7
    assert c.clear_on_resume is False
    assert c.max_scratch_bytes == 268_435_456
