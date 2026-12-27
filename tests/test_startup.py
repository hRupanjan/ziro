"""ziro_cli.cli.startup: model downloads skip what is not installed."""
import subprocess
import sys


def test_ensure_spacy_skips_without_the_guardrails_extra(monkeypatch):
    from ziro_cli.cli import startup

    calls: list[object] = []
    monkeypatch.setitem(sys.modules, "spacy", None)  # makes `import spacy` raise ImportError
    monkeypatch.setattr(subprocess, "check_call", calls.append)
    startup.ensure_spacy()
    assert calls == []
