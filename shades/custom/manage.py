"""Create, edit, deploy and remove custom shades; set a server's rules (P2-09).

Who may do what (PLAN §2.1), checked here whatever the surface:

- **create**: a member with *Manage Server* on a server that has identity
  access (premium or the ``BOT_CUSTOMIZATION`` attribute, PLAN §2.3); at most
  :data:`shades.custom.MAX_SHADES_PER_OWNER` shades each;
- **edit the sheet / avatar, delete**: the owner only;
- **deploy** on a server: the owner, with *Manage Server* on that server
  (each server checked on its own), identity access there, a complete sheet;
- **undeploy** (back to Moddy) and **rules**: *Manage Server* on the server —
  an admin who does not own the shade can remove it from their server, never
  edit it.

A sheet, rules or avatar refused by ``review.py`` is never stored. After a
change the cached entry of every affected server is rebuilt
(``resolve.invalidate``) and the identity follows in the background
(``shades/incarnation.py``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from shades.custom import MAX_SHADES_PER_OWNER

logger = logging.getLogger("moddy.shades.custom.manage")

MODULE_ID = "shades"


@dataclass
class Outcome:
    ok: bool
    code: str = ""                       # i18n code under modules.shades.shade.errors
    data: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def fail(cls, code: str) -> "Outcome":
        return cls(False, code)


def _repo(bot):
    return getattr(getattr(bot, "db", None), "custom_shades", None)


def _spawn(bot, coro, name: str) -> None:
    spawn = getattr(bot, "spawn", None)
    if spawn is not None:
        spawn(coro, name=name)
    else:
        from utils import background

        background.spawn(coro, name=name)


def can_manage_guild(guild, user_id: int) -> bool:
    """*Manage Server* on ``guild`` (guild-level, where Discord checks it)."""
    member = guild.get_member(user_id) if guild is not None else None
    perms = getattr(member, "guild_permissions", None)
    return bool(perms is not None and getattr(perms, "manage_guild", False))


async def _has_access(bot, guild_id: int) -> bool:
    from modules.bot_customization import has_identity_access

    try:
        return await has_identity_access(bot, guild_id)
    except Exception as exc:  # noqa: BLE001 - unknown = no (restrictive)
        logger.info("identity access check failed for %s: %s", guild_id, exc)
        return False


async def _module_state(bot, guild_id: int) -> Optional[str]:
    config = await bot.module_manager.get_module_config(guild_id, MODULE_ID)
    if not config:
        return None
    return config.get("state")


async def _set_config_shade(bot, guild_id: int, shade_id: str, actor_id: int) -> Optional[str]:
    """Write ``shade_id`` in the module config. Returns an error code or None."""
    manager = bot.module_manager
    saved = await manager.get_module_config(guild_id, MODULE_ID)
    if not saved:
        return "save_first"
    config = dict(saved)
    config.pop("state", None)  # the Manage panel owns the state
    config["shade_id"] = shade_id
    ok, error = await manager.save_module_config(guild_id, MODULE_ID, config,
                                                 actor_id=actor_id)
    if not ok:
        logger.info("shades config save failed in %s: %s", guild_id, error)
        return "save_failed"
    return None


async def _after_shade_change(bot, shade_id: int, *, identity: bool) -> None:
    """Rebuild every deployment's cache entry; re-apply the identity if it changed."""
    repo = _repo(bot)
    from shades import incarnation
    from shades.custom import resolve

    try:
        deployments = await repo.deployments_of(shade_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("shade %s: deployments unreadable after a change: %s", shade_id, exc)
        return
    for deployment in deployments:
        try:
            await resolve.invalidate(bot, int(deployment["guild_id"]))
        except Exception as exc:  # noqa: BLE001
            logger.debug("invalidate failed: %s", exc)
    if identity:
        _spawn(bot, incarnation.propagate(bot, shade_id), f"shades-propagate-{shade_id}")


# --------------------------------------------------------------------------- #
# Shades
# --------------------------------------------------------------------------- #

async def create(bot, *, owner_id: int, guild, preset_id: str,
                 changes: Optional[Dict[str, Any]] = None) -> Outcome:
    """A new shade from a preset (+ the owner's changes), checked before storing."""
    from pydantic import ValidationError

    from shades import model
    from shades.custom import review
    from shades.personality import presets

    repo = _repo(bot)
    if repo is None or guild is None:
        return Outcome.fail("unavailable")
    if not can_manage_guild(guild, owner_id):
        return Outcome.fail("missing_manage_guild")
    if not await _has_access(bot, guild.id):
        return Outcome.fail("premium_required")
    if preset_id not in presets.PRESETS:
        return Outcome.fail("invalid")
    if await repo.count_owned(owner_id) >= MAX_SHADES_PER_OWNER:
        return Outcome.fail("too_many")
    try:
        sheet = model.merged(presets.get(preset_id), changes or {})
    except (ValidationError, TypeError, ValueError):
        return Outcome.fail("invalid")
    checked = await review.review_sheet(bot, sheet.model_dump(mode="json"), guild_id=guild.id,
                                        user_id=owner_id)
    if not checked.ok:
        return Outcome.fail(checked.code)
    sheet = checked.sheet
    row = await repo.create_shade(owner_user_id=owner_id, name=sheet.identity.name,
                                  aliases=list(sheet.identity.aliases),
                                  personality=sheet.model_dump(mode="json"),
                                  sheet_digest=sheet.digest())
    logger.info("shade %s created by %s (preset %s)", row["id"], owner_id, preset_id)
    return Outcome(True, data={"shade": row})


async def edit_sheet(bot, *, shade_id: int, user_id: int, guild_id: Optional[int],
                     changes: Dict[str, Any]) -> Outcome:
    """Owner only. The whole new sheet is checked; refused = nothing stored."""
    from pydantic import ValidationError

    from shades import model
    from shades.custom import review

    repo = _repo(bot)
    if repo is None:
        return Outcome.fail("unavailable")
    row = await repo.get_shade(shade_id)
    if row is None:
        return Outcome.fail("not_found")
    if int(row["owner_user_id"]) != int(user_id):
        return Outcome.fail("not_owner")
    try:
        sheet = model.merged(model.parse(row.get("personality") or {}), changes)
    except (ValidationError, TypeError, ValueError):
        return Outcome.fail("invalid")
    checked = await review.review_sheet(bot, sheet.model_dump(mode="json"), guild_id=guild_id,
                                        user_id=user_id)
    if not checked.ok:
        return Outcome.fail(checked.code)
    sheet = checked.sheet
    updated = await repo.update_sheet(shade_id, user_id, name=sheet.identity.name,
                                      aliases=list(sheet.identity.aliases),
                                      personality=sheet.model_dump(mode="json"),
                                      sheet_digest=sheet.digest())
    if updated is None:
        return Outcome.fail("not_owner")
    await _after_shade_change(bot, shade_id, identity=updated["name"] != row["name"])
    return Outcome(True, data={"shade": updated})


async def set_avatar(bot, *, shade_id: int, user_id: int, guild_id: int, data: Optional[bytes],
                     content_type: Optional[str]) -> Outcome:
    """Owner only; the image goes through SafeSearch first. ``data=None`` removes it."""
    from shades.custom import review

    repo = _repo(bot)
    if repo is None:
        return Outcome.fail("unavailable")
    row = await repo.get_shade(shade_id)
    if row is None:
        return Outcome.fail("not_found")
    if int(row["owner_user_id"]) != int(user_id):
        return Outcome.fail("not_owner")
    mime = None
    if data is not None:
        checked = await review.review_avatar(bot, data, content_type or "", guild_id=guild_id,
                                             user_id=user_id)
        if not checked.ok:
            return Outcome.fail(checked.code)
        mime = (content_type or "").split(";")[0].strip().lower()
    updated = await repo.set_avatar(shade_id, user_id, avatar=data, avatar_type=mime)
    if updated is None:
        return Outcome.fail("not_owner")
    await _after_shade_change(bot, shade_id, identity=True)
    return Outcome(True, data={"shade": updated})


async def delete(bot, *, shade_id: int, user_id: int) -> Outcome:
    """Owner only. Every server gets its identity back and Moddy first; then the
    shade and its memory notes go (PLAN §9.4). A server whose identity could not
    be restored keeps the shade (nothing deleted) so the snapshot is not lost."""
    from shades import incarnation
    from shades.builtin import MODDY_SHADE_ID
    from shades.custom import resolve

    repo = _repo(bot)
    if repo is None:
        return Outcome.fail("unavailable")
    row = await repo.get_shade(shade_id)
    if row is None:
        return Outcome.fail("not_found")
    if int(row["owner_user_id"]) != int(user_id):
        return Outcome.fail("not_owner")
    failed: List[int] = []
    for deployment in await repo.deployments_of(shade_id):
        guild_id = int(deployment["guild_id"])
        await _set_config_shade(bot, guild_id, MODDY_SHADE_ID, user_id)
        await repo.deactivate(guild_id)
        if await incarnation.restore(bot, guild_id, delete_after=True) != "ok":
            failed.append(guild_id)
        await resolve.invalidate(bot, guild_id)
    if failed:
        return Outcome(False, "restore_failed", data={"guilds": failed})
    memories = getattr(getattr(bot, "db", None), "memories", None)
    if memories is not None:
        try:
            while await memories.delete_shade_notes(str(shade_id)) > 0:
                pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("shade %s notes not deleted: %s", shade_id, exc)
            return Outcome.fail("unavailable")
    await repo.delete_shade(shade_id, user_id)
    logger.info("shade %s deleted by its owner %s", shade_id, user_id)
    return Outcome(True)


# --------------------------------------------------------------------------- #
# Deployments
# --------------------------------------------------------------------------- #

async def deploy(bot, *, shade_id: int, user_id: int, guild) -> Outcome:
    """The owner puts their shade on ``guild`` (one shade per server)."""
    from shades import incarnation, model
    from shades.custom import resolve

    repo = _repo(bot)
    if repo is None or guild is None:
        return Outcome.fail("unavailable")
    row = await repo.get_shade(shade_id)
    if row is None:
        return Outcome.fail("not_found")
    if int(row["owner_user_id"]) != int(user_id):
        return Outcome.fail("not_owner")
    if not can_manage_guild(guild, user_id):
        return Outcome.fail("missing_manage_guild")
    if not await _has_access(bot, guild.id):
        return Outcome.fail("premium_required")
    try:
        if model.check_complete(model.parse(row.get("personality") or {})):
            return Outcome.fail("incomplete")
    except Exception:  # noqa: BLE001
        return Outcome.fail("invalid")
    if not await bot.module_manager.get_module_config(guild.id, MODULE_ID):
        return Outcome.fail("save_first")
    await repo.upsert_deployment(guild_id=guild.id, shade_id=shade_id, deployed_by=user_id)
    error = await _set_config_shade(bot, guild.id, str(shade_id), user_id)
    if error:
        await repo.deactivate(guild.id)
        return Outcome.fail(error)
    await resolve.invalidate(bot, guild.id)
    if await _module_state(bot, guild.id) in ("active", "simulation"):
        _spawn(bot, incarnation.apply(bot, guild.id), f"shades-apply-{guild.id}")
    logger.info("shade %s deployed on %s by %s", shade_id, guild.id, user_id)
    return Outcome(True)


async def undeploy(bot, *, user_id: int, guild) -> Outcome:
    """Back to Moddy on ``guild`` (Manage Server; the owner is not needed)."""
    from shades import incarnation
    from shades.builtin import MODDY_SHADE_ID
    from shades.custom import resolve

    repo = _repo(bot)
    if repo is None or guild is None:
        return Outcome.fail("unavailable")
    if not can_manage_guild(guild, user_id):
        return Outcome.fail("missing_manage_guild")
    error = await _set_config_shade(bot, guild.id, MODDY_SHADE_ID, user_id)
    if error and error != "save_first":
        return Outcome.fail(error)
    await repo.deactivate(guild.id)
    await resolve.invalidate(bot, guild.id)
    _spawn(bot, incarnation.restore(bot, guild.id, delete_after=True),
           f"shades-restore-{guild.id}")
    return Outcome(True)


async def retry_identity(bot, *, user_id: int, guild) -> Outcome:
    """Manage Server: run the identity step again (after a rate limit, a missing
    permission fixed…). Applies when deployed and running, restores otherwise."""
    from shades import incarnation

    repo = _repo(bot)
    if repo is None or guild is None:
        return Outcome.fail("unavailable")
    if not can_manage_guild(guild, user_id):
        return Outcome.fail("missing_manage_guild")
    deployment = await repo.deployment(guild.id)
    if deployment is None:
        return Outcome.fail("not_found")
    if deployment.get("active") and await _module_state(bot, guild.id) in ("active",
                                                                          "simulation"):
        status = await incarnation.apply(bot, guild.id)
    else:
        status = await incarnation.restore(bot, guild.id,
                                           delete_after=not deployment.get("active"))
    return Outcome(status == "ok", "" if status == "ok" else f"identity_{status}")


# --------------------------------------------------------------------------- #
# Stricter rules (PLAN §7 bis)
# --------------------------------------------------------------------------- #

async def set_rules(bot, *, guild, user_id: int, text: str) -> Outcome:
    from shades.custom import resolve, review, rules

    repo = _repo(bot)
    if repo is None or guild is None:
        return Outcome.fail("unavailable")
    if not can_manage_guild(guild, user_id):
        return Outcome.fail("missing_manage_guild")
    try:
        parsed = rules.normalize(rules.parse_lines(text))
    except rules.RulesError as exc:
        return Outcome.fail(exc.code)
    checked = await review.review_rules(bot, parsed, guild_id=guild.id, user_id=user_id)
    if not checked.ok:
        return Outcome.fail(checked.code)
    version = await repo.save_rules(guild.id, parsed, user_id)
    await resolve.invalidate(bot, guild.id)
    return Outcome(True, data={"version": version, "rules": parsed})


# --------------------------------------------------------------------------- #
# Module lifecycle (modules/shades.py)
# --------------------------------------------------------------------------- #

async def on_module_state(bot, guild_id: int, new_state: str) -> None:
    """Paused = the server's own identity back; running again = the shade's."""
    from shades import incarnation

    repo = _repo(bot)
    if repo is None:
        return
    deployment = await repo.deployment(guild_id)
    if not deployment or not deployment.get("active"):
        return
    if new_state == "paused":
        await incarnation.restore(bot, guild_id)
    elif new_state in ("active", "simulation") and not deployment.get("identity_applied"):
        await incarnation.apply(bot, guild_id)


async def on_module_deleted(bot, guild_id: int) -> None:
    """The Shades config is deleted: the shade leaves the server."""
    from shades import incarnation
    from shades.custom import resolve

    repo = _repo(bot)
    if repo is None:
        return
    if await repo.deployment(guild_id) is None:
        return
    await repo.deactivate(guild_id)
    await incarnation.restore(bot, guild_id, delete_after=True)
    await resolve.invalidate(bot, guild_id)
