from langchain_core.messages import HumanMessage

from ziro.compaction.tokenizer import count_tokens


def _with(block):
    return [HumanMessage(content=[{"type": "text", "text": ""}, block])]


def test_image_dims_formula_and_cap():
    small = {"type": "image", "ziro_media": "k", "ziro_dims": [750, 100]}
    huge = {"type": "image", "ziro_media": "k", "ziro_dims": [4000, 4000]}
    nodims = {"type": "image", "ziro_media": "k"}
    assert count_tokens(_with(small), "x/y") >= 100
    assert 1600 <= count_tokens(_with(huge), "x/y") < 1700
    assert 1000 <= count_tokens(_with(nodims), "x/y") < 1100


def test_other_kinds():
    assert 1500 <= count_tokens(_with({"type": "audio", "ziro_media": "k"}), "x/y") < 1600
    assert 5000 <= count_tokens(_with({"type": "video", "ziro_media": "k"}), "x/y") < 5100
    assert 2000 <= count_tokens(_with({"type": "file", "ziro_media": "k", "ziro_bytes": 100_000}), "x/y") < 2100


def test_legacy_image_url_block_counts_1000():
    legacy = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    assert 1000 <= count_tokens(_with(legacy), "x/y") < 1100
