"""
Persistent view registry for Moddy.

This module is the single place where every ``BaseView`` subclass that must
survive a bot restart is registered. It is called once in
``bot.setup_hook`` after all cogs have been loaded.

See ``docs/guides/PERSISTENT_VIEWS.md`` for the full pattern, custom_id convention,
and a cookbook for adding a new persistent view.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, List, Type

if TYPE_CHECKING:
    from cogs.error_handler import BaseView
    from bot import ModdyBot

logger = logging.getLogger('moddy.persistent_views')


def _collect_persistent_view_classes() -> List[Type["BaseView"]]:
    """
    Explicit registry of persistent view classes.

    New persistent views are added here by hand (no auto-discovery) so the
    full list of what survives a restart is always visible in one place and
    trivially auditable in a PR diff.
    """
    # Imported lazily so this module can be imported before cogs are loaded.
    from actions.adapters.text.views import OpenCommandView
    from utils.sanction_edit_views import SanctionEditPersistence
    from cogs.moddy import ModdyMainView, AttributionView, WeSupportView
    from utils.help_views import HelpListView
    from utils.tool_views_registry import (
        persistent_view_classes as tool_persistent_view_classes,
    )
    from cogs.preferences import PreferencesView
    from utils.privacy_views import (
        EraseChoiceView, EraseConfirmView, PrivacyView, ReceiptView,
    )
    from utils.privacy_staff_views import StaffPrivacyView
    from cogs.reminder import RemindersManageView
    from cogs.saved_messages import SavedMessagesLibraryView
    from modules.configs.social_notifications_config import (
        SocialNotificationsConfigView, AddSubscriptionView, ManageSubscriptionView,
    )
    from modules.configs.interserver_config import InterServerConfigView
    from modules.configs.auto_role_config import AutoRoleConfigView
    from modules.configs.auto_restore_roles_config import AutoRestoreRolesConfigView
    from modules.configs.starboard_config import StarboardConfigView
    from modules.starboard import StarboardCardPersistence
    from modules.configs.welcome_config import WelcomeConfigView
    from modules.configs.bump_reminder_config import (
        BumpReminderConfigView, ManageBumpReminderView,
    )
    from utils.bump_views import BumpReminderPersistence
    from cogs.config import ConfigGroupView, ConfigMainView
    from modules.configs._common import ModuleStatePersistence
    from modules.configs._test_send import TestSendPersistence
    from modules.configs.server_settings_config import ServerSettingsConfigView
    from modules.configs.adaptive_slowmode_config import AdaptiveSlowmodeConfigView
    from modules.configs.automod_ai_config import (
        AutomodAIConfigView, AutomodWizardChannelView,
        AutomodWizardLevelView, AutomodWizardModeView, AutomodConfigPersistence,
    )
    from modules.configs.automod_ai_sanctions_config import AutomodSanctionsView
    from modules.configs.automod_ai_advanced_config import (
        AutomodMonitoringView, AutomodExemptionsView, AutomodAdvancedView,
    )
    from staff.framework.cards import StaffCardPersistence
    from staff.commands.dev.serverlist import ServerListView
    from staff.commands.manage.staff import StaffManagerPanel
    from staff.commands.team.page import StaffPageCard
    from staff.commands.manage.badge import BadgePanel
    from utils.team_access_views import TeamAccessPickerView, TeamAccessRequestView
    from utils.staff_config_views import StaffConfigLauncherView
    from utils.staff_flex import UserFlexPersistence
    from staff.commands.team.team_role import TeamRoleWindowPersistence
    from utils.cases_views import CasesBrowserView
    from utils.appeal_views import AppealPersistence
    from utils.global_sanction_views import GlobalSanctionPersistence
    from utils.automod_shadow_views import ShadowAnnotationPersistence
    from utils.automod_approval_views import AutomodApprovalPersistence
    from utils.automod_label_views import LabelPersistence
    from utils.transcription_views import TranscriptionPersistence
    from utils.brocoli_dm_views import BrocoliDMPersistence
    from utils.brocoli_views import BrocoliDecisionPersistence
    from utils.manage_onboarding_views import ManageOnboardingPersistence
    from modules.configs.voice_transcription_config import VoiceTranscriptionConfigView
    from modules.configs.ai_detector_config import AiDetectorConfigView
    from utils.ai_detector_views import AiDetectorPersistence
    from modules.configs.bot_customization_config import BotCustomizationConfigView
    from modules.configs.altguard_config import AltGuardConfigView
    from modules.configs.logs_config import (
        LogsConfigView, LogsOptionsView, LogsPersistence,
    )
    from utils.altguard_views import AltGuardPanelView
    from modules.configs.member_applications_config import MemberApplicationsConfigView
    from utils.member_application_views import MemberApplicationsPersistence
    from modules.configs.sanction_appeals_config import SanctionAppealsConfigView
    from utils.sanction_appeal_views import SanctionAppealPersistence
    from modules.configs.recruitment_config import RecruitmentConfigPersistence
    from modules.configs.staff_config import StaffConfigPersistence
    from utils.staff_views import StaffPersistence
    from utils.recruitment_views import RecruitmentPersistence
    from modules.configs.tickets_config import (
        TicketsConfigView, TicketsSettingsView,
    )
    from modules.configs.tickets_category_config import TicketsConfigPersistence
    from utils.ticket_views import (
        TicketControlView, TicketClosedView, TicketCloseRequestView,
        TicketClosureSuggestionView, TicketOwnerLeftView,
        TicketEscalationView, TicketEscalateConfirmView, TicketsPersistence,
    )
    from modules.configs.temp_voice_config import (
        TempVoiceConfigView, TempVoiceAdvancedConfigView,
    )
    from utils.temp_voice_views import (
        TempVoicePanelView, TempVoicePickView, TempVoiceAccessView,
        TempVoiceSettingsView, TempVoiceDeleteView, TempVoicePersistence,
    )
    from utils.modmail_views import ModmailPersistence
    from utils.notification_views import NotificationsPersistence
    from utils.support_request_views import SupportPersistence
    from utils.bump_prospect_views import BumpProspectPersistence
    from cogs.announcement_translation import AnnouncementTranslationView
    from cogs.announcement_verification import AnnouncementVerificationView
    from utils.minibot_transfer import MinibotTransferPersistence
    from modules.configs.levels_config import LevelsConfigView
    from modules.configs.economy_config import EconomyConfigView
    from utils.economy_views import OrderView, ShopView
    from utils.backup_views import BackupCardView
    from utils.leaderboard_views import LeaderboardView
    from utils.surveillance_views import SetupView
    from modules.configs.surveillance_config import SurveillanceConfigView
    from utils.mass_action_views import MassActionView
    from utils.custom_message_views import CustomMessagePersistence
    from modules.configs.manage_migration_config import ManageMigrationView

    return [
        # /config -> Transfer from Manage (Manage Server, dynamic items)
        ManageMigrationView,
        # Group 1 — /moddy (public informational, no user auth)
        ModdyMainView,
        AttributionView,
        WeSupportView,
        # Group 2 — /config module panels (guild permission auth)
        SocialNotificationsConfigView,
        AddSubscriptionView,
        ManageSubscriptionView,
        # Group 3 — /cases & /mycases (per-mode auth)
        CasesBrowserView,
        # Group 4 — automod sanction appeals (dynamic items)
        AppealPersistence,
        # Group 4bis — global sanction staff actions (dynamic items)
        GlobalSanctionPersistence,
        # Group 5 — automod shadow-mode annotation buttons (dynamic items)
        ShadowAnnotationPersistence,
        AutomodApprovalPersistence,
        # Group 5bis — automod Moddy team labeling queue (dynamic items)
        LabelPersistence,
        # Group 6 — /preferences (owner-only dynamic items)
        PreferencesView,
        # /privacy — self-service: every click acts on interaction.user.
        PrivacyView, EraseChoiceView, EraseConfirmView, StaffPrivacyView, ReceiptView,
        # Group 7 — /reminders manage (owner-only dynamic items)
        RemindersManageView,
        # Group 8 — /library (owner-only dynamic items)
        SavedMessagesLibraryView,
        # Group 9 — /config small guild panels (guild permission auth)
        InterServerConfigView,
        AutoRoleConfigView,
        AutoRestoreRolesConfigView,
        StarboardConfigView,
        # Group 9b — starboard card reactors button (dynamic items; the
        # card message itself carries a real discord.Embed, see
        # modules/starboard.py's CLAUDE.md exception note)
        StarboardCardPersistence,
        # Group 10 — /config welcome panel, channel and DM messages (dynamic
        # items: the kind and the entry id are in every custom_id).
        WelcomeConfigView,
        # Group 10b — /config bump reminder panel (guild permission auth), plus
        # the marker registering the thank-you card's opt-in button. That button
        # is a DynamicItem carrying the bumper's user id, re-checked on every
        # click, so a card left in a channel for a month stays exactly as safe
        # as a fresh one.
        BumpReminderConfigView,
        ManageBumpReminderView,
        BumpReminderPersistence,
        # Group 10c — /config levels and economy screens (guild permission
        # auth), the shop, the balance card and the order cards (checked by
        # their actions), the pages of /leaderboard: dynamic items on all.
        LevelsConfigView,
        BackupCardView,
        EconomyConfigView,
        ShopView,
        OrderView,
        LeaderboardView,
        MassActionView,
        # /surveillance: setup card (dynamic items) and /config panel
        SetupView,
        SurveillanceConfigView,
        CustomMessagePersistence,
        # Group 11 — /config router (guild permission auth) and the
        # server-wide settings screen it opens (language of the server —
        # see utils/guild_language.py)
        ConfigMainView,
        ConfigGroupView,
        ServerSettingsConfigView,
        # Group 11b — play/pause button shared by every module's /config
        # home screen (dynamic item carrying module id + target state)
        ModuleStatePersistence,
        TestSendPersistence,
        # Group 12 — /config adaptive slowmode panel (guild permission +
        # channel-scoped dynamic items; AdaptiveSlowmodeChannelConfigView
        # is deliberately excluded, see docs/guides/PERSISTENT_VIEWS.md Step 11)
        AdaptiveSlowmodeConfigView,
        # Group 12b — /config voice transcription panel (guild permission auth)
        VoiceTranscriptionConfigView,
        # Group 12c — the "Transcribe" button posted under voice messages
        # (dynamic item, public: anyone who sees the voice message may click)
        TranscriptionPersistence,
        BrocoliDecisionPersistence,
        BrocoliDMPersistence,
        # Quick setup, recaps and proposals after a move from Manage (dynamic
        # items carrying the server id; Manage Server re-checked on each click).
        ManageOnboardingPersistence,
        # Group 12c bis — /config AI detector panel (guild permission auth)
        # and the "More information" button under each verdict card
        # (dynamic item keyed by channel/message/attachment; public, the
        # details are shown ephemerally to whoever clicks).
        AiDetectorConfigView,
        AiDetectorPersistence,
        # Group 12d — /config bot customization panel (guild permission auth;
        # its two modals are excluded like every other modal)
        BotCustomizationConfigView,
        # Group 12e — /config AltGuard panel (guild permission auth) and the
        # verification panel posted in the guild's verification channel
        # (public: whoever clicks is the member being verified; its consent
        # modal is excluded like every other modal)
        AltGuardConfigView,
        AltGuardPanelView,
        # Group 12e bis — /config member applications panel (guild permission
        # auth) and the Approve/Reject buttons of the review cards (dynamic
        # items keyed by the join request id; who may decide is re-derived
        # from Kick Members / the module's reviewer roles on every click; the
        # reject modal is excluded like every other modal).
        MemberApplicationsConfigView,
        MemberApplicationsPersistence,
        # Group 12e ter — /config sanction appeals panel (guild permission
        # auth) and the appeal's dynamic items: the member's buttons only act on
        # their own appeal, the staff's re-check Ban Members or the reviewer
        # roles on every click. The modals are excluded like every modal.
        SanctionAppealsConfigView,
        SanctionAppealPersistence,
        RecruitmentConfigPersistence,
        RecruitmentPersistence,
        StaffPersistence,
        StaffConfigPersistence,
        # Group 12f — /config server logs: the root and options panels
        # (guild permission auth) plus the category panel's dynamic items,
        # which carry the category and page in their custom_id.
        # LogsCategoryView itself is deliberately not registered — see its
        # docstring and docs/guides/PERSISTENT_VIEWS.md "Deliberate exclusions".
        LogsConfigView,
        LogsOptionsView,
        LogsPersistence,
        # Group 12g — Tickets. The /config root panel is a normal registered
        # view (guild permission auth); the panel/category/permission screens
        # are built from dynamic items carrying the entity ids, registered by
        # TicketsConfigPersistence — see docs/guides/PERSISTENT_VIEWS.md "Deliberate
        # exclusions". The ticket-channel views need no id at all: the channel
        # a click comes from IS the ticket.
        TicketsConfigView,
        TicketsSettingsView,
        TicketsConfigPersistence,
        TicketControlView,
        TicketClosedView,
        TicketCloseRequestView,
        TicketClosureSuggestionView,
        TicketOwnerLeftView,
        TicketEscalationView,
        TicketEscalateConfirmView,
        # Group 12h — the public ticket panel's open buttons / dropdown
        # (dynamic items; public: whoever clicks is the member opening).
        TicketsPersistence,
        # Group 12h bis — temporary voice channels. Everything is resolved from
        # the channel a click comes from (the channel's own chat), so the panel,
        # the pickers, the access list, the settings and the delete
        # confirmation need no id; the waiting room's decision buttons carry
        # the waiting member's id (dynamic item, TempVoicePersistence).
        TempVoiceConfigView,
        TempVoiceAdvancedConfigView,
        TempVoicePanelView,
        TempVoicePickView,
        TempVoiceAccessView,
        TempVoiceSettingsView,
        TempVoiceDeleteView,
        TempVoicePersistence,
        # Group 12h ter — modmail: the DM pickers, the DM card's Close button and
        # the server message's button (dynamic items; a DM has one user, and the
        # ticket's owner is checked on every click).
        ModmailPersistence,
        # Group 12i — the attribution + report buttons carried by every
        # notification Moddy sends, and the staff review panel they feed
        # (dynamic items keyed by the notification / report uuid).
        NotificationsPersistence,
        # Group 12j — support requests: the staff card's Claim/Reply/Resolve,
        # the reporter's Reply button on the DM, and the "Configure it for me"
        # entry point Moddy puts under its own announcements (dynamic items
        # keyed by the request uuid; the entry point carries no owner — the
        # clicker IS the requester).
        SupportPersistence,
        # Group 12j bis — bump prospect cards in the team channel: Invite,
        # Claim/Unclaim, Close, Reopen (dynamic items keyed by the prospect
        # server's id; every click re-checks the bump_prospect staff node).
        BumpProspectPersistence,
        # Group 12l — support-server announcement translations: one flag button
        # per language under an announcement (dynamic items keyed by the
        # announcement's message id; public — clicking only shows the stored
        # translation of a message the reader can already see).
        AnnouncementTranslationView,
        # Group 12m — support-server announcement authentication: the
        # Authenticate button (Manager/Dev re-checked on every click) and the
        # Translate button under each relayed copy (public), both dynamic items
        # keyed by the announcement's message id.
        AnnouncementVerificationView,
        # Group 12n — mini-bots: "Transfer to Moddy" (dynamic item keyed by
        # guild + app; Manage Server in THAT guild re-checked on every click,
        # from /config or from the installer's DM) and the Back button of the
        # external-module screen (Manage Server, guild from the interaction).
        MinibotTransferPersistence,
        # Group 13 — /config automod panel (guild permission auth). Every
        # screen has static custom_ids and is a registered shell; the
        # infraction type screen and the precedents browser are dynamic items
        # registered by AutomodConfigPersistence (their wrappers are not).
        AutomodAIConfigView,
        AutomodWizardChannelView,
        AutomodWizardLevelView,
        AutomodWizardModeView,
        AutomodSanctionsView,
        AutomodMonitoringView,
        AutomodExemptionsView,
        AutomodAdvancedView,
        AutomodConfigPersistence,
        # Group 14 — staff read-only views (owner-scoped dynamic items;
        # EmojiPreviewView is deliberately excluded — "Non-persistent...
        # Temporary by design" per its own docstring)
        StaffCardPersistence,
        ServerListView,
        # Group 15 — /team members panel (owner-scoped dynamic items).
        # HIGH PRIVILEGE — grants/revokes staff roles. See
        # docs/guides/PERSISTENT_VIEWS.md Step 15: requires human review before merge.
        StaffManagerPanel, StaffPageCard, BadgePanel,
        # Group 16 — t.access: the staffer's permission picker
        # (requester-scoped dynamic items) and the request card an
        # administrator answers (dynamic items carrying the requested
        # bitfield; auth is re-derived from interaction.user's Administrator
        # permission on every click). HIGH PRIVILEGE — accepting edits the
        # Moddy Team role's permissions.
        TeamAccessPickerView,
        TeamAccessRequestView,
        # Group 16b — `t.config`: the launcher card's button opening the
        # server's /config panel privately (auth re-derived on every click:
        # the clicker must be allowed to run t.config).
        StaffConfigLauncherView,
        # Group 16c — the Flex button /user adds when a staffer looks
        # themselves up in a DM (dynamic item keyed by the staffer's id;
        # staff roles re-read on every click).
        UserFlexPersistence,
        # Group 16d — `t.role`: the Finish button of the linking window card
        # (dynamic item keyed by guild + staffer; only that staffer may close).
        TeamRoleWindowPersistence,
        # Group 16e — text commands: the "Open" button of a typed command that
        # needs a form or a private answer (dynamic item carrying the author
        # and the message; the line, the permissions and the module are read
        # again on every click) and the /help category menu (dynamic item
        # carrying its owner, 0 on a private answer).
        OpenCommandView,
        HelpListView,
        # "Edit case" under a sanction typed without one (dynamic item carrying
        # the sanction, the member, the case and the DM; rights read per click).
        SanctionEditPersistence,
        # Group 17 — utility tools (/define, /regex, /password, /status,
        # /image…) and the music links / translate button modules. Each theme
        # lists its own classes in its views module; see
        # utils/tool_views_registry.py and docs/features/TOOLS.md.
        *tool_persistent_view_classes(),
    ]


def _discover_loaded_persistent_classes() -> list:
    """Every already-imported class that declares ``__persistent__ = True`` and
    knows how to register itself (fallback when the explicit registry is broken)."""
    import sys

    found, seen = [], set()
    for module in list(sys.modules.values()):
        name = getattr(module, "__name__", "") or ""
        if not name.startswith(("cogs.", "modules.", "utils.", "staff.", "services.")):
            continue
        try:
            members = list(vars(module).values())
        except Exception:
            continue
        for obj in members:
            try:
                if (isinstance(obj, type) and obj.__dict__.get("__persistent__") is True
                        and "register_persistent" in dir(obj) and obj not in seen):
                    seen.add(obj)
                    found.append(obj)
            except Exception:
                continue
    return found


def register_all_persistent_views(bot: "ModdyBot") -> None:
    """
    Instantiate and register every persistent view class.

    Each class is expected to:
    - Have ``__persistent__ = True``
    - Implement ``register_persistent(bot)`` which calls
      ``bot.add_view(cls())`` and/or ``bot.add_dynamic_items(...)``.

    Failures are logged but do not abort bot startup — a broken persistent
    view should never take the entire bot down.
    """
    try:
        classes = _collect_persistent_view_classes()
    except Exception as e:
        # One module of the explicit registry failing to import (a cog with a
        # syntax error, a missing dependency) used to leave EVERY persistent
        # button dead after the restart. Fall back to whatever persistent
        # classes did import, so the broken piece only costs its own views.
        logger.error(
            f"Persistent view registry could not be built ({type(e).__name__}: {e}); "
            f"falling back to the already-imported persistent classes",
            exc_info=True,
        )
        classes = _discover_loaded_persistent_classes()
    logger.info(f"Registering {len(classes)} persistent view classes...")

    registered = 0
    for cls in classes:
        if not getattr(cls, '__persistent__', False):
            logger.warning(
                f"{cls.__name__} is in the persistent view registry but its "
                f"__persistent__ attribute is False — skipping."
            )
            continue
        try:
            cls.register_persistent(bot)
            registered += 1
            logger.debug(f"Registered persistent view: {cls.__name__}")
        except Exception as e:
            logger.error(
                f"Failed to register persistent view {cls.__name__}: {e}",
                exc_info=True,
            )

    logger.info(f"Persistent views registered ({registered}/{len(classes)})")
