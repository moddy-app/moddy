"""
Amazon Bedrock adapter — text models through the Converse API.

Authenticates with a Bedrock API key sent as ``Authorization: Bearer`` (no AWS
SDK, no SigV4). Only ``chat``: one system prompt, one user message, plain text
back. The payload is the one ``AIClient.chat`` builds for every provider;
``temperature`` and ``json_mode`` are left out, the models used here refuse the
first and have no equivalent of the second.
"""

from __future__ import annotations

import json
import logging
from typing import Optional
from urllib.parse import quote

import aiohttp

from ..budget import MonthlyBudget
from .base import AdapterResult, BaseAdapter
from ..errors import ConfigurationError, ProviderError, RateLimitError
from ..spec import CallSpec

logger = logging.getLogger("moddy.gateway.bedrock")

DEFAULT_MAX_TOKENS = 512

# Dollars per million tokens (input, output), prompts up to 100,000 tokens: longer
# ones are refused, as is a model missing here. Nothing is capped blindly.
PRICES = {"global.anthropic.claude-haiku-5-5": (0.10, 0.50)}
LONGEST_PROMPT = 100_000

# Model timeout / model error: worth another try, like a 5xx.
_RETRIED_AS = {408: 504, 424: 502}


class BedrockAdapter(BaseAdapter):
    provider = "bedrock"

    def __init__(self, api_key: Optional[str], region: str = "us-east-1", *,
                 budget: MonthlyBudget):
        if not api_key:
            raise ConfigurationError("BEDROCK_API_KEY is required for BedrockAdapter")
        self._api_key = api_key
        self._budget = budget
        self._base_url = f"https://bedrock-runtime.{region}.amazonaws.com"
        self._session: Optional[aiohttp.ClientSession] = None

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {self._api_key}"})
        logger.info("Bedrock adapter ready (%s)", self._base_url)

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def execute(self, spec: CallSpec) -> AdapterResult:
        if spec.operation != "chat" or not spec.model:
            raise ConfigurationError(f"Unsupported Bedrock operation: {spec.operation!r}")
        body = self.body(spec)
        # A token is at least one byte, so this is the highest it can cost.
        size = len(json.dumps(body, ensure_ascii=False).encode())
        if spec.model not in PRICES or size > LONGEST_PROMPT:
            raise ConfigurationError(f"No price for {spec.model} with {size} bytes")
        spending = await self._budget.reserve(
            self.cost(spec.model, size, body["inferenceConfig"]["maxTokens"]))
        async with self._session.post(
            f"{self._base_url}/model/{quote(spec.model, safe='')}/converse", json=body,
        ) as resp:
            if 400 <= resp.status < 500 and resp.status not in _RETRIED_AS:
                await spending.settle(0)  # refused before the model: not billed
            if resp.status == 429:
                raise RateLimitError("bedrock", None)
            if resp.status >= 400:
                raise ProviderError("bedrock", _RETRIED_AS.get(resp.status, resp.status),
                                    (await resp.text())[:500])
            data = await resp.json()

        blocks = ((data.get("output") or {}).get("message") or {}).get("content") or []
        usage = data.get("usage") or {}
        if usage:
            await spending.settle(self.cost(
                spec.model, usage.get("inputTokens", 0), usage.get("outputTokens", 0)))
        return AdapterResult(
            data="".join(block.get("text") or "" for block in blocks),
            tokens_prompt=usage.get("inputTokens", 0),
            tokens_completion=usage.get("outputTokens", 0),
            tokens_total=usage.get("totalTokens", 0),
        )

    @staticmethod
    def cost(model: str, tokens_in: int, tokens_out: int) -> float:
        into, out = PRICES[model]
        return (tokens_in * into + tokens_out * out) / 1_000_000

    @staticmethod
    def body(spec: CallSpec) -> dict:
        messages = spec.payload["messages"]
        body: dict = {
            "system": [{"text": m["content"]} for m in messages if m["role"] == "system"],
            "messages": [{"role": m["role"], "content": [{"text": m["content"]}]}
                         for m in messages if m["role"] != "system"],
            "inferenceConfig": {
                "maxTokens": spec.payload.get("max_tokens") or DEFAULT_MAX_TOKENS},
        }
        if "claude-haiku" in spec.model:
            # Its thinking is on by default and spends the same token budget: a
            # short answer would come back empty.
            body["additionalModelRequestFields"] = {"thinking": {"type": "disabled"}}
        return body
