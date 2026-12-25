"""Personal data rights as actions (``/privacy``, docs/features/PRIVACY.md).

``privacy.export`` (access, portability), ``privacy.erase``, ``privacy.history``
(object to the encrypted message history) and ``privacy.request`` (every right
that needs a human). Each one only ever concerns **the requester's** data: no
parameter names a user. Humans only: a shade never erases someone's data.

``action_runs`` keeps the proof that a request was honoured (what, when), never
the words of a request (``private_content``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Dict, List, Literal

import discord
from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from core.privacy import registry
from core.privacy.deadline import one_month_after
from core.privacy.export import build_archive

logger = logging.getLogger("moddy.privacy")

HUMAN = frozenset({"human"})
#: What the team's card shows without cutting it (support_request_views.py).
REQUEST_MAX = 1200
#: An export reads about fifty tables: one every few minutes per person, two at once.
EXPORT_COOLDOWN_S = 300
#: Erasing a balance also forgets that the daily gift was collected today.
ACTIVITY_COOLDOWN_H = 24

_last_export: Dict[int, float] = {}
_export_slots = asyncio.Semaphore(2)


def refused(code: str, **reason_vars) -> ActionResult:
    return ActionResult("refused", reason=f"privacy.errors.{code}", reason_vars=reason_vars)


def failed(code: str) -> ActionResult:
    return ActionResult("failed", reason=f"privacy.errors.{code}")


def _locale(ctx: ActionContext) -> str:
    # The language the user reads Moddy in (/preferences included), given by the panel.
    return ctx.extras.get("locale") or ctx.locale or "en-US"


# --------------------------------------------------------------------------- #
# Access and portability (articles 15 and 20)
# --------------------------------------------------------------------------- #

@action("privacy.export", module=None, params=NoParams, risk=Risk.READ, guild_only=False,
        surfaces=HUMAN, timeout_s=120.0)
async def export_data(ctx: ActionContext, p: NoParams) -> ActionResult:
    from utils.i18n import t

    user_id = ctx.actor.id
    now = time.monotonic()
    for uid in [u for u, at in _last_export.items() if now - at >= EXPORT_COOLDOWN_S]:
        del _last_export[uid]
    if user_id in _last_export:
        return refused("export_cooldown", minutes=EXPORT_COOLDOWN_S // 60)
    _last_export[user_id] = now  # taken now: a double click must not run it twice
    try:
        async with _export_slots:
            data, truncated = await ctx.bot.db.privacy.collect(user_id)
            generated_at = datetime.now(timezone.utc)
            archive = await asyncio.to_thread(
                build_archive, data, user_id=user_id, generated_at=generated_at,
                truncated=truncated,
                readme=t("privacy.export.readme", locale=_locale(ctx), user_id=user_id,
                         date=generated_at.strftime("%Y-%m-%d %H:%M UTC")),
                extra={"message_history_refused": _history_refused(ctx.bot, user_id)})
    except BaseException:
        _last_export.pop(user_id, None)  # nothing was delivered: they may try again
        raise
    if len(archive) > ctx.extras.get("file_limit", 10 * 1024 * 1024):
        logger.warning("Personal data export too large to deliver: %s bytes", len(archive))
        return refused("export_too_large")
    result = ActionResult("ok", done={"bytes": len(archive)},
                          data={"rows": sum(len(rows) for rows in data.values()),
                                "incomplete": truncated})
    result.native = archive
    return result


# --------------------------------------------------------------------------- #
# Erasure (article 17)
# --------------------------------------------------------------------------- #

class EraseParams(BaseModel):
    model_config = {"extra": "forbid"}

    categories: List[Literal[registry.CATEGORIES]] = Field(
        ..., min_length=1, max_length=len(registry.CATEGORIES),
        description="What to erase, for good.")


@action("privacy.erase", module=None, params=EraseParams, risk=Risk.LOW, guild_only=False,
        surfaces=HUMAN, timeout_s=60.0)
async def erase_data(ctx: ActionContext, p: EraseParams) -> ActionResult:
    bot, user_id = ctx.bot, ctx.actor.id
    wanted = [c for c in registry.CATEGORIES if c in p.categories]
    if registry.ACTIVITY in wanted and await bot.db.privacy.erased_since(
            user_id, [registry.ACTIVITY], ACTIVITY_COOLDOWN_H):
        return refused("activity_cooldown", hours=ACTIVITY_COOLDOWN_H)

    erased, not_erased = [], []
    for category in wanted:
        # One category failing must not hide that the others are gone.
        try:
            await _erase_category(bot, user_id, category)
            erased.append(category)
        except Exception as exc:  # noqa: BLE001
            logger.error("Erasure of %s failed: %s", category, exc, exc_info=True,
                         extra={"category": category})
            not_erased.append(category)
    if not erased:
        return failed("erase_failed")
    return ActionResult("ok", done={"erased": erased},
                        data={"erased": erased, "failed": not_erased})


async def _erase_category(bot, user_id: int, category: str) -> None:
    cards = await bot.db.privacy.support_cards(user_id) if category == registry.SUPPORT else ()
    await bot.db.privacy.erase(user_id, category)
    if category == registry.PREFERENCES:
        from utils import user_preferences
        from utils.incognito import invalidate_incognito_cache

        user_preferences.forget(user_id)
        invalidate_incognito_cache(user_id)
    elif category == registry.MESSAGES:
        vault = getattr(bot, "message_vault", None)
        if vault is not None and vault.enabled:
            await vault.erase(user_id=user_id, source="privacy", requested_by=user_id)
    for channel_id, message_id in cards:
        await _delete_card(bot, channel_id, message_id)


async def _delete_card(bot, channel_id: int, message_id: int) -> None:
    """The team's card of an erased request repeats its text: it goes too."""
    channel = bot.get_channel(channel_id)
    if channel is None:
        logger.warning("Support card %s not deleted: channel %s not found",
                       message_id, channel_id)
        return
    try:
        await channel.get_partial_message(message_id).delete()
    except discord.NotFound:
        pass
    except discord.HTTPException as exc:
        logger.warning("Support card %s not deleted: %s", message_id, exc)


# --------------------------------------------------------------------------- #
# Objection to the encrypted message history (article 21)
# --------------------------------------------------------------------------- #

def _history_refused(bot, user_id: int) -> bool:
    vault = getattr(bot, "message_vault", None)
    return bool(vault is not None and vault.enabled and vault.refuses(user_id))


class HistoryParams(BaseModel):
    model_config = {"extra": "forbid"}

    keep: bool = Field(..., description="False: erase the requester's message history on every "
                                        "server and never collect it again. True: allow it again.")


@action("privacy.history", module=None, params=HistoryParams, risk=Risk.LOW, guild_only=False,
        surfaces=HUMAN)
async def set_history(ctx: ActionContext, p: HistoryParams) -> ActionResult:
    vault = getattr(ctx.bot, "message_vault", None)
    if vault is None or not vault.enabled:
        return refused("history_unavailable")
    if p.keep:
        await vault.unblock(user_id=ctx.actor.id)
    else:
        await vault.erase(user_id=ctx.actor.id, source="privacy", requested_by=ctx.actor.id,
                          block=True)
    return ActionResult("ok", done={"keep": p.keep})


# --------------------------------------------------------------------------- #
# Every other right: a request to the team (articles 16, 18, 21, 22, 7(3))
# --------------------------------------------------------------------------- #

class RequestParams(BaseModel):
    model_config = {"extra": "forbid"}

    right: Literal[registry.REQUEST_RIGHTS] = Field(..., description="The right exercised.")
    message: str = Field(..., min_length=1, max_length=REQUEST_MAX,
                         description="The request, in the requester's words.")


@action("privacy.request", module=None, params=RequestParams, risk=Risk.LOW, guild_only=False,
        surfaces=HUMAN, private_content=True)
async def send_request(ctx: ActionContext, p: RequestParams) -> ActionResult:
    from db.repositories.support_requests import KIND_PRIVACY
    from services.support_request_service import STAFF_PANEL_LOCALE
    from utils.i18n import t

    service = getattr(ctx.bot, "support_requests", None)
    if service is None:
        return failed("request_failed")
    if await service.is_rate_limited(ctx.actor.id, KIND_PRIVACY):
        return refused("request_cooldown")
    label = f"privacy.request.rights.{p.right}"
    deadline = one_month_after(datetime.now(timezone.utc))
    request = await service.open_request(
        kind=KIND_PRIVACY, user=ctx.actor.member, locale=_locale(ctx),
        subject=t(label, locale=_locale(ctx)), body=p.message,
        details={"right": t(label, locale=STAFF_PANEL_LOCALE),
                 "deadline": deadline.date().isoformat()})
    if request is None:
        return failed("request_failed")
    result = ActionResult("ok", done={"request_id": str(request["id"])})
    result.native = request
    return result
