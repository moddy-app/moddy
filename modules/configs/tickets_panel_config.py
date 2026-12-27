"""
``/config`` → Tickets → **one panel**.

Where the panel message goes, what it looks like, and the categories it offers.

Persistence
-----------
Every control here is a :class:`discord.ui.DynamicItem` carrying the panel id
in its ``custom_id`` (``moddy:tickets:pnl…:<panel_id>``), registered through
:class:`~modules.configs.tickets_category_config.TicketsConfigPersistence`.
The wrapper view is therefore **not** registered: it cannot be built without a
panel, and there is nothing left for it to carry once its children reconstruct
themselves on every click. Same pattern as ``LogsCategoryView`` — see
docs/guides/PERSISTENT_VIEWS.md "Deliberate exclusions".

That is also why changes apply immediately: a ``DynamicItem`` has no ``self``
to stage them on.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional

import discord
from discord import ui

from moddy.ui import OverflowMenu, OverflowMenuActionItem, OverflowMenuActionItemStyle, OverflowMenuGroup

from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import (
    ack, check_guild_perms, crumb, load_before_modal, show, state_accent,
)
from modules.configs.tickets_config import (
    LOCAL,
    PanelAppearanceModal,
    PanelNameModal,
    StaffSide,
    TicketDeletionView,
    add_entries,
    ask_deletion,
    cancel_deletion,
    finish_deletion,
    limit_notice,
    load_config,
    modmail_configured,
    panel_icon,
    panel_label,
    panel_status,
    render_panel,
    render_root,
    render_settings,
    report_save_error,
    save_config,
    setting_line,
)
from modules.ticket_schedule import (
    ALL_DAYS, TIMEZONES, default_timezone, format_hour, normalize_schedule, week,
)
from modules.tickets import (
    MODMAIL_PANEL_ID,
    PANEL_CHANNEL_TYPES,
    clear_staff_side,
    find_panel,
    get_limits,
    max_categories_for_style,
    normalize_modmail,
    staff_guild_id,
)
from utils.components_v2 import create_error_message
from utils.emojis import (
    ADD, BACK, DELETE, EDIT, INFO, MESSAGE, PAUSE, PLAY, REQUIRED_FIELDS, SYNC,
    TICKET_STAFF_SERVER, WARNING,
)
from utils.guild_language import guild_locale_cached
from utils.i18n import i18n, t
from utils.transcription_views import bounded_guild_locale

logger = logging.getLogger('moddy.modules.tickets_panel_config')

_ENTRY_ID = r"[a-z0-9_]+"
_SERVER = 'modules.tickets.staff_server'

# One template per component *type*, with disjoint action alternations, so no
# two DynamicItem classes can ever cross-match (see docs/guides/PERSISTENT_VIEWS.md).
_BUTTON_ACTIONS = "back|edit|rename|addcat|repost|toggle|delete|delconfirm|delcancel|server|hours"
_SELECT_ACTIONS = "category"
# The "..." menu of the panel screen carries the occasional actions; each one
# runs the matching TicketPanelButton handler (same auth, same logic).
_MENU_ACTIONS = "edit|rename|repost|toggle|delete"


def _guarded(callback):
    """Route a dynamic-item callback error to the central handler."""
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


class StaffServerModal(BaseModal):
    """Which server the staff answer the modmail from.

    Moddy does not know every server somebody is on: the list holds the ones it
    has seen them manage, the field takes the id of any other.
    """

    HERE = "here"

    def __init__(self, bot, locale: str, guild_id: int, user_id: int,
                 current: Optional[int], callback_func):
        super().__init__(title=t(f'{_SERVER}.title', locale=locale)[:45], timeout=None)
        self.callback_func = callback_func
        self.add_item(ui.TextDisplay(t(f'{_SERVER}.explanation', locale=locale)))
        options = [discord.SelectOption(
            label=t(f'{_SERVER}.here', locale=locale)[:100], value=self.HERE,
            default=not current)]
        guilds = sorted((g for g in bot.guilds if g.id != guild_id
                         and (g.id == current or _known_manager(g, user_id))),
                        key=lambda g: (g.id != current, g.name.lower()))
        options += [discord.SelectOption(label=g.name[:100], value=str(g.id),
                                         default=g.id == current) for g in guilds[:24]]
        self.server_select = ui.Select(options=options, min_values=1, max_values=1)
        self.add_item(ui.Label(
            text=t(f'{_SERVER}.select_label', locale=locale)[:45], component=self.server_select))
        self.id_input = ui.TextInput(
            style=discord.TextStyle.short, required=False, max_length=20)
        self.add_item(ui.Label(
            text=t(f'{_SERVER}.id_label', locale=locale)[:45],
            description=t(f'{_SERVER}.id_hint', locale=locale)[:100],
            component=self.id_input))

    async def on_submit(self, interaction: discord.Interaction):
        typed = (self.id_input.value or '').strip()
        value = typed or (self.server_select.values or [self.HERE])[0]
        if value != self.HERE and not value.isdecimal():
            locale = i18n.get_user_locale(interaction)
            await interaction.response.send_message(view=create_error_message(
                t('modules.tickets.errors.title', locale=locale),
                t(f'{_SERVER}.errors.invalid_id', locale=locale)), ephemeral=True)
            return
        await self.callback_func(interaction, None if value == self.HERE else int(value))


def _known_manager(guild: discord.Guild, user_id: int) -> bool:
    if guild.owner_id == user_id:
        return True
    member = guild.get_member(user_id)
    return member is not None and member.guild_permissions.manage_guild


_HOURS = 'modules.tickets.hours'
_PANEL_CATEGORY_BLOCKS = 13


def schedule_summary(schedule: Optional[Dict[str, Any]], locale: str,
                     server_locale: str) -> str:
    """``Monday, Friday · 18h → 10h (Europe/Paris)``. Words follow the reader,
    the day order and the clock follow the server language."""
    if not schedule:
        return t(f'{_HOURS}.always', locale=locale)
    if schedule['days'] == ALL_DAYS:
        days = t(f'{_HOURS}.every_day', locale=locale)
    else:
        days = ", ".join(t(f'{_HOURS}.days.{d}', locale=locale)
                         for d in week(server_locale) if d in schedule['days'])
    if schedule['start'] == schedule['end']:
        hours = t(f'{_HOURS}.all_day', locale=locale)
    else:
        hours = (f"{format_hour(schedule['start'], server_locale)} → "
                 f"{format_hour(schedule['end'], server_locale)}")
    return f"{days} · {hours} (`{schedule['timezone']}`)"


class PanelHoursModal(BaseModal):
    """Days and hours during which a panel opens tickets.

    Five top-level components, the most a modal holds: the days, the "Hours"
    heading, the two hours and the timezone they are read in.
    """

    def __init__(self, locale: str, server_locale: str, panel: Dict[str, Any],
                 callback_func):
        super().__init__(title=t(f'{_HOURS}.title', locale=locale)[:45], timeout=None)
        self.callback_func = callback_func
        schedule = panel.get('schedule') or {}
        chosen = schedule.get('days', ALL_DAYS)

        self.days_group = ui.CheckboxGroup(
            min_values=1, max_values=7, required=True,
            options=[discord.CheckboxGroupOption(
                label=t(f'{_HOURS}.days.{d}', locale=locale)[:100], value=str(d),
                default=d in chosen) for d in week(server_locale)])
        self.add_item(ui.Label(
            text=t(f'{_HOURS}.dates_label', locale=locale)[:45],
            component=self.days_group))

        self.add_item(ui.TextDisplay(
            f"### {t(f'{_HOURS}.hours_title', locale=locale)}\n"
            f"-# {t(f'{_HOURS}.hours_hint', locale=locale)}"))

        self.start_select = self._hour_select(server_locale, schedule.get('start', 0))
        self.end_select = self._hour_select(server_locale, schedule.get('end', 0))
        for key, select in (('start', self.start_select), ('end', self.end_select)):
            self.add_item(ui.Label(
                text=t(f'{_HOURS}.{key}_label', locale=locale)[:45], component=select))

        zone = schedule.get('timezone') or default_timezone(server_locale)
        # A zone set on the dashboard outside the list must survive a save here.
        zones = TIMEZONES if zone in TIMEZONES else (zone, *TIMEZONES[:24])
        self.zone_select = ui.Select(
            options=[discord.SelectOption(label=z, value=z, default=z == zone)
                     for z in zones])
        self.add_item(ui.Label(
            text=t(f'{_HOURS}.timezone_label', locale=locale)[:45],
            component=self.zone_select))

    @staticmethod
    def _hour_select(server_locale: str, current: int) -> ui.Select:
        return ui.Select(options=[
            discord.SelectOption(label=format_hour(h, server_locale), value=str(h),
                                 default=h == current)
            for h in range(24)])

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback_func(interaction, {'schedule': normalize_schedule({
            'days': [int(d) for d in self.days_group.values],
            'start': self.start_select.values[0],
            'end': self.end_select.values[0],
            'timezone': self.zone_select.values[0],
        })})


# =========================================================================== #
# Dynamic items
# =========================================================================== #
class TicketPanelButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:tickets:pnlbtn:(?P<action>{_BUTTON_ACTIONS}):(?P<panel_id>{_ENTRY_ID})",
):
    """An action button on the panel editor. Auth: Manage Server."""

    def __init__(self, action: str, panel_id: str, *, label: str = "—",
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary,
                 emoji: Optional[str] = None, disabled: bool = False):
        super().__init__(
            ui.Button(
                label=label[:80], style=style, disabled=disabled,
                emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
                custom_id=f"moddy:tickets:pnlbtn:{action}:{panel_id}",
            )
        )
        self.action = action
        self.panel_id = panel_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['action'], match['panel_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        handler = getattr(self, f"_on_{self.action}")
        await handler(interaction)

    # -- actions ----------------------------------------------------------- #
    async def _on_back(self, interaction: discord.Interaction):
        if self.panel_id == MODMAIL_PANEL_ID:
            # Not configured, it is only reachable from the settings: go back there.
            await ack(interaction)
            panel = await _fetch_panel(interaction, self.panel_id)
            if panel and not modmail_configured(panel):
                await render_settings(interaction)
                return
        await render_root(interaction)

    async def _on_edit(self, interaction: discord.Interaction):
        await self._open_form(interaction, PanelAppearanceModal, repost=True)

    async def _on_rename(self, interaction: discord.Interaction):
        await self._open_form(interaction, PanelNameModal, repost=False)

    async def _open_form(self, interaction: discord.Interaction, form, *, repost: bool):
        # A modal must be the first response: bounded read for the pre-fill.
        ok, panel = await load_before_modal(
            interaction, _fetch_panel(interaction, self.panel_id))
        if not ok:
            return
        if panel is None:
            await render_root(interaction)
            return

        async def apply(inner: discord.Interaction, fields: Dict[str, Any]):
            await _update_panel(inner, self.panel_id, fields, repost=repost)

        modal = form(i18n.get_user_locale(interaction), panel, apply)
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)

    async def _on_hours(self, interaction: discord.Interaction):
        # A modal must be the first response: bounded reads for the pre-fill.
        ok, panel = await load_before_modal(
            interaction, _fetch_panel(interaction, self.panel_id))
        if not ok:
            return
        if panel is None:
            await render_root(interaction)
            return
        server_locale = await bounded_guild_locale(interaction)

        async def apply(inner: discord.Interaction, fields: Dict[str, Any]):
            # The panel message does not change: nothing to re-post.
            await _update_panel(inner, self.panel_id, fields, repost=False)

        modal = PanelHoursModal(
            i18n.get_user_locale(interaction), server_locale, panel, apply)
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)

    async def _on_addcat(self, interaction: discord.Interaction):
        from modules.configs.tickets_category_config import start_category_creation
        await start_category_creation(interaction, self.panel_id)

    async def _on_server(self, interaction: discord.Interaction):
        # A modal must be the first response: bounded read for the pre-fill.
        ok, panel = await load_before_modal(
            interaction, _fetch_panel(interaction, self.panel_id))
        if not ok:
            return
        modal = StaffServerModal(
            interaction.client, i18n.get_user_locale(interaction), interaction.guild_id,
            interaction.user.id, panel.get('staff_guild_id'), _set_staff_server)
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)

    async def _on_repost(self, interaction: discord.Interaction):
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        await ack(interaction)

        module = await bot.module_manager.get_module_instance(
            interaction.guild_id, 'tickets')
        panel = module.get_panel(self.panel_id) if module else None
        message = await module.refresh_panel(panel) if panel else None

        await render_panel(interaction, self.panel_id)
        if message is None:
            await interaction.followup.send(
                view=create_error_message(
                    t('modules.tickets.errors.title', locale=locale),
                    t('modules.tickets.panel.repost_failed', locale=locale)),
                ephemeral=True)

    async def _on_toggle(self, interaction: discord.Interaction):
        await ack(interaction)
        panel = await _fetch_panel(interaction, self.panel_id)
        if panel is None:
            await render_root(interaction)
            return
        await _update_panel(interaction, self.panel_id,
                            {'enabled': not panel.get('enabled', True)}, repost=True)

    async def _on_delete(self, interaction: discord.Interaction):
        """First click: ask, in a private answer."""
        await ack(interaction)
        panel = await _fetch_panel(interaction, self.panel_id)
        if panel is None:
            await render_root(interaction)
            return
        await ask_deletion(interaction, build_panel_deletion(
            panel, i18n.get_user_locale(interaction)))

    async def _on_delcancel(self, interaction: discord.Interaction):
        await cancel_deletion(interaction)

    async def _on_delconfirm(self, interaction: discord.Interaction):
        bot = interaction.client
        await ack(interaction)

        # Take the message down before forgetting where it is.
        module = await bot.module_manager.get_module_instance(
            interaction.guild_id, 'tickets')
        panel = module.get_panel(self.panel_id) if module else None
        if panel:
            await module.delete_panel(panel, persist=False)

        config = await load_config(bot, interaction.guild_id)
        modmail = self.panel_id == MODMAIL_PANEL_ID
        if modmail:
            config['modmail'] = normalize_modmail(None)
        else:
            config['panels'] = [p for p in config['panels'] if p['id'] != self.panel_id]
        success, error = await save_config(bot, interaction.guild_id, config,
                                           interaction.user.id)
        if not success:
            await report_save_error(interaction, error)
            return
        locale = i18n.get_user_locale(interaction)
        await finish_deletion(
            interaction, t(f"modules.tickets.{_texts(modmail)}.delete_done", locale=locale),
            panel_label(panel, locale) if panel else "", render_root)


class TicketPanelMenuAction(
    ui.DynamicItem[OverflowMenuActionItem],
    template=rf"moddy:tickets:pnlmenu:(?P<action>{_MENU_ACTIONS}):(?P<panel_id>{_ENTRY_ID})",
):
    """An action of the panel editor's "..." menu (rename, repost, pause / resume,
    delete, and the modmail's contact message).

    Auth: Manage Server, re-checked by the shared handler on every click. The
    panel comes from the custom_id, everything else from the interaction.
    """

    def __init__(self, action: str, panel_id: str, *, label: str = "—",
                 emoji: Optional[str] = None, danger: bool = False, disabled: bool = False):
        super().__init__(OverflowMenuActionItem(
            label=label[:80], disabled=disabled,
            style=OverflowMenuActionItemStyle.danger if danger
            else OverflowMenuActionItemStyle.default,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            custom_id=f"moddy:tickets:pnlmenu:{action}:{panel_id}",
        ))
        self.action = action
        self.panel_id = panel_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['action'], match['panel_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        # Same code path as the button this action replaces.
        await TicketPanelButton(self.action, self.panel_id).callback(interaction)


class TicketPanelSelect(
    ui.DynamicItem[ui.Select],
    template=rf"moddy:tickets:pnlsel:(?P<action>{_SELECT_ACTIONS}):(?P<panel_id>{_ENTRY_ID})",
):
    """A dropdown on the panel editor (the category picker)."""

    def __init__(self, action: str, panel_id: str, *,
                 item: Optional[ui.Item] = None):
        super().__init__(item or ui.Select(
            options=[discord.SelectOption(label="—", value="none")],
            custom_id=f"moddy:tickets:pnlsel:{action}:{panel_id}",
        ))
        self.action = action
        self.panel_id = panel_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['action'], match['panel_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get('values') or []

        if not values or values[0] == "none":
            await ack(interaction)
            return
        from modules.configs.tickets_category_config import render_category
        await render_category(interaction, self.panel_id, values[0])


class TicketPanelChannelSelect(
    ui.DynamicItem[ui.ChannelSelect],
    template=rf"moddy:tickets:pnlchan:(?P<panel_id>{_ENTRY_ID})",
):
    """Where the panel message is posted. Auth: Manage Server."""

    def __init__(self, panel_id: str, *, placeholder: Optional[str] = None,
                 channel: Optional[discord.abc.GuildChannel] = None):
        select = ui.ChannelSelect(
            placeholder=placeholder, channel_types=PANEL_CHANNEL_TYPES,
            min_values=0, max_values=1,
            custom_id=f"moddy:tickets:pnlchan:{panel_id}",
        )
        if channel is not None:
            select.default_values = [channel]
        super().__init__(select)
        self.panel_id = panel_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['panel_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get('values') or []
        await _update_panel(interaction, self.panel_id,
                            {'channel_id': int(values[0]) if values else None},
                            repost=True)


# =========================================================================== #
# Shared write path
# =========================================================================== #
async def _fetch_panel(interaction: discord.Interaction,
                       panel_id: str) -> Optional[Dict[str, Any]]:
    config = await load_config(interaction.client, interaction.guild_id)
    return find_panel(config, panel_id)


async def _update_panel(interaction: discord.Interaction, panel_id: str,
                        fields: Dict[str, Any], *, repost: bool) -> None:
    """Apply ``fields`` to one panel, persist, and re-render the editor."""
    await ack(interaction)
    bot = interaction.client
    config = await load_config(bot, interaction.guild_id)
    panel = find_panel(config, panel_id)
    if not panel:
        await render_root(interaction)
        return

    panel.update(fields)

    success, error = await save_config(
        bot, interaction.guild_id, config, interaction.user.id,
        repost_panel_id=panel_id if repost else None)
    if not success:
        await report_save_error(interaction, error)
        return
    await render_panel(interaction, panel_id)


async def _set_staff_server(interaction: discord.Interaction,
                            chosen: Optional[int]) -> None:
    """Store it, and forget what belonged to the previous server."""
    await ack(interaction)
    bot, home = interaction.client, interaction.guild_id
    config = await load_config(bot, home)
    modmail = config['modmail']
    previous = staff_guild_id(modmail, home)
    modmail['staff_guild_id'] = None if chosen == home else chosen
    if staff_guild_id(modmail, home) != previous:
        clear_staff_side(modmail)
        # Nothing to pick any more, so the contact message goes too.
        success, error = await save_config(
            bot, home, config, interaction.user.id, repost_panel_id=MODMAIL_PANEL_ID,
            locale=i18n.get_user_locale(interaction))
        if not success:
            await report_save_error(interaction, error)
            return
    await render_panel(interaction, MODMAIL_PANEL_ID)


def _texts(modmail: bool) -> str:
    return 'modmail.config' if modmail else 'panel'


def build_panel_deletion(panel: Dict[str, Any], locale: str) -> TicketDeletionView:
    """What deleting this panel (or the tickets by DM) loses, and the two answers."""
    texts = f"modules.tickets.{_texts(panel['id'] == MODMAIL_PANEL_ID)}"
    return TicketDeletionView(
        t(f'{texts}.delete_title', locale=locale, name=panel_label(panel, locale)),
        t(f'{texts}.delete_description', locale=locale),
        TicketPanelButton('delcancel', panel['id'],
                          label=t('modules.config.buttons.cancel', locale=locale)),
        TicketPanelButton('delconfirm', panel['id'],
                          label=t(f'{texts}.delete_confirm', locale=locale),
                          style=discord.ButtonStyle.danger, emoji=DELETE))


# =========================================================================== #
# The panel editor
# =========================================================================== #
class TicketPanelConfigView(BaseView):
    """One panel: its channel, its message, its categories.

    Also the modmail, which is panel-shaped: it has no style (a DM always shows
    a list), and its message is optional, so it stays out of
    the way: one form behind the "..." menu, one line once it is posted.

    Not registered — see the module docstring. Auth: Manage Server, re-checked
    inside every dynamic item's callback.
    """

    def __init__(self, bot, guild_id: int, locale: str, panel: Dict[str, Any],
                 limits: Dict[str, Any], side: StaffSide = LOCAL):
        super().__init__()  # timeout=None
        # Day order and clock of the opening hours.
        get_guild = getattr(bot, 'get_guild', None)
        guild = get_guild(guild_id) if get_guild else None
        self.server_locale = guild_locale_cached(bot, guild) if guild else locale
        self.side = side
        self.bot = bot
        self.guild_id = guild_id
        self.locale = locale
        self.panel = panel
        self.limits = limits
        self.modmail = panel['id'] == MODMAIL_PANEL_ID

        self._build_view()

    # -- construction ------------------------------------------------------ #
    def _build_view(self):
        self.clear_items()
        enabled = self.panel.get('enabled', True)
        container = ui.Container(accent_colour=state_accent(None if enabled else 'paused'))

        name = panel_label(self.panel, self.locale)
        container.add_item(crumb(self.locale, 'tickets', name))
        container.add_item(ui.TextDisplay(
            f"### {panel_icon(self.panel)} {name}"))
        if self.modmail:
            container.add_item(ui.TextDisplay(
                t('modules.tickets.modmail.config.subtitle', locale=self.locale)))
        container.add_item(ui.TextDisplay(f"-# {panel_status(self.panel, self.locale, self.bot)}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        if self.modmail:
            self._build_staff_server(container)
            self._build_categories(container)
            self._build_contact_line(container)
            self.add_item(container)
            self._build_buttons()
            return

        # 1. Channel.
        container.add_item(ui.TextDisplay(
            f"**{t('modules.tickets.panel.channel_title', locale=self.locale)}**{REQUIRED_FIELDS}\n"
            f"-# {t('modules.tickets.panel.channel_hint', locale=self.locale)}"))
        channel = self.bot.get_channel(self.panel['channel_id']) \
            if self.bot and self.panel.get('channel_id') else None
        channel_row = ui.ActionRow()
        channel_row.add_item(TicketPanelChannelSelect(
            self.panel['id'],
            placeholder=t('modules.tickets.panel.channel_placeholder',
                          locale=self.locale),
            channel=channel,
        ))
        container.add_item(channel_row)

        # 2. The message itself.
        container.add_item(setting_line(
            t('modules.tickets.panel.message_title', locale=self.locale),
            t('modules.tickets.panel.message_summary', locale=self.locale,
              title=self.panel.get('title') or self.panel['name'],
              style=t(f"modules.tickets.panel.style_{self.panel['style']}",
                      locale=self.locale))))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # 3. Categories.
        self._build_categories(container)

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # 4. Opening hours.
        self._build_hours(container)

        self.add_item(container)
        self._build_buttons()

    def _build_hours(self, container: ui.Container):
        summary = schedule_summary(
            self.panel.get('schedule'), self.locale, self.server_locale)
        container.add_item(ui.Section(
            ui.TextDisplay(
                f"**{t(f'{_HOURS}.title', locale=self.locale)}**\n"
                f"-# {t(f'{_HOURS}.description', locale=self.locale)}\n{summary}"),
            accessory=TicketPanelButton(
                'hours', self.panel['id'],
                label=t(f'{_HOURS}.configure', locale=self.locale))))

    def _build_staff_server(self, container: ui.Container):
        if not self.side.remote:
            value = t(f'{_SERVER}.here', locale=self.locale)
        elif self.side.guild is None:
            value = f"{WARNING} {t(f'{_SERVER}.gone', locale=self.locale)}"
        else:
            value = f"`{self.side.name}`"
            if not self.side.editable:
                value += f"\n-# {INFO} {t(f'{_SERVER}.locked', locale=self.locale)}"
        container.add_item(setting_line(t(f'{_SERVER}.title', locale=self.locale), value))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

    def _build_contact_line(self, container: ui.Container):
        """Where the contact message is, only when there is one."""
        if not self.panel.get('channel_id'):
            return
        line = t('modules.tickets.modmail.config.contact_line', locale=self.locale,
                 channel=f"<#{self.panel['channel_id']}>")
        if self.panel.get('enabled') and not self.panel.get('message_id'):
            line += (f"\n-# {WARNING} "
                     f"{t('modules.tickets.config.status.not_posted', locale=self.locale)}")
        container.add_item(ui.TextDisplay(f"-# {line}"))

    def _build_categories(self, container: ui.Container):
        categories = self.panel.get('categories', [])
        cap = max_categories_for_style(self.panel['style'],
                                       self.limits.get('max_categories', 0))
        container.add_item(ui.TextDisplay(
            f"**{t('modules.tickets.panel.categories_title', locale=self.locale)}**{REQUIRED_FIELDS}\n"
            f"-# {t('modules.tickets.panel.categories_hint', locale=self.locale)}"))

        if not categories:
            container.add_item(ui.TextDisplay(
                f"{INFO} {t('modules.tickets.panel.no_category', locale=self.locale)}"))
        else:
            self._build_category_picker(container, categories)

        if categories and len(categories) >= cap:
            container.add_item(ui.TextDisplay(limit_notice(
                self.locale, 'limit_categories', self.limits, cap)))

    def _build_category_picker(self, container: ui.Container, categories):
        add_entries(container, [
            f"**{self._category_name(category)}**\n"
            f"-# {self._category_summary(category)}" for category in categories],
            # The opening hours take four of the 40 components of the screen.
            **({} if self.modmail else {'max_blocks': _PANEL_CATEGORY_BLOCKS}))
        row = ui.ActionRow()
        row.add_item(TicketPanelSelect(
            'category', self.panel['id'],
            item=ui.Select(
                placeholder=t('modules.tickets.panel.category_placeholder',
                              locale=self.locale),
                options=[
                    discord.SelectOption(
                        label=category['name'][:100], value=category['id'],
                        description=(category.get('description') or None),
                    ) for category in categories[:25]
                ],
                min_values=1, max_values=1,
                custom_id=f"moddy:tickets:pnlsel:category:{self.panel['id']}",
            ),
        ))
        container.add_item(row)

    @staticmethod
    def _category_name(category: Dict[str, Any]) -> str:
        return f"{category.get('emoji') or ''} {category['name']}".strip()

    def _category_summary(self, category: Dict[str, Any]) -> str:
        """Paused, unfinished, or where its tickets go and who answers them."""
        if not category.get('enabled', True):
            return t('modules.tickets.config.status.paused', locale=self.locale)
        parent = self.bot.get_channel(category['discord_category_id']) \
            if self.bot and category.get('discord_category_id') else None
        if not parent:
            return (f"{WARNING} "
                    f"{t('modules.tickets.panel.no_destination', locale=self.locale)}")
        roles = " ".join(self.side.role(rid) for rid in list(category['permissions'])[:3])
        extra = len(category['permissions']) - 3
        if extra > 0:
            roles += f" +{extra}"
        where = self.side.channel(parent)
        return f"{where} · {roles}" if roles else (
            f"{where} · {t('modules.tickets.panel.no_staff', locale=self.locale)}")

    def _build_buttons(self):
        panel_id = self.panel['id']
        enabled = self.panel.get('enabled', True)
        cap = max_categories_for_style(self.panel['style'],
                                       self.limits.get('max_categories', 0))

        row = ui.ActionRow()
        row.add_item(TicketPanelButton(
            'back', panel_id,
            label=t('modules.config.buttons.back', locale=self.locale),
            style=discord.ButtonStyle.secondary, emoji=BACK))
        row.add_item(TicketPanelButton(
            'addcat', panel_id,
            label=t('modules.tickets.panel.add_category', locale=self.locale),
            style=discord.ButtonStyle.success, emoji=ADD,
            disabled=len(self.panel.get('categories', [])) >= cap))

        if not self.modmail:
            row.add_item(TicketPanelButton(
                'edit', panel_id, emoji=MESSAGE,
                label=t('modules.tickets.panel.message_title', locale=self.locale)))

        if self.modmail:
            row.add_item(TicketPanelButton(
                'server', panel_id, emoji=TICKET_STAFF_SERVER,
                label=t(f'{_SERVER}.title', locale=self.locale)))

        # Off is where every modmail starts: switching it on is not an occasional
        # action, so it gets a button.
        off = self.modmail and not enabled
        if off:
            row.add_item(TicketPanelButton(
                'toggle', panel_id,
                label=t('modules.tickets.modmail.config.enable', locale=self.locale),
                style=discord.ButtonStyle.success, emoji=PLAY))

        # Occasional actions live in the "..." menu, next to the primary ones.
        actions = []
        if self.modmail:
            actions.append(TicketPanelMenuAction(
                'edit', panel_id,
                label=t('modules.tickets.modmail.config.modal_title', locale=self.locale),
                emoji=EDIT))
        else:
            actions.append(TicketPanelMenuAction(
                'rename', panel_id,
                label=t('modules.tickets.panel.rename', locale=self.locale), emoji=EDIT))
        if not self.modmail or (enabled and self.panel.get('channel_id')):
            actions.append(TicketPanelMenuAction(
                'repost', panel_id,
                label=t('modules.tickets.panel.repost', locale=self.locale),
                emoji=SYNC, disabled=not (enabled and self.panel.get('channel_id'))))
        if not off:
            actions.append(TicketPanelMenuAction(
                'toggle', panel_id,
                label=t('modules.tickets.panel.pause' if enabled
                        else 'modules.tickets.panel.resume', locale=self.locale),
                emoji=PAUSE if enabled else PLAY))
        if not self.modmail or modmail_configured(self.panel):
            actions.append(TicketPanelMenuAction(
                'delete', panel_id,
                label=t('modules.tickets.panel.delete', locale=self.locale),
                emoji=DELETE, danger=True))
        row.add_item(OverflowMenu(OverflowMenuGroup(*actions)))
        self.add_item(row)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)
