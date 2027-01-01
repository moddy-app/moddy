"""
Modmail views — the DM side of a ticket (docs/features/TICKETS.md, Modmail).

The staff side needs none: a modmail channel carries the ordinary ticket
controls (utils/ticket_views.py). Here are the pickers a member gets when they
write to Moddy, the cards of their conversation, and the message a server can
post to start one.

Every interactive piece is a :class:`ModmailButton` or a :class:`ModmailSelect`
(dynamic items): the id says what the click is about, since a DM has no server
to derive it from. Authorisation is re-checked on every click — a DM card only
ever acts on a ticket its reader opened.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

import discord
from discord import ui

from cogs.error_handler import BaseView
from modules.tickets import (
    DEFAULT_ACCENT_COLOR,
    default_modmail_description,
    default_modmail_title,
    parse_emoji,
)
from utils.components_v2 import create_success_message
from utils.emojis import (
    BACK, DELETE, INFO, LOADING, LOGOUT, MESSAGE, TICKET, TICKET_CLAIM, TICKET_CLOSE,
    TICKET_CONTINUE,
    TICKET_CLOSE_REQUEST, TICKET_ESCALATE, TICKET_MOVE, TICKET_NUDGE, TICKET_PARTICIPANTS, WARNING,
)
from utils.i18n import i18n, t
from utils.ticket_views import (
    _ack, _category_label, _guarded, add_message_body, as_ticket_error,
    handle_ticket_error, send_error,
)

_K = "modules.tickets.modmail"
MAX_OPTIONS = 25


def _card(accent: int = DEFAULT_ACCENT_COLOR) -> ui.Container:
    return ui.Container(accent_colour=discord.Colour(accent))


def _view(container: ui.Container, *rows: Sequence[ui.Item]) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    for items in rows:
        if items:
            row = ui.ActionRow()
            for item in items:
                row.add_item(item)
            view.add_item(row)
    return view


# =========================================================================== #
# Interactive items
# =========================================================================== #
class ModmailButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:modmail:btn:(?P<action>start|servers|open|close|accept|refuse|leave)"
             r":(?P<target>\d+):(?P<category>[a-z0-9_-]+)",
):
    """``target`` is a server (``open``), a ticket channel (``close``,
    ``accept``, ``refuse``, ``leave``) or 0. Auth: the clicker's own membership / ticket."""

    def __init__(self, action: str, target: int = 0, category: str = "0", *,
                 label: Optional[str] = None, emoji: Optional[str] = None,
                 style: discord.ButtonStyle = discord.ButtonStyle.primary):
        super().__init__(ui.Button(
            label=label[:80] if label else "—", style=style,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            custom_id=f"moddy:modmail:btn:{action}:{target}:{category}"))
        self.action = action
        self.target = target
        self.category = category

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['action'], int(match['target']), match['category'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if self.action == 'start':
            await _start(interaction)
        elif self.action == 'servers':
            await _show_servers(interaction)
        elif self.action == 'open':
            await _open(interaction, self.target, self.category)
        elif self.action == 'leave':
            await _leave(interaction, self.target)
        else:
            await _on_ticket(interaction, self.action, self.target)


class ModmailSelect(
    ui.DynamicItem[ui.Select],
    template=r"moddy:modmail:sel:(?P<kind>server|category|conversation):(?P<target>\d+)",
):
    """Which server, which category of ``target``, or which open conversation."""

    def __init__(self, kind: str, target: int = 0, *,
                 options: Optional[List[discord.SelectOption]] = None,
                 placeholder: Optional[str] = None):
        super().__init__(ui.Select(
            custom_id=f"moddy:modmail:sel:{kind}:{target}",
            placeholder=placeholder[:150] if placeholder else None,
            options=options or [discord.SelectOption(label="—", value="0")]))
        self.kind = kind
        self.target = target

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['kind'], int(match['target']))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        value = (interaction.data.get('values') or ["0"])[0]
        if self.kind == 'server':
            await _show_categories(interaction, int(value))
        elif self.kind == 'category':
            await _open(interaction, self.target, value)
        else:
            await _select_conversation(interaction, int(value))


# =========================================================================== #
# What a click does
# =========================================================================== #
async def _start(interaction: discord.Interaction) -> None:
    """The server message's button: send the picker by DM and lead to it."""
    from services.ticket_service import TicketError

    await _ack(interaction)
    locale = i18n.get_user_locale(interaction)
    try:
        message = await interaction.client.modmail.start_from_server(interaction.user)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    view = create_success_message(t(f'{_K}.started.title', locale=locale),
                                  t(f'{_K}.started.description', locale=locale))
    row = ui.ActionRow()
    row.add_item(ui.Button(label=t(f'{_K}.started.go', locale=locale)[:80],
                           url=message.jump_url))
    view.add_item(row)
    await interaction.followup.send(view=view, ephemeral=True)


async def _show_servers(interaction: discord.Interaction) -> None:
    await _ack(interaction, update=True)
    locale = i18n.get_user_locale(interaction)
    guilds = await interaction.client.modmail.servers_for(interaction.user.id)
    if not guilds:
        await send_error(interaction, t(f'{_K}.errors.inactive', locale=locale), locale)
        return
    await interaction.edit_original_response(view=build_server_picker(guilds, locale))


async def _show_categories(interaction: discord.Interaction, guild_id: int) -> None:
    await _ack(interaction, update=True)
    locale = i18n.get_user_locale(interaction)
    guild = interaction.client.get_guild(guild_id)
    categories = (await interaction.client.modmail.categories_in(guild, interaction.user.id)
                  if guild else [])
    if not categories:
        await send_error(interaction, t(f'{_K}.errors.inactive', locale=locale), locale)
        return
    await interaction.edit_original_response(
        view=build_category_picker(guild, categories, locale, back=True))


async def _open(interaction: discord.Interaction, guild_id: int, category_id: str) -> None:
    """Open the conversation. The picker gives way to the opening card."""
    relay = interaction.client.modmail
    locale = i18n.get_user_locale(interaction)
    guild = interaction.client.get_guild(guild_id)
    if guild is None:
        await send_error(interaction, t(f'{_K}.errors.inactive', locale=locale), locale)
        return
    # Creating a channel takes seconds: no second click meanwhile.
    await interaction.response.edit_message(view=build_opening(guild, locale))
    result = await relay.open_from_dm(interaction.user, guild, category_id,
                                      interaction.message, locale)
    if result.ok:
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass
        return
    categories = await relay.categories_in(guild, interaction.user.id)
    try:
        if categories:
            await interaction.edit_original_response(
                view=build_category_picker(guild, categories, locale, back=True))
        else:
            await interaction.delete_original_response()
    except discord.NotFound:
        pass  # a double click: the first one opened the ticket and removed the picker
    await handle_ticket_error(interaction, as_ticket_error(result))


async def _select_conversation(interaction: discord.Interaction, channel_id: int) -> None:
    from services.ticket_service import TicketError

    await _ack(interaction, update=True)
    locale = i18n.get_user_locale(interaction)
    relay = interaction.client.modmail
    try:
        await relay.select(interaction.user, channel_id, interaction.message)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    tickets = await relay.open_modmails(interaction.user.id)
    await interaction.edit_original_response(view=build_conversation_picker(
        interaction.client, tickets, locale, selected=channel_id))


async def _on_ticket(interaction: discord.Interaction, action: str, channel_id: int) -> None:
    """The member closes their modmail, or answers an offer to close it."""
    from actions import runner
    from actions.spec import ActionContext, Actor
    from services.ticket_service import TicketError

    bot, user = interaction.client, interaction.user
    await _ack(interaction, update=True)
    locale = i18n.get_user_locale(interaction)
    ticket = await bot.tickets.get_ticket(channel_id)
    guild = bot.get_guild(ticket['guild_id']) if ticket else None
    channel = bot.tickets.ticket_channel(ticket) if guild else None
    if channel is None or ticket['owner_id'] != user.id or ticket['status'] != 'open':
        await _drop_buttons(interaction)
        await send_error(interaction, t(f'{_K}.errors.closed', locale=locale), locale)
        return
    # Somebody who left the server may still end their own conversation.
    member = guild.get_member(user.id) or user
    try:
        if action == 'close':
            result = await runner.run("tickets.close", ActionContext(
                bot=bot, guild=guild, channel=channel, locale=locale,
                actor=Actor(surface="button", member=member, user_id=user.id)), {})
            if not result.ok:
                raise as_ticket_error(result)
        elif action == 'accept':
            await bot.tickets.accept_close_request(channel, member)
        else:
            await bot.tickets.cancel_close_request(channel, member)
            await channel.send(view=build_offer_refused(
                user, await bot.tickets.ticket_locale(channel.guild)))
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    await _drop_buttons(interaction)


async def _leave(interaction: discord.Interaction, channel_id: int) -> None:
    """Somebody the staff added by DM leaves the conversation."""
    bot, user = interaction.client, interaction.user
    await _ack(interaction, update=True)
    locale = i18n.get_user_locale(interaction)
    ticket = await bot.tickets.get_ticket(channel_id)
    guild = bot.get_guild(ticket['guild_id']) if ticket else None
    channel = bot.tickets.ticket_channel(ticket) if guild else None
    await _drop_buttons(interaction)
    if channel is None or user.id not in (ticket.get('dm_participants') or []):
        await send_error(interaction, t(f'{_K}.errors.not_in', locale=locale), locale)
        return
    await bot.tickets.leave_conversation(channel, user)
    await interaction.followup.send(view=create_success_message(
        t(f'{_K}.leave.title', locale=locale),
        t(f'{_K}.leave.description', locale=locale,
          server=f"**{discord.utils.escape_markdown(guild.name)}**")))


async def _drop_buttons(interaction: discord.Interaction) -> None:
    """Take this card's modmail buttons away: they have nothing left to do.
    Everything else on it (the notification's own buttons) stays."""
    try:
        view = ui.LayoutView.from_message(interaction.message, timeout=None)
        for row in [r for r in view.children if isinstance(r, ui.ActionRow)]:
            for item in list(row.children):
                if (getattr(item, 'custom_id', None) or "").startswith("moddy:modmail:btn:"):
                    row.remove_item(item)
            if not row.children:
                view.remove_item(row)
        await interaction.edit_original_response(view=view)
    except discord.HTTPException:
        pass


# =========================================================================== #
# Pickers
# =========================================================================== #
def build_server_picker(guilds: Sequence[discord.Guild], locale: str) -> ui.LayoutView:
    container = _card()
    container.add_item(ui.TextDisplay(f"### {TICKET} {t(f'{_K}.picker.title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(f'{_K}.picker.server_description', locale=locale)))
    if len(guilds) > MAX_OPTIONS:
        container.add_item(ui.TextDisplay(
            f"-# {t(f'{_K}.picker.too_many', locale=locale, max=MAX_OPTIONS)}"))
    return _view(container, [ModmailSelect(
        'server', placeholder=t(f'{_K}.picker.server_placeholder', locale=locale),
        options=[discord.SelectOption(label=g.name[:100], value=str(g.id))
                 for g in guilds[:MAX_OPTIONS]])])


def build_category_picker(guild: discord.Guild, categories: Sequence[Dict[str, Any]],
                          locale: str, *, back: bool = False) -> ui.LayoutView:
    """What the message is about. A single category needs a button, not a list:
    nothing opens without the member saying so."""
    container = _card()
    container.add_item(ui.TextDisplay(f"### {TICKET} {t(f'{_K}.picker.title', locale=locale)}"))
    single = len(categories) == 1
    container.add_item(ui.TextDisplay(t(
        f'{_K}.picker.{"confirm" if single else "category"}_description',
        locale=locale, server=f"**{discord.utils.escape_markdown(guild.name)}**")))
    others = [ModmailButton(
        'servers', label=t(f'{_K}.picker.other_server', locale=locale), emoji=BACK,
        style=discord.ButtonStyle.secondary)] if back else []
    if single:
        category = categories[0]
        return _view(container, [ModmailButton(
            'open', guild.id, category['id'], emoji=MESSAGE,
            label=t(f'{_K}.picker.contact', locale=locale)), *others])
    return _view(container, [ModmailSelect(
        'category', guild.id,
        placeholder=t(f'{_K}.picker.category_placeholder', locale=locale),
        options=[discord.SelectOption(
            label=_category_label(c) or "—", value=c['id'],
            description=c.get('description') or None, emoji=parse_emoji(c.get('emoji')))
            for c in categories[:MAX_OPTIONS]])], others)


def build_conversation_picker(bot, tickets: Sequence[Dict[str, Any]], locale: str, *,
                              selected: Optional[int] = None) -> ui.LayoutView:
    """Only for a member with several open modmails (brought by an import)."""
    container = _card()
    container.add_item(ui.TextDisplay(
        f"### {TICKET} {t(f'{_K}.conversations.title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(
        f'{_K}.conversations.{"selected" if selected else "description"}', locale=locale)))
    options = []
    for ticket in tickets[:MAX_OPTIONS]:
        guild = bot.get_guild(ticket['guild_id'])
        options.append(discord.SelectOption(
            label=f"{guild.name if guild else '—'} · #{ticket['number']}"[:100],
            value=str(ticket['channel_id']), default=ticket['channel_id'] == selected))
    return _view(container, [ModmailSelect(
        'conversation', options=options,
        placeholder=t(f'{_K}.conversations.placeholder', locale=locale))])


def build_opening(guild: discord.Guild, locale: str) -> ui.LayoutView:
    container = _card()
    container.add_item(ui.TextDisplay(f"### {LOADING} {t(f'{_K}.opening.title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(
        f'{_K}.opening.description', locale=locale,
        server=f"**{discord.utils.escape_markdown(guild.name)}**")))
    return _view(container)


# =========================================================================== #
# The member's cards
# =========================================================================== #
def _event_text(event: str, guild: discord.Guild, ticket: Dict[str, Any],
                category: Dict[str, Any], locale: str, staff: str = "—") -> str:
    return t(f'{_K}.{event}.dm_description', locale=locale, server=f"**{guild.name}**",
             number=ticket.get('number', '—'), category=category.get('name', '—'), staff=staff)


def build_opened_card(guild: discord.Guild, ticket: Dict[str, Any], category: Dict[str, Any],
                      body: str, locale: str) -> ui.LayoutView:
    """The conversation is open: the server's own words, and how it works."""
    container = _card()
    container.add_item(ui.TextDisplay(
        f"### {TICKET} {t(f'{_K}.opened.dm_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(_event_text('opened', guild, ticket, category, locale)))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    add_message_body(container, body)
    container.add_item(ui.TextDisplay(f"-# {t(f'{_K}.opened.footer', locale=locale)}"))
    return _view(container, [ModmailButton(
        'close', ticket['channel_id'], label=t('modules.tickets.actions.close', locale=locale),
        emoji=TICKET_CLOSE, style=discord.ButtonStyle.danger)])


async def _staff_name(bot, actor: discord.abc.User) -> str:
    from staff.framework.badges import render_user
    name, _orgs, _tier = await render_user(bot, actor)
    return name


_EVENT_ICONS = {'claim': TICKET_CLAIM, 'escalate': TICKET_ESCALATE, 'move': TICKET_MOVE,
                'nudge': TICKET_NUDGE}


async def build_member_notice(bot, event: str, guild: discord.Guild, ticket: Dict[str, Any],
                              category: Dict[str, Any], actor: discord.abc.User,
                              locale: str) -> ui.LayoutView:
    """Claimed, escalated, moved or nudged: what the member would see in a ticket channel."""
    container = _card()
    container.add_item(ui.TextDisplay(
        f"### {_EVENT_ICONS[event]} {t(f'{_K}.{event}.dm_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(_event_text(
        event, guild, ticket, category, locale, await _staff_name(bot, actor))))
    return _view(container)


_NOTICE_ICONS = {'participant_closed': TICKET_CLOSE, 'participant_reopened': TICKET,
                 'invited': TICKET}


async def build_conversation_notice(bot, event: str, guild: discord.Guild,
                                    ticket: Dict[str, Any], locale: str,
                                    **who: discord.abc.User) -> ui.LayoutView:
    """Who comes and goes in a conversation held by DM, and its end: the cards
    of the people the staff added, and of those who were already there."""
    container = _card()
    container.add_item(ui.TextDisplay(
        f"### {_NOTICE_ICONS.get(event, TICKET_PARTICIPANTS)} "
        f"{t(f'{_K}.{event}.dm_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(
        f'{_K}.{event}.dm_description', locale=locale, server=f"**{guild.name}**",
        **{key: await _staff_name(bot, user) for key, user in who.items()})))
    if event not in ('invited', 'participant_reopened'):
        return _view(container)
    return _view(container, [ModmailButton(
        'leave', ticket['channel_id'], label=t(f'{_K}.leave.button', locale=locale),
        emoji=LOGOUT, style=discord.ButtonStyle.secondary)])


def build_left_line(user: discord.abc.User, locale: str) -> ui.LayoutView:
    """In the staff channel: somebody added by DM left on their own."""
    container = _card(0x99AAB5)
    container.add_item(ui.TextDisplay(
        f"{INFO} {t(f'{_K}.leave.staff', locale=locale, user=user.mention)}"))
    return _view(container)


async def build_close_offer(bot, guild: discord.Guild, ticket: Dict[str, Any],
                            category: Dict[str, Any], actor: discord.abc.User,
                            reason: Optional[str], locale: str) -> ui.LayoutView:
    """The staff offers to close: the member accepts or keeps it open."""
    container = _card(0xFEE75C)  # as the same card in a ticket channel
    container.add_item(ui.TextDisplay(
        f"### {TICKET_CLOSE_REQUEST} {t(f'{_K}.close_offer.dm_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(_event_text(
        'close_offer', guild, ticket, category, locale, await _staff_name(bot, actor))))
    if reason:
        container.add_item(ui.TextDisplay(
            f"**{t('modules.tickets.fields.reason', locale=locale)}**\n{reason}"))
    channel_id = ticket['channel_id']
    return _view(container, [
        ModmailButton('accept', channel_id, emoji=TICKET_CLOSE,
                      label=t('modules.tickets.close_request.accept', locale=locale),
                      style=discord.ButtonStyle.danger),
        ModmailButton('refuse', channel_id, emoji=TICKET_CONTINUE,
                      label=t('modules.tickets.close_request.refuse', locale=locale),
                      style=discord.ButtonStyle.secondary)])


# =========================================================================== #
# The staff channel
# =========================================================================== #
async def staff_card_body(bot, member: discord.Member, ticket: Dict[str, Any],
                          category: Dict[str, Any], locale: str,
                          server: Optional[str] = None) -> str:
    """The text of the pinned card: who is writing, and how to answer. ``server``
    is where they write from, when the staff are on another one."""
    joined = getattr(member, 'joined_at', None)
    lines = [
        f"### {TICKET} {t(f'{_K}.staff_card.title', locale=locale, number=ticket['number'])}",
        f"{await _staff_name(bot, member)} · {member.mention} (`{member.id}`)",
        f"**{t('modules.tickets.fields.category', locale=locale)}** `{category['name']}`",
        t(f'{_K}.staff_card.created', locale=locale,
          date=discord.utils.format_dt(member.created_at, 'R')),
    ]
    if server:
        lines.insert(2, t(f'{_K}.staff_card.server', locale=locale, server=server))
    if joined:
        lines.append(t(f'{_K}.staff_card.joined', locale=locale,
                       date=discord.utils.format_dt(joined, 'R')))
    return "\n".join(lines) + "\n---\n" + t(f'{_K}.staff_card.help', locale=locale)


def build_offer_refused(user: discord.abc.User, locale: str) -> ui.LayoutView:
    container = _card(0x99AAB5)
    container.add_item(ui.TextDisplay(
        f"{INFO} {t('modules.tickets.close_request.refused', locale=locale, user=user.mention)}"))
    return _view(container)


def build_deleted_trace(locale: str) -> ui.LayoutView:
    """What is left of a message the member deleted: the fact, not the words."""
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.TextDisplay(f"-# {DELETE} {t(f'{_K}.deleted', locale=locale)}"))
    return view


def build_problem(key: str, locale: str, **values: str) -> ui.LayoutView:
    """One line under a message that did not get through."""
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.TextDisplay(f"{WARNING} {t(f'{_K}.problems.{key}', locale=locale, **values)}"))
    return view


# =========================================================================== #
# The server message
# =========================================================================== #
def build_announcement(panel: Dict[str, Any], locale: str) -> ui.LayoutView:
    """The optional message whose button starts the DM."""
    container = _card(panel.get('accent_color') or DEFAULT_ACCENT_COLOR)
    container.add_item(ui.TextDisplay(
        f"### {TICKET} {panel.get('title') or default_modmail_title(locale)}"))
    container.add_item(ui.TextDisplay(
        panel.get('description') or default_modmail_description(locale)))
    return _view(container, [ModmailButton(
        'start', label=t(f'{_K}.announce.button', locale=locale), emoji=MESSAGE)])


class ModmailPersistence(BaseView):
    """Marker view: registers the modmail's dynamic items at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(ModmailButton, ModmailSelect)
