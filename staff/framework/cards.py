"""The buttons of the ``/team`` cards.

``layout.py`` says what is on a card; this module draws it and runs it:

- :func:`attach` adds the rows under a card a command just built;
- :class:`CardNavButton` opens a section in a private message, the card untouched;
- :class:`CardActionButton` runs the staff command behind an action;
- :class:`CardRefreshButton` reads the card again;
- :class:`CardPickSelect` opens one entry of a list as its own card.

Nobody sees a button they may not use, and every click checks again: rights
are read from the database each time (one snapshot, see
``utils.staff_permissions.StaffAccess``), so a button left in an old message
stops working when the role goes. Only the person who ran the command may
click, and what a button answers is private to them.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from staff.framework import design
from staff.framework.context import StaffContext
from staff.framework.layout import ACTIONS, CARDS, Action, Section
from staff.framework.parsing import parse_user_id
from utils import emojis
from utils.errors import InvalidInput, NotFound, NotYours
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.staff.cards")

#: Stands for "this card is about nothing in particular" in a custom_id.
NO_TARGET = "-"
_TARGET = r"[\w-]{1,40}"
_HOME = "home"
_ROW = 5
#: What a line of buttons holds on a computer, in characters (5 of margin per
#: button, 3 per icon).
_ROW_WIDTH = 90


# --------------------------------------------------------------------------- #
# Who sees what
# --------------------------------------------------------------------------- #

def _may_run(router, access, action: Action) -> bool:
    command = router.actions.get(action.command)
    return command is not None and not access.refusal(
        command.command_type, command.name, command.permission)


def _is_here(action: Action, target: str, guild_id: Optional[int]) -> bool:
    return not action.here_only or str(guild_id) == target


def _allowed(router, access, actions: Iterable[Action], hidden: Sequence[str] = ()) -> List[Action]:
    return [a for a in actions if a.key not in hidden and _may_run(router, access, a)]


# --------------------------------------------------------------------------- #
# Drawing
# --------------------------------------------------------------------------- #

def _rows(items: List[ui.Item]) -> List[ui.ActionRow]:
    """Lines that fit: Discord wraps a too long one and leaves a button alone."""
    rows: List[List[ui.Item]] = []
    used = 0
    for item in items:
        button = getattr(item, "item", item)
        width = len(getattr(button, "label", None) or "") + 5
        width += 3 if getattr(button, "emoji", None) else 0
        if not rows or len(rows[-1]) == _ROW or used + width > _ROW_WIDTH:
            rows.append([])
            used = 0
        rows[-1].append(item)
        used += width
    return [ui.ActionRow(*row) for row in rows]


def _label(kind: str, key: str, locale: str) -> str:
    return t(f"staff.hub.{kind}.{key}.label", locale=locale)


def home_items(router, access, card_key: str, target: str, owner_id: int, locale: str,
               guild_id: Optional[int], hidden: Sequence[str] = ()) -> List[ui.Item]:
    """The buttons right under a card."""
    card = CARDS[card_key]
    items: List[ui.Item] = []
    for section in card.sections:
        allowed = _allowed(router, access, section.actions)
        if not allowed:
            continue
        if len(section.actions) == 1:
            # Nothing to choose from: the button does it.
            items.append(CardActionButton(allowed[0].key, target, owner_id,
                                          locale=locale, emoji=section.emoji))
        else:
            items.append(CardNavButton(card_key, section.key, target, owner_id, locale=locale))
    for action in _allowed(router, access, card.actions, hidden):
        if _is_here(action, target, guild_id):
            items.append(CardActionButton(action.key, target, owner_id, locale=locale))
    if card.refresh and (items or card.sections):
        items.append(CardRefreshButton(card_key, target, owner_id))
    return items


def section_items(router, access, card_key: str, section: Section, target: str, owner_id: int,
                  locale: str, guild_id: Optional[int]) -> List[ui.Item]:
    """An opened section: what each button does, then the buttons."""
    allowed = _allowed(router, access, section.actions)
    here = [a for a in allowed if _is_here(a, target, guild_id)]

    container = design.make_container(None)
    container.add_item(ui.TextDisplay(design.title_line(
        section.emoji, _label("sections", section.key, locale))))
    lines = [f"**{_label('actions', a.key, locale)}**\n"
             f"-# {t(f'staff.hub.actions.{a.key}.hint', locale=locale)}" for a in here]
    if len(here) < len(allowed):
        lines.append(f"{emojis.INFO} {t('staff.hub.here_only', locale=locale)}")
    container.add_item(ui.TextDisplay("\n".join(lines)))
    for row in _rows([CardActionButton(a.key, target, owner_id, locale=locale) for a in here]):
        container.add_item(row)
    return [container]


def card_rows(router, access, card_key: str, target: str, owner_id: int, locale: str,
              guild_id: Optional[int], hidden: Sequence[str] = ()) -> List[ui.ActionRow]:
    """The rows under a card, for a view rebuilt outside a command."""
    return _rows(home_items(router, access, card_key, target, owner_id, locale, guild_id, hidden))


def attach(ctx, view: ui.LayoutView, card_key: str, target: Any = NO_TARGET, *,
           hidden: Sequence[str] = ()) -> ui.LayoutView:
    """Put the buttons of a card under ``view``.

    Does nothing outside the router (a card built in a test, or for somebody
    whose rights are unknown): no button is better than one that may refuse.
    """
    router, access = getattr(ctx, "cog", None), getattr(ctx, "access", None)
    if access is None or not hasattr(router, "actions"):
        return view
    guild = getattr(ctx, "guild", None)
    for row in card_rows(router, access, card_key, str(target), ctx.author.id, ctx.locale,
                         guild.id if guild else None, hidden):
        view.add_item(row)
    return view


def pick_row(ctx, placeholder: str,
             entries: Iterable[Tuple[str, Any, str, Optional[str], Optional[str]]]) -> ui.ActionRow:
    """A select opening one of ``(card, target, label, description, emoji)``."""
    return ui.ActionRow(CardPickSelect(ctx.author.id, placeholder=placeholder, options=[
        discord.SelectOption(
            label=label[:100], value=f"{card}:{target}",
            description=description[:100] if description else None,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
        ) for card, target, label, description, emoji in list(entries)[:25]]))


# --------------------------------------------------------------------------- #
# Running
# --------------------------------------------------------------------------- #

def _router(interaction: discord.Interaction):
    router = getattr(interaction.client, "staff_router", None)
    if router is None:
        raise NotFound()
    return router


async def _access(interaction: discord.Interaction, owner_id: int):
    """``(router, access)`` of the person clicking, read now."""
    if interaction.user.id != owner_id:
        raise NotYours()
    router = _router(interaction)
    return router, await router.load_access(interaction.user.id)


async def _refused(interaction: discord.Interaction, access, command) -> bool:
    reason = access.refusal(command.command_type, command.name, command.permission)
    if not reason:
        return False
    view = design.permission_denied(i18n.get_user_locale(interaction), reason)
    if interaction.response.is_done():
        await interaction.followup.send(view=view, ephemeral=True)
    else:
        await interaction.response.send_message(view=view, ephemeral=True)
    return True


async def _convert(bot, option, value: Any, locale: str) -> Any:
    """A card target, or what a form returned, in the type the command expects."""
    if value in (None, ""):
        return None
    if option.type == "user" and not hasattr(value, "id"):
        user_id = parse_user_id(str(value))
        user = bot.get_user(user_id) if user_id else None
        if user is None and user_id:
            try:
                user = await bot.fetch_user(user_id)
            except discord.NotFound:
                user = None
        if user is None:
            raise NotFound(t("staff.hub.options.user", locale=locale))
        return user
    if option.type == "integer":
        try:
            return int(str(value).strip())
        except ValueError:
            raise InvalidInput(t(f"staff.hub.options.{option.name}", locale=locale)) from None
    if option.type == "string":
        return str(getattr(value, "id", value)).strip()
    return value


async def _options(bot, command, action: Action, target: str, locale: str) -> Dict[str, Any]:
    options = dict(action.fixed)
    if action.option:
        declared = {o.name: o for o in command.options}
        options[action.option] = await _convert(bot, declared[action.option], target, locale)
    return options


async def card_options(bot, command, card_key: str, target: str, locale: str) -> Dict[str, Any]:
    """The options opening a card on a target."""
    card = CARDS[card_key]
    return await _options(bot, command, Action(card_key, card.command, card.option), target, locale)


async def run_action(router, access, interaction: discord.Interaction, action: Action,
                     target: str, *, asked: Optional[Dict[str, Any]] = None,
                     edit: bool = False) -> None:
    """Run the command behind a button, through the router (audit log, errors)."""
    command = router.actions[action.command]
    locale = i18n.get_user_locale(interaction)
    options = await _options(router.bot, command, action, target, locale)
    options.update(asked or {})
    ctx = StaffContext.from_interaction(router.bot, command, interaction, options, True, cog=router)
    ctx.access, ctx.edit = access, edit
    # A form or a confirmation was already answered: nothing left to open.
    if command.defer or asked is not None:
        await ctx.defer()
    await router._invoke(command, ctx)


async def open_card(router, access, interaction: discord.Interaction, card_key: str,
                    target: str, *, edit: bool = False) -> None:
    """Show a card: in a new private message, or in place of the one clicked."""
    card = CARDS[card_key]
    command = router.actions.get(card.command)
    if command is None:
        raise NotFound()
    if await _refused(interaction, access, command):
        return
    await run_action(router, access, interaction,
                     Action(card_key, card.command, card.option), target, edit=edit)


class ActionForm(BaseModal):
    """Asks what an action still needs, built from the options it declares."""

    def __init__(self, router, action: Action, target: str, locale: str):
        super().__init__(title=_label("actions", action.key, locale)[:45])
        self.router, self.action, self.target, self.locale = router, action, target, locale
        declared = {o.name: o for o in router.actions[action.command].options}
        self.asked = [declared[name] for name in action.ask]
        self.inputs: Dict[str, ui.Item] = {}
        for option in self.asked:
            needed = option.required or option.name in action.need
            field = self._field(option, needed)
            self.inputs[option.name] = field
            self.add_item(ui.Label(
                text=t(f"staff.hub.options.{option.name}", locale=locale)[:45],
                description=t(f"staff.hub.option_hints.{option.name}", locale=locale)[:100],
                component=field,
            ))

    def _field(self, option, needed: bool) -> ui.Item:
        if option.choices:
            return ui.Select(
                required=needed, min_values=1 if needed else 0, max_values=1,
                options=[discord.SelectOption(
                    label=t(f"staff.hub.choices.{choice}", locale=self.locale)[:100],
                    value=choice, default=choice == option.default,
                ) for choice in option.choices])
        if option.type == "user" or option.name == "user":
            return ui.UserSelect(required=needed, min_values=1 if needed else 0, max_values=1)
        if option.type == "attachment":
            return ui.FileUpload(required=needed, min_values=1 if needed else 0, max_values=1)
        long = option.name in ("reason", "json")
        return ui.TextInput(
            required=needed, max_length=4000 if option.name == "json" else 1000 if long else 200,
            style=discord.TextStyle.paragraph if long else discord.TextStyle.short)

    async def _values(self) -> Dict[str, Any]:
        found: Dict[str, Any] = {}
        for option in self.asked:
            field = self.inputs[option.name]
            raw = field.value if isinstance(field, ui.TextInput) else next(iter(field.values), None)
            value = await _convert(self.router.bot, option, raw, self.locale)
            if value is not None:
                found[option.name] = value
        return found

    async def on_submit(self, interaction: discord.Interaction):
        # Minutes may have passed with the form open.
        access = await self.router.load_access(interaction.user.id)
        if await _refused(interaction, access, self.router.actions[self.action.command]):
            return
        await run_action(self.router, access, interaction, self.action, self.target,
                         asked=await self._values())


async def start_action(interaction: discord.Interaction, action: Action, target: str,
                       owner_id: int) -> None:
    """A click on an action button: check, ask what is missing, run."""
    router, access = await _access(interaction, owner_id)
    command = router.actions.get(action.command)
    if command is None:
        raise NotFound()
    if await _refused(interaction, access, command):
        return
    locale = i18n.get_user_locale(interaction)
    if not _is_here(action, target, interaction.guild_id):
        await interaction.response.send_message(
            view=design.info(_label("actions", action.key, locale),
                             t("staff.hub.here_only", locale=locale)), ephemeral=True)
        return
    if action.ask:
        await interaction.response.send_modal(ActionForm(router, action, target, locale))
        return
    if action.confirm:
        from staff.framework.views import ConfirmView

        async def _confirmed(click: discord.Interaction):
            fresh = await router.load_access(click.user.id)
            if not await _refused(click, fresh, command):
                await run_action(router, fresh, click, action, target, asked={}, edit=True)

        await interaction.response.send_message(ephemeral=True, view=ConfirmView(
            bot=router.bot, author_id=owner_id, locale=locale, danger=action.danger,
            title=_label("actions", action.key, locale),
            description=t(f"staff.hub.actions.{action.key}.hint", locale=locale),
            on_confirm=_confirmed))
        return
    await run_action(router, access, interaction, action, target)


# --------------------------------------------------------------------------- #
# Persistent items
# --------------------------------------------------------------------------- #

def _guarded(callback):
    """Dynamic items have no live view, so no ``BaseView.on_error``."""
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as exc:  # noqa: BLE001 - funnel everything to the handler
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, exc, self.__class__.__name__)
    return wrapper


class CardNavButton(ui.DynamicItem[ui.Button],
                    template=rf"moddy:sc:nav:(?P<card>[a-z]+):(?P<section>[a-z]+):"
                             rf"(?P<target>{_TARGET}):(?P<owner>\d+)"):
    """Open a section of a card, privately.

    ``home`` is the Back button of messages sent before sections got their own
    message: it still puts the card's buttons back.
    """

    def __init__(self, card: str, section: str, target: str, owner_id: int, *,
                 locale: str = "en-US"):
        back = section == _HOME
        emoji = emojis.BACK if back else next(
            (s.emoji for s in CARDS[card].sections if s.key == section), emojis.BACK)
        super().__init__(ui.Button(
            label=(t("staff.hub.back", locale=locale) if back
                   else _label("sections", section, locale))[:80],
            style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            custom_id=f"moddy:sc:nav:{card}:{section}:{target}:{owner_id}",
        ))
        self.card, self.section, self.target, self.owner_id = card, section, target, owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        if match["card"] not in CARDS:
            raise NotFound()
        return cls(match["card"], match["section"], match["target"], int(match["owner"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        router, access = await _access(interaction, self.owner_id)
        locale = i18n.get_user_locale(interaction)
        section = next((s for s in CARDS[self.card].sections if s.key == self.section), None)
        view = BaseView()
        if section is not None:
            items = section_items(router, access, self.card, section, self.target,
                                  self.owner_id, locale, interaction.guild_id)
        else:
            # The card itself is the first component of the message.
            shown = ui.LayoutView.from_message(interaction.message, timeout=None)
            items = [shown.children[0], *card_rows(router, access, self.card, self.target,
                                                   self.owner_id, locale, interaction.guild_id)]
        for item in items:
            view.add_item(item)
        # Every button here is a dynamic item: nothing to keep in memory.
        view.stop()
        if section is not None:
            await interaction.response.send_message(view=view, ephemeral=True)
        else:
            await interaction.response.edit_message(view=view)


class CardActionButton(ui.DynamicItem[ui.Button],
                       template=rf"moddy:sc:run:(?P<action>[a-z_]+):(?P<target>{_TARGET}):(?P<owner>\d+)"):
    """Run an action of a card."""

    def __init__(self, action: str, target: str, owner_id: int, *, locale: str = "en-US",
                 emoji: Optional[str] = None):
        spec = ACTIONS[action]
        icon = emoji or spec.emoji
        super().__init__(ui.Button(
            label=_label("actions", action, locale)[:80],
            style=discord.ButtonStyle.danger if spec.danger else discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(icon) if icon else None,
            custom_id=f"moddy:sc:run:{action}:{target}:{owner_id}",
        ))
        self.action, self.target, self.owner_id = spec, target, owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        if match["action"] not in ACTIONS:
            raise NotFound()
        return cls(match["action"], match["target"], int(match["owner"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await start_action(interaction, self.action, self.target, self.owner_id)


class CardRefreshButton(ui.DynamicItem[ui.Button],
                        template=rf"moddy:sc:reload:(?P<card>[a-z]+):(?P<target>{_TARGET}):(?P<owner>\d+)"):
    """Read the card again, in place."""

    def __init__(self, card: str, target: str, owner_id: int):
        super().__init__(ui.Button(
            style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(emojis.SYNC),
            custom_id=f"moddy:sc:reload:{card}:{target}:{owner_id}",
        ))
        self.card, self.target, self.owner_id = card, target, owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["card"], match["target"], int(match["owner"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        router, access = await _access(interaction, self.owner_id)
        if self.card not in CARDS:
            raise NotFound()
        await interaction.response.defer()
        await open_card(router, access, interaction, self.card, self.target, edit=True)


class CardPickSelect(ui.DynamicItem[ui.Select], template=r"moddy:sc:pick:(?P<owner>\d+)"):
    """Open one entry of a list as its own card."""

    def __init__(self, owner_id: int, *, placeholder: Optional[str] = None, options=None):
        super().__init__(ui.Select(
            custom_id=f"moddy:sc:pick:{owner_id}",
            placeholder=placeholder[:150] if placeholder else None,
            options=options or [discord.SelectOption(label="—", value="-")],
        ))
        self.owner_id = owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["owner"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        router, access = await _access(interaction, self.owner_id)
        picked = (interaction.data or {}).get("values") or [""]
        card, _, target = picked[0].partition(":")
        if card not in CARDS or not re.fullmatch(_TARGET, target):
            raise NotFound()
        await open_card(router, access, interaction, card, target)


class StaffCardPersistence(BaseView):
    """Registers the card buttons at startup.

    Auth: the staffer encoded in the custom_id only, and their rights are read
    again on every click.
    """

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(CardNavButton, CardActionButton, CardRefreshButton, CardPickSelect)
