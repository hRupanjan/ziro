"""F07 Human Handoff — agent-initiated escalation to a human operator.

Built on the shared F02 HITL interrupt mechanism (``ziro/graph/interrupts.py``,
``kind="handoff"``). The ``request_handoff`` core tool raises the interrupt; the
existing drivers (``ziro_cli/main.py`` interactive, ``ziro_cli/cli/chat_once.py``
non-interactive ``__queue__`` auto-resolve) render and resume it.
"""
