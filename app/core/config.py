import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash-lite")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_REASONING_EFFORT = os.getenv("OPENROUTER_REASONING_EFFORT", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
USE_PRODUCTION = bool(DATABASE_URL)

LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY", "")
LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY", "")
LANGFUSE_HOST = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")


def load_agent_config(path: str | Path | None = None) -> dict:
    path = Path(path) if path is not None else Path("agent_config.yaml")
    if not path.exists():
        return {}
    with path.open() as f:
        return yaml.safe_load(f) or {}


def load_mcp_config(path: str | Path | None = None) -> dict:
    """Load mcp_servers.yaml; returns {'servers': {}} if missing.
    
    Interpolates path tokens like ${PROJECT_ROOT}, ${AGENT_DIR}, ${SKILLS_DIR}
    into absolute paths at runtime.
    """
    path = Path(path) if path is not None else Path("mcp_servers.yaml")
    if not path.exists():
        return {"servers": {}}
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    data.setdefault("servers", {})
    
    # Interpolate path tokens in args
    from app.core.paths import PROJECT_ROOT, AGENTS_DIR, SKILLS_DIR, DATA_DIR
    tokens = {
        "${PROJECT_ROOT}": str(PROJECT_ROOT),
        "${AGENTS_DIR}": str(AGENTS_DIR),
        "${SKILLS_DIR}": str(SKILLS_DIR),
        "${DATA_DIR}": str(DATA_DIR),
    }
    
    for server_cfg in data.get("servers", {}).values():
        if "args" in server_cfg:
            for i, arg in enumerate(server_cfg["args"]):
                if isinstance(arg, str):
                    for token, value in tokens.items():
                        arg = arg.replace(token, value)
                    server_cfg["args"][i] = arg
    
    return data


def load_tool_policy(path: str | Path | None = None) -> dict:
    path = Path(path) if path is not None else Path("tool_policy.yaml")
    if not path.exists():
        return {"core_tools": [], "search_k": 5, "max_active": 20, "denylist": []}
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    data.setdefault("core_tools", [])
    data.setdefault("search_k", 5)
    data.setdefault("max_active", 20)
    data.setdefault("denylist", [])
    return data


def get_llm(model: str | None = None):
    """Build the chat LLM.

    Args:
        model: OpenRouter model id to use. When None, falls back to the
            ``OPENROUTER_MODEL`` env var. Per-agent overrides come from each
            agent's ``meta.yaml`` ``model`` field (see ``AgentProfile.model``).
    """
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=model or OPENROUTER_MODEL,
        openai_api_key=OPENROUTER_API_KEY,
        base_url=OPENROUTER_BASE_URL,
        default_headers={
            "HTTP-Referer": "DeepAgent",
            "X-Title": "DeepAgent",
        },
        reasoning=(
            {"effort": OPENROUTER_REASONING_EFFORT}
            if OPENROUTER_REASONING_EFFORT
            else None
        )
    )


def get_embeddings():
    from langchain_huggingface import HuggingFaceEmbeddings

    return HuggingFaceEmbeddings(model_name="sentence-transformers/all-MiniLM-L6-v2")


def get_langfuse_handler():
    if not (LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY):
        return None
    import langfuse
    from langfuse.langchain import CallbackHandler

    langfuse.Langfuse(
        public_key=LANGFUSE_PUBLIC_KEY,
        secret_key=LANGFUSE_SECRET_KEY,
        host=LANGFUSE_HOST,
    )
    return CallbackHandler(public_key=LANGFUSE_PUBLIC_KEY)
