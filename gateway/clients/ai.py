from __future__ import annotations
import uuid
from typing import Optional

from ..spec import CallSpec, QuotaPlan
from ..executor import GatewayExecutor
from ..ratelimit import UNIT_REQUESTS

# Small, fast model for short decisions, on Amazon Bedrock (worldwide profile).
BEDROCK_SMALL_MODEL = "global.anthropic.claude-haiku-5-5"


class AIClient:
    """High-level AI client.

    Usage:
        vectors = await gw.ai.embed(["hello", "world"])
        result  = await gw.ai.chat(
            system=..., user=..., model="gpt-5.6-luna",
            quota=[QuotaTarget.guild(guild_id, "ban_reason")],
            call_type="ban_reason",
            metadata={"guild_id": guild_id, "user_id": user_id},
        )
    """

    def __init__(self, executor: GatewayExecutor):
        self._executor = executor

    async def embed(
        self,
        texts: list[str],
        *,
        model: str = "text-embedding-3-small",
        call_type: str = "embed",
        correlation_id: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> list[list[float]]:
        """Embed a list of texts. Not quota-gated but fully resilient."""
        spec = CallSpec(
            provider="openai",
            operation="embed",
            model=model,
            payload={"texts": texts},
            quota=[],
            call_type=call_type,
            correlation_id=correlation_id or str(uuid.uuid4()),
            metadata=metadata or {},
            rate_cost={UNIT_REQUESTS: 1},
        )
        return await self._executor.execute(spec)

    async def chat(
        self,
        *,
        system: str,
        user: str,
        model: str = "gpt-5.6-luna",
        provider: str = "openai",
        json_mode: bool = False,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        quota: QuotaPlan,
        call_type: str,
        correlation_id: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> str | dict:
        """Chat completion with optional JSON mode. Always declaratively quota-gated.

        ``provider="bedrock"`` answers with plain text only (no JSON mode, no
        temperature): ask for JSON in the prompt and parse it. ``metadata``'s
        ``private`` keeps the texts out of the staff's API log.
        """
        payload: dict = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "json_mode": json_mode,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens

        spec = CallSpec(
            provider=provider,
            operation="chat",
            model=model,
            payload=payload,
            quota=quota,
            call_type=call_type,
            correlation_id=correlation_id or str(uuid.uuid4()),
            metadata=metadata or {},
            rate_cost={UNIT_REQUESTS: 1},
        )
        return await self._executor.execute(spec)

    async def vision(
        self,
        *,
        image: bytes,
        mime: str = "image/png",
        system: str = "",
        prompt: str = "",
        model: str = "gpt-5.6-luna",
        detail: str = "high",
        json_mode: bool = False,
        temperature: float = 0.0,
        max_tokens: Optional[int] = None,
        quota: QuotaPlan,
        call_type: str,
        correlation_id: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> str | dict:
        """Chat completion over one image (OCR, image understanding).

        The image travels on ``CallSpec.binary``; the adapter builds the
        ``image_url`` part at send time, so neither the webhook log nor the
        api_calls table ever carry the base64.
        """
        payload: dict = {
            "system": system,
            "prompt": prompt,
            "mime": mime,
            "detail": detail,
            "temperature": temperature,
            "json_mode": json_mode,
            # Metadata only — the bytes themselves ride on `binary`.
            "size_bytes": len(image),
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        spec = CallSpec(
            provider="openai",
            operation="vision",
            model=model,
            payload=payload,
            quota=quota,
            call_type=call_type,
            correlation_id=correlation_id or str(uuid.uuid4()),
            metadata=metadata or {},
            rate_cost={UNIT_REQUESTS: 1},
            binary=image,
        )
        return await self._executor.execute(spec)
