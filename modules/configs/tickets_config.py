"""
``/config`` → Tickets: the panel list and the panel editor.

The category editor lives next door in ``tickets_category_config.py``; both
share the helpers at the top of this file.

Navigation
----------
::

    Panels  ──► Panel  ──► Category  ──► Staff  ──► Rights of a role (modal)
      │           │           └──► Access / Appearance / Messages / Options (modals)
      │           └──► Message (modal)
      ├──► Add a panel (modal)
      └──► Settings  ──► Tickets by DM (until it is configured, then in the list)

Every screen reads the same way: one row per thing to configure, saying what is
stored, with its own button beside it. Nothing is listed twice, and a screen
says in one line what is missing before members can use it.

Every change is applied **immediately** — there is no Save/Cancel batching.
That is not a shortcut: the screens below are built from
:class:`discord.ui.DynamicItem`\\ s that carry the panel (and category) id in
their ``custom_id`` and reconstruct themselves from scratch on every click, so
there is no ``self`` to stage edits on. Same reasoning, and the same trade, as
the Logs category screen — see docs/guides/PERSISTENT_VIEWS.md.

Free servers get ``FREE_MAX_PANELS`` panels and ``FREE_MAX_CATEGORIES``
categories per panel; premium raises both. The limit is re-read from the
database at the moment of the action, never from the rendered panel (a screen
can sit open for hours — see docs/guides/PREMIUM.md).
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import discord
from discord import ui
from moddy.ui import ColorPicker

from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from modules.configs._common import (
    ack, check_guild_perms, config_state, crumb, crumb_segment, load_before_modal, quote,
    module_manage_button, open_main_config, show, state_accent,
)
from modules.tickets import (
    DEFAULT_ACCENT_COLOR,
    MAX_RETENTION_DAYS,
    SETTING_LOG_CHANNEL,
    SETTING_RETENTION,
    SETTING_SWITCHES,
    MAX_PANEL_DESCRIPTION,
    MAX_PANEL_NAME,
    MAX_PANEL_TITLE,
    MODULE_ID,
    PANEL_CHANNEL_TYPES,
    PANEL_STYLES,
    SETTING_TRANSCRIPTS,
    STYLE_BUTTONS,
    default_panel_description,
    default_panel_title,
    find_panel,
    get_limits,
    manages_guild,
    MODMAIL_PANEL_ID,
    default_modmail_description,
    default_modmail_title,
    new_panel_id,
    normalize_config,
    normalize_modmail,
    normalize_settings,
    staff_guild_id,
)
from utils.components_v2 import create_error_message, create_success_message
from utils.emojis import (
    ADD, BACK, INFO, MESSAGE, PREMIUM, SETTINGS, TICKET, TICKET_PANEL, TOGGLE_OFF, TOGGLE_ON,
    WARNING,
)
from utils.i18n import i18n, t

logger = logging.getLogger('moddy.modules.tickets_config')

_ENTRY_ID = r"[a-z0-9_]+"

# Root screen: guild-scoped, so static custom_ids are enough.
_CID_ROOT_BACK = "moddy:tickets:cfg:back"
_CID_ROOT_ADD = "moddy:tickets:cfg:add"
_CID_ROOT_MANAGE = "moddy:tickets:cfg:manage"

# Module-wide settings screen — guild-scoped too, so static ids are enough.
_CID_ROOT_SETTINGS = "moddy:tickets:cfg:settings"
_CID_SET_BACK = "moddy:tickets:set:back"
_CID_SET_LOG = "moddy:tickets:set:log"
_CID_SET_RETENTION = "moddy:tickets:set:retention"
_CID_SET_MODMAIL = "moddy:tickets:set:modmail"
_CID_SET_TOGGLE = "moddy:tickets:set:toggle:"  # + the setting's key

# Text blocks one list may use (see add_entries).
_MAX_BLOCKS = 15

PREMIUM_URL = "https://dashboard.moddy.app/select-premium-servers"


# =========================================================================== #
# Shared helpers
# =========================================================================== #
async def load_config(bot, guild_id: int) -> Dict[str, Any]:
    """The guild's ticket configuration, always in its normalised shape."""
    saved = await bot.module_manager.get_module_config(guild_id, MODULE_ID)
    return normalize_config(saved)


async def save_config(bot, guild_id: int, config: Dict[str, Any],
                      actor_id: Optional[int] = None,
                      *, repost_panel_id: Optional[str] = None,
                      repost_all: bool = False, locale: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """Persist the configuration and bring the panel messages back in line.

    ``repost_panel_id`` / ``repost_all`` are explicit because re-posting is a
    delete + send round-trip: it is done for the changes that are *visible on
    the panel message* (its wording, its colour, its buttons, its channel) and
    skipped for the ones that are not (permissions, ticket messages, who may
    open a category).
    """
    success, error = await bot.module_manager.save_module_config(
        guild_id, MODULE_ID, normalize_config(config), actor_id=actor_id, locale=locale)
    if not success:
        return False, error

    if not (repost_panel_id or repost_all):
        return True, None

    module = await bot.module_manager.get_module_instance(guild_id, MODULE_ID)
    if not module:
        return True, None
    try:
        if repost_all:
            await module.refresh_all_panels()
        else:
            panel = module.get_panel(repost_panel_id)
            if panel:
                await module.refresh_panel(panel)
    except Exception as e:  # a failed re-post must not undo a stored config
        logger.error(f"[Tickets] Could not refresh panel(s) for guild {guild_id}: {e}")
    return True, None


async def report_save_error(interaction: discord.Interaction, error: Optional[str]) -> None:
    locale = i18n.get_user_locale(interaction)
    view = create_error_message(
        t('modules.tickets.errors.title', locale=locale),
        t('modules.config.save.error', locale=locale, error=error or ''))
    if interaction.response.is_done():
        await interaction.followup.send(view=view, ephemeral=True)
    else:
        await interaction.response.send_message(view=view, ephemeral=True)


async def render_root(interaction: discord.Interaction) -> None:
    """(Re)build and show the panel list."""
    await ack(interaction)
    view = await TicketsConfigView.create(
        interaction.client, interaction.guild_id, interaction.user.id,
        i18n.get_user_locale(interaction))
    await _edit(interaction, view)


async def render_panel(interaction: discord.Interaction, panel_id: str) -> None:
    """(Re)build and show one panel's editor, or fall back to the list."""
    from modules.configs.tickets_panel_config import TicketPanelConfigView

    await ack(interaction)
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    config = await load_config(bot, interaction.guild_id)
    panel = find_panel(config, panel_id)
    if not panel:
        await render_root(interaction)
        return
    limits = await get_limits(bot, interaction.guild_id)
    await _edit(interaction, TicketPanelConfigView(
        bot, interaction.guild_id, locale, panel, limits,
        await staff_side(interaction, panel)))


async def _edit(interaction: discord.Interaction, view: ui.LayoutView) -> None:
    """Replace the panel in place, whether or not the interaction was deferred."""
    await show(interaction, view)


# =========================================================================== #
# The server the staff answer from
# =========================================================================== #
@dataclass(frozen=True)
class StaffSide:
    """Where a panel's Discord category and staff roles are.

    Everywhere but in a modmail answered from another server, that is the server
    /config is opened on (``LOCAL``). On another one, Discord's own channel and
    role selects cannot be used (they only list the current server) and a
    mention shows nothing: the screens list and name things themselves.
    """

    remote: bool = False
    guild: Optional[discord.Guild] = None  # remote only; None = Moddy left it
    editable: bool = True  # this person has Manage Server over there

    @property
    def name(self) -> str:
        return self.guild.name if self.guild else "—"

    def role(self, role_id: Any) -> str:
        if not self.remote:
            return f"<@&{role_id}>"
        role = self.guild.get_role(int(role_id)) if self.guild else None
        return f"`@{role.name}`" if role else f"`{role_id}`"

    def channel(self, channel: discord.abc.GuildChannel) -> str:
        return f"`{channel.name}`" if self.remote else f"<#{channel.id}>"

    def roles(self) -> List[discord.Role]:
        """The roles somebody can hold, the highest first: staff roles are there."""
        return [role for role in reversed(self.guild.roles)
                if not role.is_default() and not role.managed] if self.guild else []

    def categories(self) -> List[discord.CategoryChannel]:
        return list(self.guild.categories) if self.guild else []


LOCAL = StaffSide()


async def staff_side(interaction: discord.Interaction, panel: Dict[str, Any]) -> StaffSide:
    host = staff_guild_id(panel, interaction.guild_id)
    if host == interaction.guild_id:
        return LOCAL
    guild = interaction.client.get_guild(host)
    return StaffSide(True, guild, guild is not None and await manages_guild(
        guild, interaction.user.id))


def role_options(side: StaffSide, chosen=()) -> List[discord.SelectOption]:
    """One list of roles for a form: the chosen ones, then the highest."""
    chosen = {int(rid) for rid in chosen}
    roles = sorted(side.roles(), key=lambda role: role.id not in chosen)
    return [discord.SelectOption(label=role.name[:100], value=str(role.id),
                                 default=role.id in chosen) for role in roles[:25]]


def panel_label(panel: Dict[str, Any], locale: str) -> str:
    """A panel by its own name; the modmail, which has none, by ours."""
    if panel['id'] == MODMAIL_PANEL_ID:
        return t('modules.tickets.modmail.config.name', locale=locale)
    return panel['name']


def panel_icon(panel: Dict[str, Any]) -> str:
    """What tells the tickets by DM from the panels wherever both are listed."""
    return MESSAGE if panel['id'] == MODMAIL_PANEL_ID else TICKET_PANEL


def modmail_configured(modmail: Dict[str, Any]) -> bool:
    """Whether somebody touched the tickets by DM: until then, no list shows them."""
    return bool(modmail.get('enabled') or modmail.get('categories')
                or modmail.get('channel_id'))


def limit_notice(locale: str, key: str, limits: Dict[str, Any], maximum: int) -> str:
    """Shown only once a limit is reached: what it is, and what premium gives."""
    text = f"-# {t(f'modules.tickets.config.{key}', locale=locale, max=maximum)}"
    if not limits.get('premium'):
        text += (f"\n-# {PREMIUM} "
                 f"{t('modules.tickets.config.premium_hint', locale=locale)}")
    return text


def panel_status(panel: Dict[str, Any], locale: str, bot=None) -> str:
    """Can members use this panel, and if not, what is missing. One line."""
    def text(key: str, **values) -> str:
        return t(f'modules.tickets.config.status.{key}', locale=locale, **values)

    modmail = panel['id'] == MODMAIL_PANEL_ID
    ready = any(c.get('enabled') and c.get('discord_category_id')
                for c in panel.get('categories', []))
    if not panel.get('enabled'):
        return text('off' if modmail else 'paused')
    if not modmail and not panel.get('channel_id'):
        return f"{WARNING} {text('no_channel')}"
    if not ready:
        return f"{WARNING} {text('no_category')}"
    if modmail:
        if bot is not None and panel.get('staff_guild_id') \
                and bot.get_guild(panel['staff_guild_id']) is None:
            return f"{WARNING} {text('staff_server_gone')}"
        return text('modmail_on')
    if not panel.get('message_id'):
        return f"{WARNING} {text('not_posted')}"
    return text('online', channel=f"<#{panel['channel_id']}>")


def setting_line(title: str, value: str) -> ui.TextDisplay:
    """One thing that is configured: its name and what is stored. Its button is
    under the container, named after it."""
    return ui.TextDisplay(f"**{title}**\n{value}")


def add_entries(container: ui.Container, entries: List[str],
                max_blocks: int = _MAX_BLOCKS) -> None:
    """A list, one text block per entry so that Discord spaces them. A message
    holds 40 components: past ``max_blocks``, the last ones share a block."""
    head, tail = entries[:max_blocks - 1], entries[max_blocks - 1:]
    for text in head:
        container.add_item(ui.TextDisplay(quote(text)))
    if tail:
        container.add_item(ui.TextDisplay("\n".join(quote(text) for text in tail)))


# =========================================================================== #
# Deleting (a panel, a category, the tickets by DM)
# =========================================================================== #
#: Confirmation message id -> the click that asked for it, whose token still
#: edits the /config screen behind. Lost on a restart: that screen then stays
#: as it was, and falls back to the list on its next click.
_deletion_origins: "OrderedDict[int, discord.Interaction]" = OrderedDict()


class TicketDeletionView(BaseView):
    """The private answer that asks before deleting. Not registered: both
    buttons are dynamic items of the panel / category screens."""

    def __init__(self, title: str, description: str, *buttons: ui.Item):
        super().__init__()  # timeout=None
        container = ui.Container(accent_colour=discord.Colour(COLORS["error"]))
        container.add_item(ui.TextDisplay(f"### {WARNING} {title}\n{description}"))
        self.add_item(container)
        self.add_item(ui.ActionRow(*buttons))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)


async def ask_deletion(interaction: discord.Interaction, view: TicketDeletionView) -> None:
    """Ask in an answer of its own; the /config screen stays as it is."""
    await ack(interaction)
    message = await interaction.followup.send(view=view, ephemeral=True, wait=True)
    _deletion_origins[message.id] = interaction
    while len(_deletion_origins) > 200:
        _deletion_origins.popitem(last=False)


async def cancel_deletion(interaction: discord.Interaction) -> None:
    await ack(interaction)
    _deletion_origins.pop(interaction.message.id, None)
    await interaction.delete_original_response()


async def finish_deletion(interaction: discord.Interaction, title: str, name: str,
                          refresh: Callable[[discord.Interaction], Awaitable[None]]) -> None:
    """Say it is done, and bring the /config screen behind up to date."""
    await show(interaction, create_success_message(title, name))
    origin = _deletion_origins.pop(interaction.message.id, None)
    if origin is None:
        return
    try:
        await refresh(origin)
    except discord.HTTPException as e:  # dismissed, or its token expired
        logger.debug(f"[Tickets] Could not refresh the screen behind a deletion: {e}")


def _switch_row(title: str, hint: str, accessory: ui.Item) -> ui.Section:
    """An on/off setting: the button is its state, so it sits beside it."""
    return ui.Section(ui.TextDisplay(f"**{title}**\n-# {hint}"), accessory=accessory)


# =========================================================================== #
# Panel modals
# =========================================================================== #
class PanelNameModal(BaseModal):
    """A panel's internal name, plus its channel when it is being created.

    Creating asks for nothing else: the message starts from the default
    wording, which its own form then edits.
    """

    def __init__(self, locale: str, panel: Optional[Dict[str, Any]], callback_func):
        super().__init__(
            title=t('modules.tickets.panel.modal_title_rename' if panel
                    else 'modules.tickets.panel.modal_title_new', locale=locale)[:45],
            timeout=None,
        )
        self.creating = panel is None
        self.callback_func = callback_func
        self.name_input = ui.TextInput(
            style=discord.TextStyle.short, required=True,
            max_length=MAX_PANEL_NAME, default=(panel or {}).get('name'),
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.panel.name_label', locale=locale)[:45],
            description=t('modules.tickets.panel.name_hint', locale=locale)[:100],
            component=self.name_input,
        ))
        self.channel_select = ui.ChannelSelect(
            channel_types=PANEL_CHANNEL_TYPES, min_values=1, max_values=1, required=True)
        if self.creating:
            self.add_item(ui.Label(
                text=t('modules.tickets.panel.channel_title', locale=locale)[:45],
                description=t('modules.tickets.panel.channel_hint', locale=locale)[:100],
                component=self.channel_select,
            ))

    async def on_submit(self, interaction: discord.Interaction):
        fields: Dict[str, Any] = {'name': (self.name_input.value or '').strip()}
        if self.creating:
            chosen = self.channel_select.values
            fields['channel_id'] = chosen[0].id if chosen else None
        await self.callback_func(interaction, fields)


class PanelAppearanceModal(BaseModal):
    """The panel message: wording, colour, buttons or dropdown.

    The modmail's contact message is optional and has a single button: no
    rendering to choose, but its channel, which its screen does not show.
    """

    def __init__(self, locale: str, panel: Dict[str, Any], callback_func):
        self.modmail = panel.get('id') == MODMAIL_PANEL_ID
        super().__init__(
            title=t('modules.tickets.modmail.config.modal_title' if self.modmail
                    else 'modules.tickets.panel.modal_title_edit', locale=locale)[:45],
            timeout=None,
        )
        self.locale = locale
        self.callback_func = callback_func

        self.channel_select = ui.ChannelSelect(
            channel_types=PANEL_CHANNEL_TYPES, min_values=0, max_values=1, required=False)
        if self.modmail:
            if panel.get('channel_id'):
                self.channel_select.default_values = [discord.Object(id=panel['channel_id'])]
            self.add_item(ui.Label(
                text=t('modules.tickets.modmail.config.channel_title', locale=locale)[:45],
                description=t('modules.tickets.modmail.config.channel_hint',
                              locale=locale)[:100],
                component=self.channel_select,
            ))

        # Pre-filled with what the panel would show anyway, so the admin edits
        # a real message instead of guessing in front of an empty box.
        self.title_input = ui.TextInput(
            style=discord.TextStyle.short, required=False,
            max_length=MAX_PANEL_TITLE,
            default=panel.get('title') or (
                default_modmail_title if self.modmail else default_panel_title)(locale),
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.panel.title_label', locale=locale)[:45],
            description=None if self.modmail
            else t('modules.tickets.panel.title_hint', locale=locale)[:100],
            component=self.title_input,
        ))

        self.description_input = ui.TextInput(
            style=discord.TextStyle.paragraph, required=False,
            max_length=MAX_PANEL_DESCRIPTION,
            default=panel.get('description') or (
                default_modmail_description if self.modmail
                else default_panel_description)(locale),
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.panel.description_label', locale=locale)[:45],
            description=t('modules.tickets.panel.description_hint', locale=locale)[:100],
            component=self.description_input,
        ))

        accent = panel.get('accent_color')
        self.color_input = ColorPicker(
            custom_id="moddy:tickets:panel:color", required=False,
            default=accent if accent is not None else DEFAULT_ACCENT_COLOR,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.panel.color_label', locale=locale)[:45],
            description=t('modules.tickets.panel.color_hint', locale=locale)[:100],
            component=self.color_input,
        ))

        if self.modmail:
            return
        self.style_input = ui.RadioGroup(required=True, options=[
            discord.RadioGroupOption(
                label=t(f'modules.tickets.panel.style_{style}', locale=locale)[:100],
                description=t(f'modules.tickets.panel.style_{style}_hint',
                              locale=locale)[:100],
                value=style, default=panel.get('style', STYLE_BUTTONS) == style,
            ) for style in PANEL_STYLES
        ])
        self.add_item(ui.Label(
            text=t('modules.tickets.panel.style_title', locale=locale)[:45],
            component=self.style_input,
        ))
        self.placeholder_input = ui.TextInput(
            style=discord.TextStyle.short, required=False,
            max_length=150, default=panel.get('placeholder'),
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.panel.placeholder_label', locale=locale)[:45],
            description=t('modules.tickets.panel.placeholder_hint', locale=locale)[:100],
            component=self.placeholder_input,
        ))

    async def on_submit(self, interaction: discord.Interaction):
        fields = {
            'title': (self.title_input.value or '').strip() or None,
            'description': (self.description_input.value or '').strip() or None,
            'accent_color': (self.color_input.value.value
                             if self.color_input.value is not None else None),
        }
        if self.modmail:
            chosen = self.channel_select.values
            fields['channel_id'] = chosen[0].id if chosen else None
        else:
            fields['style'] = self.style_input.value or STYLE_BUTTONS
            fields['placeholder'] = (self.placeholder_input.value or '').strip() or None
        await self.callback_func(interaction, fields)


# =========================================================================== #
# Root screen — the panel list
# =========================================================================== #
class TicketsConfigView(BaseView):
    """The Tickets entry in ``/config``: every panel of the guild.

    Persistent: yes. Auth: Manage Server in the guild, re-checked on every
    click via ``check_guild_perms`` — never a stored ``user_id``, which cannot
    survive a restarted shell.
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None,
                 user_id: Optional[int] = None, locale: str = "en-US",
                 panels: Optional[List[Dict[str, Any]]] = None,
                 limits: Optional[Dict[str, Any]] = None,
                 module_state: Optional[str] = None,
                 modmail: Optional[Dict[str, Any]] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        self.module_state = module_state
        self.panels = panels or []
        self.modmail = modmail or normalize_modmail(None)
        self.limits = limits or {'premium': False, 'max_panels': 0, 'max_categories': 0}

        self._build_view()

    @classmethod
    async def create(cls, bot, guild_id: int, user_id: int, locale: str):
        config = await load_config(bot, guild_id)
        limits = await get_limits(bot, guild_id)
        saved = await bot.module_manager.get_module_config(guild_id, 'tickets')
        return cls(bot, guild_id, user_id, locale, config['panels'], limits,
                   module_state=config_state(saved)
                   if config['panels'] or config['modmail']['enabled'] else None,
                   modmail=config['modmail'])

    # -- construction ------------------------------------------------------ #
    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=state_accent(self.module_state))
        container.add_item(crumb(self.locale, 'tickets'))

        container.add_item(ui.TextDisplay(
            f"### {TICKET} {t('modules.tickets.config.title', locale=self.locale)}"))
        container.add_item(ui.TextDisplay(
            t('modules.tickets.config.description', locale=self.locale)))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # The modmail joins the list once somebody configured it. Before that
        # it is only offered in the settings.
        entries = list(self.panels)
        if modmail_configured(self.modmail):
            entries.append(self.modmail)
        if not self.panels:
            container.add_item(ui.TextDisplay(
                f"{INFO} {t('modules.tickets.config.empty', locale=self.locale)}"))
        if entries or self.bot is None:  # the shell declares the dropdown
            self._build_entries(container, entries)
        if self.panels and len(self.panels) >= self.limits['max_panels']:
            container.add_item(ui.TextDisplay(limit_notice(
                self.locale, 'limit_panels', self.limits, self.limits['max_panels'])))

        self.add_item(container)

        button_row = ui.ActionRow()
        back = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t('modules.config.buttons.back', locale=self.locale),
            style=discord.ButtonStyle.secondary, custom_id=_CID_ROOT_BACK,
        )
        back.callback = self.on_back
        button_row.add_item(back)

        add = ui.Button(
            emoji=discord.PartialEmoji.from_str(ADD),
            label=t('modules.tickets.config.add_panel', locale=self.locale),
            style=discord.ButtonStyle.success, custom_id=_CID_ROOT_ADD,
            disabled=len(self.panels) >= self.limits['max_panels'],
        )
        add.callback = self.on_add
        button_row.add_item(add)

        settings = ui.Button(
            emoji=discord.PartialEmoji.from_str(SETTINGS),
            label=t('modules.tickets.settings.button', locale=self.locale),
            style=discord.ButtonStyle.secondary, custom_id=_CID_ROOT_SETTINGS,
        )
        settings.callback = self.on_settings
        button_row.add_item(settings)
        if self.module_state is not None:
            button_row.add_item(module_manage_button('tickets', self.locale, state=self.module_state))
        self.add_item(button_row)

    def _build_entries(self, container: ui.Container, entries: List[Dict[str, Any]]):
        if entries:
            add_entries(container, [
                f"{panel_icon(panel)} **{panel_label(panel, self.locale)}**\n"
                f"-# {panel_status(panel, self.locale, self.bot)}" for panel in entries])
        select = ui.Select(
            placeholder=t('modules.tickets.config.manage_placeholder', locale=self.locale),
            options=[discord.SelectOption(
                label=panel_label(panel, self.locale)[:100], value=panel['id'],
                emoji=panel_icon(panel),
            ) for panel in entries[:25]]
            or [discord.SelectOption(label="—", value="none")],
            custom_id=_CID_ROOT_MANAGE,
        )
        select.callback = self.on_manage
        container.add_item(ui.ActionRow(select))

    # -- callbacks --------------------------------------------------------- #
    async def on_settings(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await render_settings(interaction)

    async def on_add(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)

        # A modal must be the first response (no defer possible), so the
        # limit check reads under a time bound (load_before_modal).
        async def _state():
            return (await load_config(bot, interaction.guild_id),
                    await get_limits(bot, interaction.guild_id))

        ok, loaded = await load_before_modal(interaction, _state())
        if not ok:
            return
        config, limits = loaded
        if len(config['panels']) >= limits['max_panels']:
            await self._limit_reached(interaction, locale, limits)
            return

        modal = PanelNameModal(locale, None, self._create_panel)
        modal.bot = bot
        await interaction.response.send_modal(modal)

    async def _create_panel(self, interaction: discord.Interaction,
                            fields: Dict[str, Any]):
        await ack(interaction)
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        config = await load_config(bot, interaction.guild_id)
        limits = await get_limits(bot, interaction.guild_id)

        if len(config['panels']) >= limits['max_panels']:
            await self._limit_reached(interaction, locale, limits)
            return

        # The words members will read: the server's language, not the admin's.
        from utils.guild_language import guild_locale
        server_locale = await guild_locale(bot, interaction.guild)
        panel_id = new_panel_id()
        config['panels'].append({
            'id': panel_id, 'enabled': True, 'categories': [],
            'title': default_panel_title(server_locale),
            'description': default_panel_description(server_locale), **fields,
        })
        success, error = await save_config(bot, interaction.guild_id, config,
                                           interaction.user.id)
        if not success:
            await report_save_error(interaction, error)
            return
        await render_panel(interaction, panel_id)

    async def _limit_reached(self, interaction: discord.Interaction, locale: str,
                             limits: Dict[str, Any]):
        description = t('modules.tickets.errors.panel_limit', locale=locale,
                        max=limits['max_panels'])
        if not limits.get('premium'):
            description += ("\n\n" +
                            t('modules.tickets.errors.premium_upsell', locale=locale,
                              url=PREMIUM_URL))
        view = create_error_message(
            t('modules.tickets.errors.title', locale=locale), description)
        if interaction.response.is_done():
            await interaction.followup.send(view=view, ephemeral=True)
        else:
            await interaction.response.send_message(view=view, ephemeral=True)

    async def on_manage(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get('values') or []
        if not values or values[0] == "none":
            await ack(interaction)
            return
        await render_panel(interaction, values[0])

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await open_main_config(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())


# =========================================================================== #
# Module-wide settings (transcripts, closure detection, ratings, log channel)
# =========================================================================== #
async def render_settings(interaction: discord.Interaction) -> None:
    """(Re)build and show the ticket settings screen."""
    await ack(interaction)
    view = await TicketsSettingsView.create(
        interaction.client, interaction.guild_id,
        i18n.get_user_locale(interaction))
    await _edit(interaction, view)


class TicketsRetentionModal(BaseModal):
    """How many days the transcripts are kept."""

    def __init__(self, locale: str, settings: Dict[str, Any], callback_func):
        super().__init__(
            title=t('modules.tickets.settings.retention_label', locale=locale)[:45],
            timeout=None,
        )
        self.callback_func = callback_func
        self.retention_input = ui.TextInput(
            style=discord.TextStyle.short, required=False, max_length=4,
            default=str(settings.get(SETTING_RETENTION, 0) or 0),
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.settings.retention_days', locale=locale)[:45],
            description=t('modules.tickets.settings.retention_hint',
                          locale=locale, max=MAX_RETENTION_DAYS)[:100],
            component=self.retention_input,
        ))

    async def on_submit(self, interaction: discord.Interaction):
        raw = (self.retention_input.value or '').strip()
        if raw and not raw.isdecimal():
            # Never read a typo as "0", which means "forever".
            locale = i18n.get_user_locale(interaction)
            await interaction.response.send_message(view=create_error_message(
                t('modules.tickets.errors.title', locale=locale),
                t('modules.tickets.settings.retention_hint', locale=locale,
                  max=MAX_RETENTION_DAYS)), ephemeral=True)
            return
        await self.callback_func(interaction, {
            SETTING_RETENTION: min(int(raw or 0), MAX_RETENTION_DAYS)})


class TicketsSettingsView(BaseView):
    """``/config`` → Tickets → Settings.

    Persistent: yes. Auth: Manage Server, re-checked on every click.
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None,
                 locale: str = "en-US",
                 settings: Optional[Dict[str, Any]] = None,
                 modmail: Optional[Dict[str, Any]] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.locale = locale
        self.settings = normalize_settings(settings)
        self.modmail = modmail or normalize_modmail(None)
        self._build_view()

    @classmethod
    async def create(cls, bot, guild_id: int, locale: str):
        config = await load_config(bot, guild_id)
        return cls(bot, guild_id, locale, config['settings'], config['modmail'])

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        container.add_item(crumb(self.locale, 'tickets', crumb_segment(self.locale, 'settings')))
        container.add_item(ui.TextDisplay(
            f"### {SETTINGS} {t('modules.tickets.settings.title', locale=self.locale)}"))
        container.add_item(ui.TextDisplay(
            t('modules.tickets.settings.description', locale=self.locale)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        for key in SETTING_SWITCHES:
            on = self.settings[key]
            toggle = ui.Button(
                emoji=discord.PartialEmoji.from_str(TOGGLE_ON if on else TOGGLE_OFF),
                label=t('modules.tickets.settings.on' if on
                        else 'modules.tickets.settings.off', locale=self.locale),
                style=discord.ButtonStyle.secondary, custom_id=_CID_SET_TOGGLE + key,
            )
            toggle.callback = self.on_toggle
            hint = t(f'modules.tickets.settings.{key}_hint', locale=self.locale)
            if key == SETTING_TRANSCRIPTS and on:
                days = self.settings[SETTING_RETENTION]
                hint += " · " + (
                    t('modules.tickets.settings.retention_value', locale=self.locale, days=days)
                    if days else
                    t('modules.tickets.settings.retention_forever', locale=self.locale))
            container.add_item(_switch_row(
                t(f'modules.tickets.settings.{key}_label', locale=self.locale), hint, toggle))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(
            f"**{t('modules.tickets.settings.log_label', locale=self.locale)}**\n"
            f"-# {t('modules.tickets.settings.log_hint', locale=self.locale)}"))

        row = ui.ActionRow()
        log_select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder=t('modules.tickets.settings.log_placeholder',
                          locale=self.locale),
            min_values=0, max_values=1, custom_id=_CID_SET_LOG,
        )
        current = self.settings.get(SETTING_LOG_CHANNEL)
        if current and self.bot is not None:
            channel = self.bot.get_channel(int(current))
            if channel is not None:
                log_select.default_values = [channel]
        log_select.callback = self.on_log_channel
        row.add_item(log_select)
        container.add_item(row)

        self.add_item(container)

        buttons = ui.ActionRow()
        back = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t('modules.config.buttons.back', locale=self.locale),
            style=discord.ButtonStyle.secondary, custom_id=_CID_SET_BACK,
        )
        back.callback = self.on_back
        buttons.add_item(back)
        if self.settings[SETTING_TRANSCRIPTS]:  # else there is nothing to keep
            buttons.add_item(self._button(
                'modules.tickets.settings.retention_button', _CID_SET_RETENTION,
                self.on_retention))
        if not modmail_configured(self.modmail):
            buttons.add_item(self._button(
                'modules.tickets.modmail.config.name', _CID_SET_MODMAIL, self.on_modmail))
        self.add_item(buttons)

    def _button(self, label: str, custom_id: str, callback) -> ui.Button:
        button = ui.Button(label=t(label, locale=self.locale),
                           style=discord.ButtonStyle.secondary, custom_id=custom_id)
        button.callback = callback
        return button

    # -- callbacks --------------------------------------------------------- #
    async def _apply(self, interaction: discord.Interaction,
                     changes: Dict[str, Any]) -> None:
        """Merge changes into the stored settings. No panel re-post: none of
        these settings is visible on a panel message."""
        await ack(interaction)
        bot = interaction.client
        config = await load_config(bot, interaction.guild_id)
        config['settings'].update(changes)
        ok, error = await save_config(bot, interaction.guild_id, config,
                                      interaction.user.id)
        if not ok:
            await report_save_error(interaction, error)
            return
        await render_settings(interaction)

    async def on_log_channel(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values: List[str] = interaction.data.get('values') or []
        await self._apply(interaction,
                          {SETTING_LOG_CHANNEL: int(values[0]) if values else None})

    async def on_toggle(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        key = (interaction.data.get('custom_id') or '').removeprefix(_CID_SET_TOGGLE)
        if key not in SETTING_SWITCHES:
            return
        await ack(interaction)
        config = await load_config(interaction.client, interaction.guild_id)
        await self._apply(interaction, {key: not config['settings'][key]})

    async def on_modmail(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await render_panel(interaction, MODMAIL_PANEL_ID)

    async def on_retention(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        locale = i18n.get_user_locale(interaction)
        # Modal pre-fill: bounded read, the modal must be the first response.
        ok, config = await load_before_modal(
            interaction, load_config(interaction.client, interaction.guild_id))
        if not ok:
            return
        await interaction.response.send_modal(
            TicketsRetentionModal(locale, config['settings'], self._apply))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await render_root(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())
