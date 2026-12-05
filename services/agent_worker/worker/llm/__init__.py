"""LLM access for the agents: an OpenAI-compatible client and versioned prompt files.

Agents call `llm.get_llm_client()` through this module (not a `from ... import`), so
tests can swap the client with `monkeypatch.setattr(worker.llm, "get_llm_client", ...)`.
"""

from worker.llm.client import (
    LLMClient,
    LLMError,
    LLMOutputError,
    LLMResult,
    LLMTransientError,
    Usage,
    get_llm_client,
)
from worker.llm.prompts import Prompt, load_prompt

__all__ = [
    "LLMClient",
    "LLMError",
    "LLMOutputError",
    "LLMResult",
    "LLMTransientError",
    "Prompt",
    "Usage",
    "get_llm_client",
    "load_prompt",
]
