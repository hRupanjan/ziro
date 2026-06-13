import os

from pydantic import SecretStr

from guardrails.models import BackendConfig, GuardrailDecision


def make_backend(cfg: BackendConfig):
    """Returns Runnable[str, GuardrailDecision]. Works for OpenRouter, Ollama, LM Studio, vLLM."""
    from langchain_openai import ChatOpenAI

    api_key = SecretStr(os.getenv(cfg.api_key_env, "no-key"))
    llm = ChatOpenAI(
        model=cfg.model,
        api_key=api_key,
        base_url=cfg.base_url,
        temperature=cfg.temperature,
        max_completion_tokens=cfg.max_tokens,
    )
    return llm.with_structured_output(GuardrailDecision)
