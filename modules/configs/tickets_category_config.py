"""
``/config`` → Tickets → panel → **one category**, and its per-role permissions.

A category is the button (or dropdown option) a member clicks, and everything
that follows from it: where the ticket channel is created, who may open one,
what each staff role may do inside it and the messages it shows. The language
a ticket speaks is *not* set here: it is the server language, configured once
in ``/config`` -> Server settings (``utils/guild_language.py``).

The screen is split the way the questions are:

- the **category screen** says, one row per question, where the tickets go, who
  answers them, who may open one, and what it looks like;
- each row's button opens the matching form (a modal), except **staff**, which
  has one entry per role and gets its own screen;
- creating a category asks for everything it needs to work (name, destination,
  staff), so a single form gives a usable one.

Persistence: every control is a :class:`discord.ui.DynamicItem` carrying the
panel and category ids (and, on the permissions screen, the role id) in its
``custom_id``, registered through :class:`TicketsConfigPersistence`. The
wrapper views are therefore not registered — same reasoning as
``LogsCategoryView``, see docs/guides/PERSISTENT_VIEWS.md — which is also why every
change here applies immediately.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from moddy.ui import OverflowMenu, OverflowMenuActionItem, OverflowMenuActionItemStyle, OverflowMenuGroup

from cogs.error_handler import BaseModal, BaseView
from core.tickets import follow_up
from modules.configs._common import ack, check_guild_perms, crumb, load_before_modal, say, show, state_accent
from modules.configs.tickets_config import (
    LOCAL,
    StaffSide,
    TicketDeletionView,
    add_entries,
    ask_deletion,
    cancel_deletion,
    finish_deletion,
    load_config,
    panel_label,
    render_panel,
    render_root,
    report_save_error,
    role_options,
    save_config,
    setting_line,
    staff_side,
)
from services.ticket_service import destination_blockers
from modules.tickets import (
    find_category,
    BUTTON_STYLES,
    DEFAULT_BUTTON_STYLE,
    DEFAULT_MAX_OPEN_PER_USER,
    DEFAULT_NAME_FORMAT,
    DEFAULT_ROLE_PERMISSIONS,
    DEFAULT_TICKET_BUTTONS,
    TICKET_BUTTONS,
    MAX_CATEGORY_DESCRIPTION,
    MAX_CATEGORY_NAME,
    MAX_CHANNEL_NAME,
    MAX_OPEN_PER_USER_CEILING,
    MAX_TICKET_MESSAGE,
    NAME_PLACEHOLDERS,
    PERM_ADMIN,
    PLACEHOLDERS,
    TICKET_PERMISSIONS,
    MODMAIL_PANEL_ID,
    STYLE_SELECT,
    default_close_message,
    default_modmail_open_message,
    default_open_message,
    find_panel,
    get_limits,
    locate_category,
    max_categories_for_style,
    new_category_id,
    parse_emoji,
)
from utils.bot_permissions import can_act_in
from utils.button_color_icons import color_icon
from utils.components_v2 import create_error_message
from utils.emojis import (
    BACK, DELETE, INFO, MESSAGE, PAUSE, PLAY, REQUIRED_FIELDS, TICKET_ACCESS, TICKET_APPEARANCE,
    PENDING, TICKET_OPTIONS, TICKET_PERMISSIONS as PERMISSIONS_ICON, WARNING,
)
from utils.i18n import i18n, t
from utils.ticket_views import TICKET_BUTTON_ICONS

logger = logging.getLogger('moddy.modules.tickets_category_config')

_ENTRY_ID = r"[a-z0-9_-]+"

_CAT_BUTTON_ACTIONS = "back|identity|access|messages|options|followup|perms|toggle|delete|delconfirm|delcancel"
# The "..." menu of the category screen: each action runs the matching
# TicketCategoryButton handler (same auth, same logic).
_CAT_MENU_ACTIONS = "toggle|delete"
_PERM_BUTTON_ACTIONS = "back|edit"

# Roles one access list holds (the module schema allows as many).
_MAX_ACCESS_ROLES = 25
# Selects one list of the staff server may take (100 roles, the highest first).
_MAX_REMOTE_PAGES = 4
# Roles named in a one-line summary before "+N".
_MAX_SHOWN_ROLES = 5


def _guarded(callback):
    """Route a dynamic-item callback error to the central handler."""
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


# =========================================================================== #
# Navigation helpers
# =========================================================================== #
async def render_category(interaction: discord.Interaction, panel_id: str,
                          category_id: str) -> None:
    """(Re)build and show one category's editor, falling back up the tree."""
    await ack(interaction)
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    config = await load_config(bot, interaction.guild_id)
    panel, category = locate_category(config, panel_id, category_id)
    if not category:
        await (render_panel(interaction, panel_id) if panel
               else render_root(interaction))
        return

    view = TicketCategoryConfigView(bot, interaction.guild_id, locale, panel,
                                    category, await staff_side(interaction, panel))
    await _edit(interaction, view)


async def render_permissions(interaction: discord.Interaction, panel_id: str,
                             category_id: str) -> None:
    """(Re)build and show the permissions screen of one category."""
    await ack(interaction)
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    config = await load_config(bot, interaction.guild_id)
    panel, category = locate_category(config, panel_id, category_id)
    if not category:
        await (render_panel(interaction, panel_id) if panel
               else render_root(interaction))
        return

    view = TicketPermissionsConfigView(bot, interaction.guild_id, locale, panel,
                                       category, await staff_side(interaction, panel))
    await _edit(interaction, view)


async def _edit(interaction: discord.Interaction, view: ui.LayoutView) -> None:
    await show(interaction, view)


async def _update_category(interaction: discord.Interaction, panel_id: str,
                           category_id: str, fields: Dict[str, Any], *,
                           repost: bool = False) -> None:
    """Apply ``fields`` to one category, persist, and re-render its editor.

    ``repost`` is only True for the handful of fields the *panel message*
    shows (name, emoji, colour, description, availability) — everything else
    changes what happens inside a ticket, not what the panel looks like.
    """
    await ack(interaction)
    bot = interaction.client
    config = await load_config(bot, interaction.guild_id)
    panel, category = locate_category(config, panel_id, category_id)
    if not category:
        await render_root(interaction)
        return

    category.update(fields)

    success, error = await save_config(
        bot, interaction.guild_id, config, interaction.user.id,
        repost_panel_id=panel_id if repost else None,
        locale=i18n.get_user_locale(interaction))
    if not success:
        await report_save_error(interaction, error)
        return
    await render_category(interaction, panel_id, category_id)


async def start_category_creation(interaction: discord.Interaction,
                                  panel_id: str) -> None:
    """Ask for what a new category needs to work, then open its editor."""
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)

    # A modal must be the first response (no defer possible): bounded read.
    async def _state():
        config = await load_config(bot, interaction.guild_id)
        panel = find_panel(config, panel_id)
        return (panel, await get_limits(bot, interaction.guild_id),
                await staff_side(interaction, panel) if panel else LOCAL)

    ok, loaded = await load_before_modal(interaction, _state())
    if not ok:
        return
    panel, limits, side = loaded
    if not panel:
        await render_root(interaction)
        return

    cap = max_categories_for_style(panel['style'], limits['max_categories'])
    if len(panel.get('categories', [])) >= cap:
        description = t('modules.tickets.errors.category_limit', locale=locale, max=cap)
        if not limits.get('premium'):
            from modules.configs.tickets_config import PREMIUM_URL
            description += ("\n\n" + t('modules.tickets.errors.premium_upsell',
                                       locale=locale, url=PREMIUM_URL))
        await say(interaction, view=create_error_message(
            t('modules.tickets.errors.title', locale=locale), description))
        return

    async def create(inner: discord.Interaction, fields: Dict[str, Any]):
        await ack(inner)
        inner_config = await load_config(bot, inner.guild_id)
        inner_panel = find_panel(inner_config, panel_id)
        if not inner_panel:
            await render_root(inner)
            return
        category_id = new_category_id()
        inner_panel.setdefault('categories', []).append({
            'id': category_id, 'enabled': True, **fields,
        })
        success, error = await save_config(bot, inner.guild_id, inner_config,
                                           inner.user.id, repost_panel_id=panel_id,
                                           locale=locale)
        if not success:
            await report_save_error(inner, error)
            return
        await render_category(inner, panel_id, category_id)

    modal = CategoryCreateModal(locale, create, side)
    modal.bot = bot
    await interaction.response.send_modal(modal)


def _placeholder_help(locale: str, placeholders) -> str:
    """The ``{placeholder}`` cheat-sheet, fetched without kwargs.

    Passing them as translation kwargs would substitute the braces away, which
    is exactly what this block must not do.
    """
    lines = [t('modules.tickets.messages.placeholders_header', locale=locale)]
    for placeholder in placeholders:
        key = placeholder.strip('{}')
        lines.append(f"`{placeholder}` — "
                     f"{t(f'modules.tickets.messages.ph_{key}', locale=locale)}")
    return "\n".join(lines)


# =========================================================================== #
# Modals
# =========================================================================== #
def _name_input(category: Dict[str, Any]) -> ui.TextInput:
    return ui.TextInput(
        style=discord.TextStyle.short, required=True,
        max_length=MAX_CATEGORY_NAME, default=category.get('name'))


def _emoji_input(category: Dict[str, Any]) -> ui.TextInput:
    return ui.TextInput(
        style=discord.TextStyle.short, required=False,
        max_length=64, default=category.get('emoji'))


def _field(locale: str, key: str, component: ui.Item) -> ui.Label:
    """A labelled form field: ``category.<key>_label`` and ``category.<key>_hint``."""
    return ui.Label(
        text=t(f'modules.tickets.category.{key}_label', locale=locale)[:45],
        description=t(f'modules.tickets.category.{key}_hint', locale=locale)[:100],
        component=component)


async def _read_emoji(interaction: discord.Interaction, raw: Optional[str]):
    """``(ok, emoji)``. Refuses an emoji Discord would reject, rather than
    letting it break the whole panel message the next time it is posted."""
    emoji = (raw or '').strip() or None
    if emoji is None or parse_emoji(emoji):
        return True, emoji
    locale = i18n.get_user_locale(interaction)
    await interaction.response.send_message(
        view=create_error_message(
            t('modules.tickets.errors.title', locale=locale),
            t('modules.tickets.errors.invalid_emoji', locale=locale)),
        ephemeral=True)
    return False, None


def _picked_id(value: Any) -> int:
    """An id, from Discord's own selects (objects) or from our lists (text)."""
    return int(getattr(value, 'id', value))


class CategoryCreateModal(BaseModal):
    """Everything a category needs to work, in one form.

    When the staff are on another server, its categories and roles are listed
    here (the first 25; the category's own screens have them all), or left out
    for somebody who has no rights over there.
    """

    def __init__(self, locale: str, callback_func, side: StaffSide = LOCAL):
        super().__init__(
            title=t('modules.tickets.category.modal_title_new', locale=locale)[:45],
            timeout=None)
        self.callback_func = callback_func
        self.name_input = _name_input({})
        self.add_item(_field(locale, 'name', self.name_input))
        self.emoji_input = _emoji_input({})
        self.add_item(_field(locale, 'emoji', self.emoji_input))
        self.destination_select: Any = ui.ChannelSelect(
            channel_types=[discord.ChannelType.category],
            min_values=1, max_values=1, required=True)
        self.staff_select: Any = ui.RoleSelect(min_values=0, max_values=10, required=False)
        if side.remote:
            places, roles = side.categories(), role_options(side)
            self.destination_select = ui.Select(
                options=[discord.SelectOption(label=c.name[:100], value=str(c.id))
                         for c in places[:25]],
                min_values=0 if len(places) > 25 else 1, max_values=1,
                required=len(places) <= 25)
            self.staff_select = ui.Select(
                options=roles, min_values=0, max_values=min(10, len(roles)) or 1,
                required=False)
        # A list cannot be empty, and is not shown to somebody without rights.
        if not side.remote or (side.editable and places):
            self.add_item(_field(locale, 'destination', self.destination_select))
        if not side.remote or (side.editable and roles):
            self.add_item(_field(locale, 'staff', self.staff_select))

    async def on_submit(self, interaction: discord.Interaction):
        ok, emoji = await _read_emoji(interaction, self.emoji_input.value)
        if not ok:
            return
        chosen = self.destination_select.values
        await self.callback_func(interaction, {
            'name': (self.name_input.value or '').strip(),
            'emoji': emoji,
            'discord_category_id': _picked_id(chosen[0]) if chosen else None,
            'permissions': {str(_picked_id(role)): list(DEFAULT_ROLE_PERMISSIONS)
                            for role in self.staff_select.values},
        })


class CategoryIdentityModal(BaseModal):
    """What the member sees: name, icon, then the button's colour or, in a
    dropdown, the line under the option. Only the one that applies is asked;
    the other keeps its stored value."""

    def __init__(self, locale: str, category: Dict[str, Any], callback_func, *,
                 dropdown: bool = False):
        super().__init__(
            title=t('modules.tickets.category.identity', locale=locale)[:45],
            timeout=None)
        self.callback_func = callback_func
        self.dropdown = dropdown
        self.name_input = _name_input(category)
        self.add_item(_field(locale, 'name', self.name_input))
        self.emoji_input = _emoji_input(category)
        self.add_item(_field(locale, 'emoji', self.emoji_input))

        if dropdown:
            self.description_input = ui.TextInput(
                style=discord.TextStyle.short, required=False,
                max_length=MAX_CATEGORY_DESCRIPTION, default=category.get('description'))
            self.add_item(_field(locale, 'description', self.description_input))
            return
        current_style = category.get('button_style', DEFAULT_BUTTON_STYLE)
        self.style_select = ui.Select(
            options=[
                discord.SelectOption(
                    label=t(f'modules.tickets.category.color_{name}', locale=locale)[:100],
                    value=name, default=current_style == name,
                    emoji=color_icon(name),
                ) for name in BUTTON_STYLES
            ],
            min_values=1, max_values=1,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.category.color_label', locale=locale)[:45],
            component=self.style_select))

    async def on_submit(self, interaction: discord.Interaction):
        ok, emoji = await _read_emoji(interaction, self.emoji_input.value)
        if not ok:
            return
        fields = {'name': (self.name_input.value or '').strip(), 'emoji': emoji}
        if self.dropdown:
            fields['description'] = (self.description_input.value or '').strip() or None
        else:
            values = self.style_select.values
            fields['button_style'] = values[0] if values else DEFAULT_BUTTON_STYLE
        await self.callback_func(interaction, fields)


class CategoryAccessModal(BaseModal):
    """Who may open a ticket here: the allowed roles, the refused ones."""

    def __init__(self, locale: str, category: Dict[str, Any], callback_func):
        super().__init__(
            title=t('modules.tickets.category.access_title', locale=locale)[:45],
            timeout=None)
        self.callback_func = callback_func
        self.allowed_select, self.denied_select = (
            ui.RoleSelect(
                min_values=0, max_values=_MAX_ACCESS_ROLES, required=False,
                default_values=[discord.Object(id=rid) for rid in
                                category.get(key, [])[:_MAX_ACCESS_ROLES]])
            for key in ('allowed_role_ids', 'denied_role_ids'))
        self.add_item(_field(locale, 'allowed', self.allowed_select))
        self.add_item(_field(locale, 'denied', self.denied_select))

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback_func(interaction, {
            'allowed_role_ids': [role.id for role in self.allowed_select.values],
            'denied_role_ids': [role.id for role in self.denied_select.values],
        })


class RolePermissionsModal(BaseModal):
    """What one staff role may do. Nothing ticked takes the role off the staff."""

    def __init__(self, locale: str, role_name: str, granted: List[str], callback_func):
        super().__init__(
            title=t('modules.tickets.permissions.modal_title', locale=locale,
                    role=role_name)[:45],
            timeout=None)
        self.callback_func = callback_func
        self.rights = ui.CheckboxGroup(
            options=[
                discord.CheckboxGroupOption(
                    label=t(f'modules.tickets.permissions.{perm}.name', locale=locale)[:100],
                    description=t(f'modules.tickets.permissions.{perm}.description',
                                  locale=locale)[:100],
                    value=perm, default=perm in granted,
                ) for perm in TICKET_PERMISSIONS
            ],
            min_values=0, max_values=len(TICKET_PERMISSIONS), required=False)
        self.add_item(ui.Label(
            text=t('modules.tickets.permissions.rights_label', locale=locale)[:45],
            description=t('modules.tickets.permissions.rights_hint', locale=locale)[:100],
            component=self.rights))

    async def on_submit(self, interaction: discord.Interaction):
        chosen = self.rights.values or []
        await self.callback_func(interaction, [p for p in TICKET_PERMISSIONS if p in chosen])


class CategoryMessagesModal(BaseModal):
    """The two messages a ticket shows, and the buttons under the first one.

    The opening field holds the **whole** message — its title line, its body,
    its footer — not a paragraph the module then wraps in a card of its own.
    An admin who wants a different heading, a different sign-off or no footer
    at all writes it here, and a line holding nothing but ``---`` becomes a
    real separator in the posted message.

    Both fields are pre-filled with the wording the ticket would use anyway,
    written in the **server** language, not the admin's (``ticket_locale``):
    these are the words the member will read. Only the labels around them
    follow the admin.
    """

    def __init__(self, locale: str, category: Dict[str, Any], callback_func,
                 ticket_locale: str = "en-US", *, modmail: bool = False):
        super().__init__(
            title=t('modules.tickets.messages.modal_title', locale=locale)[:45],
            timeout=None,
        )
        self.callback_func = callback_func

        self.open_input = ui.TextInput(
            style=discord.TextStyle.paragraph, required=False,
            max_length=MAX_TICKET_MESSAGE,
            default=category.get('open_message') or (
                default_modmail_open_message if modmail
                else default_open_message)(ticket_locale),
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.messages.open_label', locale=locale)[:45],
            description=t('modules.tickets.modmail.config.open_hint' if modmail
                          else 'modules.tickets.messages.open_hint', locale=locale)[:100],
            component=self.open_input,
        ))

        self.add_item(ui.TextDisplay(
            _placeholder_help(locale, PLACEHOLDERS) + "\n"
            + t('modules.tickets.messages.separator_hint', locale=locale)))

        self.close_input = ui.TextInput(
            style=discord.TextStyle.paragraph, required=False,
            max_length=MAX_TICKET_MESSAGE,
            default=category.get('close_message') or default_close_message(ticket_locale),
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.messages.close_label', locale=locale)[:45],
            description=t('modules.tickets.messages.close_hint', locale=locale)[:100],
            component=self.close_input,
        ))

        selected = category.get('buttons')
        if selected is None:
            selected = list(DEFAULT_TICKET_BUTTONS)
        self.buttons_select = ui.Select(
            options=[
                discord.SelectOption(
                    label=t(f'modules.tickets.actions.{key}', locale=locale)[:100],
                    value=key,
                    description=t(f'modules.tickets.buttons.{key}_hint',
                                  locale=locale)[:100],
                    default=key in selected, emoji=TICKET_BUTTON_ICONS[key],
                ) for key in TICKET_BUTTONS
            ],
            min_values=0, max_values=len(TICKET_BUTTONS), required=False,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.buttons.label', locale=locale)[:45],
            description=t('modules.tickets.buttons.hint', locale=locale)[:100],
            component=self.buttons_select,
        ))

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback_func(interaction, {
            'open_message': (self.open_input.value or '').strip() or None,
            'close_message': (self.close_input.value or '').strip() or None,
            # An empty selection is a real answer (everything in the "…" menu), so it is
            # stored as an empty list rather than falling back to the default.
            'buttons': [b for b in TICKET_BUTTONS
                        if b in (self.buttons_select.values or [])],
        })


# The three yes/no settings of a category, in one CheckboxGroup: a modal is
# capped at five top-level components, and three separate checkboxes would eat
# the whole budget for what reads as one block of switches anyway.
_OPT_PING_STAFF = "ping_staff_roles"
_OPT_CLAIM = "claim_enabled"
_OPT_CLAIM_LOCK = "claim_lock"
_CATEGORY_SWITCHES = (_OPT_PING_STAFF, _OPT_CLAIM, _OPT_CLAIM_LOCK)


class CategoryOptionsModal(BaseModal):
    """Channel naming, the anti-spam limit, the pings, and the claim switches.

    No limit for a modmail: a member has one at a time, whatever the category.
    """

    def __init__(self, locale: str, category: Dict[str, Any], callback_func, *,
                 modmail: bool = False, side: StaffSide = LOCAL):
        super().__init__(
            title=t('modules.tickets.options.modal_title', locale=locale)[:45],
            timeout=None,
        )
        self.locale = locale
        self.callback_func = callback_func
        self.modmail = modmail

        self.name_format_input = ui.TextInput(
            style=discord.TextStyle.short, required=False,
            max_length=MAX_CHANNEL_NAME,
            default=category.get('name_format') or DEFAULT_NAME_FORMAT,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.options.name_format_label', locale=locale)[:45],
            description=t('modules.tickets.options.name_format_hint',
                          locale=locale)[:100],
            component=self.name_format_input,
        ))

        self.add_item(ui.TextDisplay(_placeholder_help(locale, NAME_PLACEHOLDERS)))

        self.max_open_input = ui.TextInput(
            style=discord.TextStyle.short, required=False, max_length=2,
            default=str(category.get('max_open_per_user', DEFAULT_MAX_OPEN_PER_USER)),
        )
        if not modmail:
            self.add_item(ui.Label(
                text=t('modules.tickets.options.max_open_label', locale=locale)[:45],
                description=t('modules.tickets.options.max_open_hint',
                              locale=locale, max=MAX_OPEN_PER_USER_CEILING)[:100],
                component=self.max_open_input,
            ))

        # The roles to ping are the staff server's. Without rights over there
        # the question is not asked, and the stored answer stays.
        self.ping_select: Any = None
        pinged = category.get('ping_role_ids', [])
        if not side.remote:
            self.ping_select = ui.RoleSelect(
                min_values=0, max_values=10, required=False,
                default_values=[discord.Object(id=rid) for rid in pinged])
        elif side.editable and side.roles():
            options = role_options(side, pinged)
            self.ping_select = ui.Select(
                options=options, min_values=0, max_values=min(10, len(options)),
                required=False)
        if self.ping_select is not None:
            self.add_item(ui.Label(
                text=t('modules.tickets.options.ping_label', locale=locale)[:45],
                description=t('modules.tickets.options.ping_hint', locale=locale)[:100],
                component=self.ping_select,
            ))

        defaults = {_OPT_PING_STAFF: True, _OPT_CLAIM: True, _OPT_CLAIM_LOCK: False}
        self.switches = ui.CheckboxGroup(
            options=[
                discord.CheckboxGroupOption(
                    label=t(f'modules.tickets.options.{key}_label',
                            locale=locale)[:100],
                    value=key,
                    description=t(f'modules.tickets.options.{key}_hint',
                                  locale=locale)[:100],
                    default=bool(category.get(key, defaults[key])),
                ) for key in _CATEGORY_SWITCHES
            ],
            min_values=0, max_values=len(_CATEGORY_SWITCHES), required=False,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.options.switches_label', locale=locale)[:45],
            component=self.switches,
        ))

    async def on_submit(self, interaction: discord.Interaction):
        raw = (self.max_open_input.value or '').strip()
        try:
            max_open = int(raw) if raw else DEFAULT_MAX_OPEN_PER_USER
        except ValueError:
            max_open = DEFAULT_MAX_OPEN_PER_USER
        max_open = max(1, min(max_open, MAX_OPEN_PER_USER_CEILING))

        chosen = set(self.switches.values or [])
        await self.callback_func(interaction, {
            'name_format': (self.name_format_input.value or '').strip()
                           or DEFAULT_NAME_FORMAT,
            **({} if self.modmail else {'max_open_per_user': max_open}),
            **({} if self.ping_select is None else {
                'ping_role_ids': [_picked_id(role) for role in self.ping_select.values]}),
            **{key: key in chosen for key in _CATEGORY_SWITCHES},
        })


def delay_label(minutes: int, locale: str) -> str:
    unit, amount = follow_up.delay_parts(minutes)
    return t(f'modules.tickets.follow_up.config.{unit}', locale=locale, count=amount)


class CategoryFollowUpModal(BaseModal):
    """Automatic follow-up: on or off, the time to answer, when to give up."""

    def __init__(self, locale: str, category: Dict[str, Any], callback_func):
        super().__init__(
            title=t('modules.tickets.follow_up.config.title', locale=locale)[:45],
            timeout=None)
        self.callback_func = callback_func

        def _t(key: str, **values) -> str:
            return t(f'modules.tickets.follow_up.config.{key}', locale=locale, **values)

        self.add_item(ui.TextDisplay(_t('explanation')))
        self.switch = ui.Checkbox(default=category['follow_up_enabled'])
        self.add_item(ui.Label(text=_t('enabled_label')[:45],
                               description=_t('enabled_hint')[:100], component=self.switch))
        # When the wait starts. Without the claim, only the opening is left.
        self.start_select = None
        if category.get('claim_enabled', True):
            on_claim = category['follow_up_on_claim']
            self.start_select = ui.Select(options=[
                discord.SelectOption(label=_t(f'start_{key}')[:100], value=key,
                                     description=_t(f'start_{key}_hint')[:100],
                                     default=(key == 'claim') == on_claim)
                for key in ('opening', 'claim')])
            self.add_item(ui.Label(text=_t('start_label')[:45], component=self.start_select))
        delay = category['follow_up_delay']
        self.delay_select = ui.Select(options=[
            discord.SelectOption(label=delay_label(minutes, locale)[:100], value=str(minutes),
                                 default=minutes == delay)
            for minutes in follow_up.choices_with(delay)])
        self.add_item(ui.Label(text=_t('delay_label')[:45], description=_t('delay_hint')[:100],
                               component=self.delay_select))
        attempts = category['follow_up_attempts']
        self.attempts_select = ui.Select(options=[
            discord.SelectOption(label=_t('attempts_choice', count=count)[:100],
                                 value=str(count), default=count == attempts)
            for count in range(follow_up.MIN_ATTEMPTS, follow_up.MAX_ATTEMPTS + 1)])
        self.add_item(ui.Label(text=_t('attempts_label')[:45],
                               description=_t('attempts_hint')[:100],
                               component=self.attempts_select))

    async def on_submit(self, interaction: discord.Interaction):
        fields: Dict[str, Any] = {'follow_up_enabled': bool(self.switch.value)}
        if self.start_select is not None and self.start_select.values:
            fields['follow_up_on_claim'] = self.start_select.values[0] == 'claim'
        if self.delay_select.values:
            fields['follow_up_delay'] = int(self.delay_select.values[0])
        if self.attempts_select.values:
            fields['follow_up_attempts'] = int(self.attempts_select.values[0])
        await self.callback_func(interaction, fields)


# =========================================================================== #
# Category screen — dynamic items
# =========================================================================== #
class TicketCategoryButton(
    ui.DynamicItem[ui.Button],
    template=(rf"moddy:tickets:catbtn:(?P<action>{_CAT_BUTTON_ACTIONS}):"
              rf"(?P<panel_id>{_ENTRY_ID}):(?P<category_id>{_ENTRY_ID})"),
):
    """An action button on the category editor. Auth: Manage Server."""

    def __init__(self, action: str, panel_id: str, category_id: str, *,
                 label: str = "—", style: discord.ButtonStyle = discord.ButtonStyle.secondary,
                 emoji: Optional[str] = None):
        super().__init__(ui.Button(
            label=label[:80], style=style,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            custom_id=f"moddy:tickets:catbtn:{action}:{panel_id}:{category_id}",
        ))
        self.action = action
        self.panel_id = panel_id
        self.category_id = category_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['action'], match['panel_id'], match['category_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await getattr(self, f"_on_{self.action}")(interaction)

    async def _category(self, interaction) -> Optional[Dict[str, Any]]:
        config = await load_config(interaction.client, interaction.guild_id)
        _, category = locate_category(config, self.panel_id, self.category_id)
        return category

    # -- actions ----------------------------------------------------------- #
    async def _on_back(self, interaction: discord.Interaction):
        await render_panel(interaction, self.panel_id)

    async def _on_identity(self, interaction: discord.Interaction):
        # A modal must be the first response: bounded read for the pre-fill.
        ok, config = await load_before_modal(
            interaction, load_config(interaction.client, interaction.guild_id))
        if not ok:
            return
        panel, category = locate_category(config, self.panel_id, self.category_id)
        if not category:
            await render_panel(interaction, self.panel_id)
            return
        modal = CategoryIdentityModal(
            i18n.get_user_locale(interaction), category, self._apply_identity,
            dropdown=panel['style'] == STYLE_SELECT)
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)

    async def _apply_identity(self, interaction, fields):
        await _update_category(interaction, self.panel_id, self.category_id,
                               fields, repost=True)

    async def _on_access(self, interaction: discord.Interaction):
        # A modal must be the first response: bounded read for the pre-fill.
        ok, category = await load_before_modal(interaction, self._category(interaction))
        if not ok:
            return
        if not category:
            await render_panel(interaction, self.panel_id)
            return
        modal = CategoryAccessModal(
            i18n.get_user_locale(interaction), category, self._apply_plain)
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)

    async def _on_messages(self, interaction: discord.Interaction):
        from utils.guild_language import guild_locale

        async def _state():
            return (await self._category(interaction),
                    await guild_locale(interaction.client, interaction.guild))

        # A modal must be the first response: bounded read for the pre-fill.
        ok, loaded = await load_before_modal(interaction, _state())
        if not ok:
            return
        category, server_locale = loaded
        if not category:
            await render_panel(interaction, self.panel_id)
            return
        modal = CategoryMessagesModal(
            i18n.get_user_locale(interaction), category, self._apply_plain,
            server_locale, modmail=self.panel_id == MODMAIL_PANEL_ID)
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)

    async def _on_options(self, interaction: discord.Interaction):
        async def _state():
            config = await load_config(interaction.client, interaction.guild_id)
            panel, category = locate_category(config, self.panel_id, self.category_id)
            return category, await staff_side(interaction, panel) if panel else LOCAL

        # A modal must be the first response: bounded read for the pre-fill.
        ok, loaded = await load_before_modal(interaction, _state())
        if not ok:
            return
        category, side = loaded
        if not category:
            await render_panel(interaction, self.panel_id)
            return
        modal = CategoryOptionsModal(
            i18n.get_user_locale(interaction), category, self._apply_plain,
            modmail=self.panel_id == MODMAIL_PANEL_ID, side=side)
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)

    async def _apply_plain(self, interaction, fields):
        await _update_category(interaction, self.panel_id, self.category_id, fields)

    async def _on_followup(self, interaction: discord.Interaction):
        # A modal must be the first response: bounded read for the pre-fill.
        ok, category = await load_before_modal(interaction, self._category(interaction))
        if not ok:
            return
        if not category:
            await render_panel(interaction, self.panel_id)
            return
        modal = CategoryFollowUpModal(
            i18n.get_user_locale(interaction), category, self._apply_plain)
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)

    async def _on_perms(self, interaction: discord.Interaction):
        await render_permissions(interaction, self.panel_id, self.category_id)

    async def _on_toggle(self, interaction: discord.Interaction):
        await ack(interaction)
        category = await self._category(interaction)
        if not category:
            await render_panel(interaction, self.panel_id)
            return
        await _update_category(interaction, self.panel_id, self.category_id,
                               {'enabled': not category.get('enabled', True)},
                               repost=True)

    async def _on_delete(self, interaction: discord.Interaction):
        """First click: ask, in a private answer."""
        await ack(interaction)
        category = await self._category(interaction)
        if not category:
            await render_panel(interaction, self.panel_id)
            return
        await ask_deletion(interaction, build_category_deletion(
            self.panel_id, category, i18n.get_user_locale(interaction)))

    async def _on_delcancel(self, interaction: discord.Interaction):
        await cancel_deletion(interaction)

    async def _on_delconfirm(self, interaction: discord.Interaction):
        await ack(interaction)
        bot = interaction.client
        config = await load_config(bot, interaction.guild_id)
        panel = find_panel(config, self.panel_id)
        if not panel:
            await render_root(interaction)
            return

        category = find_category(panel, self.category_id)
        panel['categories'] = [c for c in panel.get('categories', [])
                               if c['id'] != self.category_id]
        success, error = await save_config(bot, interaction.guild_id, config,
                                           interaction.user.id,
                                           repost_panel_id=self.panel_id)
        if not success:
            await report_save_error(interaction, error)
            return
        await finish_deletion(
            interaction,
            t('modules.tickets.category.delete_done', locale=i18n.get_user_locale(interaction)),
            category['name'] if category else "",
            lambda origin: render_panel(origin, self.panel_id))


def build_category_deletion(panel_id: str, category: Dict[str, Any],
                            locale: str) -> TicketDeletionView:
    """What deleting this category loses, and the two answers."""
    texts = 'modules.tickets.category'
    return TicketDeletionView(
        t(f'{texts}.delete_title', locale=locale, name=category['name']),
        t(f'{texts}.delete_description', locale=locale),
        TicketCategoryButton('delcancel', panel_id, category['id'],
                             label=t('modules.config.buttons.cancel', locale=locale)),
        TicketCategoryButton('delconfirm', panel_id, category['id'],
                             label=t(f'{texts}.delete_confirm', locale=locale),
                             style=discord.ButtonStyle.danger, emoji=DELETE))


class TicketCategoryMenuAction(
    ui.DynamicItem[OverflowMenuActionItem],
    template=(rf"moddy:tickets:catmenu:(?P<action>{_CAT_MENU_ACTIONS}):"
              rf"(?P<panel_id>{_ENTRY_ID}):(?P<category_id>{_ENTRY_ID})"),
):
    """An action of the category editor's "..." menu (pause / resume, delete). Auth: Manage Server, re-checked by the shared handler."""

    def __init__(self, action: str, panel_id: str, category_id: str, *, label: str = "—",
                 emoji: Optional[str] = None, danger: bool = False):
        super().__init__(OverflowMenuActionItem(
            label=label[:80],
            style=OverflowMenuActionItemStyle.danger if danger
            else OverflowMenuActionItemStyle.default,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            custom_id=f"moddy:tickets:catmenu:{action}:{panel_id}:{category_id}",
        ))
        self.action = action
        self.panel_id = panel_id
        self.category_id = category_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['action'], match['panel_id'], match['category_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await TicketCategoryButton(
            self.action, self.panel_id, self.category_id).callback(interaction)


class TicketCategoryDestination(
    ui.DynamicItem[ui.ChannelSelect],
    template=(rf"moddy:tickets:catdest:(?P<panel_id>{_ENTRY_ID}):"
              rf"(?P<category_id>{_ENTRY_ID})"),
):
    """Which Discord category the ticket channels are created in."""

    def __init__(self, panel_id: str, category_id: str, *,
                 placeholder: Optional[str] = None,
                 current: Optional[discord.CategoryChannel] = None):
        select = ui.ChannelSelect(
            placeholder=placeholder,
            channel_types=[discord.ChannelType.category],
            min_values=0, max_values=1,
            custom_id=f"moddy:tickets:catdest:{panel_id}:{category_id}",
        )
        if current is not None:
            select.default_values = [current]
        super().__init__(select)
        self.panel_id = panel_id
        self.category_id = category_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['panel_id'], match['category_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get('values') or []
        # A category with no destination cannot be opened, so it disappears
        # from the panel — hence the re-post.
        await _update_category(
            interaction, self.panel_id, self.category_id,
            {'discord_category_id': int(values[0]) if values else None}, repost=True)


class TicketRemoteSelect(
    ui.DynamicItem[ui.Select],
    template=(rf"moddy:tickets:remote:(?P<kind>dest|role):(?P<page>[0-9]):"
              rf"(?P<panel_id>{_ENTRY_ID}):(?P<category_id>{_ENTRY_ID})"),
):
    """A Discord category or a role of the *staff server*, when it is another one.

    Discord's own selects only list the server /config is opened on. A list
    holds 25 entries: past that, the next ones are in a second select under it.
    Auth: Manage Server here; the save checks the rights over there
    (``TicketsModule.authorize_change``).
    """

    def __init__(self, kind: str, page: int, panel_id: str, category_id: str, *,
                 item: Optional[ui.Select] = None):
        custom_id = f"moddy:tickets:remote:{kind}:{page}:{panel_id}:{category_id}"
        item = item or ui.Select(options=[discord.SelectOption(label="—", value="none")])
        item.custom_id = custom_id
        super().__init__(item)
        self.kind = kind
        self.panel_id = panel_id
        self.category_id = category_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['kind'], int(match['page']), match['panel_id'], match['category_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get('values') or []
        chosen = int(values[0]) if values and values[0].isdecimal() else None
        if self.kind == 'dest':
            await _update_category(interaction, self.panel_id, self.category_id,
                                   {'discord_category_id': chosen}, repost=True)
        elif chosen is None:
            await ack(interaction)
        else:
            await _open_role_form(interaction, self.panel_id, self.category_id, chosen)


def add_remote_selects(container: ui.Container, kind: str, entries, panel_id: str,
                       category_id: str, placeholder: str,
                       current: Optional[int] = None) -> None:
    """Everything there is to pick, 25 per select, at most ``_MAX_REMOTE_PAGES``."""
    pages = [entries[i:i + 25] for i in range(0, len(entries), 25)][:_MAX_REMOTE_PAGES]
    for number, page in enumerate(pages):
        label = placeholder if len(pages) == 1 else f"{placeholder} ({number + 1}/{len(pages)})"
        container.add_item(ui.ActionRow(TicketRemoteSelect(
            kind, number, panel_id, category_id, item=ui.Select(
                placeholder=label[:150], min_values=0, max_values=1,
                options=[discord.SelectOption(
                    label=entry.name[:100], value=str(entry.id), default=entry.id == current)
                    for entry in page]))))


# =========================================================================== #
# Category screen
# =========================================================================== #
def _mentions(role_ids, side: StaffSide = LOCAL) -> str:
    """The first roles as mentions, then "+N"."""
    ids = list(role_ids)
    text = " ".join(side.role(rid) for rid in ids[:_MAX_SHOWN_ROLES])
    extra = len(ids) - _MAX_SHOWN_ROLES
    return f"{text} +{extra}" if extra > 0 else text


def locked_notice(side: StaffSide, locale: str) -> str:
    """Why nothing can be picked on the staff server."""
    return f"-# {INFO} " + t(
        f"modules.tickets.staff_server.{'locked' if side.guild else 'gone'}", locale=locale)


class TicketCategoryConfigView(BaseView):
    """One category: what is set in the container, the buttons that change it under.

    Not registered — see the module docstring. Auth: Manage Server, re-checked
    inside every dynamic item's callback.
    """

    def __init__(self, bot, guild_id: int, locale: str, panel: Dict[str, Any],
                 category: Dict[str, Any], side: StaffSide = LOCAL):
        super().__init__()  # timeout=None
        self.side = side
        self.bot = bot
        self.guild_id = guild_id
        self.locale = locale
        self.panel = panel
        self.category = category
        self.modmail = panel['id'] == MODMAIL_PANEL_ID

        self._build_view()

    def _build_view(self):
        self.clear_items()
        enabled = self.category.get('enabled', True)
        container = ui.Container(accent_colour=state_accent(None if enabled else 'paused'))

        name = self.category['name']
        container.add_item(crumb(
            self.locale, 'tickets', panel_label(self.panel, self.locale), name))
        container.add_item(ui.TextDisplay(
            f"### {self.category.get('emoji') or ''} {name}".replace("  ", " ")))

        if not enabled:
            container.add_item(ui.TextDisplay(
                f"{WARNING} {t('modules.tickets.category.paused_notice', locale=self.locale)}"))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # 1. Destination.
        hint = (t('modules.tickets.staff_server.destination_hint', locale=self.locale,
                  server=self.side.name) if self.side.remote
                else t('modules.tickets.category.destination_hint', locale=self.locale))
        container.add_item(ui.TextDisplay(
            f"**{t('modules.tickets.category.destination_title', locale=self.locale)}**{REQUIRED_FIELDS}\n"
            f"-# {hint}"))
        current = self.bot.get_channel(self.category['discord_category_id']) \
            if self.bot and self.category.get('discord_category_id') else None
        placeholder = t('modules.tickets.category.destination_placeholder', locale=self.locale)
        if not self.side.remote:
            container.add_item(ui.ActionRow(TicketCategoryDestination(
                self.panel['id'], self.category['id'], placeholder=placeholder,
                current=current if isinstance(current, discord.CategoryChannel) else None)))
        elif self.side.editable:
            add_remote_selects(
                container, 'dest', self.side.categories(), self.panel['id'],
                self.category['id'], placeholder, self.category.get('discord_category_id'))
            if not self.side.categories():
                container.add_item(ui.TextDisplay(f"{INFO} " + t(
                    'modules.tickets.staff_server.no_category', locale=self.locale)))
        else:
            if current:
                container.add_item(ui.TextDisplay(self.side.channel(current)))
            container.add_item(ui.TextDisplay(locked_notice(self.side, self.locale)))
        if not current:
            container.add_item(ui.TextDisplay(
                f"-# {WARNING} "
                f"{t('modules.tickets.category.destination_missing', locale=self.locale)}"))
        # Warn now, not on a member's first click: the category's own
        # permissions can strip what Moddy's role holds server-wide.
        if isinstance(current, discord.CategoryChannel):
            blockers = destination_blockers(current.guild, current)
            if blockers:
                container.add_item(ui.TextDisplay(
                    f"{WARNING} " + t('modules.tickets.category.destination_blocked',
                                      locale=self.locale,
                                      permissions=", ".join(f"`{m}`" for m in blockers))))
            elif self.modmail and not can_act_in(
                    current, current.guild.me, ["manage_webhooks"]):
                container.add_item(ui.TextDisplay(
                    f"{INFO} {t('modules.tickets.modmail.config.no_webhook', locale=self.locale)}"))

        # 2. What is set. The buttons are under the container.
        container.add_item(setting_line(self._t('staff_title'), self._staff_summary()))
        container.add_item(setting_line(self._t('access_title'), self._access_summary()))
        container.add_item(setting_line(self._t('options'), self._options_summary()))
        container.add_item(setting_line(
            t('modules.tickets.follow_up.config.title', locale=self.locale),
            self._follow_up_summary()))

        self.add_item(container)
        self._build_buttons()

    def _t(self, key: str, **values) -> str:
        return t(f'modules.tickets.category.{key}', locale=self.locale, **values)

    def _staff_summary(self) -> str:
        roles = self.category.get('permissions', {})
        return _mentions(roles, self.side) if roles else (
            f"{WARNING} {t('modules.tickets.permissions.nobody', locale=self.locale)}")

    def _access_summary(self) -> str:
        allowed = self.category.get('allowed_role_ids')
        denied = self.category.get('denied_role_ids')
        text = _mentions(allowed) if allowed else self._t('access_everyone')
        if denied:
            text += f" · {self._t('access_except', roles=_mentions(denied))}"
        return text

    def _options_summary(self) -> str:
        parts = [f"`{self.category.get('name_format', '')}`"]
        if not self.modmail:  # one modmail at a time, whatever the category
            parts.append(self._t('summary_max_open',
                                 max=self.category.get('max_open_per_user', 1)))
        claim = 'summary_claim_off'
        if self.category.get('claim_enabled', True):
            claim = ('summary_claim_locked' if self.category.get('claim_lock')
                     else 'summary_claim_on')
        parts.append(self._t(claim))
        return " · ".join(parts)

    def _follow_up_summary(self) -> str:
        if not self.category['follow_up_enabled']:
            return t('modules.tickets.follow_up.config.summary_off', locale=self.locale)
        text = t('modules.tickets.follow_up.config.summary_on', locale=self.locale,
                 delay=delay_label(self.category['follow_up_delay'], self.locale),
                 count=self.category['follow_up_attempts'])
        if follow_up.starts_on_claim(self.category):
            text += " · " + t('modules.tickets.follow_up.config.summary_claim',
                              locale=self.locale)
        return text

    def _build_buttons(self):
        panel_id, category_id = self.panel['id'], self.category['id']
        enabled = self.category.get('enabled', True)

        row = ui.ActionRow()
        row.add_item(TicketCategoryButton(
            'back', panel_id, category_id,
            label=t('modules.config.buttons.back', locale=self.locale),
            style=discord.ButtonStyle.secondary, emoji=BACK))
        for action, label, icon in (('perms', 'permissions', PERMISSIONS_ICON),
                                    ('access', 'access_button', TICKET_ACCESS),
                                    ('identity', 'identity', TICKET_APPEARANCE),
                                    ('messages', 'messages', MESSAGE)):
            row.add_item(TicketCategoryButton(
                action, panel_id, category_id, label=self._t(label), emoji=icon))
        self.add_item(row)

        row = ui.ActionRow()
        row.add_item(TicketCategoryButton(
            'options', panel_id, category_id, label=self._t('options'), emoji=TICKET_OPTIONS))
        row.add_item(TicketCategoryButton(
            'followup', panel_id, category_id,
            label=t('modules.tickets.follow_up.config.title', locale=self.locale),
            emoji=PENDING))
        row.add_item(OverflowMenu(OverflowMenuGroup(
            TicketCategoryMenuAction(
                'toggle', panel_id, category_id,
                label=t('modules.tickets.category.pause' if enabled
                        else 'modules.tickets.category.resume', locale=self.locale),
                emoji=PAUSE if enabled else PLAY),
            TicketCategoryMenuAction(
                'delete', panel_id, category_id,
                label=t('modules.tickets.category.delete', locale=self.locale),
                emoji=DELETE, danger=True),
        )))
        self.add_item(row)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)


# =========================================================================== #
# Permissions screen — dynamic items
# =========================================================================== #
async def _open_role_form(interaction: discord.Interaction, panel_id: str,
                          category_id: str, role_id: int) -> None:
    """The rights of one role, in a form. A role new to the staff starts from
    the usual set; nothing is stored until the form is sent."""
    bot = interaction.client
    # A modal must be the first response: bounded read for the pre-fill.
    async def _state():
        config = await load_config(bot, interaction.guild_id)
        panel, category = locate_category(config, panel_id, category_id)
        return category, await staff_side(interaction, panel) if panel else LOCAL

    ok, loaded = await load_before_modal(interaction, _state())
    if not ok:
        return
    category, side = loaded
    if not category:
        await render_permissions(interaction, panel_id, category_id)
        return

    async def apply(inner: discord.Interaction, chosen: List[str]):
        await ack(inner)
        fresh = await load_config(bot, inner.guild_id)
        _, target = locate_category(fresh, panel_id, category_id)
        if not target:
            await render_root(inner)
            return
        # No right left is the same thing as no entry: an empty one would list
        # a role that can do nothing.
        if chosen:
            target['permissions'][str(role_id)] = chosen
        else:
            target['permissions'].pop(str(role_id), None)
        success, error = await save_config(bot, inner.guild_id, fresh, inner.user.id,
                                           locale=i18n.get_user_locale(inner))
        if not success:
            await report_save_error(inner, error)
            return
        await render_permissions(inner, panel_id, category_id)

    host = side.guild if side.remote else interaction.guild
    role = host.get_role(role_id) if host else None
    modal = RolePermissionsModal(
        i18n.get_user_locale(interaction), role.name if role else str(role_id),
        category['permissions'].get(str(role_id)) or list(DEFAULT_ROLE_PERMISSIONS), apply)
    modal.bot = bot
    await interaction.response.send_modal(modal)


class TicketPermRoleSelect(
    ui.DynamicItem[ui.RoleSelect],
    template=(rf"moddy:tickets:permrole:(?P<panel_id>{_ENTRY_ID}):"
              rf"(?P<category_id>{_ENTRY_ID})"),
):
    """Pick a role: its rights open in a form."""

    def __init__(self, panel_id: str, category_id: str, *,
                 placeholder: Optional[str] = None):
        super().__init__(ui.RoleSelect(
            placeholder=placeholder, min_values=0, max_values=1,
            custom_id=f"moddy:tickets:permrole:{panel_id}:{category_id}"))
        self.panel_id = panel_id
        self.category_id = category_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['panel_id'], match['category_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get('values') or []
        if not values:
            await ack(interaction)
            return
        await _open_role_form(interaction, self.panel_id, self.category_id, int(values[0]))


class TicketPermButton(
    ui.DynamicItem[ui.Button],
    template=(rf"moddy:tickets:permbtn:(?P<action>{_PERM_BUTTON_ACTIONS}):"
              rf"(?P<panel_id>{_ENTRY_ID}):(?P<category_id>{_ENTRY_ID}):"
              rf"(?P<role_id>[0-9]+)"),
):
    """Back to the category, or edit the rights of one role.

    ``role_id`` is ``0`` on the Back button — always encoding it keeps
    one template for both buttons instead of two that could cross-match.
    """

    def __init__(self, action: str, panel_id: str, category_id: str,
                 role_id: int = 0, *, label: str = "—",
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary,
                 emoji: Optional[str] = None):
        super().__init__(ui.Button(
            label=label[:80], style=style,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            custom_id=f"moddy:tickets:permbtn:{action}:{panel_id}:{category_id}:{role_id}",
        ))
        self.action = action
        self.panel_id = panel_id
        self.category_id = category_id
        self.role_id = role_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['action'], match['panel_id'], match['category_id'],
                   int(match['role_id']))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return

        if self.action == 'back':
            await render_category(interaction, self.panel_id, self.category_id)
            return

        await _open_role_form(interaction, self.panel_id, self.category_id, self.role_id)


# =========================================================================== #
# Permissions screen
# =========================================================================== #
class TicketPermissionsConfigView(BaseView):
    """The staff roles of a category and their rights. Not registered — see module docstring."""

    def __init__(self, bot, guild_id: int, locale: str, panel: Dict[str, Any],
                 category: Dict[str, Any], side: StaffSide = LOCAL):
        super().__init__()  # timeout=None
        self.side = side
        self.bot = bot
        self.guild_id = guild_id
        self.locale = locale
        self.panel = panel
        self.category = category

        self._build_view()

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=state_accent(None))
        title = t('modules.tickets.category.permissions', locale=self.locale)
        container.add_item(crumb(
            self.locale, 'tickets', panel_label(self.panel, self.locale),
            self.category['name'], title))
        container.add_item(ui.TextDisplay(f"### {PERMISSIONS_ICON} {title}"))
        description = t('modules.tickets.permissions.description', locale=self.locale)
        if self.side.remote:
            description = t('modules.tickets.staff_server.permissions_description',
                            locale=self.locale, server=self.side.name)
        container.add_item(ui.TextDisplay(description))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        roles = self.category.get('permissions', {})
        if not roles:
            container.add_item(ui.TextDisplay(
                f"{WARNING} "
                f"{t('modules.tickets.permissions.nobody', locale=self.locale)}"))
        else:
            add_entries(container, [self._render_role(role_id, perms)
                                    for role_id, perms in roles.items()])

        placeholder = t('modules.tickets.permissions.role_placeholder', locale=self.locale)
        if not self.side.remote:
            container.add_item(ui.ActionRow(TicketPermRoleSelect(
                self.panel['id'], self.category['id'], placeholder=placeholder)))
        elif self.side.editable:
            add_remote_selects(container, 'role', self.side.roles(), self.panel['id'],
                               self.category['id'], placeholder)
        else:
            container.add_item(ui.TextDisplay(locked_notice(self.side, self.locale)))
        self.add_item(container)

        self.add_item(ui.ActionRow(TicketPermButton(
            'back', self.panel['id'], self.category['id'],
            label=t('modules.config.buttons.back', locale=self.locale), emoji=BACK)))

    def _render_role(self, role_id: str, perms: List[str]) -> str:
        if PERM_ADMIN in perms:
            summary = t('modules.tickets.permissions.admin.name', locale=self.locale)
        else:
            summary = ", ".join(
                t(f'modules.tickets.permissions.{p}.name', locale=self.locale)
                for p in TICKET_PERMISSIONS if p in perms)
        return f"{self.side.role(role_id)}\n-# {summary or '—'}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)


# =========================================================================== #
# Persistence marker
# =========================================================================== #
class TicketsConfigPersistence(BaseView):
    """Marker view: registers every dynamic item of the ticket config screens.

    The panel, category and permission screens are all built from dynamic
    items rather than registered views, because each of them is scoped to an
    entity (a panel, a category, a role) that a static custom_id cannot carry.
    """

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        from modules.configs.tickets_panel_config import (
            TicketPanelButton, TicketPanelChannelSelect, TicketPanelMenuAction,
            TicketPanelSelect,
        )
        bot.add_dynamic_items(
            TicketPanelButton, TicketPanelSelect, TicketPanelChannelSelect,
            TicketCategoryButton, TicketCategoryDestination,
            TicketCategoryMenuAction, TicketPanelMenuAction,
            TicketPermRoleSelect, TicketPermButton, TicketRemoteSelect,
        )
