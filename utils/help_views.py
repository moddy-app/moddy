"""``/help``: the command list, a category, one command.

Nothing here lists a command: everything is read from the catalogue of the
loaded commands (``actions/adapters/text/catalogue.py``), filtered for the
member who asked. See docs/guides/TEXT_COMMANDS.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from actions.adapters.text import catalogue, permissions
from actions.adapters.text.catalogue import Entry
from actions.adapters.text.parser import syntax
from cogs.error_handler import BaseView, report_component_error
from config import COLORS
from moddy.app_commands import surfaces_of
from utils.bot_permissions import permission_name
from utils.command_translator import command_texts
from utils.emojis import COMMANDS
from utils.errors import NotYours
from utils.i18n import i18n, t
from utils.prefix import DISABLED

#: Order of the sections. A category that is not here comes after them, the
#: modules last; "other" catches a cog that declared nothing.
CATEGORY_ORDER = ("general", "moderation", "server", "personal", "text", "media",
                  "lookup", "web", catalogue.OTHER)

HOME = "home"
#: Discord's limit for one select menu.
MAX_OPTIONS = 25


@dataclass
class HelpContext:
    """Who is asking, from where."""

    bot: Any
    member: Any
    guild: Optional[discord.Guild]      # None in DMs and where Moddy is not installed
    channel: Any
    locale: str
    prefix: str
    #: Set when the answer is public: only this member may use its menu.
    owner_id: Optional[int] = None
    entries: List[Entry] = field(default_factory=list)

    @classmethod
    async def from_interaction(cls, interaction, *, public: bool) -> "HelpContext":
        bot = interaction.client
        guild = bot.get_guild(interaction.guild_id) if interaction.guild_id else None
        channel = interaction.channel
        if guild is not None:
            channel = guild.get_channel_or_thread(interaction.channel_id) or channel
        self = cls(bot, interaction.user, guild, channel,
                   i18n.get_user_locale(interaction),
                   await bot.guild_prefix(guild.id if guild else None),
                   interaction.user.id if public else None)
        typed = (await bot.text_setting(guild.id if guild else None)).mode != DISABLED
        self.entries = [e for e in catalogue.entries(bot)
                        if (typed or e.surfaces.slash) and await self._usable(e)]
        return self

    async def exists(self, entry: Entry) -> bool:
        """Whether the command is there for this server, for anybody."""
        guild_id = self.guild.id if self.guild else None
        if not await catalogue.available(self.bot, entry, guild_id):
            return False
        # A cog that belongs to a module without being published by it.
        if entry.category.startswith("module:") and not entry.modules:
            owner = Entry(entry.command, frozenset({entry.category.split(":", 1)[1]}))
            return await catalogue.available(self.bot, owner, guild_id)
        return True

    async def _usable(self, entry: Entry) -> bool:
        if not await self.exists(entry):
            return False
        member = self.member
        if self.guild is None:
            try:
                permissions.check_context(entry, None)
            except permissions.GuildOnly:
                return False
            return True
        return await permissions.can_use(self.bot.text_commands.rules, entry, member, self.channel)

    def categories(self) -> Dict[str, List[Entry]]:
        """The usable commands by section, in display order."""
        found: Dict[str, List[Entry]] = {}
        for entry in self.entries:
            found.setdefault(entry.category, []).append(entry)

        def rank(key: str):
            if key in CATEGORY_ORDER:
                return (0, CATEGORY_ORDER.index(key), "")
            return (1, 0, category_name(key, self.locale))

        return {key: sorted(found[key], key=lambda e: e.name) for key in sorted(found, key=rank)}

    def shown_name(self, entry: Entry) -> str:
        """``ban``, or ``/webhook`` / ``!thing`` when it has a single surface."""
        surfaces = entry.surfaces
        if surfaces.slash and surfaces.text:
            return entry.name
        return f"/{entry.name}" if surfaces.slash else f"{self.prefix}{entry.name}"


def category_name(key: str, locale: str) -> str:
    if key.startswith("module:"):
        return t(f"modules.{key.split(':', 1)[1]}.name", locale=locale)
    return t(f"help.categories.{key}", locale=locale)


# --------------------------------------------------------------------------- #
# The menu
# --------------------------------------------------------------------------- #

class HelpCategorySelect(ui.DynamicItem[ui.Select],
                         template=r"moddy:help:category:(?P<owner>\d+)"):
    """Jump to a category. Persistent; the list is computed again on each use.

    Auth: ``owner`` is 0 on a private answer, else the only member who may use
    the menu of the public card.
    """

    def __init__(self, owner_id: Optional[int], options: Optional[list] = None, *,
                 placeholder: Optional[str] = None):
        super().__init__(ui.Select(
            placeholder=placeholder,
            options=options or [discord.SelectOption(label="-", value=HOME)],
            custom_id=f"moddy:help:category:{owner_id or 0}",
        ))
        self.owner_id = int(owner_id or 0)

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select,
                             match: re.Match):
        return cls(int(match["owner"]))

    async def callback(self, interaction: discord.Interaction):
        try:
            if self.owner_id and interaction.user.id != self.owner_id:
                raise NotYours()
            chosen = (interaction.data.get("values") or [HOME])[0]
            await interaction.response.defer()
            context = await HelpContext.from_interaction(interaction, public=bool(self.owner_id))
            await interaction.edit_original_response(view=HelpListView(context, chosen))
        except Exception as exc:  # noqa: BLE001 - no live view to route it
            await report_component_error(interaction, exc, type(self).__name__)


# --------------------------------------------------------------------------- #
# The cards
# --------------------------------------------------------------------------- #

class HelpListView(BaseView):
    """Every category with its commands, or one category with the descriptions."""

    __persistent__ = True

    def __init__(self, context: Optional[HelpContext] = None, chosen: str = HOME):
        super().__init__(timeout=None)
        if context is None:
            return
        locale, sections = context.locale, context.categories()
        if chosen not in sections:
            chosen = HOME
        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        title = t("help.title", locale=locale) if chosen == HOME else category_name(chosen, locale)
        container.add_item(ui.TextDisplay(f"### {COMMANDS} {title}"))
        if chosen == HOME:
            self._home(container, context, sections)
        else:
            self._category(container, context, sections[chosen])
        options = [discord.SelectOption(label=t("help.home", locale=locale)[:100], value=HOME,
                                        default=chosen == HOME)]
        options += [discord.SelectOption(label=category_name(key, locale)[:100], value=key,
                                         default=key == chosen) for key in sections]
        container.add_item(ui.ActionRow(HelpCategorySelect(
            context.owner_id, options[:MAX_OPTIONS],
            placeholder=t("help.placeholder", locale=locale))))
        self.add_item(container)

    @staticmethod
    def _home(container, context: HelpContext, sections: Dict[str, List[Entry]]) -> None:
        locale = context.locale
        key = "help.intro" if context.guild else "help.intro_dm"
        container.add_item(ui.TextDisplay(t(
            key, locale=locale, count=f"`{len(context.entries)}`",
            prefix=f"`{context.prefix}`", example=f"`{context.prefix}help ban`")))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        # A group is one name here: its sub-commands are on the category page.
        blocks = []
        for category, entries in sections.items():
            names = dict.fromkeys(
                e.root.name if e.command.parent else context.shown_name(e) for e in entries)
            blocks.append(f"**{category_name(category, locale)}**\n"
                          + " ".join(f"`{n}`" for n in names))
        container.add_item(ui.TextDisplay("\n".join(blocks)))

    @staticmethod
    def _category(container, context: HelpContext, entries: List[Entry]) -> None:
        locale = context.locale
        container.add_item(ui.TextDisplay("\n".join(
            f"- **`{context.shown_name(e)}`** {e.description(locale)}" for e in entries)))
        container.add_item(ui.TextDisplay(
            f"-# {t('help.more', locale=locale, example=f'`{context.prefix}help {entries[0].name}`')}"))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(HelpCategorySelect)


def slash_syntax(entry: Entry, locale: str) -> str:
    """``/ban <user> [duration]``, with the names Discord shows in ``locale``."""
    texts = command_texts()
    parts = [f"/{entry.localized_name(locale)}"]
    for param in entry.command._params.values():
        name = texts.parameter_text(entry.command, param, "name", locale)
        parts.append(f"<{name}>" if param.required else f"[{name}]")
    return " ".join(parts)


def text_names(entry: Entry) -> List[str]:
    """Every other name the text command answers to."""
    own = list(surfaces_of(entry.command).aliases)
    if entry.command.parent is not None:
        own = [f"{entry.command.parent.qualified_name} {alias}" for alias in own]
    names = [*own, *(entry.localized_name(code) for code in catalogue.TEXT_LOCALES)]
    return [n for n in dict.fromkeys(names) if n != entry.name]


def build_command_card(context: HelpContext, entry: Entry) -> ui.LayoutView:
    """``/help ban``: what it does, how to type it, who may use it."""
    locale, texts, surfaces = context.locale, command_texts(), entry.surfaces
    view = BaseView()
    container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
    container.add_item(ui.TextDisplay(
        f"### {COMMANDS} {entry.name}\n{entry.description(locale)}"))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

    lines = []
    if surfaces.slash:
        lines.append(f"**{t('help.command.slash', locale=locale)}**\n"
                     f"`{slash_syntax(entry, locale)}`")
    if surfaces.text:
        lines.append(f"**{t('help.command.text', locale=locale)}**\n"
                     f"`{syntax(entry, context.prefix, locale)}`")
    if entry.parameters:
        lines.append(f"**{t('help.command.parameters', locale=locale)}**\n" + "\n".join(
            f"- `{texts.parameter_text(entry.command, p, 'name', locale)}` "
            f"{texts.parameter_text(entry.command, p, 'description', locale)}" for p in entry.parameters))
    names = text_names(entry) if surfaces.text else []
    if names:
        lines.append(f"**{t('help.command.aliases', locale=locale)}**\n"
                     + " ".join(f"`{context.prefix}{n}`" for n in names))
    needed = entry.root.default_permissions
    if needed is not None:
        wanted = [name for name, on in needed if on] or ["administrator"]
        lines.append(f"**{t('help.command.permission', locale=locale)}**\n"
                     + ", ".join(permission_name(p, locale) for p in wanted))
    container.add_item(ui.TextDisplay("\n".join(lines)))

    notes = []
    if surfaces.text and entry.parameters:
        notes.append(t("help.command.legend", locale=locale))
    if surfaces.text and surfaces.private:
        notes.append(t("help.command.private", locale=locale))
    if notes:
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay("\n".join(f"-# {n}" for n in notes)))
    view.add_item(container)
    return view


def build_group_card(context: HelpContext, name: str, entries: List[Entry]) -> ui.LayoutView:
    """``/help ticket``: the sub-commands of a group."""
    view = BaseView()
    container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
    container.add_item(ui.TextDisplay(f"### {COMMANDS} {name}"))
    HelpListView._category(container, context, entries)
    view.add_item(container)
    return view
