"""OpenAI-compatible Chat Completions for the neutral LLM layer.

Two pieces:

- ``OpenAICompatLLMOps``: the ``llm_complete`` / ``llm_moderate`` operations,
  written once against the Chat Completions wire format. The existing
  ``OpenAIAdapter`` mixes it in, so OpenAI calls keep the ``openai`` provider
  name — and with it the OpenAI account's rate-limit rules and circuit breaker.
- ``OpenAICompatAdapter``: the same operations against any other compatible
  endpoint (OpenRouter, vLLM, Ollama, Mistral's compatible API, …), registered
  under its own provider name with its own base URL and key.

No provider SDK: the shared ``aiohttp`` session only. Errors are mapped to the
gateway's typed errors so retries and the circuit breaker behave like every
other provider (``gateway/resilience.py``):

- 429 → ``RateLimitError`` (retried after ``Retry-After``)
- 5xx, connection error, unreadable 2xx body → ``ProviderError`` 5xx (retried)
- 4xx content refusal → a reply with ``finish_reason="content_filter"``
  (a refusal is an answer, not an outage: it must not trip the breaker)
- other 4xx → ``ProviderError`` 4xx (not retried)
- timeout → ``asyncio.TimeoutError`` raised by ``wait_for`` → ``GatewayTimeoutError``
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

import aiohttp

from .base import AdapterResult, BaseAdapter
from ..errors import ConfigurationError, ProviderError, RateLimitError
from ..llm import openai_wire as wire
from ..llm.types import LLMRequest
from ..spec import CallSpec

logger = logging.getLogger("moddy.gateway.openai_compat")

OP_COMPLETE = "llm_complete"
OP_MODERATE = "llm_moderate"
#: Validation of a server's own key (Shades P2-18): ``GET models``, free.
OP_KEY_CHECK = "llm_key_check"
LLM_OPERATIONS = (OP_COMPLETE, OP_MODERATE, OP_KEY_CHECK)


class OpenAICompatLLMOps:
    """Mixin: needs ``self._session``, ``self._llm_base_url`` and ``self.provider``."""

    _session: Optional[aiohttp.ClientSession]
    _llm_base_url: str
    # OpenAI-only extras (prompt_cache_key); off for unknown compatible servers.
    _send_prompt_cache_key: bool = False

    def _adapt_llm_body(self, model: str, body: dict) -> dict:
        """Provider-specific knob translation. Identity for generic servers."""
        return body

    async def _post_json(self, path: str, body: dict,
                         secret: Optional[str] = None) -> tuple[int, Any, str]:
        """POST and return (status, parsed JSON or None, raw text). Raises typed errors.

        ``secret`` (a server's own key, P2-18) replaces the account header for
        this request only; every text that can leave here is then redacted.
        """
        if self._session is None:
            raise ConfigurationError(f"{self.provider} adapter is not started")
        url = f"{self._llm_base_url.rstrip('/')}/{path.lstrip('/')}"
        kwargs: dict = {"json": body}
        if secret:
            kwargs["headers"] = {"Authorization": f"Bearer {secret}"}
        try:
            async with self._session.post(url, **kwargs) as resp:
                text = await resp.text()
                status = resp.status
                if secret:
                    from ..llm.keys import redact
                    text = redact(text, secret)
                    if status == 429 and "insufficient_quota" in text:
                        # Credit exhausted on the server's account: not a rate limit.
                        raise ProviderError(self.provider, 402, "insufficient_quota")
                if status == 429:
                    retry_after: Optional[float] = None
                    try:
                        retry_after = float(resp.headers.get("Retry-After", 0)) or None
                    except (TypeError, ValueError):
                        pass
                    logger.warning("%s 429 on %s", self.provider, path)
                    raise RateLimitError(self.provider, retry_after)
        except aiohttp.ClientError as exc:
            detail = str(exc)
            if secret:
                from ..llm.keys import redact
                detail = redact(detail, secret)
            raise ProviderError(self.provider, 503, f"connection error: {detail}") from None
        parsed: Any = None
        if 200 <= status < 300:
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                raise ProviderError(self.provider, 502, "unreadable response body") from None
        return status, parsed, text

    async def _llm_complete(self, spec: CallSpec) -> AdapterResult:
        if not spec.model:
            raise ConfigurationError("llm_complete needs a model (from the catalogue)")
        request = LLMRequest.model_validate(spec.payload["request"])
        body = wire.build_chat_body(
            request,
            model=spec.model,
            max_output_tokens=spec.payload.get("max_output_tokens"),
            send_prompt_cache_key=self._send_prompt_cache_key,
        )
        body = self._adapt_llm_body(spec.model, body)

        status, data, text = await self._post_json("chat/completions", body, spec.secret)
        if status >= 400:
            if status < 500 and wire.is_content_filter_error(text):
                reply = wire.content_filtered_reply(spec.model)
                return AdapterResult(data=reply)
            raise ProviderError(self.provider, status, text[:500])
        try:
            reply = wire.parse_chat_response(data)
        except wire.InvalidProviderBody as exc:
            raise ProviderError(self.provider, 502, f"invalid response: {exc}") from None
        if not reply.model:
            reply = reply.model_copy(update={"model": spec.model})
        usage = reply.usage
        return AdapterResult(
            data=reply,
            tokens_prompt=usage.input_tokens,
            tokens_completion=usage.output_tokens,
            tokens_total=usage.total_tokens,
            tokens_cached=usage.cached_input_tokens,
        )

    async def _llm_moderate(self, spec: CallSpec) -> AdapterResult:
        if not spec.model:
            raise ConfigurationError("llm_moderate needs a model (from the catalogue)")
        body = wire.build_moderation_body(spec.payload.get("text", ""), model=spec.model)
        status, data, text = await self._post_json("moderations", body)
        if status >= 400:
            raise ProviderError(self.provider, status, text[:500])
        try:
            verdict = wire.parse_moderation_response(data, provider=self.provider,
                                                     model=spec.model)
        except wire.InvalidProviderBody as exc:
            raise ProviderError(self.provider, 502, f"invalid response: {exc}") from None
        return AdapterResult(data=verdict)

    async def _llm_key_check(self, spec: CallSpec) -> AdapterResult:
        """``GET models`` with a server's key: 2xx = the key is accepted (P2-18)."""
        if self._session is None:
            raise ConfigurationError(f"{self.provider} adapter is not started")
        if not spec.secret:
            raise ConfigurationError("llm_key_check needs the key to check")
        from ..llm.keys import redact

        url = f"{self._llm_base_url.rstrip('/')}/models"
        try:
            async with self._session.get(
                    url, headers={"Authorization": f"Bearer {spec.secret}"}) as resp:
                status = resp.status
                text = redact(await resp.text(), spec.secret)
        except aiohttp.ClientError:
            raise ProviderError(self.provider, 503, "connection error") from None
        if status == 429 and "insufficient_quota" in text:
            raise ProviderError(self.provider, 402, "insufficient_quota")
        if status == 429:
            raise RateLimitError(self.provider)
        if status >= 400:
            raise ProviderError(self.provider, status, text[:300])
        return AdapterResult(data={"ok": True})

    async def _execute_llm(self, spec: CallSpec) -> AdapterResult:
        if spec.operation == OP_COMPLETE:
            return await self._llm_complete(spec)
        if spec.operation == OP_KEY_CHECK:
            return await self._llm_key_check(spec)
        return await self._llm_moderate(spec)


class OpenAICompatAdapter(OpenAICompatLLMOps, BaseAdapter):
    """Any OpenAI-compatible endpoint under its own provider name."""

    def __init__(self, name: str, api_key: Optional[str], base_url: str):
        if not name or not base_url:
            raise ConfigurationError("OpenAICompatAdapter needs a name and a base URL")
        self._name = name
        self._api_key = api_key
        self._llm_base_url = base_url
        self._session: Optional[aiohttp.ClientSession] = None

    @property
    def provider(self) -> str:
        return self._name

    async def start(self) -> None:
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        self._session = aiohttp.ClientSession(headers=headers)
        logger.info("OpenAI-compatible adapter %r ready", self._name)

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def execute(self, spec: CallSpec) -> AdapterResult:
        if spec.operation in LLM_OPERATIONS:
            return await self._execute_llm(spec)
        raise ConfigurationError(f"Unsupported {self._name} operation: {spec.operation!r}")
