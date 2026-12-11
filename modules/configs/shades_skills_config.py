"""``/config`` → Shades → Server shade → Skills (PLAN §5.5, P2-15).

The server's own skills: procedures, FAQ, game rules, lore, how applications
are handled… Written by the admins, read by the shade when the situation calls
for it (``skills.read``). A skill is data, like the personality sheet: it lifts
no rule. Each one is checked when saved (heuristics, moderation, bypass check,
fail-closed) and bounded (number per server, size). Saving an existing name
replaces it. The common skills written by the Moddy team are listed, not
editable.

Persistent (rule 8): stable ``moddy:shades:skillcfg:<item>`` custom ids on a
``timeout=None`` view registered in ``utils/persistent_views.py``; Manage
Server is re-checked on every click, the list re-read on each click.
"""

from __future__ import annotations

import logging
from typing import List, Optional, Sequence

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import ack, check_guild_perms, crumb, show
from utils.emojis import BACK, INFO, MODDY_SQUARE_MIN
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_skills_config")

_MODULE_ID = "shades"
_PREFIX = "moddy:shades:skillcfg"
CID = {name: f"{_PREFIX}:{name}" for name in ("add", "remove", "back")}


def _sc(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.skills.{key}", locale=locale, **kwargs)


def skill_line(skill, locale: str) -> str:
    """One server skill, every value in backticks (rule 6)."""
    return _sc("skill_line", locale, name=f"`{skill.name}`",
               audience=_sc(f"audiences.{skill.audience}", locale),
               size=f"`{len(skill.content)}`",
               description=f"`{skill.description[:100]}`")


class AddSkillModal(BaseModal):
    """Name, one-line description, when to read it, audience, content."""

    def __init__(self, locale: str):
        super().__init__(title=_sc("add.modal_title", locale)[:45], timeout=None)
        from shades.skills import MAX_CONTENT, MAX_DESCRIPTION, MAX_NAME, MAX_WHEN

        self.locale = locale
        self.skill_name = ui.TextInput(style=discord.TextStyle.short, max_length=MAX_NAME,
                                 required=True, placeholder="faq-roles")
        self.description = ui.TextInput(style=discord.TextStyle.short,
                                        max_length=MAX_DESCRIPTION, required=True)
        self.when = ui.TextInput(style=discord.TextStyle.short, max_length=MAX_WHEN,
                                 required=False)
        self.audience = ui.Select(min_values=1, max_values=1, options=[
            discord.SelectOption(label=_sc(f"audiences.{a}", locale)[:100], value=a,
                                 default=a == "public") for a in ("public", "staff")])
        self.content = ui.TextInput(style=discord.TextStyle.paragraph, max_length=MAX_CONTENT,
                                    required=True)
        for key, item in (("name", self.skill_name), ("description", self.description),
                          ("when", self.when), ("audience", self.audience),
                          ("content", self.content)):
            self.add_item(ui.Label(text=_sc(f"add.fields.{key}", locale)[:45],
                                   description=_sc(f"add.fields.{key}_description", locale)[:100],
                                   component=item))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from shades import skills
        from utils.guild_language import guild_locale

        bot = interaction.client
        language = ""
        try:
            language = (await guild_locale(bot, interaction.guild) or "").split("-")[0]
        except Exception:  # noqa: BLE001 - the language is informative only
            language = ""
        audience = (self.audience.values or ["public"])[0]
        status = await skills.save_guild_skill(
            bot, interaction.guild_id, name=self.skill_name.value, description=self.description.value,
            when=self.when.value or "", audience=audience, content=self.content.value,
            author_id=interaction.user.id, language=language)
        note = _sc(f"results.{status}", self.locale)
        await show(interaction, await ShadesSkillsView.build(
            bot, interaction.guild_id, self.locale, note=note))


class ShadesSkillsView(BaseView):
    """The server's skills + the common ones. Persistent; Manage Server per click."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *, own: Sequence = (),
                 common: Sequence = (), limit: int = 0, note: Optional[str] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.locale = locale
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_sc('title', locale)}"))
        container.add_item(ui.TextDisplay(_sc("description", locale)))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        container.add_item(ui.TextDisplay(
            f"**{_sc('own_title', locale)}**\n-# "
            + _sc("count", locale, count=f"`{len(own)}`", limit=f"`{limit}`")))
        lines: List[str] = [skill_line(s, locale) for s in own]
        container.add_item(ui.TextDisplay("\n".join(lines)[:2500] if lines
                                          else _sc("empty", locale)))
        options = [discord.SelectOption(label=s.name[:100], value=s.name) for s in list(own)[:25]]
        remove = ui.Select(custom_id=CID["remove"], min_values=1, max_values=1,
                           placeholder=_sc("remove_placeholder", locale)[:150],
                           options=options or [discord.SelectOption(label="-", value="none")],
                           disabled=not options)
        remove.callback = self.on_remove
        container.add_item(ui.ActionRow(remove))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        names = ", ".join(f"`{s.name}`" for s in common) or "`-`"
        container.add_item(ui.TextDisplay(
            f"**{_sc('common_title', locale)}**\n-# {_sc('common_description', locale)}\n{names}"))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=CID["back"])
        back.callback = self.on_back
        add = ui.Button(label=_sc("add.button", locale)[:80], style=discord.ButtonStyle.secondary,
                        custom_id=CID["add"])
        add.callback = self.on_add
        self.add_item(ui.ActionRow(back, add))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str, *,
                    note: Optional[str] = None) -> "ShadesSkillsView":
        from shades import skills

        skills.invalidate(guild_id)   # the panel always shows what is stored
        own = await skills.guild_skills(bot, guild_id)
        return cls(bot, locale, own=own, common=skills.common(),
                   limit=await skills.limit_for(bot, guild_id), note=note)

    async def on_add(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await interaction.response.send_modal(AddSkillModal(i18n.get_user_locale(interaction)))

    async def on_remove(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        locale = i18n.get_user_locale(interaction)
        values = [str(v) for v in (interaction.data or {}).get("values") or []]
        note = None
        if values and values[0] != "none":
            from shades import skills

            ok = await skills.delete_guild_skill(interaction.client, interaction.guild_id,
                                                 values[0])
            note = _sc("removed" if ok else "failed", locale)
        await show(interaction, await ShadesSkillsView.build(
            interaction.client, interaction.guild_id, locale, note=note))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_shade_config import ShadesShadeView

        await show(interaction, await ShadesShadeView.build(
            interaction.client, interaction.guild_id, interaction.user.id,
            i18n.get_user_locale(interaction)))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
