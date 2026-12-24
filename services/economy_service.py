"""Buying and delivering, after the money moved (``bot.db.economy``).

Whatever goes wrong once a member has paid, they end up with the article or
with their money: a refused delivery is refunded at once, and one cut short (a
restart) is settled by :func:`settle_interrupted` within minutes.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Dict, Optional

import discord

from config import COLORS
from core.economy.money import ODDIES, SERVER, currency_of
from modules.economy import MODULE_ID, ORDER_PERMISSIONS, normalize_config
from notifications.models import ContentAuthor, NotificationContent, NotificationSource
from utils.bot_permissions import can_act_in, role_assignment_problem
from utils.guild_language import guild_locale
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.services.economy")

#: A role Moddy could not take back (permission lost, member gone): again later.
RETRY = timedelta(hours=6)


def delivery_problem(guild, config: Dict[str, Any], item: Dict[str, Any], member) -> Optional[str]:
    """Why this article cannot be delivered to ``member``, checked before
    taking any money. An ``actions.reasons`` code, or None."""
    needed = item["required_role_id"]
    owned = {role.id for role in member.roles}
    if needed and needed not in owned:
        return "economy_required_role"
    if item["kind"] == "role":
        if item["role_id"] in owned:
            return "economy_owned"
        if (not guild.me.guild_permissions.manage_roles
                or role_assignment_problem(guild, item["role_id"]) is not None):
            return "economy_undeliverable"
    if item["kind"] == "custom":
        channel = guild.get_channel(config["orders_channel_id"] or 0)
        if channel is None or not can_act_in(channel, guild.me, ORDER_PERMISSIONS):
            return "economy_undeliverable"
    return None


async def deliver(bot, guild, config: Dict[str, Any], member, purchase: Dict[str, Any]) -> None:
    """Hand over a purchase just paid. Raises what Discord refused, after
    giving the money back."""
    db = bot.db.economy
    try:
        if purchase["kind"] == "role":
            await member.add_roles(discord.Object(id=purchase["role_id"]),
                                   reason=f"Moddy Economy: purchase #{purchase['id']}")
            await db.settle(guild.id, purchase["id"], refund=False)
        elif purchase["kind"] == "custom":
            await _post_order(bot, guild, config, purchase)
    except discord.HTTPException:
        await db.settle(guild.id, purchase["id"], refund=True)
        raise
    if purchase["kind"] == "secret":
        await _send_secret(bot, guild, member, purchase)


async def _post_order(bot, guild, config: Dict[str, Any], purchase: Dict[str, Any]) -> None:
    from utils.economy_views import OrderView

    locale = await guild_locale(bot, guild)
    currency = await currency_of(bot, config, locale)
    message = await guild.get_channel(config["orders_channel_id"]).send(
        view=OrderView(purchase, currency, locale),
        allowed_mentions=discord.AllowedMentions.none())
    await bot.db.economy.set_order_message(purchase["id"], message.channel.id, message.id)


async def _dm(bot, guild, member, purchase: Dict[str, Any], key: str, locale: str, *,
              author: ContentAuthor = ContentAuthor.MODDY, **values):
    """A line about a purchase. Never raises: the shop answers without it."""
    from utils.i18n import t

    body = t(f"commands.economy.dm.{key}", locale=locale)
    try:
        return await bot.notifications.send_dm(
            member,
            content=NotificationContent(title=guild.name, body=body,
                                        accent_color=COLORS["primary"],
                                        template_id=f"economy.{key}"),
            source=NotificationSource.service_guild("economy", guild.id, author=author),
            variables={"item": discord.utils.escape_markdown(purchase["item_name"]),
                       "server": discord.utils.escape_markdown(guild.name), **values},
            locale=locale)
    except Exception:  # noqa: BLE001
        logger.warning("Purchase %s not announced", purchase["id"], exc_info=True)
        return None


async def _send_secret(bot, guild, member, purchase: Dict[str, Any]) -> None:
    sent = await _dm(bot, guild, member, purchase, "secret", await guild_locale(bot, guild),
                     author=ContentAuthor.GUILD, content=purchase["content"])
    purchase["dm_sent"] = bool(sent is not None and sent.delivered)


async def close_order(bot, guild, purchase: Dict[str, Any], *, refund: bool) -> None:
    """The order card and the buyer, once the team decided."""
    from utils.economy_views import OrderView

    locale = await guild_locale(bot, guild)
    # Named as today, in the kind it was paid with.
    config = normalize_config(await bot.module_manager.get_module_config(guild.id, MODULE_ID))
    currency = await currency_of(
        bot, {**config, "currency": SERVER if purchase["scope_id"] else ODDIES}, locale)
    channel = guild.get_channel(purchase["order_channel_id"] or 0)
    if channel is not None:
        try:
            await channel.get_partial_message(purchase["order_message_id"]).edit(
                view=OrderView(purchase, currency, locale),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.info("Order %s not redrawn: %s", purchase["id"], exc)
    member = await get_or_fetch_member(guild, purchase["member_id"])
    if member is not None:
        await _dm(bot, guild, member, purchase, "refunded" if refund else "delivered", locale)


# --------------------------------------------------------------------------- #
# Every minute (cogs/economy.py)
# --------------------------------------------------------------------------- #

async def take_back_expired_roles(bot) -> int:
    """End the temporary roles that are over. Returns how many were taken back."""
    taken = 0
    for row in await bot.db.economy.expired_roles():
        try:
            taken += await _take_back(bot, row)
        except Exception:  # noqa: BLE001 - one role never stops the others
            logger.warning("Expired role of purchase %s", row["id"], exc_info=True)
    return taken


async def _take_back(bot, row: Dict[str, Any]) -> bool:
    db, guild = bot.db.economy, bot.get_guild(row["guild_id"])
    if guild is not None and guild.get_role(row["role_id"]) is None:
        await db.role_expired(row["id"])     # the role itself is gone
        return False
    # Gone members are tried again: Moddy may give their roles back on return.
    member = await get_or_fetch_member(guild, row["member_id"]) if guild else None
    if member is None or role_assignment_problem(guild, row["role_id"]) is not None:
        await db.role_expired(row["id"], retry=RETRY)
        return False
    try:
        await member.remove_roles(discord.Object(id=row["role_id"]),
                                  reason=f"Moddy Economy: purchase #{row['id']} is over")
    except discord.HTTPException as exc:
        logger.info("Role of purchase %s not taken back: %s", row["id"], exc)
        await db.role_expired(row["id"], retry=RETRY)
        return False
    await db.role_expired(row["id"])
    return True


async def settle_interrupted(bot) -> None:
    """Purchases Moddy was stopped in the middle of: done when the member has
    the role, refunded otherwise."""
    for row in await bot.db.economy.interrupted():
        try:
            guild = bot.get_guild(row["guild_id"])
            if guild is None:
                continue
            member = await get_or_fetch_member(guild, row["member_id"])
            has_it = member is not None and any(r.id == row["role_id"] for r in member.roles)
            await bot.db.economy.settle(guild.id, row["id"], refund=not has_it)
        except Exception:  # noqa: BLE001
            logger.warning("Interrupted purchase %s", row["id"], exc_info=True)
