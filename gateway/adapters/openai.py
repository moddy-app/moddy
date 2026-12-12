from __future__ import annotations
import base64
import json
import logging
from typing import Optional

import aiohttp

from .base import BaseAdapter, AdapterResult
from .openai_compat import LLM_OPERATIONS, OpenAICompatLLMOps
from ..spec import CallSpec
from ..errors import ConfigurationError, ProviderError, RateLimitError

logger = logging.getLogger("moddy.gateway.openai")

_BASE_URL = "https://api.openai.com/v1"

# Default chat / vision model. gpt-4.1-nano was shut down on 2026-10-23;
# OpenAI names gpt-5.6-luna as its replacement.
DEFAULT_CHAT_MODEL = "gpt-5.6-luna"


def _is_reasoning_model(model: str) -> bool:
    """GPT-5+ and o-series models: reasoning models with a stricter Chat API."""
    return model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))


def _adapt_params(model: str, body: dict) -> dict:
    """Translate the classic Chat Completions knobs for reasoning models.

    Callers keep passing ``temperature`` / ``max_tokens`` whatever the model:
    reasoning models reject ``max_tokens`` (it is ``max_completion_tokens``)
    and any non-default ``temperature``. Reasoning is turned off by default so
    the output budget is not eaten by hidden reasoning tokens and latency stays
    what the old non-reasoning models gave — the callers here classify, fix
    or extract text, none of them needs reasoning.
    """
    if not _is_reasoning_model(model):
        return body
    if "max_tokens" in body:
        body["max_completion_tokens"] = body.pop("max_tokens")
    body.pop("temperature", None)
    body.setdefault("reasoning_effort", "none")
    return body


class OpenAIAdapter(OpenAICompatLLMOps, BaseAdapter):
    provider = "openai"
    # Neutral LLM layer (gateway/llm/): same session, same provider name, so
    # the OpenAI account's rate-limit rules and circuit breaker apply.
    _llm_base_url = _BASE_URL
    _send_prompt_cache_key = True

    def _adapt_llm_body(self, model: str, body: dict) -> dict:
        return _adapt_params(model, body)

    def __init__(self, api_key: Optional[str]):
        if not api_key:
            raise ConfigurationError("OPENAI_API_KEY is required for OpenAIAdapter")
        self._api_key = api_key
        self._session: Optional[aiohttp.ClientSession] = None

    async def start(self) -> None:
        # No session-wide Content-Type: ``json=`` sets application/json on its
        # own, and the provenance endpoint is multipart (aiohttp must be free
        # to set the boundary — a session header would override it).
        self._session = aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {self._api_key}"}
        )
        logger.info("OpenAI adapter ready")

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def execute(self, spec: CallSpec) -> AdapterResult:
        if spec.operation == "embed":
            return await self._embed(spec)
        if spec.operation == "chat":
            return await self._chat(spec)
        if spec.operation == "vision":
            return await self._vision(spec)
        if spec.operation == "content_provenance":
            return await self._content_provenance(spec)
        if spec.operation in LLM_OPERATIONS:
            return await self._execute_llm(spec)
        raise ConfigurationError(f"Unsupported OpenAI operation: {spec.operation!r}")

    async def _embed(self, spec: CallSpec) -> AdapterResult:
        model = spec.model or "text-embedding-3-small"
        texts = spec.payload.get("texts", [])
        body = {"model": model, "input": texts}

        async with self._session.post(f"{_BASE_URL}/embeddings", json=body) as resp:
            await self._raise_for_status(resp)
            data = await resp.json()

        # Preserve order
        embeddings = [
            item["embedding"]
            for item in sorted(data["data"], key=lambda x: x["index"])
        ]
        usage = data.get("usage", {})
        return AdapterResult(
            data=embeddings,
            tokens_prompt=usage.get("prompt_tokens", 0),
            tokens_total=usage.get("total_tokens", 0),
        )

    async def _chat(self, spec: CallSpec) -> AdapterResult:
        model = spec.model or DEFAULT_CHAT_MODEL
        payload = dict(spec.payload)
        json_mode = payload.pop("json_mode", False)
        messages = payload.pop("messages", [])

        body: dict = _adapt_params(model, {"model": model, "messages": messages, **payload})
        if json_mode:
            body["response_format"] = {"type": "json_object"}

        async with self._session.post(f"{_BASE_URL}/chat/completions", json=body) as resp:
            await self._raise_for_status(resp)
            data = await resp.json()

        content: str = data["choices"][0]["message"]["content"] or ""
        usage = data.get("usage", {})

        parsed: str | dict = content
        if json_mode:
            try:
                parsed = json.loads(content)
            except json.JSONDecodeError:
                pass

        return AdapterResult(
            data=parsed,
            tokens_prompt=usage.get("prompt_tokens", 0),
            tokens_completion=usage.get("completion_tokens", 0),
            tokens_total=usage.get("total_tokens", 0),
        )

    async def _vision(self, spec: CallSpec) -> AdapterResult:
        """Chat completion over ONE image (OCR, image understanding).

        The image travels on ``CallSpec.binary`` and is turned into a data URL
        only here, at send time: ``CallSpec.payload`` is what the staff webhook
        logger renders, and megabytes of base64 have no business being there.
        """
        if not spec.binary:
            raise ConfigurationError("vision requires image bytes on CallSpec.binary")
        model = spec.model or DEFAULT_CHAT_MODEL
        payload = dict(spec.payload or {})
        mime = payload.pop("mime", None) or "image/png"
        detail = payload.pop("detail", None) or "high"
        system = payload.pop("system", "")
        prompt = payload.pop("prompt", "")
        json_mode = payload.pop("json_mode", False)
        payload.pop("size_bytes", None)

        data_url = f"data:{mime};base64," + base64.b64encode(spec.binary).decode("ascii")
        user_parts: list = []
        if prompt:
            user_parts.append({"type": "text", "text": prompt})
        user_parts.append({"type": "image_url", "image_url": {"url": data_url, "detail": detail}})
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user_parts})

        body: dict = _adapt_params(model, {"model": model, "messages": messages, **payload})
        if json_mode:
            body["response_format"] = {"type": "json_object"}

        async with self._session.post(f"{_BASE_URL}/chat/completions", json=body) as resp:
            await self._raise_for_status(resp)
            data = await resp.json()

        content: str = data["choices"][0]["message"]["content"] or ""
        usage = data.get("usage", {})
        parsed: str | dict = content
        if json_mode:
            try:
                parsed = json.loads(content)
            except json.JSONDecodeError:
                pass
        return AdapterResult(
            data=parsed,
            tokens_prompt=usage.get("prompt_tokens", 0),
            tokens_completion=usage.get("completion_tokens", 0),
            tokens_total=usage.get("total_tokens", 0),
        )

    async def _content_provenance(self, spec: CallSpec) -> AdapterResult:
        """``POST /v1/content_provenance_checks`` — OpenAI's C2PA + SynthID check.

        One file per request, multipart field ``file`` with its media type on
        the part itself; the answer is synchronous. A 400 means *this file* was
        refused (malformed, unsupported, blocked): it is returned as data
        (``{"rejected": True}``) instead of raised, so a few odd images can
        never trip the circuit breaker for everyone. 404 (organization without
        access) and 5xx stay errors.
        """
        if not spec.binary:
            raise ConfigurationError("content_provenance requires image bytes on CallSpec.binary")
        payload = spec.payload or {}
        form = aiohttp.FormData()
        form.add_field(
            "file",
            spec.binary,
            filename=payload.get("filename") or "image",
            content_type=payload.get("mime") or "application/octet-stream",
        )
        async with self._session.post(
            f"{_BASE_URL}/content_provenance_checks", data=form
        ) as resp:
            if resp.status == 400:
                try:
                    body = await resp.text()
                except Exception:
                    body = ""
                logger.debug("OpenAI provenance check refused the file: %s", body[:300])
                return AdapterResult(data={"rejected": True, "results": []})
            await self._raise_for_status(resp)
            self._note_provenance_limits(resp)
            data = await resp.json()
        return AdapterResult(data=data if isinstance(data, dict) else {})

    def _note_provenance_limits(self, resp: aiohttp.ClientResponse) -> None:
        """Log the account's real provenance-check limit when OpenAI reports it.

        OpenAI publishes no number for this endpoint ("strict" limits); the
        ``x-ratelimit-*`` headers are the only source. Logged at INFO the first
        time and whenever the limit changes, so the OPENAI_PROVENANCE_* env vars
        can be set from it.
        """
        limit = resp.headers.get("x-ratelimit-limit-requests")
        if not limit or limit == getattr(self, "_provenance_limit_seen", None):
            return
        self._provenance_limit_seen = limit
        logger.info(
            "OpenAI provenance check limit: %s requests (remaining %s, reset %s)",
            limit, resp.headers.get("x-ratelimit-remaining-requests"),
            resp.headers.get("x-ratelimit-reset-requests"),
        )

    async def _raise_for_status(self, resp: aiohttp.ClientResponse) -> None:
        if resp.status == 429:
            retry_after: Optional[float] = None
            try:
                retry_after = float(resp.headers.get("Retry-After", 0)) or None
            except (ValueError, TypeError):
                pass
            try:
                body = await resp.text()
            except Exception:
                body = ""
            logger.warning("OpenAI 429 on %s: %s", resp.url, body[:500])
            raise RateLimitError("openai", retry_after)
        if resp.status >= 400:
            try:
                body = await resp.text()
            except Exception:
                body = ""
            raise ProviderError("openai", resp.status, body[:500])
