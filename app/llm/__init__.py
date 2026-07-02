"""Centralized LLM adapter layer — every LLM call in the codebase goes through
``LLMAdapter`` (see ``app.llm.adapter``); ``OpenrouterAdapter`` is the concrete,
currently-only implementation.
"""
