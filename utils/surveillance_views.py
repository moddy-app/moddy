"""Surveillance cards: the setup card (persistent), the forum post cards, the list.

The setup card holds nothing: the choices live in the draft row, so it works
after a restart. Only the person who opened it may use it.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from config import COLORS
from core.surveillance import config as core
from core.surveillance import events
from utils.emojis import DONE, PLAY, SURVEILLANCE, UNDONE, log_emoji
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.surveillance.views")

_P = "modules.surveillance"


def _stamp(moment, style: str = "f") -> str:
    return f"<t:{int(moment.timestamp())}:{style}>"


def _action_emoji(action: str) -> Optional[discord.PartialEmoji]:
    name = events.ACTION_ICONS.get(action)
    return discord.PartialEmoji.from_str(log_emoji(name)) if name else None


def _action_names(actions: List[str], mode: str, locale: str) -> str:
    if set(actions) >= set(events.actions_for_mode(mode)):
        return t(f"{_P}.actions.all", locale=locale)
    return ", ".join(t(f"{_P}.actions.{a}", locale=locale) for a in actions)


def _mode_line(row: Dict[str, Any], locale: str) -> str:
    key = "ping" if row["mode"] == core.MODE_PING else (
        "forum_ping" if row["ping"] else "forum")
    return t(f"{_P}.mode_line.{key}", locale=locale)


# --------------------------------------------------------------------------- #
# Forum post
# --------------------------------------------------------------------------- #

def opening_card(row: Dict[str, Any], member, locale: str) -> ui.LayoutView:
    name = f"**{discord.utils.escape_markdown(member.display_name)}** " if member else ""
    lines = [
        f"**{t(f'{_P}.post.member', locale=locale)}:** {name}<@{row['target_id']}> "
        f"`{row['target_id']}`",
        f"**{t(f'{_P}.post.opened_by', locale=locale)}:** <@{row['opened_by']}>",
        f"**{t(f'{_P}.post.reason', locale=locale)}:** "
        f"{discord.utils.escape_markdown(row['reason'])}",
        f"**{t(f'{_P}.post.actions', locale=locale)}:** {_action_names(row['actions'], row['mode'], locale)}",
    ]
    if row.get("ends_at"):
        lines.append(f"**{t(f'{_P}.post.ends', locale=locale)}:** {_stamp(row['ends_at'])}")
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(
        ui.TextDisplay(f"### {SURVEILLANCE} {t(f'{_P}.post.title', locale=locale)}"),
        ui.TextDisplay("\n".join(lines)),
        accent_colour=COLORS["warning"]))
    return view


def status_card(status: str, actor_id: Optional[int], locale: str) -> ui.LayoutView:
    if actor_id:
        text = t(f"{_P}.status.{status}", locale=locale, moderator=f"<@{actor_id}>")
    else:
        text = t(f"{_P}.status.ended_auto", locale=locale)
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(ui.TextDisplay(text), accent_colour=COLORS["neutral"]))
    return view


def list_card(rows: List[Dict[str, Any]], locale: str) -> ui.LayoutView:
    container = ui.Container(accent_colour=COLORS["primary"])
    container.add_item(ui.TextDisplay(f"### {SURVEILLANCE} {t(f'{_P}.list.title', locale=locale)}"))
    if not rows:
        container.add_item(ui.TextDisplay(t(f"{_P}.list.empty", locale=locale)))
    blocks = []
    for row in rows[:core.MAX_ACTIVE]:
        state = t(f"{_P}.tags.{row['status']}", locale=locale)
        line = (f"<@{row['target_id']}> · **{state}**\n"
                f"-# {_mode_line(row, locale)} · "
                f"{t(f'{_P}.list.ends', locale=locale, date=_stamp(row['ends_at'], 'R'))}")
        if row.get("thread_id"):
            line += f" · <#{row['thread_id']}>"
        blocks.append(line)
    if blocks:
        container.add_item(ui.TextDisplay("\n".join(blocks)[:3800]))
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    return view


# --------------------------------------------------------------------------- #
# Setup card
# --------------------------------------------------------------------------- #

async def options_for(bot, guild, row: Dict[str, Any]) -> Dict[str, Any]:
    """What this server lets a surveillance do, and the choices made so far."""
    service = bot.surveillance
    module = await service.module(guild.id)
    settings = module.settings if module else core.default_config()
    roles = service.ping_roles(guild, settings)
    forum = guild.get_channel(settings["forum_channel_id"] or 0)
    logs = await service.logs_module(guild.id)
    can_ping_logs = bool(roles) and service.logs_that_ping(
        logs, events.actions_for_mode(core.MODE_PING))
    modes = []
    if can_ping_logs:
        modes.append(core.MODE_PING)
    if isinstance(forum, discord.ForumChannel):
        modes.append(core.MODE_FORUM)
    mode = row["mode"] if row["mode"] in modes else (modes[-1] if modes else core.MODE_FORUM)
    actions = events.clean_actions(row["actions"], mode)
    return {"modes": modes, "mode": mode, "actions": actions, "roles": roles,
            "ping": bool(row["ping"]) and bool(roles),
            "logs": logs is not None, "forum": forum}


class SetupView(BaseView):
    """The private card of ``/surveillance open``. Persistent through its items."""

    __persistent__ = True

    def __init__(self, row: Optional[Dict[str, Any]] = None,
                 options: Optional[Dict[str, Any]] = None, locale: str = "en-US"):
        super().__init__()
        draft = row["id"] if row else 0
        options = options or {"modes": [core.MODE_PING, core.MODE_FORUM], "mode": "forum",
                              "actions": list(events.ALL_ACTIONS), "roles": [],
                              "ping": False, "logs": True, "forum": None}
        loc = locale
        mode = options["mode"]
        container = ui.Container(accent_colour=COLORS["primary"])
        container.add_item(ui.TextDisplay(f"### {SURVEILLANCE} {t(f'{_P}.setup.title', locale=loc)}"))
        if row:
            days = t(f"{_P}.setup.days", locale=loc, days=row["duration_days"])
            container.add_item(ui.TextDisplay(
                f"<@{row['target_id']}> · {days}\n"
                f"-# {discord.utils.escape_markdown(row['reason'])}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        if len(options["modes"]) > 1:
            container.add_item(ui.TextDisplay(f"**{t(f'{_P}.setup.mode', locale=loc)}**"))
            container.add_item(ui.ActionRow(SetupMode(draft, options["modes"], mode, loc)))
        elif mode == core.MODE_FORUM:
            key = "forum_only" if options["logs"] else "forum_only_no_logs"
            container.add_item(ui.TextDisplay(f"-# {t(f'{_P}.setup.{key}', locale=loc)}"))

        container.add_item(ui.TextDisplay(f"**{t(f'{_P}.setup.actions', locale=loc)}**"))
        container.add_item(ui.ActionRow(
            SetupActions(draft, mode, options["actions"], loc)))

        if mode == core.MODE_PING:
            container.add_item(ui.TextDisplay(
                f"-# {t(f'{_P}.setup.ping_note', locale=loc, roles=_roles(options))}"))
        elif options["roles"]:
            container.add_item(ui.TextDisplay(f"**{t(f'{_P}.setup.ping', locale=loc)}**"))
            container.add_item(ui.ActionRow(
                SetupPing(draft, options["ping"], ", ".join(r.name for r in options["roles"]), loc)))

        self.add_item(container)
        self.add_item(ui.ActionRow(SetupStart(draft, loc), SetupCancel(draft, loc)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(SetupMode, SetupActions, SetupPing, SetupStart, SetupCancel)


def _roles(options) -> str:
    return " ".join(r.mention for r in options["roles"]) or "@"


async def _draft(interaction: discord.Interaction, draft_id: int) -> Optional[Dict[str, Any]]:
    """The draft behind a click, only for who opened it. Answers when refused."""
    if not interaction.response.is_done():
        await interaction.response.defer()
    row = await interaction.client.db.get_surveillance(draft_id)
    locale = i18n.get_user_locale(interaction)
    if (row is None or row["status"] != "draft" or row["guild_id"] != interaction.guild_id
            or row["opened_by"] != interaction.user.id):
        from utils.errors import build_error_card
        await interaction.followup.send(view=build_error_card(
            t(f"{_P}.errors.title", locale=locale),
            t(f"{_P}.errors.expired", locale=locale), severity="warning"), ephemeral=True)
        return None
    return row


async def _save(interaction: discord.Interaction, row: Dict[str, Any], **changes) -> None:
    """Store a choice and redraw the card."""
    bot = interaction.client
    row = {**row, **changes}
    options = await options_for(bot, interaction.guild, row)
    await bot.db.update_surveillance_draft(
        row["id"], mode=options["mode"], ping=options["ping"], actions=options["actions"])
    await interaction.edit_original_response(
        view=SetupView(row, options, i18n.get_user_locale(interaction)))


class SetupMode(ui.DynamicItem[ui.Select], template=r"moddy:surveillance:mode:(?P<id>\d+)"):
    def __init__(self, draft_id: int, modes=None, mode: str = "forum", locale: str = "en-US"):
        self.draft_id = draft_id
        modes = modes or [core.MODE_PING, core.MODE_FORUM]
        super().__init__(ui.Select(
            custom_id=f"moddy:surveillance:mode:{draft_id}",
            options=[discord.SelectOption(
                value=m, label=t(f"{_P}.setup.modes.{m}", locale=locale)[:100],
                description=t(f"{_P}.setup.modes.{m}_description", locale=locale)[:100],
                default=m == mode) for m in modes]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        row = await _draft(interaction, self.draft_id)
        if row:
            # Actions are shared by both modes: keep the choice, all if none.
            await _save(interaction, row, mode=self.item.values[0])


class SetupActions(ui.DynamicItem[ui.Select],
                   template=r"moddy:surveillance:actions:(?P<id>\d+)"):
    def __init__(self, draft_id: int, mode: str = "forum", chosen=None, locale: str = "en-US"):
        self.draft_id = draft_id
        available = events.actions_for_mode(mode)
        chosen = set(chosen if chosen is not None else available)
        super().__init__(ui.Select(
            custom_id=f"moddy:surveillance:actions:{draft_id}",
            min_values=1, max_values=len(available),
            options=[discord.SelectOption(
                value=a, label=t(f"{_P}.actions.{a}", locale=locale)[:100],
                emoji=_action_emoji(a),
                default=a in chosen) for a in available]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        values = list(interaction.data.get("values") or [])
        row = await _draft(interaction, self.draft_id)
        if row:
            await _save(interaction, row, actions=values)


class SetupPing(ui.DynamicItem[ui.Select], template=r"moddy:surveillance:ping:(?P<id>\d+)"):
    def __init__(self, draft_id: int, ping: bool = False, roles: str = "",
                 locale: str = "en-US"):
        self.draft_id = draft_id
        super().__init__(ui.Select(
            custom_id=f"moddy:surveillance:ping:{draft_id}",
            options=[
                discord.SelectOption(
                    value="no", label=t(f"{_P}.setup.ping_no", locale=locale)[:100],
                    default=not ping),
                discord.SelectOption(
                    value="yes",
                    label=t(f"{_P}.setup.ping_yes", locale=locale, roles=roles)[:100],
                    default=ping),
            ]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        values = interaction.data.get("values") or []
        row = await _draft(interaction, self.draft_id)
        if row:
            await _save(interaction, row, ping=values == ["yes"])


class SetupStart(ui.DynamicItem[ui.Button], template=r"moddy:surveillance:start:(?P<id>\d+)"):
    def __init__(self, draft_id: int, locale: str = "en-US"):
        self.draft_id = draft_id
        super().__init__(ui.Button(
            custom_id=f"moddy:surveillance:start:{draft_id}",
            label=t(f"{_P}.setup.start", locale=locale)[:80],
            emoji=discord.PartialEmoji.from_str(PLAY), style=discord.ButtonStyle.success))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        from actions.adapters.slash import result_view, run_interaction

        row = await _draft(interaction, self.draft_id)
        if not row:
            return
        options = await options_for(interaction.client, interaction.guild, row)
        result = await run_interaction(
            interaction, "surveillance.open", user_id=row["target_id"], draft_id=row["id"],
            mode=options["mode"], ping=options["ping"], actions=options["actions"])
        locale = i18n.get_user_locale(interaction)
        if result.status != "ok":
            await interaction.followup.send(view=result_view(result, locale), ephemeral=True)
            return
        await interaction.edit_original_response(view=started_card(result.native, locale))


def started_card(row: Dict[str, Any], locale: str) -> ui.LayoutView:
    lines = [t(f"{_P}.started.body", locale=locale, user=f"<@{row['target_id']}>",
               date=_stamp(row["ends_at"])),
             f"-# {_mode_line(row, locale)}"]
    if row.get("thread_id"):
        lines.append(f"<#{row['thread_id']}>")
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(
        ui.TextDisplay(f"### {DONE} {t(f'{_P}.started.title', locale=locale)}"),
        ui.TextDisplay("\n".join(lines)), accent_colour=COLORS["success"]))
    return view


class SetupCancel(ui.DynamicItem[ui.Button],
                  template=r"moddy:surveillance:cancel:(?P<id>\d+)"):
    def __init__(self, draft_id: int, locale: str = "en-US"):
        self.draft_id = draft_id
        super().__init__(ui.Button(
            custom_id=f"moddy:surveillance:cancel:{draft_id}",
            label=t("modules.config.buttons.cancel", locale=locale)[:80],
            emoji=discord.PartialEmoji.from_str(UNDONE), style=discord.ButtonStyle.secondary))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        row = await _draft(interaction, self.draft_id)
        if not row:
            return
        await interaction.client.db.delete_surveillance(row["id"])
        locale = i18n.get_user_locale(interaction)
        view = ui.LayoutView(timeout=None)
        view.add_item(ui.Container(ui.TextDisplay(t(f"{_P}.setup.cancelled", locale=locale))))
        await interaction.edit_original_response(view=view)
