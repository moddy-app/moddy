"""`mod.altguard.link` — a verification link that accepts a VPN.

For someone whose network blocks the verification site: without a VPN the page
does not load, with one the service refuses it. Everything else is checked as
usual (unlike `mod.altguard.verify`, which checks nothing).
"""

import logging

from services.altguard_client import AltGuardError
from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from staff.commands.mod.altguard._shared import (
    GROUP, GROUP_DESCRIPTION, PERMISSION, resolve_module, resolve_target,
)
from utils.altguard_views import format_member_name, parse_expiry
from utils.emojis import LINK
from utils.i18n import t

logger = logging.getLogger("moddy.staff.altguard")


@staff_command
class AltGuardLinkCommand(StaffCommand):
    command_type = CommandType.MODERATOR
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "link"
    permission = PERMISSION
    description = "Create an AltGuard verification link that accepts a VPN."
    options = [
        SlashOption("user", "string", "User id or mention.", required=True),
        SlashOption("guild", "string", "Server id where the member is gated.", required=True),
    ]

    def parse_message(self, raw: str) -> dict:
        parts = (raw or "").split()
        return {"user": parts[0] if parts else "", "guild": parts[1] if len(parts) > 1 else ""}

    async def execute(self, ctx):
        guild, member, error = await resolve_target(ctx)
        if error:
            await ctx.send(view=error)
            return

        module, error = await resolve_module(ctx, guild.id)
        if error:
            await ctx.send(view=error)
            return

        who = {
            "name": await format_member_name(ctx.bot, member),
            "id": member.id,
            "guild": f"`{guild.name}`",
        }
        # The roles are what the server enforces (same rule as the panel).
        if module.has_verified_role(member):
            await ctx.send(view=design.info(
                t("staff.mod.altguard.link_already_title", locale=ctx.locale),
                t("staff.mod.altguard.link_already", locale=ctx.locale, **who),
            ))
            return

        inviter_id = None
        try:
            row = await ctx.bot.db.get_altguard_member(guild.id, member.id)
            inviter_id = (row or {}).get("inviter_id")
        except Exception as e:  # noqa: BLE001 — optional signal
            logger.debug("[AltGuard] Inviter lookup failed for %s: %s", member.id, e)

        client = getattr(ctx.bot, "altguard", None)
        try:
            if client is None:
                raise AltGuardError("not_configured")
            result = await client.create_vpn_link(
                discord_user_id=member.id, guild_id=guild.id, inviter_id=inviter_id)
            url = result.get("url")
            expiry = parse_expiry(result.get("expires_at"))
            if not url or not expiry:
                raise AltGuardError("unexpected_status", "incomplete answer")
        except AltGuardError as e:
            logger.warning("[AltGuard] VPN link failed for %s in guild %s: %s (%s)",
                           member.id, guild.id, e.code, e.message)
            await ctx.send(view=design.error(
                t("staff.mod.altguard.link_failed_title", locale=ctx.locale),
                t("staff.mod.altguard.link_failed", locale=ctx.locale, code=f"`{e.code}`"),
            ))
            return

        await ctx.send(view=design.panel(
            "success",
            t("staff.mod.altguard.link_title", locale=ctx.locale),
            # A code block: one tap to copy, and no preview fetched by Discord.
            t("staff.mod.altguard.link", locale=ctx.locale, url=f"```\n{url}\n```", **who),
            emoji=LINK,
            footer=t("staff.mod.altguard.link_footer", locale=ctx.locale,
                     timestamp=f"<t:{expiry}:R>"),
        ))
