"""Provider-neutral LLM layer of the gateway (docs/infra/API_GATEWAY.md, PLAN §5.3).

- ``types``       our request / response format (pure)
- ``catalog``     role + tier -> provider:model, prices (file + Redis override)
- ``tiers``       usage tiers per server (pure rule + Redis budget)
- ``openai_wire`` Chat Completions <-> neutral types (pure)

The client is ``gateway/clients/llm.py`` (``bot.gateway.llm``). This package
imports nothing heavy and no provider SDK.
"""

from .types import (
    LLMCallRecord,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    ModerationVerdict,
    ToolCall,
    ToolSpec,
    Usage,
)

__all__ = [
    "LLMCallRecord",
    "LLMMessage",
    "LLMRequest",
    "LLMResponse",
    "ModerationVerdict",
    "ToolCall",
    "ToolSpec",
    "Usage",
]
