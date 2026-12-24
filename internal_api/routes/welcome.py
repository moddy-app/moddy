"""
Internal welcome-image routes (MDY-214).

The backend (dashboard) cannot decode pictures the way the bot does, and must
not store them somewhere the bot cannot read. These routes let it hand an
uploaded background to the bot, which runs it through the *same* normaliser as
the `/config` panel (`tools.welcome_image.prepare_background`) and stores it in
the `welcome_images` table — durable, unlike a Discord attachment URL.

- PUT    /welcome/{guild_id}/{entry_id}/background  raw image body -> stored picture
- GET    /welcome/{guild_id}/{entry_id}/background  the stored JPEG (dashboard preview)
- DELETE /welcome/{guild_id}/{entry_id}/background  remove it

The upload does **not** touch the guild config: the caller then writes
`messages[].image.background_image = <sha256 returned>` and
`background_type = "image"` itself (the bot's own validation refuses a config
whose picture is missing or stale). Upload first, config second; if the config
save fails, DELETE the picture.

Authentication: `Authorization: Bearer {INTERNAL_API_SECRET}`, same contract as
the rest of the internal API. See docs/features/WELCOME_MESSAGES.md §8.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from core.tools import welcome_image as wimg
from core.tools.media_errors import MediaError

logger = logging.getLogger("moddy.internal_api.welcome")

router = APIRouter(prefix="/welcome", tags=["welcome"])

MODULE_ID = "welcome_channel"

_MIN_SNOWFLAKE = 1
_MAX_SNOWFLAKE = (1 << 64) - 1
# ``messages[].id`` is generated as ``wm_`` + 8 hex characters; accept a little
# more than that so a hand-written id from an older config still works.
_ENTRY_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Decoding is CPU-bound and runs in a worker thread: bound how many run at once.
_decode_slots: Optional[asyncio.Semaphore] = None


def _slots() -> asyncio.Semaphore:
    global _decode_slots
    if _decode_slots is None:
        _decode_slots = asyncio.Semaphore(2)
    return _decode_slots


def _error(status: int, code: str, message: str) -> JSONResponse:
    """Explicit failure — never a silent pass, never a bare 500."""
    return JSONResponse(status_code=status, content={"ok": False, "error": code, "reason": message})


def _background_path(guild_id: int, entry_id: str) -> str:
    return f"/welcome/{guild_id}/{entry_id}/background"


def _parse_target(guild_id: str, entry_id: str):
    """``(guild_id, entry_id)`` or the error response to return."""
    try:
        gid = int(str(guild_id).strip())
    except (TypeError, ValueError):
        return _error(400, "invalid_guild_id", f"Invalid guild_id: {guild_id!r}")
    if not (_MIN_SNOWFLAKE <= gid <= _MAX_SNOWFLAKE):
        return _error(400, "invalid_guild_id", f"Invalid guild_id: {guild_id!r}")
    if not _ENTRY_ID.match(entry_id or ""):
        return _error(400, "invalid_entry_id", "Invalid entry_id")
    return gid, entry_id


async def _entry_exists(bot, guild_id: int, entry_id: str) -> bool:
    """True when the guild's welcome config has a message with this id."""
    config = await bot.module_manager.get_module_config(guild_id, MODULE_ID) or {}
    messages = config.get("messages") if isinstance(config, dict) else None
    return any(isinstance(m, dict) and m.get("id") == entry_id for m in (messages or []))


async def _read_body(request: Request, limit: int) -> Optional[bytes]:
    """The request body, or None as soon as it is known to exceed ``limit``."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        return None
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _actor(request: Request) -> Optional[int]:
    """Optional ``X-Actor-Id``: the Discord id of the admin who uploaded (audit)."""
    raw = request.headers.get("x-actor-id", "").strip()
    return int(raw) if raw.isdigit() and int(raw) <= _MAX_SNOWFLAKE else None


def _media_error(error: MediaError) -> JSONResponse:
    if error.code in ("too_large", "too_many_pixels"):
        return _error(413, error.code, "The picture is too large.")
    if error.code == "unreadable":
        return _error(415, "unsupported_image", "The file is not a readable picture.")
    return _error(422, error.code, "The picture cannot be used.")


@router.put("/{guild_id}/{entry_id}/background")
async def upload_background(guild_id: str, entry_id: str, request: Request):
    """Normalise and store the background picture of one welcome message.

    Body: the raw picture bytes, `Content-Type: image/*`, at most
    `tools.welcome_image.MAX_UPLOAD_BYTES` (8 MiB). Optional header
    `X-Actor-Id`. Refuses non-images (415), oversized files or pixel counts
    (413) and unknown messages (404).

    Returns `{"ok": true, "sha256", "width", "height", "size_bytes", "mime",
    "path"}`: `sha256` is what the config must reference, `path` serves the
    stored picture back (GET, same auth).
    """
    from ..server import check_auth, get_bot

    if not check_auth(request):
        return _error(401, "unauthorized", "Unauthorized")
    target = _parse_target(guild_id, entry_id)
    if isinstance(target, JSONResponse):
        return target
    guild_id_int, entry = target

    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if not content_type.startswith("image/"):
        return _error(415, "unsupported_media_type", "Content-Type must be image/*")

    bot = get_bot()
    if bot is None or getattr(bot, "db", None) is None:
        return _error(503, "bot_not_ready", "The bot is not ready")

    try:
        if not await _entry_exists(bot, guild_id_int, entry):
            return _error(404, "unknown_entry",
                          "This welcome message does not exist: save it before uploading its picture")
    except Exception as exc:  # noqa: BLE001 - a database blip must not become a 500
        logger.error("welcome upload: config read failed (guild %s): %s", guild_id_int, exc)
        return _error(503, "unavailable", "Cannot read the server configuration")

    body = await _read_body(request, wimg.MAX_UPLOAD_BYTES)
    if body is None:
        return _error(413, "too_large", "The picture is too large.")
    if not body:
        return _error(400, "empty_body", "Empty body")

    try:
        async with _slots():
            stored = await asyncio.to_thread(wimg.prepare_background, body)
    except MediaError as error:
        return _media_error(error)
    except Exception as exc:  # noqa: BLE001 - never leak a Pillow traceback
        logger.warning("welcome upload: normalisation crashed (guild %s): %s", guild_id_int, exc)
        return _error(415, "unsupported_image", "The file is not a readable picture.")

    try:
        await bot.db.put_welcome_image(
            guild_id_int, entry, data=stored.data, sha256=stored.sha256, mime=stored.mime,
            width=stored.width, height=stored.height, created_by=_actor(request))
    except Exception as exc:  # noqa: BLE001
        logger.error("welcome upload: store failed (guild %s): %s", guild_id_int, exc, exc_info=True)
        return _error(503, "unavailable", "Cannot store the picture")

    logger.info("welcome image stored (guild %s, entry %s, %d bytes)",
                guild_id_int, entry, len(stored.data))
    return {
        "ok": True,
        "sha256": stored.sha256,
        "width": stored.width,
        "height": stored.height,
        "size_bytes": len(stored.data),
        "mime": stored.mime,
        "path": _background_path(guild_id_int, entry),
    }


@router.get("/{guild_id}/{entry_id}/background")
async def get_background(guild_id: str, entry_id: str, request: Request):
    """The stored picture (`image/jpeg`), with its sha256 as `ETag`."""
    from ..server import check_auth, get_bot

    if not check_auth(request):
        return _error(401, "unauthorized", "Unauthorized")
    target = _parse_target(guild_id, entry_id)
    if isinstance(target, JSONResponse):
        return target
    bot = get_bot()
    if bot is None or getattr(bot, "db", None) is None:
        return _error(503, "bot_not_ready", "The bot is not ready")
    try:
        row = await bot.db.get_welcome_image(*target)
    except Exception as exc:  # noqa: BLE001
        logger.error("welcome background read failed: %s", exc)
        return _error(503, "unavailable", "Cannot read the picture")
    if row is None:
        return _error(404, "no_background", "No stored picture for this message")
    etag = f'"{row["sha256"]}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(content=row["data"], media_type=row["mime"],
                    headers={"ETag": etag, "Cache-Control": "private, max-age=0, must-revalidate"})


@router.delete("/{guild_id}/{entry_id}/background")
async def delete_background(guild_id: str, entry_id: str, request: Request):
    """Remove the stored picture. Idempotent: `{"ok": true, "deleted": false}` when none."""
    from ..server import check_auth, get_bot

    if not check_auth(request):
        return _error(401, "unauthorized", "Unauthorized")
    target = _parse_target(guild_id, entry_id)
    if isinstance(target, JSONResponse):
        return target
    bot = get_bot()
    if bot is None or getattr(bot, "db", None) is None:
        return _error(503, "bot_not_ready", "The bot is not ready")
    try:
        deleted = await bot.db.delete_welcome_image(*target)
    except Exception as exc:  # noqa: BLE001
        logger.error("welcome background delete failed: %s", exc)
        return _error(503, "unavailable", "Cannot delete the picture")
    return {"ok": True, "deleted": bool(deleted)}
