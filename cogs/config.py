"""
/config — the server configuration panel.

One screen, one dropdown: every module Moddy offers, plus the server-wide
settings entry that used to sit on its own button. Small modules share one
entry (``ModuleBase.CONFIG_GROUP``) that opens a screen listing them. Below the
container come the links a server owner reaches for when the panel is not
enough — the support server, the dashboard… — as link buttons *outside* the
container, the way docs/guides/DESIGN.md wants call-to-actions that leave Discord.

Access: anyone with **Manage Server**. The panel used to be gated behind the
TEAM/BETA attributes while the module system was being built; Moddy is in beta
now and the modules are live, so the gate is gone.
"""

import discord
from discord import app_commands, ui
from discord.ext import commands
from typing import Optional
import logging

from config import COLORS, DASHBOARD_URL, DOCS_URL, SUPPORT_URL
from utils.i18n import i18n, t
from utils.emojis import BACK, EMOJIS, SETTINGS, UTILITIES
from utils import global_sanctions
from utils.components_v2 import create_limited_message
from utils.errors import ModdyError, Unavailable
from cogs.error_handler import BaseView
from utils.incognito import resolve_default_incognito
from modules.configs._common import (
    ack, breadcrumb, check_bot_perms, check_guild_perms, config_family, config_home, merged_state,
    open_main_config, quote, show, state_label,
)
from modules.module_manager import STATUS_NOT_CONFIGURED

HELP_CATEGORY = "server"

logger = logging.getLogger('moddy.cogs.config')

_CID_MODULE_SELECT = "moddy:config:main:module_select"

#: Value of the dropdown entry that opens the server-wide settings screen.
#: Prefixed so it can never collide with a module id.
SETTINGS_OPTION = "__server_settings__"

#: Value prefix of the entries that open a group of modules.
GROUP_OPTION_PREFIX = "__group__:"

#: {ModuleBase.CONFIG_GROUP: icon}. An empty icon = no icon.
GROUP_EMOJIS = {"utilities": UTILITIES}


async def build_module_config_view(bot, guild_id: int, user_id: int, locale: str,
                                   module_id: str, module_config: Optional[dict]):
    """Build a module's home config screen, or None for an unknown module.

    Shared by the /config dropdown and by the shared Manage panel
    (``modules.configs._common.ModuleManageButton``), whose Back and
    delete-configuration actions land back on this screen.
    """
    config_view = None

    if module_id in ('welcome_channel', 'welcome_dm'):   # one screen for both
        from modules.configs.welcome_config import WelcomeConfigView
        config_view = await WelcomeConfigView.create(bot, guild_id, locale)
    elif module_id == 'interserver':
        from modules.configs.interserver_config import InterServerConfigView
        config_view = InterServerConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'starboard':
        from modules.configs.starboard_config import StarboardConfigView
        config_view = StarboardConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'auto_restore_roles':
        from modules.configs.auto_restore_roles_config import AutoRestoreRolesConfigView
        config_view = AutoRestoreRolesConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'auto_role':
        from modules.configs.auto_role_config import AutoRoleConfigView
        config_view = AutoRoleConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'social_notifications':
        from modules.configs.social_notifications_config import SocialNotificationsConfigView
        config_view = await SocialNotificationsConfigView.create(
            bot,
            guild_id,
            user_id,
            locale
        )
    elif module_id == 'levels':
        from modules.configs import levels_config
        config_view = await levels_config.build(bot, guild_id, locale, module_config)
    elif module_id == 'economy':
        from modules.configs import economy_config
        config_view = await economy_config.build(bot, guild_id, locale, module_config)
    elif module_id == 'bump_reminder':
        from modules.configs.bump_reminder_config import BumpReminderConfigView
        config_view = await BumpReminderConfigView.create(
            bot,
            guild_id,
            user_id,
            locale
        )
    elif module_id == 'adaptive_slowmode':
        from modules.configs.adaptive_slowmode_config import AdaptiveSlowmodeConfigView
        config_view = AdaptiveSlowmodeConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'command_only':
        from modules.configs import command_only_config
        config_view = command_only_config.build(
            bot, guild_id, user_id, locale, module_config)
    elif module_id == 'voice_transcription':
        from modules.configs.voice_transcription_config import VoiceTranscriptionConfigView
        config_view = VoiceTranscriptionConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'bot_customization':
        from modules.configs.bot_customization_config import BotCustomizationConfigView
        config_view = await BotCustomizationConfigView.create(
            bot,
            guild_id,
            user_id,
            locale
        )
    elif module_id == 'member_applications':
        from modules.configs.member_applications_config import MemberApplicationsConfigView
        config_view = MemberApplicationsConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'sanction_appeals':
        from modules.configs.sanction_appeals_config import SanctionAppealsConfigView
        config_view = SanctionAppealsConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'surveillance':
        from modules.configs.surveillance_config import SurveillanceConfigView
        config_view = SurveillanceConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'temp_voice':
        from modules.configs.temp_voice_config import TempVoiceConfigView
        config_view = TempVoiceConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'staff':
        from modules.configs.staff_config import build
        config_view = await build(bot, guild_id, 'home', '-', locale)
    elif module_id == 'recruitment':
        from modules.configs.recruitment_config import RecruitmentConfigView
        config_view = RecruitmentConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'altguard':
        from modules.configs.altguard_config import AltGuardConfigView
        config_view = AltGuardConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'logs':
        from modules.configs.logs_config import LogsConfigView
        config_view = await LogsConfigView.create(
            bot,
            guild_id,
            user_id,
            locale
        )
    elif module_id == 'tickets':
        from modules.configs.tickets_config import TicketsConfigView
        config_view = await TicketsConfigView.create(
            bot,
            guild_id,
            user_id,
            locale
        )
    elif module_id == 'ai_detector':
        from modules.configs.ai_detector_config import AiDetectorConfigView
        config_view = AiDetectorConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'music_links':
        from modules.configs.music_links_config import MusicLinksConfigView
        config_view = MusicLinksConfigView(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'translate_button':
        from modules.configs.translate_button_config import TranslateButtonConfigView
        config_view = await TranslateButtonConfigView.create(
            bot,
            guild_id,
            user_id,
            locale,
            module_config
        )
    elif module_id == 'automod_ai':
        from modules.configs.automod_ai_config import open_automod_panel
        # First run -> the setup wizard; configured -> the home screen.
        config_view = await open_automod_panel(bot, guild_id, locale, module_config)

    return config_view


async def open_module_config(interaction: discord.Interaction, module_id: str) -> None:
    """Open the config screen of ``module_id`` in place of the panel, after
    every check (availability, owner app, bot permissions, global sanction).

    Shared by the main dropdown and by the group screens. The interaction must
    already be authorized and acknowledged.
    """
    bot = interaction.client
    guild_id = interaction.guild_id
    user_id = interaction.user.id
    locale = i18n.get_user_locale(interaction)
    module_id = config_home(module_id)

    # Le bot ne demande jamais Administrateur (CLAUDE.md #12) : chaque
    # module déclare les permissions dont IL a besoin, vérifiées ici
    # avant d'ouvrir son écran de configuration.
    module_class = bot.module_manager.registered_modules.get(module_id)

    # A module that does not exist here (restricted to some servers, see
    # ModuleBase.available_in) — an old menu can still carry it.
    if module_class and not bot.module_manager.is_available(module_id, guild_id):
        raise Unavailable(t('modules.config.errors.module_unavailable', locale=locale))

    # Récupère la configuration actuelle du module
    module_config = await bot.module_manager.get_module_config(guild_id, module_id)

    # Run here by a mini-bot: its settings are not editable from Moddy
    # until they are transferred (manual handoff, docs/features/MINIBOTS.md).
    if module_class and not bot.module_manager.owns(module_config):
        from minibots.ownership import config_app
        from utils.minibot_transfer import build_external_module_view
        await interaction.edit_original_response(view=build_external_module_view(
            bot, guild_id, locale, module_id, config_app(module_config),
            viewer_app=bot.module_manager.app))
        return

    # One combined check: baseline + module permissions guild-wide AND the
    # permissions needed in the channels already configured. Everything
    # missing is listed at once, never one permission per attempt.
    try:
        channel_needs = (module_class.channel_requirements(module_config or {})
                         if module_class else {})
    except Exception:
        channel_needs = {}  # malformed stored config: guild-level check still runs
    if module_class and not await check_bot_perms(
        interaction, module_class.required_permissions(),
        module_name=t(f"modules.{module_id}.name", locale=locale), followup=True,
        channel_requirements=channel_needs,
    ):
        return

    # Sanction globale "limité" : un module jamais configuré ne peut plus
    # être mis en place. On le dit tout de suite plutôt qu'à la sauvegarde.
    configured = bool(module_config)
    for sibling in config_family(bot, module_id)[1:]:
        configured = configured or bool(
            await bot.module_manager.get_module_config(guild_id, sibling))
    if (not configured and not getattr(module_class, 'DEFAULT_ENABLED', False)
            and await global_sanctions.is_limited(
        bot, user_id=user_id, guild_id=guild_id
    )):
        guild_limited = await global_sanctions.is_limited(bot, guild_id=guild_id)
        await interaction.followup.send(
            view=create_limited_message(locale, guild=guild_limited),
            ephemeral=True,
        )
        return

    try:
        config_view = await build_module_config_view(
            bot, guild_id, user_id, locale, module_id, module_config)
    except ModdyError:
        raise
    except Exception:
        # One module's screen failing to build (malformed stored config, a
        # bug) must not break /config: the main panel stays as it is and the
        # admin gets a clean card instead of an interaction that hangs.
        logger.exception("Config screen of module %s failed to build (guild %s)",
                         module_id, guild_id)
        raise Unavailable(t('modules.config.errors.unavailable', locale=locale))

    if config_view:
        # Affiche la vue de configuration du module
        await interaction.edit_original_response(view=config_view)
    else:
        # Module non implémenté
        await interaction.followup.send(
            t('modules.config.main.not_implemented', locale=locale, module_name=module_id),
            ephemeral=True
        )


async def _migration_data(bot, guild_id: int) -> Optional[dict]:
    """Stored state only: /config never waits for Manage."""
    service = getattr(bot, "manage_migration", None)
    if service is None or not service.enabled:
        return None
    return await service.screen_data(guild_id)


class ConfigMainView(BaseView):
    """
    Vue principale de la commande /config
    Affiche la liste des modules disponibles et permet d'accéder à leur configuration

    Persistent: yes. Auth: Manage Server in the guild (checked on every
    click via check_guild_perms — NOT via a stored user_id, which cannot
    survive a restarted shell).
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None, user_id: Optional[int] = None,
                 locale: str = "en-US", limited: bool = False,
                 statuses: Optional[dict] = None, foreign: Optional[dict] = None,
                 migration: Optional[dict] = None):
        """
        Initialise la vue principale

        Args:
            bot: Instance du bot
            guild_id: ID du serveur
            user_id: ID de l'utilisateur qui configure (informational only —
                not used for authorization, see check_guild_perms)
            locale: Langue de l'utilisateur
            limited: Le serveur (ou l'utilisateur) porte une sanction globale
                "limité" — un bandeau l'annonce, et le module manager refuse
                de configurer un module qui ne l'a jamais été
        """
        super().__init__()  # timeout=None
        # Set bot for error handling
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        self.limited = limited
        # {module_id: state or STATUS_NOT_CONFIGURED}, see
        # ModuleManager.get_module_statuses(); empty -> no state prefix.
        self.statuses = statuses or {}
        # {module_id: app} run here by a mini-bot — a "Transfer to Moddy"
        # banner per mini-bot (utils/minibot_transfer.py).
        self.foreign = foreign or {}
        # Transfer from Manage (manage_migration.screen_data): None = no entry.
        self.migration = migration

        self._build_view()

    @classmethod
    async def create(cls, bot, guild_id: int, user_id: int, locale: str,
                     limited: bool = False) -> "ConfigMainView":
        """Build the main screen WITH each module's state. Use this (or
        ``modules.configs._common.open_main_config``) for every "Back" button:
        the plain constructor shows no state."""
        statuses = await bot.module_manager.get_module_statuses(guild_id)
        foreign = await bot.module_manager.get_foreign_modules(guild_id)
        return cls(bot, guild_id, user_id, locale, limited=limited, statuses=statuses,
                   foreign=foreign, migration=await _migration_data(bot, guild_id))

    # ----------------------------------------------------------------- #
    # Rendering
    # ----------------------------------------------------------------- #

    def _build_view(self):
        """Construit l'interface principale."""
        self.clear_items()

        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))

        container.add_item(ui.TextDisplay(
            f"### {SETTINGS} {t('modules.config.main.title', locale=self.locale)}"
        ))
        container.add_item(ui.TextDisplay(
            t('modules.config.main.description', locale=self.locale)
        ))

        # Bandeau de sanction globale "limité".
        if self.limited:
            container.add_item(ui.TextDisplay(
                f"{EMOJIS['warning']} **{t('global_sanctions.limited.banner_title', locale=self.locale)}**\n"
                f"-# {t('global_sanctions.limited.no_new_modules', locale=self.locale)}"
            ))

        # Modules a mini-bot runs here: offer to move them to Moddy.
        if self.foreign and self.guild_id:
            from utils.minibot_transfer import config_banner_items
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            for item in config_banner_items(self.guild_id, self.foreign, self.bot, self.locale):
                container.add_item(item)

        # A server that used Manage: what moved, and what is left to do.
        if self.migration:
            from modules.configs.manage_migration_config import config_banner_items as transfer_items
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            for item in transfer_items(self.migration, self.locale):
                container.add_item(item)

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(
            f"-# {t('modules.config.main.hint', locale=self.locale)}"
        ))
        container.add_item(self._select_row())

        self.add_item(container)
        self.add_item(self._links_row())

    def _select_row(self) -> ui.ActionRow:
        """The one dropdown: the server settings, then every module.

        The settings entry lives *in* the menu rather than on a button next to
        it — from the reader's side "the language Moddy speaks here" is one
        more thing to configure, not a different kind of action.
        """
        row = ui.ActionRow()
        options = [self._settings_option()]

        if self.bot is None:
            # Registration shell: no live module_manager to list modules from.
            # Register the custom_id anyway so a real message's select still
            # dispatches after a restart — the callback re-derives everything
            # from the interaction.
            select = ui.Select(
                placeholder=t('modules.config.main.select_placeholder', locale=self.locale),
                options=options, min_values=1, max_values=1,
                custom_id=_CID_MODULE_SELECT,
            )
            select.callback = self.on_module_select
            row.add_item(select)
            return row

        groups_listed = set()
        available = self.bot.module_manager.get_available_modules(self.guild_id)
        listed = {info['id'] for info in available}
        for module_info in available:
            # Covered by another module's entry (ModuleBase.CONFIG_PARENT).
            if module_info.get('parent') in listed:
                continue
            # Grouped modules share one entry, at the place of the first one.
            group = module_info.get('group')
            if group:
                if group not in groups_listed:
                    groups_listed.add(group)
                    options.append(self._group_option(group))
                continue
            description = t(f"modules.{module_info['id']}.description", locale=self.locale)
            status = merged_state([
                self.statuses.get(info['id']) for info in available
                if module_info['id'] in (info['id'], info.get('parent'))])
            if status:
                # "Paused · Automatically assigns roles..." -- the state leads,
                # so the list reads as a dashboard of what is running.
                description = f"{state_label(status, self.locale)} · {description}"
            options.append(discord.SelectOption(
                label=t(f"modules.{module_info['id']}.name", locale=self.locale)[:100],
                value=module_info['id'],
                description=description[:100],
                emoji=module_info['emoji'] or None,  # an empty icon = no icon
            ))

        select = ui.Select(
            placeholder=t('modules.config.main.select_placeholder', locale=self.locale),
            # Discord caps a select at 25 options; the settings entry is the
            # one that must never be pushed out, hence its slot at the top.
            options=options[:25],
            min_values=1,
            max_values=1,
            custom_id=_CID_MODULE_SELECT,
        )
        select.callback = self.on_module_select
        row.add_item(select)
        return row

    def _settings_option(self) -> discord.SelectOption:
        return discord.SelectOption(
            label=t('modules.config.settings.title', locale=self.locale),
            value=SETTINGS_OPTION,
            description=t('modules.config.settings.short_description',
                          locale=self.locale)[:100],
            emoji=discord.PartialEmoji.from_str(SETTINGS),
        )

    def _group_option(self, group: str) -> discord.SelectOption:
        return discord.SelectOption(
            label=t(f'modules.config.groups.{group}.title', locale=self.locale)[:100],
            value=f"{GROUP_OPTION_PREFIX}{group}",
            description=t(f'modules.config.groups.{group}.short_description',
                          locale=self.locale)[:100],
            emoji=GROUP_EMOJIS.get(group) or None,
        )

    def _links_row(self) -> ui.ActionRow:
        """AI setup, dashboard, support and documentation — outside the container."""
        row = ui.ActionRow()
        if getattr(self.bot, "app_id", None):
            # A mini-bot has no dashboard (docs/features/MINIBOTS.md): its way
            # to "more options" is Moddy itself.
            from config import MODDY_INVITE_URL
            row.add_item(ui.Button(
                label=t('minibots.links.get_moddy', locale=self.locale),
                style=discord.ButtonStyle.link, url=MODDY_INVITE_URL,
            ))
            row.add_item(ui.Button(
                label=t('modules.config.main.links.support', locale=self.locale),
                style=discord.ButtonStyle.link, url=SUPPORT_URL,
            ))
            row.add_item(ui.Button(
                label=t('modules.config.main.links.docs', locale=self.locale),
                style=discord.ButtonStyle.link, url=DOCS_URL,
            ))
            return row
        row.add_item(ui.Button(
            label=t('modules.config.main.links.ai_configure', locale=self.locale),
            style=discord.ButtonStyle.link,
            url=f"{DASHBOARD_URL}/servers/{self.guild_id}/brocoli",
        ))
        row.add_item(ui.Button(
            label=t('modules.config.main.links.dashboard', locale=self.locale),
            style=discord.ButtonStyle.link,
            url=f"{DASHBOARD_URL}/servers/{self.guild_id}/",
        ))
        row.add_item(ui.Button(
            label=t('modules.config.main.links.support', locale=self.locale),
            style=discord.ButtonStyle.link, url=SUPPORT_URL,
        ))
        row.add_item(ui.Button(
            label=t('modules.config.main.links.docs', locale=self.locale),
            style=discord.ButtonStyle.link, url=DOCS_URL,
        ))
        return row

    # ----------------------------------------------------------------- #
    # Callbacks
    # ----------------------------------------------------------------- #

    async def on_module_select(self, interaction: discord.Interaction):
        """Callback quand un module (ou les paramètres du serveur) est choisi."""
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)

        bot = interaction.client
        guild_id = interaction.guild_id
        user_id = interaction.user.id
        locale = i18n.get_user_locale(interaction)

        module_id = interaction.data['values'][0]

        if module_id == SETTINGS_OPTION:
            from modules.configs.server_settings_config import ServerSettingsConfigView

            view = await ServerSettingsConfigView.create(bot, guild_id, user_id, locale)
            await show(interaction, view)
            return

        if module_id.startswith(GROUP_OPTION_PREFIX):
            group = module_id.removeprefix(GROUP_OPTION_PREFIX)
            await show(interaction, await ConfigGroupView.create(bot, guild_id, locale, group))
            return

        await open_module_config(interaction, module_id)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Vérifie les permissions pour chaque interaction"""
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())


class ConfigGroupSelect(
    ui.DynamicItem[ui.Select],
    template=r"moddy:config:group:(?P<group>[a-z0-9_]{1,40}):select",
):
    """Pick a module of the group. Auth: Manage Server, re-checked on every use."""

    def __init__(self, group: str, options=None, *, locale: str = "en-US"):
        super().__init__(ui.Select(
            placeholder=t('modules.config.main.select_placeholder', locale=locale),
            options=options or [discord.SelectOption(label="-", value="-")],
            min_values=1, max_values=1,
            custom_id=f"moddy:config:group:{group}:select",
        ))
        self.group = group

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select, match):
        return cls(match["group"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        await open_module_config(interaction, interaction.data["values"][0])


class ConfigGroupBackButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:config:group:(?P<group>[a-z0-9_]{1,40}):back",
):
    """Back to the main screen. Auth: Manage Server, re-checked on every click."""

    def __init__(self, group: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t('modules.config.buttons.back', locale=locale),
            emoji=discord.PartialEmoji.from_str(BACK),
            style=discord.ButtonStyle.secondary,
            custom_id=f"moddy:config:group:{group}:back",
        ))
        self.group = group

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match):
        return cls(match["group"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await open_main_config(interaction)


class ConfigGroupView(BaseView):
    """``/config`` -> a group (Utilities): its modules, their state, a dropdown.

    Persistent: yes, through its two dynamic items (the group is in the
    custom_id, the guild comes from the interaction).
    """

    __persistent__ = True

    def __init__(self, group: str = "utilities", locale: str = "en-US",
                 modules: Optional[list] = None, statuses: Optional[dict] = None):
        super().__init__()  # timeout=None
        statuses = statuses or {}
        title = t(f'modules.config.groups.{group}.title', locale=locale)
        icon = GROUP_EMOJIS.get(group)

        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        container.add_item(breadcrumb(locale, title))
        container.add_item(ui.TextDisplay(f"### {icon} {title}" if icon else f"### {title}"))
        container.add_item(ui.TextDisplay(
            t(f'modules.config.groups.{group}.description', locale=locale)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        options, lines = [], []
        for info in modules or []:
            name = t(f"modules.{info['id']}.name", locale=locale)
            description = t(f"modules.{info['id']}.description", locale=locale)
            state = state_label(statuses.get(info['id']), locale)
            head = f"{info['emoji']} **{name}**" if info['emoji'] else f"**{name}**"
            lines.append(quote(f"{head} · {state}\n-# {description}"))
            options.append(discord.SelectOption(
                label=name[:100], value=info['id'], emoji=info['emoji'] or None))
        if options:
            container.add_item(ui.TextDisplay("\n\n".join(lines)))
            container.add_item(ui.ActionRow(
                ConfigGroupSelect(group, options[:25], locale=locale)))
        self.add_item(container)
        self.add_item(ui.ActionRow(ConfigGroupBackButton(group, locale=locale)))

    @classmethod
    async def create(cls, bot, guild_id: int, locale: str, group: str) -> "ConfigGroupView":
        modules = [m for m in bot.module_manager.get_available_modules(guild_id)
                   if m.get('group') == group]
        statuses = await bot.module_manager.get_module_statuses(guild_id)
        return cls(group, locale, modules, statuses)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_dynamic_items(ConfigGroupSelect, ConfigGroupBackButton)


class Config(commands.Cog):
    """
    Cog de configuration des modules de serveur
    """

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="config",
        description="Configure server modules"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        incognito="Make response visible only to you"
    )
    async def config(self, interaction: discord.Interaction, incognito: Optional[bool] = None):
        """
        Commande /config
        Permet de configurer les différents modules du serveur
        """

        # Gestion du mode incognito
        if incognito is None and self.bot.db:
            # Cached + bounded lookup: safe to await before the first response.
            ephemeral = await resolve_default_incognito(self.bot, interaction.user.id)
        else:
            ephemeral = incognito if incognito is not None else True

        # Vérifie que c'est bien dans un serveur
        if not interaction.guild:
            await interaction.response.send_message(
                t('modules.config.errors.guild_only', interaction),
                ephemeral=True
            )
            return

        # Vérifie que le bot est bien membre du serveur
        if not interaction.guild.me:
            await interaction.response.send_message(
                t('modules.config.errors.bot_not_in_guild', interaction),
                ephemeral=True
            )
            return

        # Moddy ne demande jamais Administrateur (CLAUDE.md #12) : chaque
        # module vérifie individuellement ses propres permissions au moment
        # où on le sélectionne (voir ConfigMainView.on_module_select).

        # Vérifie que l'utilisateur a les permissions de gérer le serveur
        user_perms = getattr(interaction.user, "guild_permissions", None)
        if user_perms is None or not user_perms.manage_guild:
            await interaction.response.send_message(
                t('modules.config.errors.no_user_perms', interaction),
                ephemeral=True
            )
            return

        # Acknowledge before the (database-backed) sanction lookup: Discord
        # wants the initial response within 3 s.
        await interaction.response.defer(ephemeral=ephemeral)

        # Sanction globale "limité" : les modules déjà configurés restent
        # modifiables, mais aucun NOUVEAU module ne peut être mis en place.
        limited = await global_sanctions.is_limited(
            self.bot, user_id=interaction.user.id, guild_id=interaction.guild.id
        )

        # Affiche le menu principal de configuration
        statuses = await self.bot.module_manager.get_module_statuses(interaction.guild.id)
        foreign = await self.bot.module_manager.get_foreign_modules(interaction.guild.id)
        main_view = ConfigMainView(
            self.bot,
            interaction.guild.id,
            interaction.user.id,
            str(interaction.locale),
            limited=limited,
            statuses=statuses,
            foreign=foreign,
            migration=await _migration_data(self.bot, interaction.guild.id),
        )

        await interaction.followup.send(view=main_view, ephemeral=ephemeral)


async def setup(bot):
    """Charge le cog"""
    await bot.add_cog(Config(bot))