"""PR 5 review fix batch 2: the fetchers module stays import-light; the marketplace cache is removable."""

from tests.plugin_fx import plugin_env  # noqa: F401


def test_fetchers_import_stays_light():
    import subprocess
    import sys

    code = "import sys, ziro.plugins.fetchers; sys.exit(1 if 'langgraph' in sys.modules or 'langchain_core' in sys.modules else 0)"
    assert subprocess.run([sys.executable, "-I", "-c", code]).returncode == 0


def test_removing_a_marketplace_drops_its_cache(plugin_env):
    from ziro.plugins import marketplace

    cache = marketplace._market_cache("acme")
    (cache / ".claude-plugin").mkdir(parents=True)
    (cache / ".claude-plugin" / "marketplace.json").write_text("{}")
    marketplace._update_marketplaces(lambda data: data.update({"acme": {"source": "x"}}) or True)
    assert marketplace.remove_marketplace("acme")
    assert not cache.exists()
