"""`/dev cogs` — the loaded cogs, and turning one off or on without a restart."""

from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from utils import emojis
from utils.i18n import t

ACTIONS = ("list", "disable", "enable")


@staff_command
class CogsCommand(StaffCommand):
    command_type = CommandType.DEV
    name = "cogs"
    description = "List the cogs, turn one off or on."
    options = [
        SlashOption("action", "string", "What to do. Default: list.", default="list",
                    choices=list(ACTIONS)),
        SlashOption("cog", "string", "Cog name (to turn one off or on)."),
    ]

    def parse_message(self, raw: str) -> dict:
        """``d.cogs``, ``d.cogs disable <Cog>``, ``d.cogs enable <Cog>``."""
        parts = (raw or "").split()
        return {"action": parts[0].lower() if parts else "list",
                "cog": parts[1] if len(parts) > 1 else None}

    async def execute(self, ctx):
        locale = ctx.locale
        action, cog = ctx.opt("action", "list"), (ctx.opt("cog") or "").strip()
        if action not in ACTIONS or (action != "list" and not cog):
            await ctx.send(view=design.invalid_usage(locale, "d.cogs [disable|enable <Cog>]"))
            return

        manager = ctx.bot.get_cog("CogManager")
        if action == "list":
            await ctx.send(view=self._list(ctx.bot, manager, locale))
            return
        if not manager:
            await ctx.send(view=design.error(
                t("staff.common.error.title", locale=locale),
                t("staff.dev.cogmanager_missing", locale=locale)))
            return

        ok, result = await (manager.disable_cog if action == "disable" else manager.enable_cog)(cog)
        text = t(f"staff.dev.cogs.result.{result}", locale=locale, cog=f"`{cog}`")
        if ok:
            await ctx.send(view=design.success(t(f"staff.dev.{action}.title", locale=locale), text))
        else:
            await ctx.send(view=design.error(t(f"staff.dev.{action}.fail_title", locale=locale), text))

    @staticmethod
    def _list(bot, manager, locale: str):
        disabled = manager.disabled_cogs if manager else set()
        names = sorted(bot.cogs)
        # The ones turned off first: they are what one comes to check.
        off = [f"{emojis.UNDONE} `{name}`" for name in names if name in disabled]
        on = [f"`{name}`" for name in names if name not in disabled]
        return design.panel(
            "developer", t("staff.dev.cogs.title", locale=locale),
            f"**{t('staff.dev.cogs.total', locale=locale, count=len(names))}**",
            emoji=emojis.COMMANDS,
            fields=[
                {"name": f"{t('staff.dev.cogs.disabled', locale=locale)} (`{len(off)}`)",
                 "value": "\n".join(off) or f"-# {t('staff.team.none', locale=locale)}"},
                {"name": f"{t('staff.dev.cogs.enabled', locale=locale)} (`{len(on)}`)",
                 "value": " ".join(on) or f"-# {t('staff.dev.cogs.none', locale=locale)}"},
            ])
