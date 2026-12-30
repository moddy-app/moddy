"""Persistence contract tests.

Every class in ``utils/persistent_views.py::_collect_persistent_view_classes()``
must be constructible as a bare shell and must satisfy discord.py's definition
of a persistent view. Run with:

    pytest tests/test_persistent_views.py -q
    pytest tests/test_persistent_views.py -k <module> -q
"""

import re

import pytest

from utils.persistent_views import _collect_persistent_view_classes

# Parametrise by class so `-k <name>` filters to one module's views.
VIEW_CLASSES = _collect_persistent_view_classes()
IDS = [c.__name__ for c in VIEW_CLASSES]

CID_RE = re.compile(r"^moddy:[a-z0-9_]+:[a-z0-9_]+:[a-z0-9_]+(:.+)?$")


@pytest.fixture
def shell(request):
    """A default-constructed view — mirrors what register_persistent builds.

    No bot, no guild, no user: exactly the state discord.py falls back to
    after a restart. Constructing this is the single most valuable assertion
    in the suite; most migration bugs are an AttributeError right here.
    """
    return request.param()


@pytest.mark.parametrize("cls", VIEW_CLASSES, ids=IDS)
async def test_shell_constructs(cls):
    """Step 2 + step 3 of the cookbook: optional args, guarded self.bot."""
    cls()  # must not raise


@pytest.mark.parametrize("cls", VIEW_CLASSES, ids=IDS)
async def test_marked_persistent(cls):
    """Step 7: the registry skips anything without __persistent__."""
    assert cls.__persistent__ is True


@pytest.mark.parametrize("cls", VIEW_CLASSES, ids=IDS)
async def test_no_timeout(cls):
    view = cls()
    assert view.timeout is None, (
        f"{cls.__name__} passes a numeric timeout to super().__init__(); "
        "a persistent view must not expire"
    )


@pytest.mark.parametrize("cls", VIEW_CLASSES, ids=IDS)
async def test_is_persistent(cls):
    """The assertion cookbook step 10 is really asking for.

    Marker views (AppealPersistence, ShadowAnnotationPersistence) have zero
    children and are trivially persistent — they register dynamic items in
    register_persistent instead. Both cases must pass.
    """
    view = cls()
    assert view.is_persistent(), (
        f"{cls.__name__} has at least one child without a custom_id"
    )


@pytest.mark.parametrize("cls", VIEW_CLASSES, ids=IDS)
async def test_custom_ids_are_namespaced(cls):
    """Guards against the collisions catalogued in Appendix B.5."""
    view = cls()
    for item in view.walk_children():
        cid = getattr(item, "custom_id", None)
        if cid is None or getattr(item, "url", None):
            continue
        assert CID_RE.match(cid), (
            f"{cls.__name__}: custom_id {cid!r} is not "
            "moddy:<cog>:<view>:<action>[:<param>]"
        )


async def test_no_duplicate_custom_ids_across_registered_views():
    """Two registered views sharing a custom_id: one silently shadows the other.

    This is the test that would have caught the two welcome panels
    shipping identical ids.
    """
    seen: dict[str, str] = {}
    for cls in VIEW_CLASSES:
        for item in cls().walk_children():
            cid = getattr(item, "custom_id", None)
            if cid is None or getattr(item, "url", None):
                continue
            assert cid not in seen, (
                f"custom_id {cid!r} is used by both {seen[cid]} and "
                f"{cls.__name__} — clicks will dispatch to only one of them"
            )
            seen[cid] = cls.__name__


# --------------------------------------------------------------------------- #
# DynamicItem templates
#
# A template that does not match the custom_id the item emits fails SILENTLY:
# the click is never dispatched and the user sees "This interaction failed".
# Add one row per DynamicItem subclass as the migration introduces them.
# --------------------------------------------------------------------------- #

def _dynamic_item_cases():
    from utils.custom_message_views import (
        ReplyAction, ReplyButton, ReplySelect,
    )
    from utils.automod_shadow_views import ShadowAnnotateButton
    from utils.automod_label_views import (
        LabelCategorySelect, LabelTermsButton, LabelVerdictButton,
    )
    from utils.transcription_views import TranscribeButton
    from utils.ai_detector_views import AiDetectorDetailsButton
    from utils.appeal_views import (
        AppealNewButton, AppealClaimButton, AppealInviteButton,
        AppealDecisionButton, AppealAcceptChoiceButton,
    )
    from utils.cases_views import CaseOpenButton
    from cogs.preferences import PreferencesManageButton, TimezoneSelect
    from utils.privacy_views import EraseButton
    from utils.privacy_staff_views import StaffPrivacyButton, StaffPrivacySelect
    from cogs.reminder import ReminderManageButton, ReminderMenuAction
    from cogs.saved_messages import (
        SavedMessagesListButton, SavedMessagesDetailButton, SavedMessagesDetailMenuAction,
    )
    from modules.configs._common import ModuleManageMenuAction
    from modules.configs.adaptive_slowmode_config import SlowmodeListButton
    from modules.configs.logs_config import (
        LogsCategoryButton, LogsCategoryChannels, LogsCategoryEvents,
    )
    from staff.framework.cards import (
        CardActionButton, CardNavButton, CardPickSelect, CardRefreshButton,
    )
    from staff.commands.dev.serverlist import ServerListNavButton
    from staff.commands.manage.staff import (
        StaffPanelRolesSelect, StaffPanelScopeSelect, StaffPanelPermsSelect,
    )
    from utils.modmail_views import ModmailButton, ModmailSelect
    from utils.ticket_views import TicketOpenButton, TicketOpenSelect
    from utils.notification_views import (
        NotifReviewClaimButton, NotifReviewPreviewButton, NotifReviewDecisionButton,
    )
    from utils.bump_views import BumpOptInButton
    from utils.temp_voice_views import TempVoiceDecisionButton
    from cogs.announcement_translation import AnnouncementLanguageButton
    from modules.configs.tickets_panel_config import (
        TicketPanelButton, TicketPanelSelect, TicketPanelChannelSelect, TicketPanelMenuAction,
    )
    from modules.configs.tickets_category_config import (
        TicketCategoryButton, TicketCategoryMenuAction, TicketCategoryDestination,
        TicketPermRoleSelect, TicketPermButton,
    )
    from modules.configs.automod_ai_sanctions_config import (
        TypeActionSelect, TypeActionsSelect, TypeButton,
    )
    from modules.configs.automod_ai_precedents_view import (
        PrecedentsDeleteSelect, PrecedentsNavButton,
    )
    from utils.staff_flex import FlexSendButton
    from staff.commands.team.team_role import FinishWindowButton
    from staff.commands.team.page import StaffPageButton, StaffPageOpenButton
    from modules.configs.levels_config import (
        LevelsConfigButton, LevelsConfigChannels, LevelsConfigRoles, LevelsConfigSelect,
    )
    from modules.configs.economy_config import (
        EconomyConfigButton, EconomyConfigChannels, EconomyConfigRoles, EconomyConfigSelect,
        EconomyItemButton,
    )
    from utils.economy_views import (
        BuyButton, EconomyButton, OrderButton, ShopPageButton, ShopSelect,
    )
    from utils.leaderboard_views import LeaderboardButton
    from utils.backup_views import (
        ApplyButton, BackupButton, BackupPick, NavButton, OptionsButton, RetryButton, StopButton,
        TemplateButton,
    )
    from utils.mass_action_views import (
        DropButton, StartButton, StopButton as MassStopButton,
    )
    from modules.configs.manage_migration_config import (
        ManageMigrationButton, ManageMigrationKeep, ManageMigrationPick,
    )
    from utils.tool_views_registry import dynamic_item_cases as tool_dynamic_item_cases
    _U = "0f7d9c62-3b4e-4a1f-9c2d-5e6f70819a2b"
    _SNOWFLAKE = 123456789012345678
    _SNOWFLAKE2 = 987654321098765432
    return [
        (ShadowAnnotateButton, ("ok", _U)),
        (LabelVerdictButton, ("yes", _U)),
        (LabelCategorySelect, (_U,)),
        (LabelTermsButton, (_U,)),
        (TranscribeButton, (_SNOWFLAKE, _SNOWFLAKE2)),
        (AiDetectorDetailsButton, (_SNOWFLAKE, _SNOWFLAKE2, _SNOWFLAKE)),
        (AppealNewButton, ("s", _U, _U)),
        (AppealClaimButton, (_U,)),
        (AppealInviteButton, (_U,)),
        (AppealDecisionButton, ("accept", _U)),
        (AppealAcceptChoiceButton, ("full", _U)),
        (PreferencesManageButton, ("timezone", _SNOWFLAKE)),
        (EraseButton, (["reminders", "technical"],)),
        (StaffPrivacyButton, ("erase", _SNOWFLAKE, 5)),
        (StaffPrivacySelect, (_SNOWFLAKE,)),
        (TimezoneSelect, (_SNOWFLAKE,)),
        (ReminderManageButton, ("add", _SNOWFLAKE)),
        (ReminderMenuAction, ("delete", _SNOWFLAKE)),
        (ModuleManageMenuAction, ("starboard", "delete")),
        (CaseOpenButton, ("server", "0a1b2c3d", _U)),
        (SavedMessagesListButton, ("view", _SNOWFLAKE, 0)),
        (SavedMessagesDetailButton, ("back", _SNOWFLAKE, 42, 0)),
        (SavedMessagesDetailMenuAction, ("export", _SNOWFLAKE, 42, 0)),
        (SlowmodeListButton, ("edit", _SNOWFLAKE)),
        (LogsCategoryChannels, ("server",)),
        (LogsCategoryEvents, ("server", 1)),
        (LogsCategoryButton, ("next", "server", 1)),
        (CardNavButton, ("user", "moderation", str(_SNOWFLAKE), _SNOWFLAKE2)),
        (CardActionButton, ("sub_view", str(_SNOWFLAKE), _SNOWFLAKE2)),
        (CardRefreshButton, ("server", str(_SNOWFLAKE), _SNOWFLAKE2)),
        (CardPickSelect, (_SNOWFLAKE,)),
        (ServerListNavButton, ("prev", _SNOWFLAKE, 2)),
        (StaffPanelRolesSelect, (_SNOWFLAKE, _SNOWFLAKE2)),
        (StaffPanelScopeSelect, (_SNOWFLAKE, _SNOWFLAKE2)),
        (StaffPanelPermsSelect, (_SNOWFLAKE, _SNOWFLAKE2, "Team_Manager")),
        (FlexSendButton, (_SNOWFLAKE,)),
        (FinishWindowButton, (_SNOWFLAKE, _SNOWFLAKE2)),
        # Tickets — the public panel (whoever clicks opens a ticket)…
        (TicketOpenButton, ("p_ab12cd", "c_ab12cd")),
        (TicketOpenSelect, ("p_ab12cd",)),
        # Modmail — in the member's DM, where only the id says what it is about.
        (ModmailButton, ("open", _SNOWFLAKE, "c_ab12cd")),
        (ModmailSelect, ("category", _SNOWFLAKE)),
        # …and every /config screen below the module root.
        (TicketPanelButton, ("repost", "p_ab12cd")),
        (TicketPanelMenuAction, ("repost", "p_ab12cd")),
        (TicketPanelSelect, ("category", "p_ab12cd")),
        (TicketPanelChannelSelect, ("p_ab12cd",)),
        (TicketCategoryButton, ("perms", "p_ab12cd", "c_ab12cd")),
        (TicketCategoryMenuAction, ("toggle", "p_ab12cd", "c_ab12cd")),
        (TicketCategoryDestination, ("p_ab12cd", "c_ab12cd")),
        (TicketPermRoleSelect, ("p_ab12cd", "c_ab12cd")),
        (TicketPermButton, ("edit", "p_ab12cd", "c_ab12cd", _SNOWFLAKE)),
        # Notifications — the staff review panel, keyed by the report uuid.
        # A member's DM carries no button at all: its origin is one greyed
        # `sent by` line (see notifications/render.py).
        (NotifReviewClaimButton, (_U,)),
        (NotifReviewPreviewButton, (_U,)),
        (NotifReviewDecisionButton, ("accept", _U)),
        # Bump reminder — the "ping me next time" button on a thank-you card,
        # scoped to the person who ran the bump.
        (BumpOptInButton, ("disboard", _SNOWFLAKE)),
        # Temporary voice — the waiting room's decision buttons, keyed by the
        # waiting member's id.
        (TempVoiceDecisionButton, ("accept", _SNOWFLAKE)),
        # Announcement translation — one flag button per language under a
        # support-server announcement, keyed by that announcement's id.
        (AnnouncementLanguageButton, ("fr", _SNOWFLAKE)),
        # Automod AI /config — one infraction type, and the precedents browser.
        (TypeButton, ("toggle", "insulte")),
        (TypeActionSelect, ("profil_pseudo",)),
        (TypeActionsSelect, ("insulte",)),
        (PrecedentsNavButton, ("next", 2)),
        (PrecedentsDeleteSelect, (2,)),
        # Utility tools + music links / translate button: each theme lists
        # its own cases (utils/tool_views_registry.py).
        *tool_dynamic_item_cases(),
        (LevelsConfigButton, ("announce_card",)),
        (LevelsConfigSelect, ("mode",)),
        (LevelsConfigChannels, ("announce",)),
        (LevelsConfigRoles, ()),
        (EconomyConfigButton, ("card_color",)),
        (EconomyItemButton, ("edit", "a1b2c3d4")),
        (EconomyConfigSelect, ("add",)),
        (EconomyConfigChannels, ("orders",)),
        (EconomyConfigRoles, ()),
        (EconomyButton, ("daily",)),
        (ShopSelect, ()),
        (ShopPageButton, ("next", _SNOWFLAKE, 2)),
        (BuyButton, ("a1b2c3d4", 500)),
        (OrderButton, ("refund", 42)),
        (StartButton, ("add_role", "0123456789ab")),
        (DropButton, ("0123456789ab",)),
        (MassStopButton, (12,)),
        (LeaderboardButton, ("next", "levels", _SNOWFLAKE, 2)),
        (NavButton, ("home",)),
        (StaffPageButton, (_SNOWFLAKE, _SNOWFLAKE)),
        (StaffPageOpenButton, (_SNOWFLAKE,)),
        (BackupButton, ("use", f"b.{_U}")),
        (OptionsButton, (f"b.{_U}", 127, 3, True)),
        (RetryButton, (f"b.{_U}", 127, True)),
        (StopButton, (_U,)),
        (ApplyButton, (f"b.{_U}", 127, True, "0123456789abcdef")),
        (BackupPick, ()),
        (TemplateButton, ("sync",)),
        (ReplyButton, (1, 2)),
        (ReplyAction, (1, 2, 3)),
        (ReplySelect, ("1.0.1.0.0",)),
        (ManageMigrationButton, ("open",)),
        (ManageMigrationPick, ()),
        (ManageMigrationKeep, ("manage", "welcome")),
    ]


@pytest.mark.parametrize(
    "cls,args", _dynamic_item_cases(),
    ids=lambda v: getattr(v, "__name__", ""),
)
async def test_dynamic_item_template_matches_emitted_id(cls, args):
    item = cls(*args)
    cid = item.item.custom_id
    assert cls.__discord_ui_compiled_template__.fullmatch(cid), (
        f"{cls.__name__}: template does not match its own custom_id {cid!r}"
    )
    assert len(cid) <= 100, f"{cls.__name__}: custom_id exceeds 100 chars"


async def test_dynamic_item_templates_do_not_overlap():
    """Two DynamicItem classes must never share (or cross-match) a template.

    discord.py stores dynamic items in a dict keyed by the *compiled* pattern
    and dispatches to the first template that matches. ``re.compile`` caches,
    so two classes declared with the same pattern string end up as a single
    registry entry: the last one registered silently shadows the others and
    every click on a shadowed control dies with "This interaction failed".
    That is what the four /team members panel controls used to do.
    """
    cases = _dynamic_item_cases()
    for cls, args in cases:
        cid = cls(*args).item.custom_id
        matching = [
            other.__name__ for other, _ in cases
            if other.__discord_ui_compiled_template__.fullmatch(cid)
        ]
        assert matching == [cls.__name__], (
            f"custom_id {cid!r} emitted by {cls.__name__} also matches "
            f"{[m for m in matching if m != cls.__name__]} — clicks dispatch "
            "to only one of them"
        )
