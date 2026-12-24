"""`/staff find` — paste an id, get the right card.

A staffer has an id in front of them (a report, a log, a screenshot) and should
not have to know what it is an id *of*. The shape of the text gives the few
things it can be; each one is looked up, and the card it leads to is opened
with the rights that card asks for.
"""

from __future__ import annotations

import logging
import re
from typing import List, Optional, Tuple

from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from staff.framework import cards
from staff.framework.layout import CARDS
from staff.framework.parsing import find_guilds
from utils import emojis
from utils.i18n import t
from utils.moderation_cases import REFERENCE_ALPHABET, REFERENCE_LENGTH

logger = logging.getLogger("moddy.staff.find")

_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
_SNOWFLAKE = re.compile(r"\d{15,20}")
_CODE = re.compile(r"[0-9A-Z]{8}")
_CASE = re.compile(rf"[{re.escape(REFERENCE_ALPHABET)}]{{{REFERENCE_LENGTH}}}")


async def _exists(coro) -> bool:
    try:
        return bool(await coro)
    except Exception as exc:  # noqa: BLE001 - one unreadable table, not the whole search
        logger.debug("find: lookup failed: %s", exc)
        return False


async def _notification(bot, reference: str):
    service = getattr(bot, "notifications", None)
    if service is None:
        return None
    return await service.get(reference) or await service.get_report(reference)


async def identify(bot, text: str) -> Optional[Tuple[str, str]]:
    """``(card, target)`` for an id, ``None`` when nothing has it."""
    text = text.strip()
    db = bot.db

    # An id copied inside something: a mention, a message, a log line.
    if found := _UUID.search(text):
        reference = found.group().lower()
        if await _exists(_notification(bot, reference)):
            return "notif", reference
        if await _exists(db.list_group_cases(reference)):
            return "global", reference
        if await _exists(db.get_altguard_verification(reference)):
            return "altguard", reference
        return None
    if found := _SNOWFLAKE.search(text):
        reference = found.group()
        return ("server" if bot.get_guild(int(reference)) else "user"), reference

    code = text.strip("`# ").upper()
    if _CASE.fullmatch(code) and await _exists(db.get_case_by_reference(code)):
        return "case", code
    if _CODE.fullmatch(code):
        tracker = bot.get_cog("ErrorTracker")
        cached = tracker is not None and any(e["code"] == code for e in tracker.error_cache)
        if cached or await _exists(db.get_error(code)):
            return "error", code
        if await _exists(db.get_interserver_message(code)):
            return "interserver", code
    return None


def _picks(bot, text: str) -> List:
    return find_guilds(bot, text) if len(text.strip()) >= 2 else []


@staff_command
class FindCommand(StaffCommand):
    command_type = CommandType.STAFF
    name = "find"
    aliases = ("search",)
    description = "Paste any id (case, notification, error, user, server…) to open it."
    options = [
        SlashOption("id", "string", "The id, or the name of a server."),
    ]

    async def execute(self, ctx):
        bot, locale = ctx.bot, ctx.locale
        text = (ctx.opt("id") or "").strip()
        if not text:
            view = design.panel(
                "info", t("staff.hub.find.title", locale=locale),
                t("staff.hub.find.description", locale=locale),
                emoji=emojis.SEARCH, accent="primary")
            await ctx.send(view=cards.attach(ctx, view, "find"))
            return

        await ctx.defer()
        found = await identify(bot, text)
        if found is None:
            guilds = _picks(bot, text)
            if len(guilds) > 1:
                from staff.commands.team.server import several_servers
                await ctx.send(view=several_servers(ctx, text, guilds))
                return
            if guilds:
                found = "server", str(guilds[0].id)
        if found is None:
            await ctx.send(view=design.warning(
                t("staff.hub.find.nothing_title", locale=locale),
                t("staff.hub.find.nothing", locale=locale, id=f"`{text[:100]}`")))
            return

        card, target = found
        command = ctx.cog.actions.get(CARDS[card].command)
        reason = "role" if command is None else ctx.access.refusal(
            command.command_type, command.name, command.permission)
        if reason:
            await ctx.send(view=design.permission_denied(locale, reason))
            return
        ctx.options = await cards.card_options(bot, command, card, target, locale)
        await command.execute(ctx)
