"""JokeAPI v2 (https://v2.jokeapi.dev): jokes in en, de, es, pt, fr, cs.

Checked on 2026-12-11 (official docs page): ``GET /joke/<Cat1,Cat2|Any>`` with
``lang=<iso639-1>``, ``blacklistFlags=nsfw,religious,political,racist,sexist,explicit``,
``safe-mode`` (no value), ``type=single|twopart``, ``amount=1..10``. Single
jokes carry ``joke``, two-part ones ``setup`` + ``delivery``; both carry
``id``, ``category``, ``flags``, ``safe``, ``lang``; several jokes come as
``{"jokes": [...], "amount"}``; "no matching joke" is ``error: true, code
106``. Rate limit: 120 requests a minute per client (HTTP 429 +
``Retry-After``); no key needed. MIT-licensed; the author does not guarantee
the quality of jokes outside English and German, and takes no responsibility
for the jokes served (especially "Dark"). Moddy's cap stays below
(``JOKEAPI_PER_MINUTE``, default 60).

Operation ``random``: payload ``{"lang", "categories": [..], "blacklist": [..],
"safe": bool, "amount": int}`` → ``{"jokes": [{"id", "category", "lang",
"setup", "delivery", "joke", "flags", "safe"}]}``.
"""

from __future__ import annotations

import logging
from typing import Optional

import aiohttp

from .base import AdapterResult, BaseAdapter
from ..errors import ConfigurationError, ProviderError, RateLimitError
from ..spec import CallSpec

logger = logging.getLogger("moddy.gateway.jokeapi")

BASE_URL = "https://v2.jokeapi.dev"
MODEL = "random"
LANGS = ("en", "de", "es", "pt", "fr", "cs")
CATEGORIES = ("Any", "Misc", "Programming", "Dark", "Pun", "Spooky", "Christmas")
FLAGS = ("nsfw", "religious", "political", "racist", "sexist", "explicit")


class JokeAPIAdapter(BaseAdapter):
    provider = "jokeapi"

    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def execute(self, spec: CallSpec) -> AdapterResult:
        if spec.operation != "random":
            raise ConfigurationError(f"Unsupported JokeAPI operation: {spec.operation!r}")
        url, params = request_of(spec.payload or {})
        async with self._session.get(url, params=params) as resp:
            if resp.status == 429:
                try:
                    retry = float(resp.headers.get("Retry-After", 0)) or None
                except (TypeError, ValueError):
                    retry = None
                raise RateLimitError("jokeapi", retry)
            data = await resp.json(content_type=None) if resp.status < 500 else None
            if resp.status >= 400 and not (isinstance(data, dict) and data.get("code") == 106):
                raise ProviderError("jokeapi", resp.status, str(data)[:300])
        return AdapterResult(data={"jokes": parse(data)})


def request_of(payload: dict) -> tuple:
    lang = payload.get("lang") or "en"
    if lang not in LANGS:
        raise ConfigurationError(f"JokeAPI has no language {lang!r}")
    cats = [c for c in payload.get("categories") or () if c in CATEGORIES] or ["Any"]
    params = {"lang": lang, "amount": str(max(1, min(10, int(payload.get("amount") or 1))))}
    flags = [f for f in payload.get("blacklist") or () if f in FLAGS]
    if flags:
        params["blacklistFlags"] = ",".join(flags)
    if payload.get("safe"):
        params["safe-mode"] = ""
    return f"{BASE_URL}/joke/{','.join(cats)}", params


def parse(data) -> list:
    if not isinstance(data, dict) or data.get("error"):
        return []
    items = data.get("jokes") if isinstance(data.get("jokes"), list) else [data]
    out = []
    for item in items:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        out.append({"id": item.get("id"), "category": item.get("category") or "Misc",
                    "lang": item.get("lang") or "", "joke": str(item.get("joke") or ""),
                    "setup": str(item.get("setup") or ""),
                    "delivery": str(item.get("delivery") or ""),
                    "flags": dict(item.get("flags") or {}), "safe": bool(item.get("safe"))})
    return out
