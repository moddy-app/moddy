"""``aiohttp`` without a network: Discord is the fake one, the rest is unreachable."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Optional
from urllib.parse import unquote

import aiohttp
from multidict import CIMultiDict
from yarl import URL

from .server import _PNG, Discord


class Offline(aiohttp.ClientConnectionError):
    """An outside service during a wash: always down, and never the bot's fault."""


class Response:
    """The part of ``aiohttp.ClientResponse`` people use."""

    def __init__(self, status: int, body: bytes, kind: str, *, planned: bool = False, url="") -> None:
        self.status, self._body, self.planned, self.url = status, body, planned, url
        self.reason = {200: "OK", 204: "No Content", 400: "Bad Request", 403: "Forbidden",
                       404: "Not Found", 429: "Too Many Requests"}.get(status, "Error")
        self.headers = CIMultiDict({"content-type": kind, "Via": "fake"})
        self.content_type, self.ok, self.content_length = kind, status < 400, len(body)
        self.history = ()
        self.content = self

    async def read(self) -> bytes:
        return self._body

    async def text(self, encoding: Optional[str] = None, errors: str = "strict") -> str:
        return self._body.decode(encoding or "utf-8", errors)

    async def json(self, **_: Any) -> Any:
        return json.loads(self._body)

    async def iter_chunked(self, size: int):
        for start in range(0, len(self._body), size):
            yield self._body[start:start + size]

    def raise_for_status(self) -> None:
        if not self.ok:
            raise Offline(f"{self.status} {self.reason}")

    def release(self) -> None:
        pass

    close = release

    async def wait_for_close(self) -> None:
        pass

    async def __aenter__(self) -> "Response":
        return self

    async def __aexit__(self, *_: Any) -> None:
        pass


#: The Discord every session of this process talks to. One at a time.
_current: Optional[Discord] = None
#: Seconds one request takes.
delay = 0.08
_original = aiohttp.ClientSession._request


def connect(discord: Optional[Discord]) -> None:
    global _current
    _current = discord
    aiohttp.ClientSession._request = _request if discord else _original


def _payload(data: Any):
    if isinstance(data, aiohttp.FormData):
        body, files = {}, {}
        for options, _headers, value in data._fields:
            if options.get("name") == "payload_json":
                body = json.loads(value)
            elif options.get("filename"):
                content = value if isinstance(value, bytes) else value.read()
                files[options["filename"]] = content
            else:
                body[options["name"]] = value
        return body, files
    if isinstance(data, (str, bytes)):
        return json.loads(data), {}
    return data, {}


async def _request(self, method, address, *, params=None, data=None, json=None, headers=None, **_):
    url = URL(str(address))
    query = {**dict(url.query), **{k: str(v) for k, v in dict(params or {}).items()}}
    if (url.host or "").endswith(("discordapp.com", "discordapp.net")):
        await asyncio.sleep(delay)
        return Response(200, _PNG, "image/png", url=url)
    api = re.fullmatch(r"/api(?:/v\d+)?(/.*)", url.path)
    if url.host != "discord.com" or not api:
        await asyncio.sleep(delay)
        raise Offline(f"no Internet during a wash: {method} {url.host}")
    await asyncio.sleep(delay)
    body, files = _payload(json if json is not None else data)
    reason = (headers or {}).get("X-Audit-Log-Reason")
    reply = await _current.answer(method, unquote(api.group(1)), query, body, files,
                                  unquote(reason) if reason else None)
    content = b"" if reply.status == 204 else _dump(reply.data)
    return Response(reply.status, content, "application/json" if content else "", planned=reply.planned, url=url)


def _dump(data: Any) -> bytes:
    return json.dumps(data).encode()
