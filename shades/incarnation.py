"""A custom shade **is** the bot member of its server (PLAN §2.3, P2-09).

The identity goes through the single write path of ``bot_customization``
(:meth:`modules.bot_customization.BotCustomizationModule.apply_customization`,
``source="shade"``): never a Discord call of its own. Only the **nickname**
and the **avatar** are managed by the shade; banner, bio and the name style
stay the server's.

- :func:`apply` — before the first change, the server's own identity is
  stored in its ``shade_deployments`` row (nickname, avatar hash and source,
  and the avatar bytes: the shade's avatar replaces the server's only if the
  server's could be saved). Then the shade's name (and avatar, if it has
  one) is applied.
- :func:`restore` — puts the stored identity back (module paused, shade
  replaced or removed, premium lost). The row keeps the snapshot until the
  restoration succeeded.
- :func:`propagate` — after an edit, every server of the shade, one at a
  time, :data:`PROPAGATION_DELAY_S` apart; a ``rate_limited`` answer waits
  :data:`RATE_LIMIT_BACKOFF_S` and retries once; a failure on one server
  never stops the others.

Permissions (docs/guides/DISCORD_PERMISSIONS.md, *Modify Current Member*):
changing the bot's own nickname needs ``change_nickname`` (guild-level, as
``bot_customization`` already declares); the avatar needs nothing. Checked
before the call, and Discord's refusal is still caught.

Every function returns the stored ``identity_status`` and never raises.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger("moddy.shades.incarnation")

PROPAGATION_DELAY_S = 2.0
RATE_LIMIT_BACKOFF_S = 30.0

Sleeper = Callable[[float], Awaitable[None]]

_ERROR_STATUS = {"rate_limited": "rate_limited", "missing_permissions": "missing_permissions"}


def _repo(bot):
    return getattr(getattr(bot, "db", None), "custom_shades", None)


async def _module(bot, guild_id: int):
    from modules.bot_customization import MODULE_ID, BotCustomizationModule

    manager = bot.module_manager
    module = await manager.get_module_instance(guild_id, MODULE_ID)
    if module is None:
        module = BotCustomizationModule(bot, guild_id)
        await module.load_config(await manager.get_module_config(guild_id, MODULE_ID) or {})
    return module


def _can_rename(guild) -> bool:
    me = getattr(guild, "me", None)
    perms = getattr(me, "guild_permissions", None)
    return bool(perms is not None and getattr(perms, "change_nickname", False))


def _avatar_url(bot, guild_id: int, avatar_hash: str) -> Optional[str]:
    user = getattr(bot, "user", None)
    if user is None or not avatar_hash:
        return None
    ext = "gif" if avatar_hash.startswith("a_") else "png"
    return (f"https://cdn.discordapp.com/guilds/{guild_id}/users/{user.id}/avatars/"
            f"{avatar_hash}.{ext}?size=1024")


async def _snapshot(bot, repo, guild_id: int, module) -> Dict[str, Any]:
    """Store the server's own identity before the shade replaces it."""
    from modules.bot_customization import download_image

    config = dict(getattr(module, "config", None) or {})
    identity = {"nickname": config.get("nickname"), "avatar_hash": config.get("avatar_hash"),
                "avatar_source": config.get("avatar_source"), "avatar_saved": False}
    data = content_type = None
    if identity["avatar_hash"]:
        for url in (identity["avatar_source"],
                    _avatar_url(bot, guild_id, identity["avatar_hash"])):
            if not url:
                continue
            try:
                data, content_type = await download_image(url)
                identity["avatar_saved"] = True
                break
            except Exception as exc:  # noqa: BLE001 - try the next source
                logger.info("could not save the avatar of guild %s: %s", guild_id, exc)
    await repo.save_previous_identity(guild_id, identity, data, content_type)
    return identity


async def apply(bot, guild_id: int) -> str:
    """Give the bot member of ``guild_id`` its deployed shade's identity."""
    repo = _repo(bot)
    if repo is None:
        return "failed"
    try:
        return await _apply(bot, repo, guild_id)
    except Exception as exc:  # noqa: BLE001 - one server costs that server only
        logger.warning("shade identity apply failed in guild %s: %s", guild_id, exc,
                       exc_info=True)
        await _set(repo, guild_id, "failed", error=type(exc).__name__)
        return "failed"


async def _apply(bot, repo, guild_id: int) -> str:
    from modules.bot_customization import CustomizationError, has_identity_access

    deployment = await repo.deployment(guild_id)
    if not deployment or not deployment.get("active"):
        return "pending"
    shade = await repo.get_shade(int(deployment["shade_id"]), with_avatar=True)
    if shade is None:
        return "failed"
    if not await has_identity_access(bot, guild_id):
        await _set(repo, guild_id, "no_access")
        if deployment.get("identity_applied"):
            await restore(bot, guild_id)
            await _set(repo, guild_id, "no_access")
        return "no_access"
    guild = bot.get_guild(guild_id)
    if guild is None:
        await _set(repo, guild_id, "failed", error="guild_unavailable")
        return "failed"
    if not _can_rename(guild):
        await _set(repo, guild_id, "missing_permissions", error="change_nickname")
        return "missing_permissions"

    module = await _module(bot, guild_id)
    if deployment.get("identity_applied"):
        previous = deployment.get("previous_identity") or {}
    else:
        previous = await _snapshot(bot, repo, guild_id, module)

    kwargs: Dict[str, Any] = {"nickname": shade["name"]}
    if shade.get("avatar") and (previous.get("avatar_saved") or not previous.get("avatar_hash")):
        kwargs["avatar"] = (shade["avatar"], shade.get("avatar_type") or "image/png")
    try:
        await module.apply_customization(actor_id=deployment.get("deployed_by"),
                                         source="shade", **kwargs)
    except CustomizationError as exc:
        status = _ERROR_STATUS.get(exc.code, "failed")
        await _set(repo, guild_id, status, error=exc.code)
        return status
    await repo.set_identity_state(guild_id, status="ok", applied=True,
                                  version=int(shade.get("version") or 0))
    return "ok"


async def restore(bot, guild_id: int, *, delete_after: bool = False) -> str:
    """Put the server's own identity back. ``delete_after``: drop the row once done."""
    repo = _repo(bot)
    if repo is None:
        return "failed"
    try:
        return await _restore(bot, repo, guild_id, delete_after)
    except Exception as exc:  # noqa: BLE001
        logger.warning("shade identity restore failed in guild %s: %s", guild_id, exc,
                       exc_info=True)
        await _set(repo, guild_id, "failed", error=type(exc).__name__)
        return "failed"


async def _restore(bot, repo, guild_id: int, delete_after: bool) -> str:
    from modules.bot_customization import UNSET, CustomizationError

    deployment = await repo.deployment(guild_id)
    if deployment is None:
        return "ok"
    if not deployment.get("identity_applied"):
        if delete_after:
            await repo.delete_deployment(guild_id)
        return "ok"
    previous = deployment.get("previous_identity") or {}
    module = await _module(bot, guild_id)
    current = dict(getattr(module, "config", None) or {})

    avatar: Any = UNSET
    if current.get("avatar_hash") != previous.get("avatar_hash"):
        if not previous.get("avatar_hash"):
            avatar = None
        elif previous.get("avatar_saved"):
            data, content_type = await repo.previous_avatar(guild_id)
            if data:
                avatar = (data, content_type or "image/png")
    try:
        await module.apply_customization(
            nickname=previous.get("nickname"), avatar=avatar,
            avatar_source=previous.get("avatar_source"), source="shade",
            actor_id=deployment.get("deployed_by"))
    except CustomizationError as exc:
        status = _ERROR_STATUS.get(exc.code, "failed")
        await _set(repo, guild_id, status, error=exc.code)
        return status
    if delete_after:
        await repo.delete_deployment(guild_id)
    else:
        await repo.set_identity_state(guild_id, status="ok", applied=False)
    return "ok"


async def _set(repo, guild_id: int, status: str, *, error: Optional[str] = None) -> None:
    try:
        await repo.set_identity_state(guild_id, status=status, error=error)
    except Exception as exc:  # noqa: BLE001
        logger.debug("identity state write failed: %s", exc)


async def propagate(bot, shade_id: int, *, sleep: Sleeper = asyncio.sleep) -> Dict[int, str]:
    """Re-apply ``shade_id``'s identity on every server it is deployed on."""
    repo = _repo(bot)
    if repo is None:
        return {}
    try:
        deployments: List[Dict[str, Any]] = await repo.deployments_of(shade_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("shade %s propagation: deployments unreadable: %s", shade_id, exc)
        return {}
    results: Dict[int, str] = {}
    first = True
    for deployment in deployments:
        if not deployment.get("active"):
            continue
        guild_id = int(deployment["guild_id"])
        if not first:
            await sleep(PROPAGATION_DELAY_S)
        first = False
        status = await apply(bot, guild_id)
        if status == "rate_limited":
            await sleep(RATE_LIMIT_BACKOFF_S)
            status = await apply(bot, guild_id)
        results[guild_id] = status
    logger.info("shade %s identity propagated: %s", shade_id, results)
    return results
