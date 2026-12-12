"""`/dev shades tier <guild> <1-5|auto> [hours]` — force a server's tier (P1-09 §5.6).

The forced tier is a Redis key with its own expiry (``gateway/llm/tiers.py``
``force_key``): it always ends by itself (24 h by default, 7 days at most).
``auto`` clears it. Safety roles (moderation, judge) are never degraded.
"""

from __future__ import annotations

from staff.commands.dev.shades._shared import DEFAULT_FORCE_S, GROUP, GROUP_DESCRIPTION, llm_of
from staff.framework import CommandType, SlashOption, StaffCommand, design, parse_guild_id, staff_command
from utils.i18n import t

CHOICES = ["1", "2", "3", "4", "5", "auto"]


@staff_command
class ShadesTierCommand(StaffCommand):
    command_type = CommandType.DEV
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "tier"
    description = "Force a server's usage tier for a while (auto = back to the budget)."
    options = [
        SlashOption("guild", "string", "The server id.", required=True),
        SlashOption("tier", "string", "1 (full) … 5 (pause), or auto.", required=True,
                    choices=CHOICES),
        SlashOption("hours", "integer", "How long (default 24, max 168)."),
    ]
    defer = True

    def parse_message(self, raw: str) -> dict:
        parts = (raw or "").split()
        return {"guild": parts[0] if parts else None,
                "tier": parts[1].lower() if len(parts) > 1 else None,
                "hours": int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None}

    async def execute(self, ctx):
        locale = ctx.locale
        usage = "d.shades tier <guild_id> <1-5|auto> [hours]"
        guild_id = parse_guild_id(str(ctx.opt("guild") or ""))
        choice = str(ctx.opt("tier") or "").lower()
        if not guild_id or choice not in CHOICES:
            await ctx.send(view=design.invalid_usage(locale, usage))
            return
        hours = ctx.opt("hours")
        seconds = int(hours) * 3600 if hours else DEFAULT_FORCE_S
        llm = llm_of(ctx.bot)
        if llm is None or not hasattr(llm, "force_tier"):
            await ctx.send(view=design.error(t("staff.dev.shades.tier.failed_title", locale=locale),
                                             t("staff.dev.shades.inspect.llm_unavailable",
                                               locale=locale)))
            return
        tier = None if choice == "auto" else int(choice)
        if not await llm.force_tier(guild_id, tier, seconds):
            await ctx.send(view=design.error(t("staff.dev.shades.tier.failed_title", locale=locale),
                                             t("staff.dev.shades.tier.failed", locale=locale)))
            return
        if tier is None:
            body = t("staff.dev.shades.tier.cleared", locale=locale, guild=f"`{guild_id}`")
        else:
            ttl = await llm.forced_tier_ttl(guild_id) or seconds
            body = t("staff.dev.shades.tier.forced", locale=locale, guild=f"`{guild_id}`",
                     tier=f"`{tier}`", hours=f"`{round(ttl / 3600, 1)}`")
        await ctx.send(view=design.success(t("staff.dev.shades.tier.title", locale=locale), body))
