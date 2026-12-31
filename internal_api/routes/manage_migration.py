"""
Transfer from Manage — routes of migration/CONTRAT.md §6.

Their own secret (``MANAGE_MIGRATION_SECRET``), not ``INTERNAL_API_SECRET``:
Manage may ask for a transfer and nothing else. With the feature off or no
secret, the routes answer 404 as if they did not exist.

Errors: ``{"ok": false, "error": "<code>"}``.
"""

from __future__ import annotations

import hmac
import logging
import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("moddy.internal_api.manage_migration")

router = APIRouter(prefix="/manage-migration", tags=["manage-migration"])

MAX_GUILD_IDS = 200
MAX_NOTE = 600


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "error": code})


def _snowflake(value: Any) -> Optional[int]:
    text = str(value)
    if not (text.isascii() and text.isdigit() and len(text) <= 20):
        return None
    number = int(text)
    return number if 0 < number < 1 << 63 else None


def _open(request: Request):
    """``(bot, service)``, or the response refusing the call."""
    from ..server import get_bot

    bot = get_bot()
    service = getattr(bot, "manage_migration", None)
    secret = os.getenv("MANAGE_MIGRATION_SECRET")
    if service is None or not service.enabled or not secret:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(value.encode(), secret.encode()):
        return _error(401, "unauthorized")
    if not bot.is_ready() or getattr(bot, "db", None) is None:
        return _error(503, "unavailable")
    return bot, service


async def _body(request: Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def _call(coro):
    """A service call as a response; an expected refusal keeps its code."""
    from services.manage_migration_service import MigrationError

    try:
        return await coro
    except MigrationError as exc:
        return _error(exc.status, exc.code)
    except Exception as exc:  # noqa: BLE001 - explicit failure, never a bare 500
        logger.error("manage-migration request failed", exc_info=exc)
        return _error(503, "unavailable")


@router.post("/lookup")
async def bulk_lookup(request: Request):
    opened = _open(request)
    if isinstance(opened, JSONResponse):
        return opened
    bot, service = opened
    raw = (await _body(request)).get("guildIds")
    if not isinstance(raw, list) or len(raw) > MAX_GUILD_IDS:
        return _error(400, "invalid_guild_ids")
    ids = [_snowflake(value) for value in raw]
    if any(value is None for value in ids):
        return _error(400, "invalid_guild_ids")

    async def run():
        from services.manage_migration_service import public
        rows = await service.repo.latest_many(ids)
        return {"ok": True, "guilds": {
            str(i): {"present": bot.get_guild(i) is not None, "transfer": public(rows.get(i))}
            for i in ids}}

    return await _call(run())


@router.get("/{guild_id}")
async def get_transfer(guild_id: str, request: Request):
    opened = _open(request)
    if isinstance(opened, JSONResponse):
        return opened
    bot, service = opened
    gid = _snowflake(guild_id)
    if gid is None:
        return _error(400, "invalid_guild_id")

    async def run():
        from services.manage_migration_service import public
        row = await service.get(gid)
        return {"ok": True, "present": bot.get_guild(gid) is not None, "transfer": public(row),
                "details": _details(row)}

    return await _call(run())


def _details(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What did not move, module by module, in the words of /config.

    In French: only read by Manage's team."""
    from modules.configs.manage_migration_config import detail_line

    modules = ((row or {}).get("report") or {}).get("modules") or {}
    return {key: [detail_line(entry, "fr") for entry in detail["missing"]]
            for key, detail in modules.items() if (detail or {}).get("missing")}


@router.get("/{guild_id}/lookup")
async def get_lookup(guild_id: str, request: Request):
    opened = _open(request)
    if isinstance(opened, JSONResponse):
        return opened
    bot, service = opened
    gid = _snowflake(guild_id)
    if gid is None:
        return _error(400, "invalid_guild_id")

    async def run():
        from services.manage_migration_service import configured_keys, public
        row = await service.get(gid)
        lookup = await service.lookup(gid)
        if lookup is not None:
            configured = configured_keys(lookup)
        else:
            configured = ((await service.presence(gid)) or {}).get("configured") or []
        return {"ok": True, "guildId": str(gid), "present": bot.get_guild(gid) is not None,
                "configuredModules": configured, "transfer": public(row)}

    return await _call(run())


async def _action(guild_id: str, request: Request, action: str):
    opened = _open(request)
    if isinstance(opened, JSONResponse):
        return opened
    bot, service = opened
    gid = _snowflake(guild_id)
    if gid is None:
        return _error(400, "invalid_guild_id")
    body = await _body(request)
    actor_id = _snowflake(body.get("actorId"))
    if actor_id is None:
        return _error(403, "forbidden")
    modules = body.get("modules")
    if modules is not None and not (isinstance(modules, list)
                                    and all(isinstance(m, str) for m in modules)):
        return _error(400, "invalid_modules")
    # Manage's team acting from its console: Manage checked its own staff level.
    staff = body.get("staff") is True
    # Words the team adds to the message sent to whoever added Moddy.
    note = body.get("note")
    if note is not None and not (isinstance(note, str) and len(note) <= MAX_NOTE):
        return _error(400, "invalid_note")
    guild = bot.get_guild(gid)
    if guild is None:
        return _error(404, "moddy_absent")

    async def run():
        from services.manage_migration_service import public
        if action == "start":
            row = await service.start(guild, "manage", actor_id, modules=modules, wait=False,
                                      staff=staff, note=note)
        elif action == "finish":
            row = await service.finish(guild, actor_id, origin="manage", wait=False, staff=staff,
                                       note=note)
        else:
            row = await service.cancel(guild, actor_id, staff=staff)
        return JSONResponse(status_code=200 if action == "cancel" else 202,
                            content={"ok": True, "transfer": public(row)})

    return await _call(run())


@router.post("/{guild_id}")
async def start_transfer(guild_id: str, request: Request):
    return await _action(guild_id, request, "start")


@router.post("/{guild_id}/finish")
async def finish_transfer(guild_id: str, request: Request):
    return await _action(guild_id, request, "finish")


@router.post("/{guild_id}/cancel")
async def cancel_transfer(guild_id: str, request: Request):
    return await _action(guild_id, request, "cancel")
