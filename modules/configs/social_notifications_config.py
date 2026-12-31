"""
Configuration UI for the Social Notifications module (`/config`).

This panel is *live*: because adding a target requires resolving it through the
external service (a Redis round-trip), actions are applied immediately rather
than batched behind a Save button. The flow is:

  Main panel ──► Add subscription ──► (platform + channel + roles + account + message) ──► confirm
            └──► Manage subscription ──► change channel / roles / message / pause / remove

Message customization is done through **Modals V2** (see docs/guides/MODALS_V2.md):
  - one modal collects the account handle/URL,
  - a second modal customizes the message (full text incl. title), the accent
    colour and the display toggles (avatar thumbnail / media preview).

Persistence (see docs/guides/PERSISTENT_VIEWS.md): every interactive component uses a
stable, namespaced ``custom_id`` and the views never time out. The main panel is
registered as a persistent shell (guild permission auth) so it survives a bot
restart; its callbacks re-derive all context from ``interaction`` + the DB. The
add/manage sub-flows are always re-entered from the main panel.

All contract logic (subscribe / unsubscribe) is delegated to the
``SocialNotifications`` cog so it lives in one place.
"""

import logging
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from moddy.ui import ColorPicker

from cogs.error_handler import BaseView, BaseModal
from config import COLORS
from modules.configs._common import (
    quote,
    ack, show, say, crumb, crumb_segment, open_main_config, state_accent, config_state,
    module_manage_button,
)
from modules.configs._test_send import TestSendButton, confirmation_view
from modules.social_notifications import (
    SUPPORTED_PLATFORMS,
    DEFAULT_DESCRIPTION_LENGTH,
    MAX_DESCRIPTION_LENGTH,
    MAX_MESSAGE_LENGTH,
    PLATFORM_VARIABLES,
    content_types,
    custom_message,
    has_type_choice,
    is_platform_disabled,
    normalize_content_types,
    normalize_identifier,
    platform_subscription_limit,
    supports_avatar,
    supports_media,
    platform_color,
    get_default_message,
    platform_placeholders,
)
from utils.emojis import (
    SOCIAL, ADD, BACK, EDIT, DELETE, DONE, INFO, WARNING,
    REQUIRED_FIELDS, PAUSE, PLAY, get_platform_emoji,
)
from utils.i18n import t, i18n

logger = logging.getLogger('moddy.modules.social_notifications_config')

# Channel types that can receive notifications.
_CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news]

# Keep the panel under Discord's component/character limits even when a guild
# follows many accounts. The manage selector still exposes up to 25 of them.
_MAX_LIST_DISPLAY = 20

# --------------------------------------------------------------------------- #
# Namespaced custom_id constants (persistent dispatch).
# Format: moddy:social:<view>:<action>. Guild context is re-derived from
# ``interaction.guild_id`` so the ids can stay static (one shell, all guilds).
# --------------------------------------------------------------------------- #
_CID_MAIN_ADD = "moddy:social:main:add"
_CID_MAIN_BACK = "moddy:social:main:back"
_CID_MAIN_MANAGE = "moddy:social:main:manage"

_CID_ADD_PLATFORM = "moddy:social:add:platform"
_CID_ADD_CHANNEL = "moddy:social:add:channel"
_CID_ADD_ROLES = "moddy:social:add:roles"
_CID_ADD_TYPES = "moddy:social:add:types"
_CID_ADD_ACCOUNT = "moddy:social:add:account"
_CID_ADD_CUSTOMIZE = "moddy:social:add:customize"
_CID_ADD_CONFIRM = "moddy:social:add:confirm"
_CID_ADD_BACK = "moddy:social:add:back"

_CID_MANAGE_CHANNEL = "moddy:social:manage:channel"
_CID_MANAGE_ROLES = "moddy:social:manage:roles"
_CID_MANAGE_TYPES = "moddy:social:manage:types"
_CID_MANAGE_EDIT = "moddy:social:manage:edit"
_CID_MANAGE_TOGGLE = "moddy:social:manage:toggle"
_CID_MANAGE_REMOVE = "moddy:social:manage:remove"
_CID_MANAGE_BACK = "moddy:social:manage:back"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _platform_label(platform: str, locale: str) -> str:
    if not platform:
        return ""
    return t(f"modules.social_notifications.platforms.{platform}", locale=locale)


def _sub_key(sub: Dict[str, Any]) -> str:
    """Stable select value identifying a subscription."""
    return f"{sub['platform']}:{sub['target_id']}"


def _color_to_hex(value: int) -> str:
    return f"#{value:06X}"


def _placeholder_help(platform: str, locale: str) -> str:
    """Human-readable list of the placeholders available for a platform.

    Fetched WITHOUT kwargs so the literal ``{placeholder}`` braces survive
    (``i18n.t`` only runs ``str.format`` when kwargs are passed).
    """
    header = t("modules.social_notifications.customize.placeholders_header", locale=locale)
    lines = [header]
    for ph in platform_placeholders(platform):
        label = t(f"modules.social_notifications.customize.ph_{ph[1:-1]}", locale=locale)
        lines.append(f"`{ph}` — {label}")
    lines.append("-# " + t("modules.social_notifications.customize.empty_lines", locale=locale))
    return "\n".join(lines)


def _types_label(platform: str, selected: List[str], locale: str) -> str:
    """Names of the followed content types, e.g. ``Videos, Lives``."""
    return ", ".join(
        t(f"modules.social_notifications.types.{kind}", locale=locale)
        for kind in (selected or content_types(platform)))


def _add_types_section(container: ui.Container, platform: str, selected: List[str],
                       locale: str, custom_id: str, callback) -> None:
    """Which content is announced. Only for a platform that publishes several kinds."""
    container.add_item(ui.TextDisplay(
        f"**{t('modules.social_notifications.types.title', locale=locale)}**\n"
        f"-# {t('modules.social_notifications.types.description', locale=locale)}"
    ))
    kinds = content_types(platform)
    select = ui.Select(
        options=[discord.SelectOption(
            label=t(f"modules.social_notifications.types.{kind}", locale=locale),
            value=kind, default=not selected or kind in selected,
        ) for kind in kinds],
        min_values=1, max_values=len(kinds), custom_id=custom_id,
    )
    select.callback = callback
    row = ui.ActionRow()
    row.add_item(select)
    container.add_item(row)


def _default_text(platform: str, selected: Optional[List[str]]) -> str:
    """Default text the editor opens on: the one of the first type announced."""
    kinds = selected or content_types(platform)
    return get_default_message(platform, kinds[0] if kinds else None)


def _message_state(platform: Optional[str], customized: bool, locale: str) -> str:
    if customized:
        key = "custom_state"
    else:
        key = "default_state_types" if has_type_choice(platform or "") else "default_state"
    return t(f"modules.social_notifications.customize.{key}", locale=locale)


async def _check_perms(interaction: discord.Interaction) -> bool:
    """Authorize a config interaction: requires Manage Server in this guild
    (or a staffer in the private ``t.config`` panel, see check_guild_perms)."""
    perms = getattr(interaction.user, "guild_permissions", None)
    if interaction.guild_id and perms is not None and perms.manage_guild:
        return True
    from utils.staff_config_views import is_staff_config_session
    if not interaction.guild_id or not await is_staff_config_session(interaction):
        await say(
            interaction,
            t('modules.social_notifications.errors.no_permission',
              locale=i18n.get_user_locale(interaction)),
        )
        return False
    return True


async def _render_main(interaction: discord.Interaction) -> None:
    """(Re)build and show the main panel from a live interaction."""
    await ack(interaction)
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    view = await SocialNotificationsConfigView.create(
        bot, interaction.guild_id, interaction.user.id, locale
    )
    await show(interaction, view)


# =========================================================================== #
# Modals (V2)
# =========================================================================== #
class AccountModal(BaseModal):
    """Collects the platform account (handle / username / channel or feed URL)."""

    def __init__(self, locale: str, current_identifier: str, callback_func):
        super().__init__(
            title=t('modules.social_notifications.account.modal_title', locale=locale),
            timeout=None,
        )
        self.locale = locale
        self.callback_func = callback_func

        self.identifier_input = ui.TextInput(
            style=discord.TextStyle.short,
            placeholder=t('modules.social_notifications.account.placeholder', locale=locale),
            default=current_identifier or None,
            max_length=300,
            required=True,
        )
        self.add_item(ui.Label(
            text=t('modules.social_notifications.account.label', locale=locale),
            description=t('modules.social_notifications.account.description', locale=locale),
            component=self.identifier_input,
        ))

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback_func(interaction, self.identifier_input.value.strip())


#: Lengths offered for {description}.
DESCRIPTION_LENGTHS = (100, 200, 300, 500, 750, 1000, MAX_DESCRIPTION_LENGTH)


class MessageCustomizationModal(BaseModal):
    """Customizes the message, accent colour and display toggles.

    The two display toggles (avatar thumbnail / media preview) are only offered
    for platforms that actually expose them.
    """

    def __init__(
        self,
        locale: str,
        platform: str,
        current_message: Optional[str],
        current_color: Optional[int],
        show_avatar: bool,
        show_media: bool,
        callback_func,
        description_length: int = DEFAULT_DESCRIPTION_LENGTH,
    ):
        super().__init__(
            title=t('modules.social_notifications.customize.modal_title', locale=locale),
            timeout=None,
        )
        self.locale = locale
        self.platform = platform
        self.callback_func = callback_func

        # 1. Message (defaults to the current message, or the platform default
        #    so the user can see/edit it — not just a placeholder).
        default_msg = current_message if current_message else get_default_message(platform)
        self.message_input = ui.TextInput(
            style=discord.TextStyle.paragraph,
            default=default_msg,
            max_length=MAX_MESSAGE_LENGTH,
            required=True,
        )
        self.add_item(ui.Label(
            text=t('modules.social_notifications.customize.message_label', locale=locale),
            description=t('modules.social_notifications.customize.message_description', locale=locale),
            component=self.message_input,
        ))

        # 2. Placeholder cheat-sheet (static text, adapts to the platform).
        self.add_item(ui.TextDisplay(_placeholder_help(platform, locale)))

        # 3. Longest {description}. The dashboard takes any number: one that is not
        #    in the list is added to it, so that saving the modal never changes it.
        self.description_length = description_length
        self.length_select: Optional[ui.Select] = None
        if "description" in PLATFORM_VARIABLES.get(platform, []):
            self.length_select = ui.Select(
                custom_id="moddy:social:customize:description_length",
                options=[
                    discord.SelectOption(
                        label=t('modules.social_notifications.customize.length_option',
                                locale=locale, count=count),
                        value=str(count), default=count == description_length,
                    ) for count in sorted({*DESCRIPTION_LENGTHS, description_length})
                ],
            )
            self.add_item(ui.Label(
                text=t('modules.social_notifications.customize.length_label', locale=locale),
                component=self.length_select,
            ))

        # 4. Accent colour: a Color Picker, optional (cleared = platform colour).
        default_color = current_color if current_color is not None else platform_color(platform)
        self.color_input = ColorPicker(
            custom_id="moddy:social:customize:color",
            required=False,
            default=default_color,
        )
        self.add_item(ui.Label(
            text=t('modules.social_notifications.customize.color_label', locale=locale),
            description=t('modules.social_notifications.customize.color_description', locale=locale),
            component=self.color_input,
        ))

        # 5. Display toggles — only those the platform supports.
        self.options_group: Optional[ui.CheckboxGroup] = None
        options = []
        if supports_avatar(platform):
            options.append(discord.CheckboxGroupOption(
                label=t('modules.social_notifications.customize.option_avatar', locale=locale),
                value="avatar", default=show_avatar,
            ))
        if supports_media(platform):
            options.append(discord.CheckboxGroupOption(
                label=t('modules.social_notifications.customize.option_media', locale=locale),
                value="media", default=show_media,
            ))
        if options:
            self.options_group = ui.CheckboxGroup(
                options=options, min_values=0, max_values=len(options), required=False,
            )
            self.add_item(ui.Label(
                text=t('modules.social_notifications.customize.display_label', locale=locale),
                component=self.options_group,
            ))

    async def on_submit(self, interaction: discord.Interaction):
        message = self.message_input.value.strip()
        picked = self.color_input.value
        color = picked.value if picked is not None else None
        if self.options_group is not None:
            selected = set(self.options_group.values)
            show_avatar = "avatar" in selected
            show_media = "media" in selected
        else:
            # Platform exposes neither — keep them off (renderer ignores anyway).
            show_avatar = False
            show_media = False
        length = self.description_length
        if self.length_select is not None and self.length_select.values:
            length = int(self.length_select.values[0])
        await self.callback_func(interaction, message, color, show_avatar, show_media, length)


# =========================================================================== #
# Main panel
# =========================================================================== #
class SocialNotificationsConfigView(BaseView):
    """Lists current subscriptions and entry points to add/manage them.

    Persistent: yes. Auth: Manage Server in the guild.
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None, user_id: Optional[int] = None,
                 locale: str = "en-US", subscriptions: Optional[List[Dict[str, Any]]] = None,
                 service_alive: bool = True, is_premium: bool = False,
                 module_state: Optional[str] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        self.subscriptions = subscriptions or []
        self.service_alive = service_alive
        self.is_premium = is_premium
        self.module_state = module_state

        self._build_view()

    # -- construction ----------------------------------------------------- #
    @classmethod
    async def create(cls, bot, guild_id: int, user_id: int, locale: str):
        """Async factory: load subscriptions + service health before building."""
        subscriptions = await bot.db.list_social_subscriptions(guild_id)
        service_alive = True
        is_premium = False
        try:
            if getattr(bot, "feeds_client", None):
                service_alive = await bot.feeds_client.is_service_alive()
            is_premium = await bot.db.is_guild_premium(guild_id)
        except Exception:
            pass
        # Subscriptions are table-backed; the minimal stored config is what lets
        # the module be paused (also backfills guilds that subscribed before).
        saved = None
        if subscriptions:
            try:
                from modules.social_notifications import ensure_module_config
                saved = await ensure_module_config(bot, guild_id)
            except Exception:
                saved = None
        return cls(bot, guild_id, user_id, locale, subscriptions, service_alive, is_premium,
                   module_state=config_state(saved) if subscriptions else None)

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=state_accent(self.module_state))
        container.add_item(crumb(self.locale, 'social_notifications'))

        container.add_item(ui.TextDisplay(
            f"### {SOCIAL} {t('modules.social_notifications.config.title', locale=self.locale)}"
        ))
        container.add_item(ui.TextDisplay(
            t('modules.social_notifications.config.description', locale=self.locale)
        ))

        # Polling-speed hint (premium = faster checks).
        speed_key = 'premium_note' if self.is_premium else 'free_note'
        container.add_item(ui.TextDisplay(
            f"-# {t(f'modules.social_notifications.config.{speed_key}', locale=self.locale)}"
        ))

        # Service health warning.
        if not self.service_alive:
            container.add_item(ui.TextDisplay(
                f"{WARNING} {t('modules.social_notifications.config.service_down', locale=self.locale)}"
            ))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        if self.subscriptions:
            for sub in self.subscriptions[:_MAX_LIST_DISPLAY]:
                container.add_item(ui.TextDisplay(quote(self._render_entry(sub))))
            if len(self.subscriptions) > _MAX_LIST_DISPLAY:
                container.add_item(ui.TextDisplay(
                    f"-# {t('modules.social_notifications.config.list.more', locale=self.locale, count=len(self.subscriptions) - _MAX_LIST_DISPLAY)}"
                ))

            # Manage selector (real options).
            manage_row = ui.ActionRow()
            options = []
            for sub in self.subscriptions[:25]:
                name = sub.get('display_name') or sub.get('identifier') or sub['target_id']
                options.append(discord.SelectOption(
                    label=name[:100],
                    value=_sub_key(sub),
                    description=_platform_label(sub['platform'], self.locale)[:100],
                    emoji=discord.PartialEmoji.from_str(get_platform_emoji(sub['platform'])),
                ))
            manage_select = ui.Select(
                placeholder=t('modules.social_notifications.config.manage_placeholder', locale=self.locale),
                options=options, min_values=1, max_values=1, custom_id=_CID_MAIN_MANAGE,
            )
            manage_select.callback = self.on_manage_select
            manage_row.add_item(manage_select)
            container.add_item(manage_row)
        else:
            container.add_item(ui.TextDisplay(
                f"{INFO} {t('modules.social_notifications.config.list.empty', locale=self.locale)}"
            ))
            # Shell (no live bot) still needs the select registered for dispatch.
            if self.bot is None:
                manage_row = ui.ActionRow()
                shell_select = ui.Select(
                    placeholder=t('modules.social_notifications.config.manage_placeholder', locale=self.locale),
                    options=[discord.SelectOption(label="—", value="none")],
                    min_values=1, max_values=1, custom_id=_CID_MAIN_MANAGE, disabled=True,
                )
                shell_select.callback = self.on_manage_select
                manage_row.add_item(shell_select)
                container.add_item(manage_row)

        self.add_item(container)

        # Action buttons.
        button_row = ui.ActionRow()
        back_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t('modules.config.buttons.back', locale=self.locale),
            style=discord.ButtonStyle.secondary, custom_id=_CID_MAIN_BACK,
        )
        back_btn.callback = self.on_back
        button_row.add_item(back_btn)

        add_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(ADD),
            label=t('modules.social_notifications.buttons.add', locale=self.locale),
            style=discord.ButtonStyle.success, custom_id=_CID_MAIN_ADD,
        )
        add_btn.callback = self.on_add
        button_row.add_item(add_btn)
        if self.module_state is not None:
            button_row.add_item(module_manage_button('social_notifications', self.locale, state=self.module_state))
        self.add_item(button_row)

    def _render_entry(self, sub: Dict[str, Any]) -> str:
        emoji = get_platform_emoji(sub['platform'])
        name = sub.get('display_name') or sub.get('identifier') or sub['target_id']
        channel = self.bot.get_channel(sub['channel_id']) if self.bot else None
        channel_ref = channel.mention if channel else f"`{sub['channel_id']}`"
        line = f"{emoji} **{discord.utils.escape_markdown(name)}** → {channel_ref}"
        extras = []
        if sub.get('content_types'):
            extras.append(_types_label(sub['platform'], sub['content_types'], self.locale))
        if sub.get('mention_role_ids'):
            extras.append(t('modules.social_notifications.config.list.roles',
                            locale=self.locale, count=len(sub['mention_role_ids'])))
        if not sub.get('enabled', True):
            extras.append(t('modules.social_notifications.config.list.paused', locale=self.locale))
        if extras:
            line += f"\n-# {' · '.join(extras)}"
        return line

    # -- callbacks (re-derive context from interaction) ------------------- #
    async def on_add(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        await show(interaction, await AddSubscriptionView.create(interaction))

    async def on_manage_select(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        key = interaction.data['values'][0]
        subs = await bot.db.list_social_subscriptions(interaction.guild_id)
        sub = next((s for s in subs if _sub_key(s) == key), None)
        if not sub:
            await _render_main(interaction)
            return
        manage_view = ManageSubscriptionView(bot, interaction.guild_id, locale, sub)
        await show(interaction, manage_view)

    async def on_back(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await open_main_config(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _check_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())


# =========================================================================== #
# Add subscription
# =========================================================================== #
class AddSubscriptionView(BaseView):
    """Guided flow to add a new subscription. Auth: Manage Server.

    Persistent: yes. The choices made so far live in the view only: after a
    restart the click starts a new form (same as CaseCreationView, see
    docs/guides/PERSISTENT_VIEWS.md Appendix B.1.c). The registered shell
    answers for every server, so it never keeps a choice: it hands the click to
    a form of its own (``interaction_check``).
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None, locale: str = "en-US",
                 is_premium: bool = False):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.locale = locale
        self.is_premium = is_premium

        self.platform: Optional[str] = None
        self.channel_id: Optional[int] = None
        self.role_ids: List[int] = []
        self.content_types: List[str] = []  # empty = every type
        self.identifier: Optional[str] = None
        # Message customization (None / defaults until the user opens the modal).
        self.message: Optional[str] = None
        self.description_length: int = DEFAULT_DESCRIPTION_LENGTH
        self.embed_color: Optional[int] = None
        self.show_avatar: bool = True
        self.show_media: bool = True
        self.customized: bool = False

        self._build_view()

    @classmethod
    async def create(cls, interaction: discord.Interaction) -> "AddSubscriptionView":
        """An empty form for the server and the person of ``interaction``."""
        bot = interaction.client
        is_premium = False
        try:
            is_premium = await bot.db.is_guild_premium(interaction.guild_id)
        except Exception:
            pass
        return cls(bot, interaction.guild_id, i18n.get_user_locale(interaction), is_premium)

    @property
    def _can_confirm(self) -> bool:
        return bool(
            self.platform and not is_platform_disabled(self.platform)
            and self.channel_id and self.identifier
        )

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        container.add_item(crumb(self.locale, 'social_notifications',
                                 crumb_segment(self.locale, 'add')))

        container.add_item(ui.TextDisplay(
            f"### {ADD} {t('modules.social_notifications.add.title', locale=self.locale)}"
        ))
        container.add_item(ui.TextDisplay(
            t('modules.social_notifications.add.description', locale=self.locale)
        ))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # 1. Platform.
        limit = platform_subscription_limit(self.is_premium)
        limit_key = 'add.limit_premium' if self.is_premium else 'add.limit_free'
        container.add_item(ui.TextDisplay(
            f"**{t('modules.social_notifications.add.platform.title', locale=self.locale)}**{REQUIRED_FIELDS}\n"
            f"-# {t('modules.social_notifications.add.platform.description', locale=self.locale)}\n"
            f"-# {t(f'modules.social_notifications.{limit_key}', locale=self.locale, max=limit)}"
        ))
        platform_row = ui.ActionRow()
        platform_options = []
        for p in SUPPORTED_PLATFORMS:
            disabled = is_platform_disabled(p)
            label = _platform_label(p, self.locale)
            if disabled:
                label = f"{label} ({t('modules.social_notifications.add.soon', locale=self.locale)})"
            platform_options.append(discord.SelectOption(
                label=label[:100], value=p,
                emoji=discord.PartialEmoji.from_str(get_platform_emoji(p)),
                default=(self.platform == p),
            ))
        platform_select = ui.Select(
            placeholder=t('modules.social_notifications.add.platform.placeholder', locale=self.locale),
            options=platform_options, min_values=1, max_values=1, custom_id=_CID_ADD_PLATFORM,
        )
        platform_select.callback = self.on_platform_select
        platform_row.add_item(platform_select)
        container.add_item(platform_row)

        if self.platform and is_platform_disabled(self.platform):
            container.add_item(ui.TextDisplay(
                f"{WARNING} {t('modules.social_notifications.add.platform_disabled', locale=self.locale)}"
            ))

        # 2. Channel.
        container.add_item(ui.TextDisplay(
            f"**{t('modules.social_notifications.add.channel.title', locale=self.locale)}**{REQUIRED_FIELDS}\n"
            f"-# {t('modules.social_notifications.add.channel.description', locale=self.locale)}"
        ))
        channel_row = ui.ActionRow()
        channel_select = ui.ChannelSelect(
            placeholder=t('modules.social_notifications.add.channel.placeholder', locale=self.locale),
            channel_types=_CHANNEL_TYPES, min_values=1, max_values=1, custom_id=_CID_ADD_CHANNEL,
        )
        if self.channel_id and self.bot:
            ch = self.bot.get_channel(self.channel_id)
            if ch:
                channel_select.default_values = [ch]
        channel_select.callback = self.on_channel_select
        channel_row.add_item(channel_select)
        container.add_item(channel_row)

        # 3. Roles (optional).
        container.add_item(ui.TextDisplay(
            f"**{t('modules.social_notifications.add.roles.title', locale=self.locale)}**\n"
            f"-# {t('modules.social_notifications.add.roles.description', locale=self.locale)}"
        ))
        role_row = ui.ActionRow()
        role_select = ui.RoleSelect(
            placeholder=t('modules.social_notifications.add.roles.placeholder', locale=self.locale),
            min_values=0, max_values=10, custom_id=_CID_ADD_ROLES,
        )
        if self.role_ids and self.bot:
            guild = self.bot.get_guild(self.guild_id)
            if guild:
                selected = [guild.get_role(r) for r in self.role_ids if guild.get_role(r)]
                if selected:
                    role_select.default_values = selected
        role_select.callback = self.on_role_select
        role_row.add_item(role_select)
        container.add_item(role_row)

        # 4. Content types (the shell registers the select for every server).
        if self.bot is None or has_type_choice(self.platform or ""):
            _add_types_section(container, self.platform or "youtube", self.content_types,
                               self.locale, _CID_ADD_TYPES, self.on_types_select)

        # 5. Account.
        if self.identifier:
            src = f"`{discord.utils.escape_markdown(self.identifier)}`"
        else:
            src = t('modules.social_notifications.account.not_set', locale=self.locale)
        container.add_item(ui.TextDisplay(
            f"**{t('modules.social_notifications.account.title', locale=self.locale)}**{REQUIRED_FIELDS}\n"
            f"-# {t('modules.social_notifications.account.section_description', locale=self.locale)}\n"
            f"-# {t('modules.social_notifications.account.current', locale=self.locale)} {src}"
        ))
        account_row = ui.ActionRow()
        account_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(EDIT),
            label=t('modules.social_notifications.account.button', locale=self.locale),
            style=discord.ButtonStyle.primary, custom_id=_CID_ADD_ACCOUNT,
        )
        account_btn.callback = self.on_set_account
        account_row.add_item(account_btn)
        container.add_item(account_row)

        # 6. Message customization.
        container.add_item(ui.TextDisplay(
            f"**{t('modules.social_notifications.customize.title', locale=self.locale)}**\n"
            f"-# {t('modules.social_notifications.customize.section_description', locale=self.locale)}\n"
            f"-# {_message_state(self.platform, self.customized, self.locale)}"
        ))
        customize_row = ui.ActionRow()
        customize_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(EDIT),
            label=t('modules.social_notifications.customize.button', locale=self.locale),
            style=discord.ButtonStyle.secondary, custom_id=_CID_ADD_CUSTOMIZE,
            disabled=not self.platform,
        )
        customize_btn.callback = self.on_customize
        customize_row.add_item(customize_btn)
        container.add_item(customize_row)

        self.add_item(container)

        # Action buttons.
        button_row = ui.ActionRow()
        back_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t('modules.config.buttons.back', locale=self.locale),
            style=discord.ButtonStyle.secondary, custom_id=_CID_ADD_BACK,
        )
        back_btn.callback = self.on_back
        button_row.add_item(back_btn)

        confirm_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(DONE),
            label=t('modules.social_notifications.buttons.confirm', locale=self.locale),
            style=discord.ButtonStyle.success, custom_id=_CID_ADD_CONFIRM,
            disabled=not self._can_confirm,
        )
        confirm_btn.callback = self.on_confirm
        button_row.add_item(confirm_btn)
        self.add_item(button_row)

    # -- callbacks -------------------------------------------------------- #
    async def on_platform_select(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        self.platform = interaction.data['values'][0]
        # Reset platform-specific customization to that platform's defaults.
        self.message = None
        self.description_length = DEFAULT_DESCRIPTION_LENGTH
        self.embed_color = None
        self.show_avatar = True
        self.show_media = True
        self.customized = False
        self.content_types = []
        self._build_view()
        await show(interaction, self)

    async def on_channel_select(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        values = interaction.data.get('values')
        self.channel_id = int(values[0]) if values else None
        self._build_view()
        await show(interaction, self)

    async def on_role_select(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        self.role_ids = [int(r) for r in interaction.data.get('values', [])]
        self._build_view()
        await show(interaction, self)

    async def on_types_select(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        self.content_types = normalize_content_types(
            self.platform, interaction.data.get('values', []))
        self._build_view()
        await show(interaction, self)

    async def on_set_account(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        modal = AccountModal(self.locale, self.identifier or "", self._on_account_set)
        modal.bot = self.bot
        await interaction.response.send_modal(modal)

    async def _on_account_set(self, interaction: discord.Interaction, identifier: str):
        # Turn a pasted profile URL into a clean handle right away.
        self.identifier = normalize_identifier(self.platform or "", identifier) or None
        self._build_view()
        await show(interaction, self)

    async def on_customize(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        if not self.platform:
            return
        modal = MessageCustomizationModal(
            self.locale, self.platform,
            self.message or _default_text(self.platform, self.content_types), self.embed_color,
            self.show_avatar, self.show_media, self._on_customized,
            self.description_length,
        )
        modal.bot = self.bot
        await interaction.response.send_modal(modal)

    async def _on_customized(self, interaction: discord.Interaction, message: str,
                             color: Optional[int], show_avatar: bool, show_media: bool,
                             description_length: int):
        self.description_length = description_length
        self.message = custom_message(self.platform, message)
        self.embed_color = color
        self.show_avatar = show_avatar
        self.show_media = show_media
        self.customized = self.message is not None
        self._build_view()
        await show(interaction, self)

    async def on_confirm(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        if not self._can_confirm:
            return
        await ack(interaction)

        cog = interaction.client.get_cog("SocialNotifications")
        if not cog:
            await interaction.followup.send(
                t('modules.social_notifications.errors.service_unavailable', locale=self.locale),
                ephemeral=True,
            )
            return

        ok, reply = await cog.add_subscription(
            guild=interaction.client.get_guild(interaction.guild_id),
            platform=self.platform,
            identifier=self.identifier,
            channel_id=self.channel_id,
            role_ids=self.role_ids,
            message=self.message,
            embed_color=self.embed_color,
            show_avatar=self.show_avatar,
            show_media=self.show_media,
            content_types=self.content_types,
            description_length=self.description_length,
            created_by=interaction.user.id,
        )

        if ok:
            await _render_main(interaction)
            name = reply.get('display_name') or self.identifier
            # The row id is what the "Send a test" button carries.
            created = await interaction.client.db.get_social_subscription(
                interaction.guild_id, self.platform, reply.get('target_id'))
            await interaction.followup.send(
                view=confirmation_view(
                    'social_notifications', (created or {}).get('id'), self.locale,
                    t('modules.social_notifications.add.success', locale=self.locale, name=name),
                    accent=self.embed_color,
                ),
                ephemeral=True,
            )
        else:
            error_code = reply.get('error', 'internal_error')
            await interaction.followup.send(self._error_text(error_code), ephemeral=True)

    def _error_text(self, code: str) -> str:
        msg = t(f'modules.social_notifications.errors.{code}', locale=self.locale)
        if msg.startswith('['):
            msg = t('modules.social_notifications.errors.internal_error', locale=self.locale)
        return msg

    async def on_back(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await _render_main(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await _check_perms(interaction):
            return False
        if self.guild_id is not None:
            return True
        # The shell, shared by every server: this click gets its own form.
        form = await self.create(interaction)
        handler = {
            _CID_ADD_PLATFORM: form.on_platform_select, _CID_ADD_CHANNEL: form.on_channel_select,
            _CID_ADD_ROLES: form.on_role_select, _CID_ADD_ACCOUNT: form.on_set_account,
            _CID_ADD_BACK: form.on_back,
        }.get(interaction.data.get('custom_id'))
        if handler:
            await handler(interaction)
        else:  # nothing chosen any more: show the form empty again
            await show(interaction, form)
        return False

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())


# =========================================================================== #
# Manage subscription
# =========================================================================== #
class ManageSubscriptionView(BaseView):
    """Edit channel / roles / message, pause or remove an existing subscription.

    Auth: Manage Server.

    Persistent: yes. ``self.sub`` (the subscription row shown) is not
    reconstructible from a bare custom_id — same accepted-loss UX as
    AddSubscriptionView: the shell renders an empty card and every callback
    re-checks _check_perms(interaction). The shell answers for every server and
    never keeps a subscription: a click on it goes back to the list.
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None, locale: str = "en-US",
                 subscription: Optional[Dict[str, Any]] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.locale = locale
        self.sub = subscription or {}

        self._build_view()

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))

        platform = self.sub.get('platform', '')
        emoji = get_platform_emoji(platform)
        name = self.sub.get('display_name') or self.sub.get('identifier') or self.sub.get('target_id', '')
        container.add_item(crumb(self.locale, 'social_notifications',
                                 discord.utils.escape_markdown(str(name)).replace('\n', ' ')))
        container.add_item(ui.TextDisplay(
            f"### {emoji} {discord.utils.escape_markdown(str(name))}"
        ))
        container.add_item(ui.TextDisplay(
            f"-# {_platform_label(platform, self.locale)} · `{self.sub.get('target_id', '')}`"
        ))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # Channel.
        container.add_item(ui.TextDisplay(
            f"**{t('modules.social_notifications.manage.channel.title', locale=self.locale)}**{REQUIRED_FIELDS}\n"
            f"-# {t('modules.social_notifications.manage.channel.description', locale=self.locale)}"
        ))
        channel_row = ui.ActionRow()
        channel_select = ui.ChannelSelect(
            placeholder=t('modules.social_notifications.manage.channel.placeholder', locale=self.locale),
            channel_types=_CHANNEL_TYPES, min_values=1, max_values=1, custom_id=_CID_MANAGE_CHANNEL,
        )
        ch = self.bot.get_channel(self.sub['channel_id']) if self.bot and self.sub.get('channel_id') else None
        if ch:
            channel_select.default_values = [ch]
        channel_select.callback = self.on_channel_select
        channel_row.add_item(channel_select)
        container.add_item(channel_row)

        # Roles.
        container.add_item(ui.TextDisplay(
            f"**{t('modules.social_notifications.manage.roles.title', locale=self.locale)}**\n"
            f"-# {t('modules.social_notifications.manage.roles.description', locale=self.locale)}"
        ))
        role_row = ui.ActionRow()
        role_select = ui.RoleSelect(
            placeholder=t('modules.social_notifications.manage.roles.placeholder', locale=self.locale),
            min_values=0, max_values=10, custom_id=_CID_MANAGE_ROLES,
        )
        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if guild and self.sub.get('mention_role_ids'):
            selected = [guild.get_role(r) for r in self.sub['mention_role_ids'] if guild.get_role(r)]
            if selected:
                role_select.default_values = selected
        role_select.callback = self.on_role_select
        role_row.add_item(role_select)
        container.add_item(role_row)

        # Content types (the shell registers the select for every server).
        if self.bot is None or has_type_choice(platform):
            _add_types_section(container, platform or "youtube", self.sub.get('content_types') or [],
                               self.locale, _CID_MANAGE_TYPES, self.on_types_select)

        # Message customization state.
        customized = custom_message(platform, self.sub.get('message')) is not None
        container.add_item(ui.TextDisplay(
            f"**{t('modules.social_notifications.customize.title', locale=self.locale)}**\n"
            f"-# {t('modules.social_notifications.customize.section_description', locale=self.locale)}\n"
            f"-# {_message_state(platform, customized, self.locale)}"
        ))
        msg_row = ui.ActionRow()
        msg_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(EDIT),
            label=t('modules.social_notifications.customize.button', locale=self.locale),
            style=discord.ButtonStyle.primary, custom_id=_CID_MANAGE_EDIT,
        )
        msg_btn.callback = self.on_edit_message
        msg_row.add_item(msg_btn)
        if self.sub.get('id'):
            msg_row.add_item(TestSendButton(
                'social_notifications', str(self.sub['id']), locale=self.locale))
        container.add_item(msg_row)

        self.add_item(container)

        # Action buttons.
        button_row = ui.ActionRow()
        back_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t('modules.config.buttons.back', locale=self.locale),
            style=discord.ButtonStyle.secondary, custom_id=_CID_MANAGE_BACK,
        )
        back_btn.callback = self.on_back
        button_row.add_item(back_btn)

        enabled = self.sub.get('enabled', True)
        toggle_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(PAUSE if enabled else PLAY),
            label=t(
                'modules.social_notifications.manage.pause' if enabled
                else 'modules.social_notifications.manage.resume',
                locale=self.locale,
            ),
            style=discord.ButtonStyle.secondary, custom_id=_CID_MANAGE_TOGGLE,
        )
        toggle_btn.callback = self.on_toggle
        button_row.add_item(toggle_btn)

        remove_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(DELETE),
            label=t('modules.social_notifications.manage.remove', locale=self.locale),
            style=discord.ButtonStyle.danger, custom_id=_CID_MANAGE_REMOVE,
        )
        remove_btn.callback = self.on_remove
        button_row.add_item(remove_btn)
        self.add_item(button_row)

    # -- callbacks -------------------------------------------------------- #
    async def _persist(self, **fields):
        await self.bot.db.update_social_subscription(
            self.guild_id, self.sub['platform'], self.sub['target_id'], **fields
        )
        self.sub.update(fields)

    async def on_channel_select(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        values = interaction.data.get('values')
        if values:
            await self._persist(channel_id=int(values[0]))
        self._build_view()
        await show(interaction, self)

    async def on_role_select(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        role_ids = [int(r) for r in interaction.data.get('values', [])]
        await self._persist(mention_role_ids=role_ids)
        self._build_view()
        await show(interaction, self)

    async def on_types_select(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        await self._persist(content_types=normalize_content_types(
            self.sub['platform'], interaction.data.get('values', [])))
        self._build_view()
        await show(interaction, self)

    async def on_edit_message(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        modal = MessageCustomizationModal(
            self.locale, self.sub['platform'],
            custom_message(self.sub['platform'], self.sub.get('message'))
            or _default_text(self.sub['platform'], self.sub.get('content_types')),
            self.sub.get('embed_color'),
            self.sub.get('show_avatar', True), self.sub.get('show_media', True),
            self._on_message_edited,
            self.sub.get('description_length') or DEFAULT_DESCRIPTION_LENGTH,
        )
        modal.bot = self.bot
        await interaction.response.send_modal(modal)

    async def _on_message_edited(self, interaction: discord.Interaction, message: str,
                                 color: Optional[int], show_avatar: bool, show_media: bool,
                                 description_length: int):
        await ack(interaction)
        await self._persist(
            message=custom_message(self.sub['platform'], message), embed_color=color,
            show_avatar=show_avatar, show_media=show_media,
            description_length=description_length,
        )
        self._build_view()
        await show(interaction, self)

    async def on_toggle(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        await self._persist(enabled=not self.sub.get('enabled', True))
        self._build_view()
        await show(interaction, self)

    async def on_remove(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await ack(interaction)
        cog = interaction.client.get_cog("SocialNotifications")
        if cog:
            await cog.remove_subscription(self.guild_id, self.sub['platform'], self.sub['target_id'])
        else:
            await self.bot.db.remove_social_subscription(
                self.guild_id, self.sub['platform'], self.sub['target_id']
            )
        await _render_main(interaction)
        await interaction.followup.send(
            t('modules.social_notifications.manage.removed', locale=self.locale),
            ephemeral=True,
        )

    async def on_back(self, interaction: discord.Interaction):
        if not await _check_perms(interaction):
            return
        await _render_main(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await _check_perms(interaction):
            return False
        if self.guild_id is not None:
            return True
        await _render_main(interaction)  # the shell does not know which one it was
        return False

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())
