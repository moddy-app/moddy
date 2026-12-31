"""HTTP client of Manage's internal server (migration/CONTRAT.md §3).

One typed error per way a call can fail, so the service can tell "Manage does
not answer" (use the backup export) from "Manage does not know this server".

The backup: ``MANAGE_EXPORT_FALLBACK`` is a directory or a base URL holding
``<guild_id>.json`` files written by Manage's ``scripts/migration-export.js``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import aiohttp

logger = logging.getLogger("moddy.manage_client")

TIMEOUT = 20.0
#: An export carries images in base64 and every member of the server.
EXPORT_TIMEOUT = 90.0


class ManageError(Exception):
    """``code``: Manage's error code, or a local one."""

    def __init__(self, code: str, status: Optional[int] = None):
        super().__init__(code)
        self.code = code
        self.status = status


class ManageUnreachable(ManageError):
    """Not configured, no connection, timeout or 5xx."""


class ManageUnknownGuild(ManageError):
    """404 ``unknown_guild``: Manage is not there and keeps nothing."""


class ManageNotOpen(ManageUnknownGuild):
    """404 ``not_open``: Manage does not offer this server for now.

    Same outcome as an unknown server, but the answer can change at any time."""


class ManageRefused(ManageError):
    """Any other refusal (bad secret, bad request)."""


class ManageClient:
    def __init__(self, base_url: Optional[str] = None, secret: Optional[str] = None,
                 fallback: Optional[str] = None):
        self.base_url = (base_url if base_url is not None
                         else os.getenv("MANAGE_INTERNAL_URL") or "").rstrip("/")
        self.secret = secret if secret is not None else os.getenv("MANAGE_MIGRATION_SECRET") or ""
        self.fallback = (fallback if fallback is not None
                         else os.getenv("MANAGE_EXPORT_FALLBACK") or "").strip()
        self._session: Optional[aiohttp.ClientSession] = None

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _request(self, method: str, path: str, *, timeout: float = TIMEOUT,
                       raw: bool = False, **kwargs) -> Any:
        if not self.base_url or not self.secret:
            raise ManageUnreachable("not_configured")
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        try:
            async with self._session.request(
                    method, self.base_url + path,
                    headers={"Authorization": f"Bearer {self.secret}"},
                    timeout=aiohttp.ClientTimeout(total=timeout), **kwargs) as response:
                if response.status == 200 or response.status == 202:
                    return await (response.text() if raw else response.json(content_type=None))
                try:
                    code = str((await response.json(content_type=None)).get("error") or "")
                except (aiohttp.ClientError, ValueError, AttributeError):
                    code = ""
                if response.status >= 500:
                    raise ManageUnreachable(code or "server_error", response.status)
                if response.status == 404 and code == "unknown_guild":
                    raise ManageUnknownGuild(code, 404)
                if response.status == 404 and code == "not_open":
                    raise ManageNotOpen(code, 404)
                raise ManageRefused(code or f"http_{response.status}", response.status)
        except ManageError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            raise ManageUnreachable(type(exc).__name__) from exc

    async def lookup(self, guild_id: int, *, timeout: float = TIMEOUT) -> Dict[str, Any]:
        return await self._request("GET", f"/internal/lookup/{guild_id}", timeout=timeout)

    async def export(self, guild_id: int, modules: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        params = {"modules": ",".join(modules)} if modules else None
        return await self._request("GET", f"/internal/export/{guild_id}", params=params,
                                   timeout=EXPORT_TIMEOUT)

    async def list_transcripts(self, guild_id: int) -> List[Dict[str, Any]]:
        answer = await self._request("GET", f"/internal/transcripts/{guild_id}")
        return list(answer.get("transcripts") or [])

    async def get_transcript(self, guild_id: int, transcript_id: Any) -> str:
        return await self._request(
            "GET", f"/internal/transcripts/{guild_id}/{int(transcript_id)}", raw=True,
            timeout=EXPORT_TIMEOUT)

    async def push_status(self, guild_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._request("POST", f"/internal/migration-status/{guild_id}",
                                   json=payload)

    async def grant_tickets(self, guild_id: int, moddy_id: int,
                            channel_ids: Iterable[Any]) -> Dict[str, Any]:
        return await self._request(
            "POST", f"/internal/tickets/{guild_id}/grant", timeout=EXPORT_TIMEOUT,
            json={"moddyId": str(moddy_id), "channelIds": [str(c) for c in channel_ids]})

    async def grant_channels(self, guild_id: int, moddy_id: int,
                             channel_ids: Iterable[Any]) -> Dict[str, Any]:
        """Let Moddy write in the channels of the modules it takes over."""
        return await self._request(
            "POST", f"/internal/channels/{guild_id}/grant", timeout=TIMEOUT,
            json={"moddyId": str(moddy_id), "channelIds": [str(c) for c in channel_ids]})

    async def release_tickets(self, guild_id: int,
                              channel_ids: Iterable[Any]) -> Dict[str, Any]:
        return await self._request(
            "POST", f"/internal/tickets/{guild_id}/release", timeout=EXPORT_TIMEOUT,
            json={"channelIds": [str(c) for c in channel_ids]})

    # ------------------------------------------------------------------ #
    # Backup export
    # ------------------------------------------------------------------ #

    async def backup_export(self, guild_id: int) -> Optional[Dict[str, Any]]:
        """The last backup export of this server, or None. Never raises."""
        if not self.fallback:
            return None
        name = f"{int(guild_id)}.json"
        try:
            if self.fallback.startswith(("http://", "https://")):
                # No secret: this address is not Manage's internal server.
                async with aiohttp.ClientSession() as session, session.get(
                        f"{self.fallback.rstrip('/')}/{name}",
                        timeout=aiohttp.ClientTimeout(total=EXPORT_TIMEOUT)) as response:
                    if response.status != 200:
                        return None
                    export = await response.json(content_type=None)
            else:
                path = Path(self.fallback) / name
                export = await asyncio.to_thread(
                    lambda: json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            logger.warning("Backup export of %s unreadable: %s", guild_id, type(exc).__name__)
            return None
        if not isinstance(export, dict) or \
                str((export.get("guild") or {}).get("id")) != str(guild_id):
            return None
        return {**export, "origin": "backup"}
