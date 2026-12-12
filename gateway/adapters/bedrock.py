"""Amazon Bedrock (Converse API) for the neutral LLM layer.

Authenticates with a **Bedrock API key** sent as ``Authorization: Bearer``
(no AWS SigV4, no SDK: the shared ``aiohttp`` session only). One endpoint for
every hosted model: ``POST https://bedrock-runtime.<region>.amazonaws.com/
model/<model id>/converse``. The catalogue's ``model`` is the Bedrock model id
or inference profile (``us.anthropic.…``, ``global.…``, an ARN), URL-encoded
here.

Only ``llm_complete``. Bedrock has no moderation endpoint: keep the
``moderation`` role on OpenAI.

Errors (AWS REST: the HTTP status carries the type, body ``{"message": …}``):

- 429 ThrottlingException / ModelNotReady -> ``RateLimitError`` (retried)
- 408 ModelTimeoutException -> ``ProviderError`` 504 (retried)
- 424 ModelErrorException -> ``ProviderError`` 502 (retried)
- 5xx, connection error, unreadable 2xx body -> ``ProviderError`` 5xx (retried)
- 4xx whose message says the content was filtered -> a reply with
  ``finish_reason="content_filter"`` (an answer, not an outage)
- other 4xx (validation, access denied, unknown model) -> ``ProviderError`` 4xx
- timeout -> ``GatewayTimeoutError`` (raised by the executor's ``wait_for``)
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional
from urllib.parse import quote

import aiohttp

from .base import AdapterResult, BaseAdapter
from ..errors import ConfigurationError, ProviderError, RateLimitError
from ..hardlimit import METADATA_KEY, HardLimitError
from ..llm import bedrock_wire as wire
from ..llm.types import LLMRequest, ProviderReply
from ..spec import CallSpec

logger = logging.getLogger("moddy.gateway.bedrock")

PROVIDER = "bedrock"
OP_COMPLETE = "llm_complete"

# Bedrock statuses that mean "try again" but are not 5xx.
_RETRIABLE_AS = {408: 504, 424: 502}


class BedrockAdapter(BaseAdapter):
    def __init__(self, api_key: str, region: str = "us-east-1", *,
                 prompt_cache: bool = True, base_url: Optional[str] = None,
                 tail_cache: bool = True):
        if not api_key:
            raise ConfigurationError("BedrockAdapter needs an API key")
        self._api_key = api_key
        self._base_url = (base_url or f"https://bedrock-runtime.{region}.amazonaws.com").rstrip("/")
        self._prompt_cache = prompt_cache
        self._tail_cache = tail_cache
        self._session: Optional[aiohttp.ClientSession] = None

    @property
    def provider(self) -> str:
        return PROVIDER

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(headers={
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        logger.info("Bedrock adapter ready (%s)", self._base_url)

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def execute(self, spec: CallSpec) -> AdapterResult:
        if spec.operation == OP_COMPLETE:
            # Second lock behind the executor: no reservation id from the hard
            # spend limit (gateway/hardlimit.py), no call to the paid API.
            if not (spec.metadata or {}).get(METADATA_KEY):
                raise HardLimitError("bedrock call without a hard-limit reservation — refused")
            return await self._complete(spec)
        if spec.operation == "llm_moderate":
            raise ConfigurationError(
                "Bedrock has no moderation endpoint: keep the moderation role on openai")
        raise ConfigurationError(f"Unsupported bedrock operation: {spec.operation!r}")

    async def _post(self, model: str, body: dict) -> tuple[int, Any, str]:
        if self._session is None:
            raise ConfigurationError("bedrock adapter is not started")
        url = f"{self._base_url}/model/{quote(model, safe='')}/converse"
        try:
            async with self._session.post(url, json=body) as resp:
                text = await resp.text()
                status = resp.status
        except aiohttp.ClientError as exc:
            raise ProviderError(PROVIDER, 503, f"connection error: {exc}") from exc
        if status == 429:
            logger.warning("bedrock 429 on %s", model)
            raise RateLimitError(PROVIDER, None)
        parsed: Any = None
        if 200 <= status < 300:
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                raise ProviderError(PROVIDER, 502, "unreadable response body") from None
        return status, parsed, text

    async def _complete(self, spec: CallSpec) -> AdapterResult:
        if not spec.model:
            raise ConfigurationError("llm_complete needs a model (from the catalogue)")
        request = LLMRequest.model_validate(spec.payload["request"])
        body = wire.build_converse_body(
            request,
            max_output_tokens=spec.payload.get("max_output_tokens"),
            prompt_cache=self._prompt_cache, tail_cache=self._tail_cache,
            model=spec.model,
            reasoning=spec.payload.get("reasoning"),
        )
        status, data, text = await self._post(spec.model, body)
        if status >= 400:
            if status in _RETRIABLE_AS:
                raise ProviderError(PROVIDER, _RETRIABLE_AS[status], text[:500])
            if status < 500 and wire.is_content_filter_error(text):
                return AdapterResult(data=ProviderReply(
                    text="", finish_reason="content_filter", model=spec.model))
            raise ProviderError(PROVIDER, status, text[:500])
        try:
            reply = wire.parse_converse_response(
                data, json_mode=request.response_format == "json")
        except wire.InvalidProviderBody as exc:
            raise ProviderError(PROVIDER, 502, f"invalid response: {exc}") from None
        reply = reply.model_copy(update={"model": spec.model})
        usage = reply.usage
        return AdapterResult(
            data=reply,
            tokens_prompt=usage.input_tokens,
            tokens_completion=usage.output_tokens,
            tokens_total=usage.total_tokens,
            tokens_cached=usage.cached_input_tokens,
        )
