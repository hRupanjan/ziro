"""F-webfetch: the ``web_fetch`` deferred tool — fetch a URL, return cleaned text.

Gated by per-agent ``webfetch_policy.yaml`` (``enabled`` flag), exactly like F07
handoff / F09 subagents: ``enabled: false`` → the tool is never registered, so it
is invisible to discovery and the permission view. That absence IS the disable.
"""
