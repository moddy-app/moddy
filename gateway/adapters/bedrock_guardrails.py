"""Amazon Bedrock Guardrails, ``ApplyGuardrail`` (Shades P2-16, PLAN §8.9).

Evaluates a text against a guardrail **without calling any model**:
prompt attacks, content filters, sensitive data. Raw aiohttp (no AWS SDK),
the Bedrock API key as a bearer token (``BEDROCK_API_KEY``, the same key as
the LLM adapter — to be checked by the team that the key's policy allows
``bedrock:ApplyGuardrail``), and its own guardrail settings:
``BEDROCK_GUARDRAIL_ID``, ``BEDROCK_GUARDRAIL_VERSION`` (default ``DRAFT``
is refused: a numbered version only), ``BEDROCK_GUARDRAIL_REGION`` (default
``eu-west-1``: member messages stay in the EU). Disabled when any is missing.

Wire (AWS docs, "ApplyGuardrail", checked 2026-12-11):
``POST https://bedrock-runtime.<region>.amazonaws.com/guardrail/<id>/version/<v>/apply``
body ``{"source": "INPUT"|"OUTPUT", "content": [{"text": {"text": ...}}],
"outputScope": "FULL"}`` → ``{"action", "assessments": [{"contentPolicy":
{"filters": [{"type", "confidence", "action"}]}, "sensitiveInformationPolicy":
{"piiEntities": [{"type", "match", "action"}], "regexes": [...]}}], ...}``.

Operation ``guard_check``: payload ``{"text", "kind"}`` →
:class:`gateway.guard.types.DetectorResult` (as a dict).
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional
from urllib.parse import quote

import aiohttp

from .base import AdapterResult, BaseAdapter
from ..errors import ConfigurationError, ProviderError, RateLimitError
from ..spec import CallSpec

logger = logging.getLogger("moddy.gateway.bedrock_guardrails")

PROVIDER = "bedrock_guardrails"
OPERATION = "guard_check"
CONFIDENCE = {"NONE": 0.0, "LOW": 0.33, "MEDIUM": 0.66, "HIGH": 1.0}
_CATEGORY = {"SEXUAL": "sexual", "VIOLENCE": "violence", "HATE": "hate",
             "INSULTS": "insults", "MISCONDUCT": "misconduct"}


class BedrockGuardrailsAdapter(BaseAdapter):
    provider = PROVIDER

    def __init__(self, api_key: Optional[str], guardrail_id: Optional[str],
                 version: Optional[str], region: str = "eu-west-1"):
        if not (api_key and guardrail_id and version):
            raise ConfigurationError("BEDROCK_API_KEY, BEDROCK_GUARDRAIL_ID and "
                                     "BEDROCK_GUARDRAIL_VERSION are required")
        if str(version).upper() == "DRAFT":
            raise ConfigurationError("BEDROCK_GUARDRAIL_VERSION must be a numbered version")
        self._key = api_key
        self._url = (f"https://bedrock-runtime.{region}.amazonaws.com/guardrail/"
                     f"{quote(guardrail_id, safe='')}/version/{quote(str(version), safe='')}"
                     "/apply")
        self._session: Optional[aiohttp.ClientSession] = None

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(headers={
            "Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
            "Accept": "application/json"}, timeout=aiohttp.ClientTimeout(total=10))

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def execute(self, spec: CallSpec) -> AdapterResult:
        if spec.operation != OPERATION:
            raise ConfigurationError(f"Unsupported {PROVIDER} operation: {spec.operation!r}")
        if self._session is None:
            raise ConfigurationError(f"{PROVIDER} adapter is not started")
        text = str((spec.payload or {}).get("text") or "")
        source = "OUTPUT" if (spec.payload or {}).get("kind") == "output" else "INPUT"
        body = {"source": source, "content": [{"text": {"text": text}}], "outputScope": "FULL"}
        start = time.monotonic()
        try:
            async with self._session.post(self._url, json=body) as resp:
                status, raw = resp.status, await resp.text()
        except aiohttp.ClientError as exc:
            raise ProviderError(PROVIDER, 503, f"connection error: {exc}") from exc
        if status == 429:
            raise RateLimitError(PROVIDER, None)
        if status >= 400:
            raise ProviderError(PROVIDER, status, raw[:300])
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            raise ProviderError(PROVIDER, 502, "unreadable response body") from None
        result = parse(data, text)
        result["latency_ms"] = int((time.monotonic() - start) * 1000)
        return AdapterResult(data=result)


def parse(data: Any, text: str) -> dict:
    """ApplyGuardrail response → DetectorResult dict. Strict about the shape."""
    if not isinstance(data, dict) or not isinstance(data.get("assessments", []), list):
        raise ProviderError(PROVIDER, 502, "invalid response shape")
    attack: float = 0.0
    categories: dict = {}
    sensitive: list = []
    for assessment in data.get("assessments") or []:
        if not isinstance(assessment, dict):
            continue
        for item in (assessment.get("contentPolicy") or {}).get("filters") or []:
            score = CONFIDENCE.get(str(item.get("confidence", "NONE")).upper(), 0.0)
            kind = str(item.get("type", "")).upper()
            if kind == "PROMPT_ATTACK":
                attack = max(attack, score)
            elif kind in _CATEGORY and score:
                categories[_CATEGORY[kind]] = max(categories.get(_CATEGORY[kind], 0.0), score)
        info = assessment.get("sensitiveInformationPolicy") or {}
        for item in (info.get("piiEntities") or []) + (info.get("regexes") or []):
            match = str(item.get("match") or "")
            start = text.find(match) if match else -1
            sensitive.append({"type": str(item.get("type") or item.get("name") or "custom"),
                              "start": start, "end": start + len(match) if start >= 0 else -1})
    return {"provider": PROVIDER, "attack_score": attack, "categories": categories,
            "sensitive": sensitive[:20]}
