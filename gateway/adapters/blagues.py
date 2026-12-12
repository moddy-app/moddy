"""Blagues API (https://www.blagues-api.fr, the DraftBot team): French jokes.

Checked on 2026-12-11 (site home page): ``GET /api/random`` (optional
``disallow=<type>``, repeated), ``GET /api/type/<type>/random``,
``GET /api/id/<id>``; header ``Authorization: Bearer <token>`` (a token tied
to a Discord account, from the site's profile page); response
``{"id", "type", "joke", "answer"}``; types ``global, dev, dark, limit,
beauf, blondes``. No rate limit is published: the gateway caps it
prudently (``BLAGUES_PER_MINUTE`` / ``BLAGUES_PER_DAY``). The API is free and
open source; no formal terms are published.

Operation ``random``: payload ``{"type": str | None, "disallow": [str]}`` →
``{"jokes": [{"id", "type", "joke", "answer"}]}`` (404 = none).
"""

from __future__ import annotations

import logging
from typing import Optional

import aiohttp

from .base import AdapterResult, BaseAdapter
from ..errors import ConfigurationError, ProviderError, RateLimitError
from ..spec import CallSpec

logger = logging.getLogger("moddy.gateway.blagues")

BASE_URL = "https://www.blagues-api.fr/api"
MODEL = "random"
TYPES = ("global", "dev", "dark", "limit", "beauf", "blondes")


class BlaguesAdapter(BaseAdapter):
    provider = "blagues"

    def __init__(self, token: Optional[str]):
        if not token:
            raise ConfigurationError("BLAGUES_API_TOKEN is required for BlaguesAdapter")
        self._token = token
        self._session: Optional[aiohttp.ClientSession] = None

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {self._token}"},
            timeout=aiohttp.ClientTimeout(total=10))

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def execute(self, spec: CallSpec) -> AdapterResult:
        if spec.operation != "random":
            raise ConfigurationError(f"Unsupported Blagues API operation: {spec.operation!r}")
        payload = spec.payload or {}
        joke_type = payload.get("type")
        if joke_type and joke_type not in TYPES:
            raise ConfigurationError(f"Unknown Blagues API type: {joke_type!r}")
        if joke_type:
            url, params = f"{BASE_URL}/type/{joke_type}/random", None
        else:
            url = f"{BASE_URL}/random"
            params = [("disallow", t) for t in payload.get("disallow") or () if t in TYPES]
        async with self._session.get(url, params=params) as resp:
            if resp.status == 404:
                return AdapterResult(data={"jokes": []})
            await _raise_for_status(resp)
            data = await resp.json(content_type=None)
        return AdapterResult(data={"jokes": [parse(data)] if isinstance(data, dict)
                                   and data.get("joke") else []})


def parse(data: dict) -> dict:
    return {"id": data.get("id"), "type": data.get("type") or "global",
            "joke": str(data.get("joke") or ""), "answer": str(data.get("answer") or "")}


async def _raise_for_status(resp) -> None:
    if resp.status == 429:
        try:
            retry = float(resp.headers.get("Retry-After", 0)) or None
        except (TypeError, ValueError):
            retry = None
        raise RateLimitError("blagues", retry)
    if resp.status >= 400:
        body = ""
        try:
            body = await resp.text()
        except Exception:  # noqa: BLE001
            pass
        raise ProviderError("blagues", resp.status, body[:300])
