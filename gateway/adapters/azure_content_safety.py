"""Azure AI Content Safety: Prompt Shields + text analysis (Shades P2-16, PLAN §8.9).

Prompt Shields detects **direct** attacks (in the member's message) and
**indirect** ones (instructions hidden in a document: a nickname, a quoted
message, a search result, a note). Raw aiohttp, key in a header.
Settings: ``AZURE_CONTENT_SAFETY_ENDPOINT`` (``https://<resource>.cognitiveservices.azure.com``,
a resource in an EU region) and ``AZURE_CONTENT_SAFETY_KEY``. Disabled when
either is missing.

Wire (Azure docs, API version ``2024-09-01``, checked 2026-12-11):
``POST {endpoint}/contentsafety/text:shieldPrompt`` body
``{"userPrompt": str, "documents": [str]}`` → ``{"userPromptAnalysis":
{"attackDetected": bool}, "documentsAnalysis": [{"attackDetected": bool}]}``;
``POST {endpoint}/contentsafety/text:analyze`` body ``{"text", "outputType":
"FourSeverityLevels"}`` → ``{"categoriesAnalysis": [{"category", "severity"}]}``
(severity 0 / 2 / 4 / 6). Header ``Ocp-Apim-Subscription-Key``.

Operation ``guard_check``: payload ``{"text", "kind"}``. ``user_input`` → the
text as ``userPrompt``; ``third_party`` / ``memory_write`` → as a document;
``output`` → text analysis (categories only, no attack check).
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

import aiohttp

from .base import AdapterResult, BaseAdapter
from ..errors import ConfigurationError, ProviderError, RateLimitError
from ..spec import CallSpec

logger = logging.getLogger("moddy.gateway.azure_content_safety")

PROVIDER = "azure_content_safety"
OPERATION = "guard_check"
API_VERSION = "2024-09-01"


class AzureContentSafetyAdapter(BaseAdapter):
    provider = PROVIDER

    def __init__(self, endpoint: Optional[str], key: Optional[str]):
        if not (endpoint and key):
            raise ConfigurationError("AZURE_CONTENT_SAFETY_ENDPOINT and _KEY are required")
        if not endpoint.startswith("https://"):
            raise ConfigurationError("AZURE_CONTENT_SAFETY_ENDPOINT must be https")
        self._endpoint = endpoint.rstrip("/")
        self._key = key
        self._session: Optional[aiohttp.ClientSession] = None

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(headers={
            "Ocp-Apim-Subscription-Key": self._key, "Content-Type": "application/json"},
            timeout=aiohttp.ClientTimeout(total=10))

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _post(self, path: str, body: dict) -> Any:
        url = f"{self._endpoint}/contentsafety/{path}?api-version={API_VERSION}"
        try:
            async with self._session.post(url, json=body) as resp:
                status, raw = resp.status, await resp.text()
        except aiohttp.ClientError as exc:
            raise ProviderError(PROVIDER, 503, f"connection error: {exc}") from exc
        if status == 429:
            raise RateLimitError(PROVIDER, None)
        if status >= 400:
            raise ProviderError(PROVIDER, status, raw[:300])
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            raise ProviderError(PROVIDER, 502, "unreadable response body") from None

    async def execute(self, spec: CallSpec) -> AdapterResult:
        if spec.operation != OPERATION:
            raise ConfigurationError(f"Unsupported {PROVIDER} operation: {spec.operation!r}")
        if self._session is None:
            raise ConfigurationError(f"{PROVIDER} adapter is not started")
        payload = spec.payload or {}
        text, kind = str(payload.get("text") or ""), payload.get("kind")
        start = time.monotonic()
        if kind == "output":
            result = parse_analyze(await self._post(
                "text:analyze", {"text": text[:10000], "outputType": "FourSeverityLevels"}))
        else:
            body = ({"userPrompt": text, "documents": []} if kind == "user_input"
                    else {"userPrompt": "", "documents": [text]})
            result = parse_shield(await self._post("text:shieldPrompt", body))
        result["latency_ms"] = int((time.monotonic() - start) * 1000)
        return AdapterResult(data=result)


def parse_shield(data: Any) -> dict:
    if not isinstance(data, dict):
        raise ProviderError(PROVIDER, 502, "invalid response shape")
    hits = [bool((data.get("userPromptAnalysis") or {}).get("attackDetected"))]
    docs = data.get("documentsAnalysis") or []
    if not isinstance(docs, list):
        raise ProviderError(PROVIDER, 502, "invalid response shape")
    hits += [bool((d or {}).get("attackDetected")) for d in docs if isinstance(d, dict)]
    return {"provider": PROVIDER, "attack_score": 1.0 if any(hits) else 0.0,
            "categories": {}, "sensitive": []}


def parse_analyze(data: Any) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("categoriesAnalysis", []), list):
        raise ProviderError(PROVIDER, 502, "invalid response shape")
    categories = {}
    for item in data.get("categoriesAnalysis") or []:
        name = str((item or {}).get("category") or "").lower()
        severity = float((item or {}).get("severity") or 0)
        if name and severity:
            name = {"selfharm": "self_harm"}.get(name, name)
            categories[name] = round(min(severity / 6.0, 1.0), 3)
    return {"provider": PROVIDER, "attack_score": None, "categories": categories,
            "sensitive": []}
