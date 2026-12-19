"""Chat model factory. Specs look like 'provider:model':

    ollama:gpt-oss:20b            local, via Ollama (pip install 'labpilot[ollama]')
    ollama:qwen3:8b               a smaller local model
    anthropic:claude-sonnet-5-5   hosted comparison (pip install 'labpilot[anthropic]')
    openai:<model>                hosted comparison (pip install 'labpilot[openai]')
"""

from __future__ import annotations

import os


def make_model(spec: str):
    provider, _, name = spec.partition(":")
    if not name:
        raise ValueError(f"model spec must look like provider:model, got {spec!r}")
    from langchain.chat_models import init_chat_model

    kwargs: dict = {"temperature": 0}
    if provider == "ollama":
        kwargs["base_url"] = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        kwargs["num_ctx"] = int(os.environ.get("LABPILOT_NUM_CTX", "16384"))
        if os.environ.get("LABPILOT_REASONING"):  # thinking models: true/false, or low/medium/high for gpt-oss
            effort = os.environ["LABPILOT_REASONING"].lower()
            kwargs["reasoning"] = {"true": True, "false": False}.get(effort, effort)
    try:
        return init_chat_model(name, model_provider=provider, **kwargs)
    except ImportError as e:
        raise RuntimeError(f"{e}. Install the provider extra, e.g. pip install 'labpilot[{provider}]'") from e


def langfuse_callbacks() -> list:
    """Trace model calls to a (self-hosted) Langfuse when LANGFUSE_* variables are set."""
    if not os.environ.get("LANGFUSE_PUBLIC_KEY"):
        return []
    try:
        from langfuse.langchain import CallbackHandler
    except ImportError:
        return []
    return [CallbackHandler()]
