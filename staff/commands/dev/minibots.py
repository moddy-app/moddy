"""`/dev minibots` — health of every mini-bot, and acting on one.

Reads what the mini-bots process publishes (``minibots:status``, every 30 s)
and the presence table (``app_guilds``). An app whose heartbeat is older than
90 s shows as *silent* — the process is down or stuck.

- ``restart <app>``: reconnect that app (new gateway session);
- ``reload <app|*> <guild_id>``: drop its cached modules for one server so the
  next event re-reads the configuration.

Both go through ``minibots:control`` and are idempotent. There is no way to
move a module from here on purpose: a transfer is the server admin's call
(``/config``, or ``/staff server`` → Access for the team).
See docs/features/MINIBOTS.md.
"""

import time

from minibots import status as mstatus
from minibots.ownership import MODDY_APP
from minibots.spec import all_specs, app_display_name, get_spec
from staff.framework import (
    StaffCommand, SlashOption, staff_command, design, CommandType, parse_guild_id,
)
from utils import emojis
from utils.i18n import t

ACTIONS = ("restart", "reload")

_STATE_EMOJIS = {
    mstatus.STATE_READY: emojis.DONE,
    mstatus.STATE_CONNECTING: emojis.LOADING,
    mstatus.STATE_CRASHED: emojis.ERROR,
    mstatus.STATE_SILENT: emojis.WARNING,
    mstatus.STATE_STOPPED: emojis.UNDONE,
    mstatus.STATE_NO_TOKEN: emojis.UNDONE,
}


def app_field(locale: str, app: str, status, guild_count: int, now: float) -> dict:
    state = status.effective_state(now) if status else mstatus.STATE_SILENT
    lines = [
        f"{_STATE_EMOJIS.get(state, emojis.INFO)} **{t('staff.dev.minibots.state', locale=locale)}** "
        f"`{t(f'staff.dev.minibots.states.{state}', locale=locale)}`",
        f"**{t('staff.dev.minibots.guilds', locale=locale)}** `{guild_count}`",
    ]
    if status is not None:
        if status.latency_ms is not None:
            lines.append(f"**{t('staff.dev.minibots.latency', locale=locale)}** `{status.latency_ms}ms`")
        if status.started_at:
            lines.append(f"**{t('staff.dev.minibots.since', locale=locale)}** <t:{int(status.started_at)}:R>")
        if status.restarts:
            lines.append(f"**{t('staff.dev.minibots.restarts', locale=locale)}** `{status.restarts}`")
        if status.last_error and state != mstatus.STATE_READY:
            lines.append(f"**{t('staff.dev.minibots.last_error', locale=locale)}** `{status.last_error[:120]}`")
    return {"name": f"{app_display_name(app)} `{app}`", "value": "\n".join(lines)}


@staff_command
class MinibotsCommand(StaffCommand):
    command_type = CommandType.DEV
    name = "minibots"
    aliases = ("minibot",)
    description = "Health of the mini-bots, restart one, reload its modules."
    defer = True
    options = [
        SlashOption("action", "string", "What to do. Default: status.", default="status",
                    choices=["status", *ACTIONS]),
        SlashOption("app", "string", "Mini-bot id (* = every mini-bot, reload only)."),
        SlashOption("guild_id", "string", "Server id (reload only)."),
    ]

    def parse_message(self, raw: str) -> dict:
        """``d.minibots``, ``d.minibots restart <app>``, ``d.minibots reload <app|*> <guild>``."""
        parts = (raw or "").split()
        return {
            "action": parts[0].lower() if parts else "status",
            "app": parts[1] if len(parts) > 1 else None,
            "guild_id": parts[2] if len(parts) > 2 else None,
        }

    async def execute(self, ctx):
        if ctx.opt("action", "status") == "status":
            await self._status(ctx)
        else:
            await self._control(ctx)

    async def _status(self, ctx):
        bot = ctx.bot
        locale = ctx.locale
        apps, process = await mstatus.read_statuses(getattr(bot, "redis", None))
        counts = {}
        if bot.db:
            try:
                counts = await bot.db.count_guilds_by_app()
            except Exception:
                counts = {}

        known = [spec.id for spec in all_specs()]
        ids = sorted(set(known) | set(apps))
        now = time.time()
        fields = [app_field(locale, app, apps.get(app), counts.get(app, 0), now) for app in ids]

        if process is not None and (now - (process.updated_at or 0)) <= mstatus.STALE_AFTER:
            proc = t("staff.dev.minibots.process", locale=locale,
                     ram=f"`{process.rss_mb if process.rss_mb is not None else '?'} MB`",
                     version=f"`{process.version or '?'}`",
                     since=f"<t:{int(process.started_at or now)}:R>")
        else:
            proc = t("staff.dev.minibots.process_down", locale=locale)

        description = (
            t("staff.dev.minibots.description", locale=locale,
              count=f"`{len(ids)}`", moddy=f"`{counts.get(MODDY_APP, 0)}`")
            + "\n" + proc
        )
        if not ids:
            description += "\n-# " + t("staff.dev.minibots.none", locale=locale)
        await ctx.send(view=design.panel(
            "developer", t("staff.dev.minibots.title", locale=locale), description,
            emoji=emojis.MODDY, fields=fields[:20],
        ))

    async def _control(self, ctx):
        bot = ctx.bot
        locale = ctx.locale
        action = (ctx.opt("action") or "").lower()
        app = (ctx.opt("app") or "").strip()
        usage = "d.minibots <restart|reload> <app|*> [guild_id]"

        if action not in ACTIONS or not app:
            await ctx.send(view=design.invalid_usage(locale, usage))
            return
        if not (app == "*" and action == "reload") and get_spec(app) is None:
            await ctx.send(view=design.error(
                t("staff.dev.minibot.unknown.title", locale=locale),
                t("staff.dev.minibot.unknown.description", locale=locale, app=f"`{app}`")))
            return

        fields = {"app": app}
        if action == "reload":
            guild_id = parse_guild_id(ctx.opt("guild_id") or "")
            if not guild_id:
                await ctx.send(view=design.invalid_usage(locale, usage))
                return
            fields["guild_id"] = str(guild_id)
            kind = mstatus.CTRL_RELOAD_GUILD
        else:
            kind = mstatus.CTRL_RESTART

        redis = getattr(bot, "redis", None)
        listeners = 0
        if redis is not None:
            try:
                listeners = await redis.publish(mstatus.CONTROL_CHANNEL,
                                                mstatus.control_message(kind, **fields))
            except Exception:
                listeners = 0
        if not listeners:
            await ctx.send(view=design.error(
                t("staff.dev.minibot.unreachable.title", locale=locale),
                t("staff.dev.minibot.unreachable.description", locale=locale)))
            return

        name = app_display_name(app) if app != "*" else "*"
        await ctx.send(view=design.success(
            t("staff.dev.minibot.sent.title", locale=locale),
            t(f"staff.dev.minibot.sent.{action}", locale=locale, app=f"`{name}`",
              guild=f"`{fields.get('guild_id', '')}`"),
            emoji=emojis.SYNC))
