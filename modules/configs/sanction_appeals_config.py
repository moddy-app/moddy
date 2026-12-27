"""
Configuration UI for the Sanction Appeals module.

One screen: the forum appeals are posted in, the form (up to five steps of
five questions, each edited in a Modal V2), which sanctions may be appealed,
who decides and who is pinged. A server with a stored configuration is a
server using the module; pausing and deleting are in the "…" menu.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import (
    ack,
    check_guild_perms,
    config_state,
    crumb,
    load_before_modal,
    module_manage_button,
    open_main_config,
    quote,
    show,
    state_accent,
)
from modules.sanction_appeals import (
    CHANNEL_TYPES,
    MAX_PING_ROLES,
    MAX_QUESTIONS,
    MAX_QUESTION_LENGTH,
    MAX_REVIEWER_ROLES,
    MAX_SECTIONS,
    MAX_TITLE_LENGTH,
    MODULE_ID,
    SANCTION_TYPES,
    SanctionAppealsModule,
    normalize_questions,
    normalize_sections,
    normalize_types,
)
from utils.emojis import ADD, BACK, BALANCE, EDIT, SAVE, UNDONE
from utils import sanction_icons
from utils.i18n import i18n, t

_CID = "moddy:sanction_appeals:config"
_P = "modules.sanction_appeals.config"
#: Questions are listed shortened so a full form stays under the text limit.
LISTED_QUESTION = 60


def _default_config(bot, guild_id) -> Dict[str, Any]:
    return SanctionAppealsModule(bot, guild_id).get_default_config()


class SectionModal(BaseModal):
    """One step of the form. No question left = the step is removed."""

    def __init__(self, locale: str, number: int, section: Optional[Dict[str, Any]],
                 callback_func):
        super().__init__(
            title=t(f"{_P}.form.modal_title", locale=locale, number=number)[:45], timeout=None)
        self.callback_func = callback_func
        section = section or {}
        self.title_input = ui.TextInput(
            default=section.get("title") or None, max_length=MAX_TITLE_LENGTH,
            required=False, custom_id=f"{_CID}:section_title")
        self.add_item(ui.Label(
            text=t(f"{_P}.form.modal_name", locale=locale)[:45],
            description=t(f"{_P}.form.modal_name_description", locale=locale)[:100],
            component=self.title_input))
        self.questions_input = ui.TextInput(
            style=discord.TextStyle.paragraph,
            default="\n".join(section.get("questions") or []) or None,
            max_length=MAX_QUESTIONS * (MAX_QUESTION_LENGTH + 1),
            required=False, custom_id=f"{_CID}:section_questions")
        self.add_item(ui.Label(
            text=t(f"{_P}.form.modal_questions", locale=locale)[:45],
            description=t(f"{_P}.form.modal_questions_description", locale=locale,
                          max=MAX_QUESTIONS)[:100],
            component=self.questions_input))

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback_func(
            interaction, (self.title_input.value or "").strip(),
            normalize_questions(self.questions_input.value or ""))


class SanctionAppealsConfigView(BaseView):
    """Sanction Appeals configuration panel.

    Persistent: yes. Auth: Manage Server in the guild, re-checked on every click.
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None,
                 user_id: Optional[int] = None, locale: str = "en-US",
                 current_config: Optional[Dict[str, Any]] = None):
        super().__init__()
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        default = _default_config(bot, guild_id)
        if current_config and current_config.get("forum_channel_id") is not None:
            self.current_config = {**default, **current_config}
            self.has_existing_config = True
        else:
            self.current_config = default
            self.has_existing_config = False
        self.working_config = dict(self.current_config)
        self.has_changes = False
        self._build_view()

    # ----------------------------------------------------------------- render

    def _build_view(self):
        self.clear_items()
        loc = self.locale
        # Registration shell: every conditional component, so discord.py learns
        # each custom_id (docs/guides/PERSISTENT_VIEWS.md).
        shell = self.bot is None
        state = config_state(self.current_config) if self.has_existing_config else None
        container = ui.Container(accent_colour=state_accent(state))
        container.add_item(crumb(loc, MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {BALANCE} {t(f'{_P}.title', locale=loc)}"))
        container.add_item(ui.TextDisplay(t(f"{_P}.description", locale=loc)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        def heading(key: str, **kwargs):
            container.add_item(ui.TextDisplay(
                f"**{t(f'{_P}.{key}.section_title', locale=loc)}**\n"
                f"-# {t(f'{_P}.{key}.section_description', locale=loc, **kwargs)}"))

        heading("forum")
        forum = ui.ChannelSelect(
            placeholder=t(f"{_P}.forum.placeholder", locale=loc),
            channel_types=CHANNEL_TYPES, min_values=0, max_values=1,
            custom_id=f"{_CID}:forum")
        forum_id = self.working_config.get("forum_channel_id")
        if forum_id:
            forum.default_values = [discord.Object(id=int(forum_id))]
        forum.callback = self.on_forum
        container.add_item(ui.ActionRow(forum))

        sections = normalize_sections(self.working_config.get("sections"))
        heading("form", sections=MAX_SECTIONS, questions=MAX_QUESTIONS)
        for number, section in enumerate(sections, start=1):
            lines = [f"**{number}. {discord.utils.escape_markdown(section['title'])}**"]
            for question in section["questions"]:
                if len(question) > LISTED_QUESTION:
                    question = question[:LISTED_QUESTION - 1].rstrip() + "…"
                lines.append(f"- {discord.utils.escape_markdown(question)}")
            container.add_item(ui.TextDisplay(quote("\n".join(lines))))
        if sections or shell:
            edit = ui.Select(
                placeholder=t(f"{_P}.form.edit_placeholder", locale=loc),
                options=[discord.SelectOption(
                    label=f"{i + 1}. {s['title']}"[:100], value=str(i),
                    emoji=discord.PartialEmoji.from_str(EDIT))
                    for i, s in enumerate(sections)]
                or [discord.SelectOption(label="—", value="0")],
                custom_id=f"{_CID}:edit_section")
            edit.callback = self.on_edit_section
            container.add_item(ui.ActionRow(edit))
        add = ui.Button(
            label=t(f"{_P}.form.add", locale=loc), style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(ADD), custom_id=f"{_CID}:add_section",
            disabled=len(sections) >= MAX_SECTIONS)
        add.callback = self.on_add_section
        container.add_item(ui.ActionRow(add))

        heading("types")
        chosen = normalize_types(self.working_config.get("sanction_types"))
        types = ui.Select(
            placeholder=t(f"{_P}.types.placeholder", locale=loc),
            min_values=1, max_values=len(SANCTION_TYPES),
            options=[discord.SelectOption(
                label=t(f"modules.sanction_appeals.types.{value}", locale=loc),
                value=value, default=value in chosen,
                emoji=discord.PartialEmoji.from_str(sanction_icons.icon(value))) for value in SANCTION_TYPES],
            custom_id=f"{_CID}:types")
        types.callback = self.on_types
        container.add_item(ui.ActionRow(types))

        for key, field, cap, callback in (
                ("reviewer_roles", "reviewer_role_ids", MAX_REVIEWER_ROLES, self.on_reviewers),
                ("ping_roles", "ping_role_ids", MAX_PING_ROLES, self.on_pings)):
            heading(key, max=cap)
            select = ui.RoleSelect(
                placeholder=t(f"{_P}.{key}.placeholder", locale=loc),
                min_values=0, max_values=cap, custom_id=f"{_CID}:{key}")
            ids = self.working_config.get(field) or []
            if ids:
                select.default_values = [discord.Object(id=int(r)) for r in ids]
            select.callback = callback
            container.add_item(ui.ActionRow(select))

        self.add_item(container)
        self._add_action_buttons()

    def _add_action_buttons(self):
        loc = self.locale
        row = ui.ActionRow()
        back = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t("modules.config.buttons.back", locale=loc),
            style=discord.ButtonStyle.secondary, custom_id=f"{_CID}:back",
            disabled=self.has_changes)
        back.callback = self.on_back
        row.add_item(back)
        if self.has_changes or self.bot is None:
            save = ui.Button(
                emoji=discord.PartialEmoji.from_str(SAVE),
                label=t("modules.config.buttons.save", locale=loc),
                style=discord.ButtonStyle.success, custom_id=f"{_CID}:save")
            save.callback = self.on_save
            row.add_item(save)
            cancel = ui.Button(
                emoji=discord.PartialEmoji.from_str(UNDONE),
                label=t("modules.config.buttons.cancel", locale=loc),
                style=discord.ButtonStyle.danger, custom_id=f"{_CID}:cancel")
            cancel.callback = self.on_cancel
            row.add_item(cancel)
        if not self.has_changes and self.has_existing_config:
            row.add_item(module_manage_button(
                MODULE_ID, loc, state=config_state(self.current_config)))
        self.add_item(row)

    # ----------------------------------------------------------------- state

    async def _fresh_working_config(self, interaction: discord.Interaction) -> Dict[str, Any]:
        """The working copy: from memory when live, from the database otherwise."""
        if self.bot is not None and self.guild_id == interaction.guild_id:
            return dict(self.working_config)
        config = _default_config(interaction.client, interaction.guild_id)
        saved = await interaction.client.module_manager.get_module_config(
            interaction.guild_id, MODULE_ID)
        if saved and saved.get("forum_channel_id") is not None:
            config.update(saved)
        return config

    async def _rebuild(self, interaction: discord.Interaction, working: Dict[str, Any],
                       has_changes: bool) -> "SanctionAppealsConfigView":
        """Always a new instance: ``self`` may be the shared shell."""
        saved = await interaction.client.module_manager.get_module_config(
            interaction.guild_id, MODULE_ID)
        view = SanctionAppealsConfigView(
            interaction.client, interaction.guild_id, interaction.user.id,
            i18n.get_user_locale(interaction), current_config=saved)
        view.working_config = working
        view.has_changes = has_changes
        view._build_view()
        return view

    async def _update(self, interaction: discord.Interaction, key: str, value: Any):
        await ack(interaction)
        working = await self._fresh_working_config(interaction)
        working[key] = value
        await show(interaction, await self._rebuild(interaction, working, True))

    def _values(self, interaction: discord.Interaction) -> List[str]:
        return interaction.data.get("values") or []

    # ----------------------------------------------------------------- callbacks

    async def on_forum(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = self._values(interaction)
        await self._update(interaction, "forum_channel_id",
                           int(values[0]) if values else None)

    async def on_types(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await self._update(interaction, "sanction_types",
                           normalize_types(self._values(interaction)))

    async def on_reviewers(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await self._update(interaction, "reviewer_role_ids",
                           [int(v) for v in self._values(interaction)][:MAX_REVIEWER_ROLES])

    async def on_pings(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await self._update(interaction, "ping_role_ids",
                           [int(v) for v in self._values(interaction)][:MAX_PING_ROLES])

    async def on_add_section(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await self._open_section(interaction, None)

    async def on_edit_section(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = self._values(interaction)
        await self._open_section(interaction, int(values[0]) if values else 0)

    async def _open_section(self, interaction: discord.Interaction, index: Optional[int]):
        ok, working = await load_before_modal(
            interaction, self._fresh_working_config(interaction))
        if not ok:
            return
        sections = normalize_sections(working.get("sections"))
        if index is not None and index >= len(sections):
            index = None
        position = len(sections) if index is None else index
        locale = i18n.get_user_locale(interaction)

        async def on_section(modal: discord.Interaction, title: str, questions: List[str]):
            if not await check_guild_perms(modal):
                return
            updated = list(sections)
            if questions:
                title_ = title or t(f"{_P}.form.default_title", locale=locale,
                                    number=position + 1)
                entry = {"title": title_[:MAX_TITLE_LENGTH], "questions": questions}
                if index is None:
                    updated.append(entry)
                else:
                    updated[index] = entry
            elif index is not None:
                updated.pop(index)
            working["sections"] = updated[:MAX_SECTIONS]
            await ack(modal)
            await show(modal, await self._rebuild(modal, working, True))

        await interaction.response.send_modal(SectionModal(
            locale, position + 1, None if index is None else sections[index], on_section))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await open_main_config(interaction)

    async def on_save(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        working = await self._fresh_working_config(interaction)
        working["sections"] = normalize_sections(working.get("sections"))
        success, error = await bot.module_manager.save_module_config(
            interaction.guild_id, MODULE_ID, working, actor_id=interaction.user.id)
        if not success:
            await interaction.followup.send(
                t("modules.config.save.error", locale=locale, error=error), ephemeral=True)
            return
        view = SanctionAppealsConfigView(
            bot, interaction.guild_id, interaction.user.id, locale, current_config=working)
        await interaction.followup.send(
            t("modules.config.save.success", locale=locale), ephemeral=True)
        await interaction.edit_original_response(view=view)

    async def on_cancel(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        saved = await interaction.client.module_manager.get_module_config(
            interaction.guild_id, MODULE_ID)
        await show(interaction, SanctionAppealsConfigView(
            interaction.client, interaction.guild_id, interaction.user.id,
            i18n.get_user_locale(interaction), current_config=saved))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())
