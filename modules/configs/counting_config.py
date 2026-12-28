"""
Configuration UI for the Counting module: the channel, the goal, the weekly and
milestone roles, and the count itself (to take over a game started with another
bot).
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from core.counting import rules as core
from modules.configs._common import (
    ack,
    check_guild_perms,
    config_state,
    crumb,
    module_manage_button,
    open_main_config,
    quote,
    say,
    show,
    state_accent,
)
from modules.counting import MODULE_ID
from utils.counting_icons import week_icon
from utils.emojis import ADD, BACK, EDIT, ERROR, NUMBERS, REQUIRED_FIELDS, SAVE, UNDONE
from utils.i18n import i18n, t

_CID = "moddy:counting:config"
_P = "modules.counting.config"


def _saved(config: Optional[Dict[str, Any]]) -> bool:
    return bool(config and config.get("channel_id"))


def _digits(value: str) -> Optional[int]:
    """A number typed in a modal; spaces allowed (``12 000``)."""
    text = "".join(value.split())
    return int(text) if text.isascii() and text.isdigit() else None


class CountingConfigView(BaseView):
    """Counting configuration panel.

    Persistent: yes. Auth: Manage Server, re-checked on every click.
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None,
                 user_id: Optional[int] = None, locale: str = "en-US",
                 current_config: Optional[Dict[str, Any]] = None,
                 count_state: Optional[Dict[str, Any]] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        self.has_existing_config = _saved(current_config)
        self.current_config = {**core.default_config(), **(current_config or {})}
        self.working_config = dict(self.current_config)
        self.has_changes = False
        self.count_state = count_state or {"current": 0}
        self._build_view()

    @classmethod
    async def open(cls, bot, guild_id: int, user_id: int, locale: str,
                   current_config: Optional[Dict[str, Any]]) -> "CountingConfigView":
        """The panel with where the count stands (read from the database)."""
        state = await bot.db.counting.state(guild_id) if _saved(current_config) else None
        return cls(bot, guild_id, user_id, locale, current_config, state)

    def _text(self, key: str, **values) -> str:
        return t(f"{_P}.{key}", locale=self.locale, **values)

    def _heading(self, key: str, *, required: bool = False) -> str:
        mark = REQUIRED_FIELDS if required else ""
        return (f"**{self._text(f'{key}.title')}**{mark}\n"
                f"-# {self._text(f'{key}.description')}")

    def _build_view(self):
        self.clear_items()
        # Registration shell (self.bot is None): render every conditional
        # component so discord.py learns each custom_id.
        is_shell = self.bot is None
        settings = core.normalize(self.working_config)
        state = config_state(self.current_config) if self.has_existing_config else None

        container = ui.Container(accent_colour=state_accent(state))
        container.add_item(crumb(self.locale, MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {NUMBERS} {self._text('title')}"))
        container.add_item(ui.TextDisplay(self._text("description")))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        channel = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text], min_values=0, max_values=1,
            placeholder=self._text("channel.placeholder"), custom_id=f"{_CID}:channel")
        if settings["channel_id"]:
            channel.default_values = [discord.Object(id=settings["channel_id"])]
        channel.callback = self.on_channel
        container.add_item(ui.TextDisplay(self._heading("channel", required=True)))
        container.add_item(ui.ActionRow(channel))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        self._add_goal(container, settings["goal"])
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        self._add_weekly(container, settings["weekly_role_id"])
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        self._add_milestones(container, settings["milestones"], is_shell)

        # The count itself is no setting: it moves by playing, or through this.
        if (self.has_existing_config and not self.has_changes) or is_shell:
            set_count = ui.Button(
                emoji=discord.PartialEmoji.from_str(EDIT),
                label=self._text("count.button"),
                style=discord.ButtonStyle.secondary,
                custom_id=f"{_CID}:set_count")
            set_count.callback = self.on_set_count
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.Section(ui.TextDisplay(
                f"**{self._text('count.title')}**\n" + quote(self._text(
                    "count.value", current=self.count_state["current"],
                    next=self.count_state["current"] + 1))), accessory=set_count))

        self.add_item(container)
        self._add_action_buttons(is_shell)

    def _add_goal(self, container: ui.Container, goal: Optional[int]) -> None:
        button = ui.Button(
            emoji=discord.PartialEmoji.from_str(EDIT), label=self._text("goal.button"),
            style=discord.ButtonStyle.secondary, custom_id=f"{_CID}:set_goal")
        button.callback = self.on_set_goal
        value = self._text("goal.value", goal=goal) if goal else self._text("goal.none")
        container.add_item(ui.Section(
            ui.TextDisplay(f"{self._heading('goal')}\n{quote(value)}"), accessory=button))

    def _add_weekly(self, container: ui.Container, role_id: Optional[int]) -> None:
        role = ui.RoleSelect(
            min_values=0, max_values=1, placeholder=self._text("weekly.placeholder"),
            custom_id=f"{_CID}:weekly_role")
        if role_id:
            role.default_values = [discord.Object(id=role_id)]
        role.callback = self.on_weekly_role
        container.add_item(ui.TextDisplay(week_icon() + self._heading("weekly")))
        container.add_item(ui.ActionRow(role))

    def _add_milestones(self, container: ui.Container, milestones, is_shell: bool) -> None:
        container.add_item(ui.TextDisplay(self._heading("milestones")))
        if milestones:
            container.add_item(ui.TextDisplay(quote("\n".join(
                self._text("milestones.line", count=m["count"], role=f"<@&{m['role_id']}>")
                for m in milestones))))
        add = ui.Button(
            emoji=discord.PartialEmoji.from_str(ADD), label=self._text("milestones.add"),
            style=discord.ButtonStyle.secondary, custom_id=f"{_CID}:add_milestone",
            disabled=len(milestones) >= core.MAX_MILESTONES and not is_shell)
        add.callback = self.on_add_milestone
        container.add_item(ui.ActionRow(add))
        if milestones or is_shell:
            remove = ui.Select(
                custom_id=f"{_CID}:remove_milestone",
                placeholder=self._text("milestones.remove"),
                options=[discord.SelectOption(
                    value=str(m["count"]),
                    label=self._text("milestones.option", count=m["count"]))
                    for m in milestones] or [discord.SelectOption(label="-", value="0")])
            remove.callback = self.on_remove_milestone
            container.add_item(ui.ActionRow(remove))

    def _add_action_buttons(self, is_shell: bool):
        row = ui.ActionRow()

        back = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t("modules.config.buttons.back", locale=self.locale),
            style=discord.ButtonStyle.secondary, custom_id=f"{_CID}:back",
            disabled=self.has_changes)
        back.callback = self.on_back
        row.add_item(back)

        if self.has_changes or is_shell:
            save = ui.Button(
                emoji=discord.PartialEmoji.from_str(SAVE),
                label=t("modules.config.buttons.save", locale=self.locale),
                style=discord.ButtonStyle.success, custom_id=f"{_CID}:save")
            save.callback = self.on_save
            row.add_item(save)
            cancel = ui.Button(
                emoji=discord.PartialEmoji.from_str(UNDONE),
                label=t("modules.config.buttons.cancel", locale=self.locale),
                style=discord.ButtonStyle.danger, custom_id=f"{_CID}:cancel")
            cancel.callback = self.on_cancel
            row.add_item(cancel)

        if not self.has_changes and self.has_existing_config:
            row.add_item(module_manage_button(
                MODULE_ID, self.locale, state=config_state(self.current_config)))
        self.add_item(row)

    # ----------------------------------------------------------------- #
    # Persistence helpers
    # ----------------------------------------------------------------- #

    async def draft(self, interaction: discord.Interaction) -> Dict[str, Any]:
        """Working copy to change — from memory when live, from the DB otherwise."""
        if self.bot is not None and self.guild_id == interaction.guild_id:
            return dict(self.working_config)
        saved = await interaction.client.module_manager.get_module_config(
            interaction.guild_id, MODULE_ID)
        return {**core.default_config(), **(saved or {})}

    async def redraw(self, interaction: discord.Interaction,
                     working_config: Optional[Dict[str, Any]] = None) -> None:
        """Always a NEW instance: ``self`` may be the shared shell."""
        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, MODULE_ID)
        view = await CountingConfigView.open(
            bot, interaction.guild_id, interaction.user.id,
            i18n.get_user_locale(interaction), saved)
        if working_config is not None:
            view.working_config = working_config
            view.has_changes = True
            view._build_view()
        await show(interaction, view)

    async def _set(self, interaction: discord.Interaction, key: str, value: Any) -> None:
        await ack(interaction)
        draft = await self.draft(interaction)
        draft[key] = value
        await self.redraw(interaction, draft)

    # ----------------------------------------------------------------- #
    # Callbacks
    # ----------------------------------------------------------------- #

    async def on_channel(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        await self._set(interaction, "channel_id", int(values[0]) if values else None)

    async def on_weekly_role(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        await self._set(interaction, "weekly_role_id", int(values[0]) if values else None)

    async def on_set_goal(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        draft = await self.draft(interaction)
        await interaction.response.send_modal(GoalModal(
            self, i18n.get_user_locale(interaction), core.normalize(draft)["goal"]))

    async def on_add_milestone(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await interaction.response.send_modal(
            MilestoneModal(self, i18n.get_user_locale(interaction)))

    async def on_remove_milestone(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        if not values:
            return
        await ack(interaction)
        draft = await self.draft(interaction)
        draft["milestones"] = [m for m in core.normalize(draft)["milestones"]
                               if str(m["count"]) != values[0]]
        await self.redraw(interaction, draft)

    async def on_set_count(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        state = await interaction.client.db.counting.state(interaction.guild_id)
        await interaction.response.send_modal(
            SetCountModal(self, i18n.get_user_locale(interaction), state))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await open_main_config(interaction)

    async def on_save(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        locale = i18n.get_user_locale(interaction)
        success, error = await interaction.client.module_manager.save_module_config(
            interaction.guild_id, MODULE_ID, await self.draft(interaction),
            actor_id=interaction.user.id)
        if success:
            await self.redraw(interaction)
            await say(interaction, t("modules.config.save.success", locale=locale))
        else:
            await say(interaction, t("modules.config.save.error", locale=locale, error=error))

    async def on_cancel(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        await self.redraw(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())


class MilestoneModal(BaseModal):
    """A role for the members who counted enough numbers."""

    def __init__(self, panel: CountingConfigView, locale: str):
        super().__init__(title=t(f"{_P}.modal.milestone_title", locale=locale)[:45],
                         timeout=None)
        self.panel, self.locale = panel, locale
        self.count = ui.TextInput(max_length=9, required=True, placeholder="100")
        self.role = ui.RoleSelect(min_values=1, max_values=1, required=True)
        self.add_item(ui.Label(
            text=t(f"{_P}.modal.count", locale=locale)[:45],
            description=t(f"{_P}.modal.count_hint", locale=locale)[:100],
            component=self.count))
        self.add_item(ui.Label(text=t(f"{_P}.modal.role", locale=locale)[:45],
                               component=self.role))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        count = _digits(self.count.value)
        if count is None or not 1 <= count <= core.MAX_MILESTONE:
            await say(interaction, f"{ERROR} " + t(
                f"{_P}.modal.invalid", locale=self.locale, min=1, max=core.MAX_MILESTONE))
            return
        draft = await self.panel.draft(interaction)
        others = [m for m in core.normalize(draft)["milestones"] if m["count"] != count]
        others.append({"count": count, "role_id": self.role.values[0].id})
        draft["milestones"] = sorted(others, key=lambda m: m["count"])
        await self.panel.redraw(interaction, draft)


class GoalModal(BaseModal):
    """The number the server aims for; empty: none."""

    def __init__(self, panel: CountingConfigView, locale: str, goal: Optional[int]):
        super().__init__(title=t(f"{_P}.modal.goal_title", locale=locale)[:45], timeout=None)
        self.panel, self.locale = panel, locale
        self.goal = ui.TextInput(default=str(goal) if goal else None, max_length=13,
                                 required=False, placeholder="10000")
        self.add_item(ui.Label(
            text=t(f"{_P}.modal.goal", locale=locale)[:45],
            description=t(f"{_P}.modal.goal_hint", locale=locale)[:100],
            component=self.goal))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        typed = self.goal.value.strip()
        goal = _digits(typed) if typed else None
        if typed and (goal is None or not 1 <= goal <= core.MAX_COUNT):
            await say(interaction, f"{ERROR} " + t(
                f"{_P}.modal.invalid", locale=self.locale, min=1, max=core.MAX_COUNT))
            return
        draft = await self.panel.draft(interaction)
        draft["goal"] = goal
        await self.panel.redraw(interaction, draft)


class SetCountModal(BaseModal):
    """Where the count stands, typed by hand (a game taken over from another bot)."""

    def __init__(self, panel: CountingConfigView, locale: str, state: Dict[str, Any]):
        super().__init__(title=t(f"{_P}.modal.count_title", locale=locale)[:45], timeout=None)
        self.panel, self.locale = panel, locale
        self.current = ui.TextInput(default=str(state["current"]), max_length=13, required=True)
        self.add_item(ui.Label(
            text=t(f"{_P}.modal.current", locale=locale)[:45],
            description=t(f"{_P}.modal.current_hint", locale=locale)[:100],
            component=self.current))

    async def on_submit(self, interaction: discord.Interaction):
        from actions.adapters.slash import result_view, run_interaction

        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        current = _digits(self.current.value)
        if current is None or current > core.MAX_COUNT:
            await say(interaction, f"{ERROR} " + t(
                f"{_P}.modal.invalid", locale=self.locale, min=0, max=core.MAX_COUNT))
            return
        result = await run_interaction(interaction, "counting.set_count", current=current)
        if not result.ok:
            await say(interaction, view=result_view(result, self.locale))
            return
        await self.panel.redraw(interaction)
        await say(interaction, view=result_view(result, self.locale))
