"""Tickets module — configuration schema, permission model and rendering.

Everything here is pure Python: no gateway, no database. The Discord objects
the permission code touches (guild, member, role) are replaced by the small
stubs at the top of the file, which is exactly the surface the production code
uses.

    pytest tests/test_tickets.py -q
"""

import re
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from moddy.ui import OverflowMenu
from modules.tickets import (
    DEFAULT_ROLE_PERMISSIONS,
    DEFAULT_SETTINGS,
    DEFAULT_MAX_OPEN_PER_USER,
    FREE_MAX_CATEGORIES,
    FREE_MAX_PANELS,
    MAX_BUTTONS_PER_PANEL,
    MAX_SELECT_OPTIONS,
    PERM_ADMIN,
    PLACEHOLDERS,
    PERM_CLOSE,
    PERM_VIEW,
    PERM_CLAIM,
    PERM_UNCLAIM_OTHERS,
    PREMIUM_MAX_CATEGORIES,
    PREMIUM_MAX_PANELS,
    STATUS_DOT_CLAIMED,
    STATUS_DOT_CLOSED,
    STATUS_DOT_ESCALATED,
    STATUS_DOT_UNCLAIMED,
    STYLE_BUTTONS,
    STYLE_SELECT,
    TICKET_BUTTONS,
    TICKET_PERMISSIONS,
    apply_status_prefix,
    can_open,
    find_category,
    find_panel,
    get_limits,
    locate_category,
    max_categories_for_style,
    member_permissions,
    normalize_category,
    normalize_config,
    normalize_permissions,
    parse_emoji,
    render_channel_name,
    render_text,
    role_permissions,
    split_message_blocks,
    staff_role_ids,
    strip_status_prefix,
    ticket_status_dot,
)


# --------------------------------------------------------------------------- #
# Stubs
# --------------------------------------------------------------------------- #
class FakeRole:
    def __init__(self, role_id: int, name: str = "role"):
        self.id = role_id
        self.name = name
        self.mention = f"<@&{role_id}>"


LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


class FakeMember:
    def __init__(self, user_id: int, roles=(), administrator: bool = False,
                 name: str = "member", display_name: str = None):
        self.id = user_id
        self.roles = list(roles)
        self.name = name
        self.display_name = display_name or name
        self.mention = f"<@{user_id}>"
        self.guild_permissions = SimpleNamespace(administrator=administrator)


def make_category(**overrides):
    base = {
        'name': "Support",
        'discord_category_id': 100,
        'permissions': {},
        'allowed_role_ids': [],
        'denied_role_ids': [],
    }
    base.update(overrides)
    return normalize_category(base)


# =========================================================================== #
# Normalisation
# =========================================================================== #
class TestNormalisation:
    def test_empty_config_is_a_panel_list(self):
        for raw in (None, {}, "nonsense"):
            config = normalize_config(raw)
            assert config['panels'] == []
            assert config['settings'] == DEFAULT_SETTINGS

    def test_panel_without_a_name_is_dropped(self):
        config = normalize_config({'panels': [{'id': 'p_a'}, {'name': "Kept"}]})
        assert [p['name'] for p in config['panels']] == ["Kept"]

    def test_ids_are_generated_when_missing(self):
        config = normalize_config({'panels': [
            {'name': "P", 'categories': [{'name': "C"}]},
        ]})
        panel = config['panels'][0]
        assert panel['id'].startswith('p_')
        assert panel['categories'][0]['id'].startswith('c_')

    def test_duplicate_ids_are_dropped(self):
        config = normalize_config({'panels': [
            {'id': 'p_a', 'name': "First"},
            {'id': 'p_a', 'name': "Shadow"},
        ]})
        assert [p['name'] for p in config['panels']] == ["First"]

    def test_snowflakes_survive_a_json_round_trip_as_strings(self):
        """The dashboard writes ids as strings; JSON has no 64-bit int."""
        category = make_category(discord_category_id="123456789012345678",
                                 allowed_role_ids=["1", 2, "1"])
        assert category['discord_category_id'] == 123456789012345678
        assert category['allowed_role_ids'] == [1, 2]

    def test_unknown_style_falls_back_to_buttons(self):
        config = normalize_config({'panels': [{'name': "P", 'style': "carousel"}]})
        assert config['panels'][0]['style'] == STYLE_BUTTONS

    def test_a_category_carries_no_language(self):
        """A ticket speaks the server language — see utils/guild_language.py."""
        assert 'locale' not in make_category(locale="klingon")

    def test_max_open_per_user_is_clamped(self):
        assert make_category(max_open_per_user=0)['max_open_per_user'] == \
            DEFAULT_MAX_OPEN_PER_USER
        assert make_category(max_open_per_user=999)['max_open_per_user'] == 10

    def test_unknown_permissions_are_dropped(self):
        permissions = normalize_permissions({
            "42": ["view", "delete_the_server", "close"],
            "not-a-role": ["view"],
            "43": [],
        })
        assert permissions == {"42": ["view", "close"]}

    def test_accent_colour_is_clamped_to_rgb(self):
        config = normalize_config({'panels': [
            {'name': "P", 'accent_color': 0xFFFFFFFF},
        ]})
        assert config['panels'][0]['accent_color'] == 0xFFFFFF


# =========================================================================== #
# Lookups
# =========================================================================== #
class TestLookups:
    def setup_method(self):
        self.config = normalize_config({'panels': [
            {'id': 'p_a', 'name': "A", 'categories': [
                {'id': 'c_1', 'name': "One"}, {'id': 'c_2', 'name': "Two"},
            ]},
        ]})

    def test_find_panel_and_category(self):
        panel = find_panel(self.config, 'p_a')
        assert panel['name'] == "A"
        assert find_category(panel, 'c_2')['name'] == "Two"

    def test_missing_entries_are_none_not_an_error(self):
        assert find_panel(self.config, 'p_nope') is None
        assert find_category(None, 'c_1') is None
        assert locate_category(self.config, 'p_nope', 'c_1') == (None, None)


# =========================================================================== #
# Limits
# =========================================================================== #
class TestLimits:
    class _Bot:
        def __init__(self, premium):
            self._premium = premium

    @pytest.fixture
    def patched(self, monkeypatch):
        def install(premium=False, raises=False):
            async def fake(bot, guild_id):
                if raises:
                    raise RuntimeError("redis is down")
                return premium
            monkeypatch.setattr("utils.subscription.is_guild_premium", fake)
        return install

    async def test_free_limits(self, patched):
        patched(premium=False)
        limits = await get_limits(self._Bot(False), 1)
        assert limits == {'premium': False,
                          'max_panels': FREE_MAX_PANELS,
                          'max_categories': FREE_MAX_CATEGORIES}

    async def test_premium_limits(self, patched):
        patched(premium=True)
        limits = await get_limits(self._Bot(True), 1)
        assert limits == {'premium': True,
                          'max_panels': PREMIUM_MAX_PANELS,
                          'max_categories': PREMIUM_MAX_CATEGORIES}

    async def test_a_lookup_failure_never_grants_the_premium_quota(self, patched):
        patched(raises=True)
        limits = await get_limits(self._Bot(False), 1)
        assert limits['premium'] is False
        assert limits['max_panels'] == FREE_MAX_PANELS

    def test_the_rendering_caps_the_plan(self):
        # Premium allows 15 categories, but a dropdown could take 25 and a
        # button panel only 15 — the plan is what binds here.
        assert max_categories_for_style(STYLE_SELECT, PREMIUM_MAX_CATEGORIES) == \
            PREMIUM_MAX_CATEGORIES
        assert max_categories_for_style(STYLE_BUTTONS, PREMIUM_MAX_CATEGORIES) == \
            PREMIUM_MAX_CATEGORIES
        # …and a hypothetical plan above the rendering limit is capped by it.
        assert max_categories_for_style(STYLE_BUTTONS, 99) == MAX_BUTTONS_PER_PANEL
        assert max_categories_for_style(STYLE_SELECT, 99) == MAX_SELECT_OPTIONS


# =========================================================================== #
# Who may open a ticket
# =========================================================================== #
class TestCanOpen:
    def test_empty_allow_list_means_everyone(self):
        assert can_open(FakeMember(1), make_category()) is True

    def test_allow_list_restricts(self):
        category = make_category(allowed_role_ids=[10])
        assert can_open(FakeMember(1), category) is False
        assert can_open(FakeMember(1, [FakeRole(10)]), category) is True

    def test_deny_list_wins_over_allow_list(self):
        category = make_category(allowed_role_ids=[10], denied_role_ids=[11])
        member = FakeMember(1, [FakeRole(10), FakeRole(11)])
        assert can_open(member, category) is False

    def test_deny_list_wins_over_administrator(self):
        """A denied role that an admin could walk past would be a trap."""
        category = make_category(denied_role_ids=[11])
        member = FakeMember(1, [FakeRole(11)], administrator=True)
        assert can_open(member, category) is False

    def test_administrator_passes_an_allow_list(self):
        category = make_category(allowed_role_ids=[10])
        assert can_open(FakeMember(1, administrator=True), category) is True


# =========================================================================== #
# What a member may do inside a ticket
# =========================================================================== #
class TestMemberPermissions:
    def test_admin_permission_expands_to_everything(self):
        category = make_category(permissions={"10": [PERM_ADMIN]})
        assert set(role_permissions(category, 10)) == set(TICKET_PERMISSIONS)

    def test_roles_are_cumulative(self):
        category = make_category(permissions={
            "10": [PERM_VIEW], "11": [PERM_CLOSE],
        })
        member = FakeMember(1, [FakeRole(10), FakeRole(11)])
        assert member_permissions(member, category) == {PERM_VIEW, PERM_CLOSE}

    def test_guild_administrator_has_everything(self):
        member = FakeMember(1, administrator=True)
        assert member_permissions(member, make_category()) == set(TICKET_PERMISSIONS)

    def test_the_opener_can_see_their_ticket_but_gets_no_staff_power(self):
        ticket = {'owner_id': 7}
        granted = member_permissions(FakeMember(7), make_category(), ticket)
        assert granted == {PERM_VIEW}

    def test_a_stranger_has_nothing(self):
        assert member_permissions(FakeMember(9), make_category(), {'owner_id': 7}) == set()

    def test_someone_added_by_hand_can_see_the_ticket(self):
        """Must mirror the overwrites: they can read it, so they can act in it."""
        ticket = {'owner_id': 7, 'participants': [9], 'participant_roles': []}
        assert member_permissions(FakeMember(9), make_category(), ticket) == {PERM_VIEW}

    def test_a_role_added_by_hand_can_see_the_ticket(self):
        ticket = {'owner_id': 7, 'participants': [], 'participant_roles': [20]}
        member = FakeMember(9, [FakeRole(20)])
        assert member_permissions(member, make_category(), ticket) == {PERM_VIEW}

    def test_staff_role_ids_filters_by_permission(self):
        category = make_category(permissions={
            "10": [PERM_VIEW],
            "11": [PERM_VIEW, PERM_CLOSE],
            "12": [PERM_ADMIN],
        })
        assert sorted(staff_role_ids(category)) == [10, 11, 12]
        assert sorted(staff_role_ids(category, permission=PERM_CLOSE)) == [11, 12]
        assert staff_role_ids(category, permission=PERM_ADMIN) == [12]


# =========================================================================== #
# Close requests point both ways
#
# The same action asks the staff to close (run by a member) or offers the
# closure to the opener (run by the staff). Which side may answer the card
# therefore depends on the direction the request was stored with.
# =========================================================================== #
class TestCloseRequestDirection:
    def setup_method(self):
        from services.ticket_service import TicketService

        self.service = TicketService(bot=None)
        self.category = make_category(permissions={"11": [PERM_VIEW, PERM_CLOSE]})
        self.owner = FakeMember(7)
        self.staffer = FakeMember(3, [FakeRole(11)])
        self.participant = FakeMember(9)

    def _ticket(self, to_staff, requester):
        return {'owner_id': 7, 'participants': [9], 'participant_roles': [],
                'status': 'open', 'escalated': False,
                'close_requested_by': requester, 'close_request_to_staff': to_staff}

    def _may(self, actor, ticket):
        return self.service._may_answer_close_request(
            actor, ticket, member_permissions(actor, self.category, ticket))

    def test_a_member_asking_is_answered_by_the_staff(self):
        ticket = self._ticket(True, self.owner.id)
        assert self._may(self.staffer, ticket) is True
        # Not by the opener: they asked, they cannot grant it to themselves.
        assert self._may(self.owner, ticket) is False
        assert self._may(self.participant, ticket) is False

    def test_the_staff_offering_is_answered_by_the_opener(self):
        ticket = self._ticket(False, self.staffer.id)
        assert self._may(self.owner, ticket) is True
        # Anyone else added to the ticket is a spectator here.
        assert self._may(self.participant, ticket) is False
        # The staff could have closed it outright, so they may conclude it too.
        assert self._may(self.staffer, ticket) is True


# =========================================================================== #
# Rendering
# =========================================================================== #
class TestRendering:
    def test_channel_name_placeholders_and_sanitisation(self):
        category = make_category(name="Général", name_format="ticket-{number}-{username}")
        name = render_channel_name(category, member=FakeMember(1, name="Ada Lovelace"),
                                   number=42)
        assert name == "ticket-0042-ada-lovelace"

    def test_channel_name_never_ends_up_empty(self):
        category = make_category(name_format="!!!")
        assert render_channel_name(category, member=FakeMember(1), number=7) == \
            "ticket-0007"

    def test_message_placeholders(self):
        guild = SimpleNamespace(name="My Server")
        category = make_category(name="Billing")
        out = render_text("Hi {display_name}, ticket {number} on {server} — {category}",
                          member=FakeMember(1, name="ada", display_name="Ada"),
                          guild=guild, category=category, number=3)
        assert out == "Hi Ada, ticket 3 on My Server — Billing"

    def test_a_stray_brace_does_not_break_the_message(self):
        """str.format would raise here and silence the whole ticket."""
        guild = SimpleNamespace(name="S")
        out = render_text("50% off {not_a_placeholder} {",
                          member=FakeMember(1), guild=guild,
                          category=make_category(), number=1)
        assert out == "50% off {not_a_placeholder} {"

    @pytest.mark.parametrize("raw", [None, "", "support", "not an emoji at all"])
    def test_invalid_emoji_is_rejected(self, raw):
        assert parse_emoji(raw) is None

    def test_custom_emoji_is_accepted(self):
        emoji = parse_emoji("<:support:1519797524813185164>")
        assert emoji is not None and emoji.id == 1519797524813185164

    def test_unicode_emoji_is_accepted(self):
        assert parse_emoji("🎫") is not None


# =========================================================================== #
# Channel overwrites
# =========================================================================== #
class FakeGuild:
    def __init__(self, roles=(), members=()):
        self.default_role = FakeRole(0, "@everyone")
        self.me = FakeMember(999, name="Moddy")
        self._roles = {r.id: r for r in roles}
        self._members = {m.id: m for m in members}

    def get_role(self, role_id):
        return self._roles.get(role_id)

    def get_member(self, user_id):
        return self._members.get(user_id)


class TestOverwrites:
    def setup_method(self):
        from services.ticket_service import TicketService

        self.service = TicketService(bot=None)
        self.support = FakeRole(10, "Support")
        self.lead = FakeRole(11, "Lead")
        self.owner = FakeMember(7, name="opener")
        self.helper = FakeMember(8, name="helper")
        self.guild = FakeGuild(roles=[self.support, self.lead],
                               members=[self.owner, self.helper])
        self.category = make_category(permissions={
            "10": [PERM_VIEW, PERM_CLOSE],
            "11": [PERM_ADMIN],
        })

    def _ticket(self, **overrides):
        base = {'owner_id': 7, 'status': 'open', 'escalated': False,
                'participants': [], 'participant_roles': []}
        base.update(overrides)
        return base

    def test_an_open_ticket_hides_from_everyone_else(self):
        overwrites = self.service.build_overwrites(
            self.guild, self.category, self._ticket())
        assert overwrites[self.guild.default_role].view_channel is False
        assert overwrites[self.support].view_channel is True
        assert overwrites[self.lead].view_channel is True
        assert overwrites[self.owner].view_channel is True

    def test_participants_get_access(self):
        overwrites = self.service.build_overwrites(
            self.guild, self.category, self._ticket(participants=[8]))
        assert overwrites[self.helper].view_channel is True

    def test_escalation_keeps_only_the_responsibles_the_opener_and_manual_members(self):
        overwrites = self.service.build_overwrites(
            self.guild, self.category,
            self._ticket(escalated=True, participants=[8]))
        assert self.support not in overwrites      # plain staff role: out
        assert overwrites[self.lead].view_channel is True   # admin role: in
        assert overwrites[self.owner].view_channel is True  # opener: always in
        assert overwrites[self.helper].view_channel is True  # added by hand: in

    def test_escalation_after_dropping_participants(self):
        overwrites = self.service.build_overwrites(
            self.guild, self.category, self._ticket(escalated=True))
        assert self.helper not in overwrites

    def test_closing_hides_the_ticket_from_the_member_side_only(self):
        overwrites = self.service.build_overwrites(
            self.guild, self.category,
            self._ticket(status='closed', participants=[8]))
        assert self.owner not in overwrites
        assert self.helper not in overwrites
        assert overwrites[self.support].view_channel is True

    def test_a_missing_role_is_skipped_not_crashed_on(self):
        category = make_category(permissions={"404": [PERM_VIEW]})
        overwrites = self.service.build_overwrites(
            self.guild, category, self._ticket())
        assert all(getattr(target, 'id', None) != 404 for target in overwrites)

    def test_an_escalation_can_keep_people_reading_without_letting_them_write(self):
        overwrites = self.service.build_overwrites(
            self.guild, self.category,
            self._ticket(escalated=True, escalation_mute=True, participants=[8]))
        assert overwrites[self.helper].view_channel is True
        assert overwrites[self.helper].send_messages is False
        assert overwrites[self.owner].send_messages is False


# =========================================================================== #
# The claim system
# =========================================================================== #
class TestClaimOverwrites:
    """`claim_lock` decides who may *speak*, never who may read: a locked
    ticket is not a private one."""

    def setup_method(self):
        from services.ticket_service import TicketService

        self.service = TicketService(bot=None)
        self.support = FakeRole(10, "Support")
        self.lead = FakeRole(11, "Lead")
        self.owner = FakeMember(7, name="opener")
        self.agent = FakeMember(8, name="agent")
        self.guild = FakeGuild(roles=[self.support, self.lead],
                               members=[self.owner, self.agent])

    def _category(self, **overrides):
        return make_category(permissions={"10": [PERM_VIEW, PERM_CLAIM],
                                          "11": [PERM_ADMIN]}, **overrides)

    def _ticket(self, **overrides):
        base = {'owner_id': 7, 'status': 'open', 'escalated': False,
                'participants': [], 'participant_roles': [], 'claimed_by': None}
        base.update(overrides)
        return base

    def test_without_the_lock_nothing_changes(self):
        overwrites = self.service.build_overwrites(
            self.guild, self._category(claim_lock=False), self._ticket(claimed_by=8))
        assert overwrites[self.support].send_messages is True

    def test_the_lock_only_bites_once_somebody_holds_the_ticket(self):
        """An unclaimed ticket nobody may answer would be a dead end."""
        overwrites = self.service.build_overwrites(
            self.guild, self._category(claim_lock=True), self._ticket())
        assert overwrites[self.support].send_messages is True

    def test_a_locked_ticket_silences_the_other_agents_but_not_the_claimer(self):
        overwrites = self.service.build_overwrites(
            self.guild, self._category(claim_lock=True), self._ticket(claimed_by=8))
        assert overwrites[self.support].send_messages is False
        assert overwrites[self.support].view_channel is True
        # The claimer's own overwrite outranks the role they were just muted by.
        assert overwrites[self.agent].send_messages is True

    def test_the_responsibles_always_speak(self):
        overwrites = self.service.build_overwrites(
            self.guild, self._category(claim_lock=True), self._ticket(claimed_by=8))
        assert overwrites[self.lead].send_messages is True

    def test_the_opener_and_the_manual_participants_always_speak(self):
        overwrites = self.service.build_overwrites(
            self.guild, self._category(claim_lock=True),
            self._ticket(claimed_by=11, participants=[8]))
        assert overwrites[self.owner].send_messages is True
        assert overwrites[self.agent].send_messages is True

    def test_claiming_an_escalated_ticket_needs_to_be_a_responsible(self):
        assert self.service.claim_permission(self._ticket()) == PERM_CLAIM
        assert self.service.claim_permission(
            self._ticket(escalated=True)) == PERM_ADMIN

    def test_responsible_covers_both_claim_permissions(self):
        category = make_category(permissions={"11": [PERM_ADMIN]})
        granted = role_permissions(category, 11)
        assert PERM_CLAIM in granted and PERM_UNCLAIM_OTHERS in granted


class TestStatusDot:
    def _ticket(self, **overrides):
        base = {'status': 'open', 'escalated': False, 'claimed_by': None}
        base.update(overrides)
        return base

    def test_the_four_states(self):
        category = make_category(claim_enabled=True)
        assert ticket_status_dot(category, self._ticket()) == STATUS_DOT_UNCLAIMED
        assert ticket_status_dot(category, self._ticket(claimed_by=8)) == \
            STATUS_DOT_CLAIMED
        assert ticket_status_dot(category, self._ticket(escalated=True)) == \
            STATUS_DOT_ESCALATED
        assert ticket_status_dot(category, self._ticket(status='closed')) == \
            STATUS_DOT_CLOSED

    def test_closed_wins_over_escalated_and_claimed(self):
        category = make_category(claim_enabled=True)
        assert ticket_status_dot(
            category, self._ticket(status='closed', escalated=True,
                                   claimed_by=8)) == STATUS_DOT_CLOSED

    def test_a_category_without_claiming_gets_no_dot(self):
        assert ticket_status_dot(make_category(claim_enabled=False),
                                 self._ticket()) is None

    def test_a_ticket_never_accumulates_dots(self):
        name = "ticket-0003"
        for dot in (STATUS_DOT_UNCLAIMED, STATUS_DOT_CLAIMED,
                    STATUS_DOT_ESCALATED, STATUS_DOT_CLOSED):
            name = apply_status_prefix(name, dot)
            assert name == f"{dot}〡ticket-0003"
        assert strip_status_prefix(name) == "ticket-0003"

    def test_switching_the_system_off_takes_the_dot_away(self):
        assert apply_status_prefix("🟢〡ticket-0003", None) == "ticket-0003"

    def test_a_plain_name_is_left_alone(self):
        assert strip_status_prefix("ticket-0003") == "ticket-0003"


def _member(uid, roles=(), admin=False):
    member = MagicMock(spec=discord.Member)
    member.id, member.mention, member.bot = uid, f"<@{uid}>", False
    member.roles = [SimpleNamespace(id=rid) for rid in roles]
    member.guild_permissions = discord.Permissions(administrator=admin)
    return member


def _role(rid):
    role = MagicMock(spec=discord.Role)
    role.id, role.mention = rid, f"<@&{rid}>"
    return role


class TestPresence:
    """Why each person is there decides who stays, and who can be added."""

    def setup_method(self):
        self.category = make_category(permissions={
            "10": [PERM_VIEW, PERM_CLOSE], "11": [PERM_ADMIN]})
        self.ticket = {
            'number': 1, 'owner_id': 7, 'status': 'open', 'escalated': False,
            'source': "panel", 'participants': [8], 'participant_roles': [20],
            'dm_participants': [9], 'participant_info': {"8": {'by': 3, 'at': 1700000000}}}

    @pytest.mark.parametrize("target, why", [
        (_member(7, roles=[10]), "owner"), (_member(8, roles=[10]), "manual"),
        (_member(9), "dm"), (_member(1, roles=[20, 10]), "manual_role"),
        (_member(1, roles=[10]), "category"), (_member(1, admin=True), "admin"),
        (_role(20), "manual"), (_role(10), "category"),
    ])
    def test_the_reason_and_the_refusal_to_add_again(self, target, why):
        from modules.tickets import presence_of
        from services.ticket_service import TicketService
        from utils.i18n import t

        assert presence_of(target, self.category, self.ticket)[0] == why
        problem = TicketService.check_add(target, self.category, self.ticket)
        assert ".already." in problem.key
        for locale in LOCALES:
            text = problem.message(locale)
            assert target.mention in text and "{" not in text and not text.startswith("[")
        removable = TicketService.check_remove(target, self.category, self.ticket) is None
        assert removable is (why in ("manual", "dm"))
        assert t(problem.key, locale="fr") != problem.key

    def test_who_follows_the_category_and_who_does_not(self):
        from modules.tickets import presence_of

        elsewhere = make_category(permissions={"30": [PERM_VIEW]})
        assert presence_of(_member(1, roles=[10]), elsewhere, self.ticket) is None
        assert presence_of(_member(8), elsewhere, self.ticket) == ("manual", None)
        escalated = {**self.ticket, 'escalated': True}
        assert presence_of(_role(10), self.category, escalated) is None
        assert presence_of(_role(11), self.category, escalated) == ("category", 11)

    def test_a_role_added_by_hand_stays_through_an_escalation(self):
        from services.ticket_service import TicketService

        role = FakeRole(20, "Partner")
        guild = FakeGuild(roles=[role], members=[])
        for mute in (False, True):
            overwrites = TicketService(bot=None).build_overwrites(guild, self.category, {
                **self.ticket, 'escalated': True, 'escalation_mute': mute})
            assert overwrites[role].view_channel is True
            assert overwrites[role].send_messages is (not mute)

    async def _update(self, refuse_discord=False, **kw):
        from services.ticket_service import TicketService

        service = TicketService(SimpleNamespace(db=SimpleNamespace(
            set_participants=AsyncMock())))
        service.resolve = AsyncMock(return_value=(self.ticket, {}, self.category))
        service.sync_permissions = AsyncMock(return_value=not refuse_discord)
        self.service = service
        return await service.update_participants(
            SimpleNamespace(id=5), _member(3, admin=True), **kw)

    def test_each_target_is_judged_on_its_own(self):
        change = asyncio.run(self._update(add=[_member(8), _member(50), _role(60), _member(50)]))
        assert [x.id for x in change.added] == [50, 60] and len(change.refused) == 2
        stored = self.service.bot.db.set_participants.await_args.kwargs
        assert stored['users'] == [8, 50] and stored['roles'] == [20, 60]
        assert stored['info']["50"]['by'] == 3 and stored['info']["8"]['by'] == 3

    def test_an_access_discord_refused_is_not_kept(self):
        from services.ticket_service import TicketError

        with pytest.raises(TicketError):
            asyncio.run(self._update(refuse_discord=True, add=[_member(50)]))
        assert self.service.bot.db.set_participants.await_args.kwargs['users'] == [8]

    @pytest.mark.parametrize("locale", LOCALES)
    def test_the_card_says_who_is_there_and_why(self, locale):
        from utils.ticket_views import build_participants_card

        change = asyncio.run(self._update(add=[_member(50), _member(7)]))
        text = "\n".join(i.content for i in build_participants_card(change, locale).walk_children()
                         if isinstance(i, discord.ui.TextDisplay))
        for expected in ("<@50>", "<@7>", "<@&10>", "<@&20>", "<@9>", "<t:1700000000:R>"):
            assert expected in text
        assert "[modules" not in text and "{" not in text


class TestMessageBlocks:
    def test_a_dashes_line_cuts_the_message(self):
        assert split_message_blocks("Top\n---\nBottom") == ["Top", "Bottom"]

    def test_dashes_inside_a_line_are_just_text(self):
        assert split_message_blocks("a --- b") == ["a --- b"]

    def test_empty_blocks_are_dropped(self):
        assert split_message_blocks("---\nOnly\n---\n---") == ["Only"]

    def test_no_text_means_no_block(self):
        assert split_message_blocks(None) == []
        assert split_message_blocks("   ") == []


# =========================================================================== #
# Panel message
# =========================================================================== #
class TestPanelView:
    def _panel(self, style, count):
        return normalize_config({'panels': [{
            'id': 'p_a', 'name': "Support", 'style': style,
            'categories': [
                {'id': f'c_{i}', 'name': f"Cat {i}", 'discord_category_id': 100}
                for i in range(count)
            ],
        }]})['panels'][0]

    def _custom_ids(self, view):
        return [getattr(item, 'custom_id', None) for item in view.walk_children()]

    def test_buttons_are_rendered_one_per_category(self):
        from utils.ticket_views import build_panel_view

        view = build_panel_view(self._panel(STYLE_BUTTONS, 7))
        ids = [cid for cid in self._custom_ids(view)
               if cid and cid.startswith("moddy:tickets:open:")]
        assert len(ids) == 7
        assert ids[0] == "moddy:tickets:open:p_a:c_0"

    def test_a_dropdown_panel_renders_one_select(self):
        from utils.ticket_views import build_panel_view

        view = build_panel_view(self._panel(STYLE_SELECT, 7))
        ids = [cid for cid in self._custom_ids(view) if cid]
        assert ids == ["moddy:tickets:opensel:p_a"]

    def test_a_category_with_no_destination_is_not_offered(self):
        from utils.ticket_views import build_panel_view

        panel = self._panel(STYLE_BUTTONS, 3)
        panel['categories'][1]['discord_category_id'] = None
        panel['categories'][2]['enabled'] = False
        view = build_panel_view(panel)
        ids = [cid for cid in self._custom_ids(view)
               if cid and cid.startswith("moddy:tickets:open:")]
        assert ids == ["moddy:tickets:open:p_a:c_0"]

    def test_the_panel_view_never_expires(self):
        from utils.ticket_views import build_panel_view

        assert build_panel_view(self._panel(STYLE_BUTTONS, 1)).timeout is None


# =========================================================================== #
# /config screens
#
# The panel, category and permission screens are deliberately NOT in the
# persistent-view registry (their controls are dynamic items carrying the
# entity ids), so tests/test_persistent_views.py never builds them. These
# smoke tests are what stands in for that: they catch a screen that cannot be
# rendered at all, which is the failure mode that matters.
# =========================================================================== #
class FakeBot:
    """Just enough bot for a config screen: channel lookup and nothing else."""

    def __init__(self, channels=()):
        self._channels = {c.id: c for c in channels}

    def get_channel(self, channel_id):
        return self._channels.get(channel_id)


class TestConfigScreens:
    def setup_method(self):
        self.config = normalize_config({'panels': [{
            'id': 'p_a', 'name': "Support", 'channel_id': 500,
            'categories': [{
                'id': 'c_1', 'name': "General", 'discord_category_id': 100,
                'permissions': {"10": [PERM_VIEW, PERM_CLOSE], "11": [PERM_ADMIN]},
            }],
        }]})
        self.panel = self.config['panels'][0]
        self.category = self.panel['categories'][0]
        self.limits = {'premium': False, 'max_panels': FREE_MAX_PANELS,
                       'max_categories': FREE_MAX_CATEGORIES}
        self.bot = FakeBot()

    def _ids(self, view):
        return [cid for cid in
                (getattr(i, 'custom_id', None) for i in view.walk_children()) if cid]

    def test_panel_screen_renders(self):
        from modules.configs.tickets_panel_config import TicketPanelConfigView

        view = TicketPanelConfigView(self.bot, 1, "en-US", self.panel, self.limits)
        ids = self._ids(view)
        assert "moddy:tickets:pnlchan:p_a" in ids
        assert "moddy:tickets:pnlbtn:edit:p_a" in ids
        assert "moddy:tickets:pnlsel:category:p_a" in ids
        assert "moddy:tickets:pnlbtn:addcat:p_a" in ids
        assert view.timeout is None

    @pytest.mark.parametrize("target", ["panel", "category", "modmail"])
    @pytest.mark.parametrize("answer", ["delcancel", "delconfirm", "restarted"])
    def test_deleting_asks_in_its_own_answer(self, target, answer, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock
        from modules.configs import tickets_category_config as cat
        from modules.configs import tickets_config as root
        from modules.configs import tickets_panel_config as pnl

        config = normalize_config({**self.config, 'modmail': {
            'enabled': True, 'channel_id': 500, 'message_id': 9, 'categories': [
                {'id': 'c_m', 'name': "Help", 'discord_category_id': 100}]}})
        module = SimpleNamespace(get_panel=lambda pid: find_panel(config, pid),
                                 delete_panel=AsyncMock())
        client = SimpleNamespace(module_manager=SimpleNamespace(
            get_module_instance=AsyncMock(return_value=module)))
        saved = []

        async def save(_bot, _guild, new, *_a, **_k):
            saved.append(normalize_config(new))
            return True, None

        async def load(*_a):
            return normalize_config(config)

        refresh = AsyncMock()
        for where in (cat, pnl):
            monkeypatch.setattr(where, 'check_guild_perms', AsyncMock(return_value=True))
            monkeypatch.setattr(where, 'load_config', load)
            monkeypatch.setattr(where, 'save_config', save)
            monkeypatch.setattr(where, 'render_panel', refresh)
            monkeypatch.setattr(where, 'render_root', refresh)

        def click(message_id):
            it = MagicMock(client=client, guild_id=1, message=SimpleNamespace(id=message_id))
            it.response.is_done.return_value = True
            it.followup.send = AsyncMock(return_value=SimpleNamespace(id=77))
            it.edit_original_response = AsyncMock()
            it.delete_original_response = AsyncMock()
            return it

        def button(action):
            if target == "category":
                return cat.TicketCategoryButton(action, 'p_a', 'c_1')
            return pnl.TicketPanelButton(action, 'modmail' if target == "modmail" else 'p_a')

        async def go():
            asked = click(1)
            await button("delete").callback(asked)
            # The /config screen is not touched, nothing is deleted yet.
            asked.edit_original_response.assert_not_awaited()
            assert asked.followup.send.await_args.kwargs['ephemeral'] and not saved
            ids = self._ids(asked.followup.send.await_args.kwargs['view'])
            assert any(":delconfirm:" in i for i in ids) and any(":delcancel:" in i for i in ids)

            if answer == "restarted":
                root._deletion_origins.clear()
            answered = click(77)
            await button("delcancel" if answer == "delcancel" else "delconfirm").callback(answered)
            assert not root._deletion_origins
            if answer == "delcancel":
                answered.delete_original_response.assert_awaited_once()
                assert not saved
                return
            answered.edit_original_response.assert_awaited_once()
            if answer == "restarted":
                refresh.assert_not_awaited()
            else:
                assert refresh.await_args.args[0] is asked  # the screen behind
            (new,) = saved
            assert [p['id'] for p in new['panels']] == ([] if target == "panel" else ['p_a'])
            if target == "category":
                assert new['panels'][0]['categories'] == []
            assert root.modmail_configured(new['modmail']) is (target != "modmail")
            assert module.delete_panel.await_count == (0 if target == "category" else 1)

        asyncio.run(go())

    def test_every_entry_has_its_own_block_within_the_limit(self):
        from modules.configs.tickets_category_config import TicketPermissionsConfigView
        from modules.configs.tickets_panel_config import TicketPanelConfigView

        def blocks(view):
            return [i.content for i in view.walk_children()
                    if isinstance(i, discord.ui.TextDisplay) and i.content.startswith("> ")]

        view = TicketPermissionsConfigView(self.bot, 1, "en-US", self.panel, self.category)
        assert len(blocks(view)) == 2
        category = {**self.category, 'permissions': {str(i): [PERM_VIEW] for i in range(60)}}
        view = TicketPermissionsConfigView(self.bot, 1, "en-US", self.panel, category)
        assert view.total_children_count <= 40
        assert sum(b.count("<@&") for b in blocks(view)) == 60
        full = {**self.panel, 'categories': [self.category] * 15}
        view = TicketPanelConfigView(self.bot, 1, "en-US", full, {
            'premium': True, 'max_panels': 10, 'max_categories': 15})
        assert len(blocks(view)) == 15 and view.total_children_count <= 40

    def test_the_choices_of_a_category_show_their_icons(self, monkeypatch):
        from modules.configs.tickets_category_config import (
            CategoryIdentityModal, CategoryMessagesModal)
        from utils import button_color_icons
        from utils.app_emojis import ASSETS

        for name in button_color_icons.NAMES.values():
            assert (ASSETS / "buttons" / f"{name}.png").stat().st_size < 256_000
        monkeypatch.setattr(button_color_icons, '_markup', {})
        modal = CategoryIdentityModal("fr", self.category, None)  # not uploaded yet
        assert all(o.emoji is None for o in modal.style_select.options)
        button_color_icons._markup.update(primary="<:button_blue:111111111111111111>")
        modal = CategoryIdentityModal("fr", self.category, None)
        assert modal.style_select.options[0].emoji.name == "button_blue"
        buttons = CategoryMessagesModal("fr", self.category, None, "fr").buttons_select
        assert all(o.emoji for o in buttons.options)

    def test_category_screen_renders(self):
        from modules.configs.tickets_category_config import TicketCategoryConfigView

        view = TicketCategoryConfigView(self.bot, 1, "en-US", self.panel, self.category)
        ids = self._ids(view)
        assert "moddy:tickets:catdest:p_a:c_1" in ids
        for action in ("perms", "access", "identity", "messages", "options"):
            assert f"moddy:tickets:catbtn:{action}:p_a:c_1" in ids
        # The category has no language control: the server has one setting.
        assert not any(i.startswith("moddy:tickets:catlang") for i in ids)

    def test_permissions_screen_lists_roles_and_one_picker(self):
        from modules.configs.tickets_category_config import TicketPermissionsConfigView

        view = TicketPermissionsConfigView(self.bot, 1, "en-US", self.panel,
                                           self.category)
        assert self._ids(view) == ["moddy:tickets:permrole:p_a:c_1",
                                   "moddy:tickets:permbtn:back:p_a:c_1:0"]
        text = "\n".join(i.content for i in view.walk_children()
                         if isinstance(i, discord.ui.TextDisplay))
        assert "<@&10>" in text and "<@&11>" in text

    def test_settings_are_shown_inside_and_changed_from_named_buttons(self):
        """The container says what is set; the buttons are under it and named
        after what they change. No column of identical Edit buttons."""
        from modules.configs.tickets_category_config import TicketCategoryConfigView
        from modules.configs.tickets_panel_config import TicketPanelConfigView

        for view in (TicketCategoryConfigView(self.bot, 1, "fr", self.panel, self.category),
                     TicketPanelConfigView(self.bot, 1, "fr", self.panel, self.limits)):
            container = view.children[0]
            assert not [i for i in container.walk_children()
                        if isinstance(i, discord.ui.Section)]
            labels = [i.item.label for i in view.walk_children()
                      if isinstance(i, discord.ui.DynamicItem)
                      and isinstance(i.item, discord.ui.Button)]
            assert len(labels) == len(set(labels)) and "Modifier" not in labels

    @pytest.mark.parametrize("count", [0, 1, 5, 6, 15])
    def test_no_screen_goes_over_forty_components(self, count):
        """Discord refuses a message of more than 40."""
        from modules.configs.tickets_category_config import (
            TicketCategoryConfigView, TicketPermissionsConfigView,
        )
        from modules.configs.tickets_config import TicketsConfigView
        from modules.configs.tickets_panel_config import TicketPanelConfigView

        panel = {**self.panel, 'message_id': None, 'categories': [
            {**self.category, 'id': f'c_{i}'} for i in range(count)]}
        category = {**self.category, 'permissions': {
            str(i + 1): [PERM_VIEW] for i in range(count)}}
        modmail = normalize_config({'modmail': {'enabled': True}})['modmail']
        limits = {'premium': False, 'max_panels': count, 'max_categories': count}
        root = TicketsConfigView(
            self.bot, 1, 1, "en-US",
            [{**panel, 'id': f'p_{i}'} for i in range(min(count, 10))], limits,
            module_state="active", modmail=modmail)
        screen = TicketPanelConfigView(self.bot, 1, "en-US", panel, limits)
        staff = TicketPermissionsConfigView(self.bot, 1, "en-US", panel, category)
        for view in (root, screen, staff,
                     TicketCategoryConfigView(self.bot, 1, "en-US", panel, category)):
            assert view.total_children_count <= 40, type(view).__name__
        if count > 5:
            assert "moddy:tickets:cfg:manage" in self._ids(root)
            assert "moddy:tickets:pnlsel:category:p_a" in self._ids(screen)

    @pytest.mark.parametrize("raw, listed", [
        ({}, False), ({'enabled': True}, True), ({'channel_id': 5}, True),
        ({'categories': [{'name': "Help"}]}, True),
    ])
    def test_tickets_by_dm_are_listed_once_configured(self, raw, listed):
        from modules.configs.tickets_config import TicketsConfigView, TicketsSettingsView

        config = normalize_config({'modmail': raw})
        root = TicketsConfigView(self.bot, 1, 1, "en-US", self.config['panels'],
                                 self.limits, modmail=config['modmail'])
        settings = TicketsSettingsView(self.bot, 1, "en-US", config['settings'],
                                       config['modmail'])
        offered = [option.value for item in root.walk_children()
                   if isinstance(item, discord.ui.Select) for option in item.options]
        assert ("modmail" in offered) is listed
        # Never unreachable: before that, the settings are the way in.
        assert ("moddy:tickets:set:modmail" in self._ids(settings)) is not listed

    @pytest.mark.parametrize("change, key", [
        ({'enabled': False}, 'paused'), ({'channel_id': None}, 'no_channel'),
        ({'categories': []}, 'no_category'), ({}, 'not_posted'),
        ({'message_id': 9}, 'online'),
    ])
    def test_the_status_line_says_what_is_missing(self, change, key):
        from modules.configs.tickets_config import panel_status
        from utils.i18n import t

        expected = t(f'modules.tickets.config.status.{key}', locale="en-US",
                     channel="<#500>")
        assert panel_status({**self.panel, **change}, "en-US").endswith(expected)

    def test_every_config_custom_id_fits_discords_limit(self):
        from modules.configs.tickets_category_config import (
            TicketCategoryConfigView, TicketPermissionsConfigView,
        )
        from modules.configs.tickets_panel_config import TicketPanelConfigView

        views = [
            TicketPanelConfigView(self.bot, 1, "en-US", self.panel, self.limits),
            TicketCategoryConfigView(self.bot, 1, "en-US", self.panel, self.category),
            TicketPermissionsConfigView(self.bot, 1, "en-US", self.panel,
                                        {**self.category, 'permissions': {
                                            "123456789012345678": [PERM_VIEW]}}),
        ]
        for view in views:
            for cid in self._ids(view):
                assert len(cid) <= 100, f"{cid} is {len(cid)} chars"


# =========================================================================== #
# i18n completeness
# =========================================================================== #


def _tickets_block(locale: str) -> dict:
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    with open(root / "locales" / f"{locale}.json", encoding="utf-8") as handle:
        return json.load(handle)["modules"]["tickets"]


def _flatten(node, prefix=""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _flatten(value, f"{prefix}.{key}" if prefix else key)
    else:
        yield prefix


@pytest.mark.parametrize("locale", [l for l in LOCALES if l != "en-US"])
def test_every_locale_has_the_same_ticket_keys(locale):
    reference = set(_flatten(_tickets_block("en-US")))
    translated = set(_flatten(_tickets_block(locale)))
    assert reference - translated == set(), \
        f"locales/{locale}.json is missing ticket keys"
    assert translated - reference == set(), \
        f"locales/{locale}.json has ticket keys English does not"


@pytest.mark.parametrize("locale", LOCALES)
def test_every_permission_is_named_and_described(locale):
    block = _tickets_block(locale)["permissions"]
    for permission in TICKET_PERMISSIONS:
        assert block[permission]["name"], f"{locale}: {permission} has no name"
        assert block[permission]["description"], \
            f"{locale}: {permission} has no description"


# =========================================================================== #
# Modals
#
# A modal over five top-level components is rejected by Discord at send time,
# with nothing in the logs to say which one — so the count is asserted here
# rather than discovered in production.
# =========================================================================== #
async def _noop(*args, **kwargs):
    pass


class TestModals:
    def setup_method(self):
        self.category = normalize_category({'name': "Support", 'ping_role_ids': [1, 2]})
        self.panel = normalize_config({'panels': [
            {'id': 'p_a', 'name': "Support", 'style': STYLE_SELECT},
        ]})['panels'][0]

    def _modals(self):
        from modules.configs.tickets_category_config import (
            CategoryAccessModal, CategoryCreateModal, CategoryIdentityModal,
            CategoryMessagesModal, CategoryOptionsModal, RolePermissionsModal,
        )
        from modules.configs.tickets_config import (
            PanelAppearanceModal, PanelNameModal, TicketsRetentionModal,
        )
        from utils.ticket_views import (
            TicketParticipantsModal, TicketReasonModal, TicketRenameModal,
        )

        return [
            PanelNameModal("fr", None, _noop),
            PanelNameModal("fr", self.panel, _noop),
            PanelAppearanceModal("fr", self.panel, _noop),
            CategoryCreateModal("fr", _noop),
            CategoryIdentityModal("fr", self.category, _noop),
            CategoryIdentityModal("fr", self.category, _noop, dropdown=True),
            CategoryAccessModal("fr", self.category, _noop),
            RolePermissionsModal("fr", "R" * 100, [PERM_VIEW], _noop),
            TicketsRetentionModal("fr", {}, _noop),
            CategoryMessagesModal("fr", self.category, _noop),
            CategoryOptionsModal("fr", self.category, _noop),
            TicketReasonModal("fr", "close", _noop),
            TicketRenameModal("fr", "ticket-0001", _noop),
            TicketParticipantsModal("fr", {'owner_id': 7, 'participants': [8],
                                           'participant_roles': [10]}, self.category, _noop),
        ]

    def test_the_messages_modal_offers_every_button(self):
        from modules.configs.tickets_category_config import CategoryMessagesModal

        modal = CategoryMessagesModal("fr", self.category, _noop)
        assert [o.value for o in modal.buttons_select.options] == list(TICKET_BUTTONS)

    def test_every_modal_builds_within_discords_limits(self):
        for modal in self._modals():
            assert len(modal.children) <= 5, type(modal).__name__
            assert len(modal.title) <= 45, type(modal).__name__

    def test_modal_titles_are_translated_not_key_paths(self):
        for modal in self._modals():
            assert not modal.title.startswith("["), \
                f"{type(modal).__name__}: missing translation {modal.title}"


class TestConfigWrites:
    """The forms of /config, down to what is stored."""

    def setup_method(self):
        self.stored = normalize_config({'panels': [{
            'id': 'p_a', 'name': "Support", 'channel_id': 5, 'categories': [{
                'id': 'c_1', 'name': "General", 'discord_category_id': 100,
                'description': "kept", 'button_style': 'danger',
                'permissions': {"10": [PERM_VIEW]}}]}]})
        self.category = self.stored['panels'][0]['categories'][0]

    async def test_creating_a_category_makes_it_ready_to_use(self):
        from modules.configs.tickets_category_config import CategoryCreateModal

        got = []

        async def callback(_, fields):
            got.append(normalize_category(fields))

        modal = CategoryCreateModal("en-US", callback)
        modal.name_input._value = "Help"
        modal.destination_select._values = [SimpleNamespace(id=100)]
        modal.staff_select._values = [SimpleNamespace(id=7)]
        await modal.on_submit(None)
        assert got[0]['discord_category_id'] == 100
        assert got[0]['permissions'] == {"7": list(DEFAULT_ROLE_PERMISSIONS)}

    @pytest.mark.parametrize("dropdown, asked, left", [
        (True, 'description', 'button_style'), (False, 'button_style', 'description')])
    async def test_the_field_that_does_not_apply_is_left_alone(self, dropdown, asked, left):
        from modules.configs.tickets_category_config import CategoryIdentityModal

        got = {}

        async def callback(_, fields):
            got.update(fields)

        modal = CategoryIdentityModal("en-US", self.category, callback, dropdown=dropdown)
        await modal.on_submit(None)
        assert asked in got and left not in got

    async def test_a_typo_never_becomes_keep_forever(self):
        from modules.configs.tickets_config import TicketsRetentionModal

        got, sent = [], []

        async def callback(_, fields):
            got.append(fields)

        async def send_message(**kwargs):
            sent.append(kwargs)

        interaction = SimpleNamespace(
            user=SimpleNamespace(id=1), locale="en-US", guild_locale=None,
            response=SimpleNamespace(send_message=send_message))
        modal = TicketsRetentionModal("en-US", {}, callback)
        modal.retention_input._value = "3O"
        await modal.on_submit(interaction)
        assert not got and sent
        modal.retention_input._value = "30"
        await modal.on_submit(interaction)
        assert got == [{'transcript_retention_days': 30}]

    @pytest.mark.parametrize("chosen", [[PERM_CLOSE], []])
    async def test_role_rights_are_stored_or_the_role_leaves(self, chosen, monkeypatch):
        import modules.configs.tickets_category_config as screens

        saved, rendered, modals = [], [], []

        async def load(*_):
            return self.stored

        async def save(_bot, _guild, config, _actor, **_kwargs):
            saved.append(config)
            return True, None

        async def render(*args):
            rendered.append(args[1:])

        async def send_modal(modal):
            modals.append(modal)

        monkeypatch.setattr(screens, 'load_config', load)
        monkeypatch.setattr(screens, 'save_config', save)
        monkeypatch.setattr(screens, 'render_permissions', render)
        monkeypatch.setattr(screens, 'ack', _noop)
        interaction = SimpleNamespace(
            client=None, guild_id=1, user=SimpleNamespace(id=1), locale="en-US",
            guild=SimpleNamespace(get_role=lambda _: None),
            response=SimpleNamespace(send_modal=send_modal))
        await screens._open_role_form(interaction, 'p_a', 'c_1', 10)
        assert not saved  # opening the form stores nothing
        await modals[0].callback_func(interaction, chosen)
        assert self.category['permissions'] == ({"10": chosen} if chosen else {})
        assert rendered == [('p_a', 'c_1')]


# =========================================================================== #
# Ticket-channel views
# =========================================================================== #
class TestTicketChannelViews:
    def setup_method(self):
        self.category = normalize_category({'name': "Support", 'locale': "fr"})
        self.ticket = {'number': 42, 'owner_id': 7, 'status': 'open',
                       'escalated': False, 'participants': [8],
                       'participant_roles': [10]}
        self.actor = FakeMember(3, name="mod")

    def _ids(self, view):
        return [cid for cid in
                (getattr(i, 'custom_id', None) for i in view.walk_children()) if cid]

    def test_control_bar_offers_the_default_actions_close_then_claim(self):
        from utils.ticket_views import build_ticket_message

        view = build_ticket_message(self.ticket, self.category, "Hello", "fr")
        assert self._ids(view) == [
            "moddy:tickets:ctrl:close",
            "moddy:tickets:ctrl:claim",
            "moddy:tickets:ctrl:escalate",
            "moddy:tickets:ctrl:staff_thread",
            "moddy:tickets:ctrl:participants",
            "moddy:tickets:ctrl:nudge",
            "moddy:tickets:ctrlmenu:close_request",
        ]

    def test_close_request_is_in_the_menu_unless_asked_for(self):
        """It left the default set; a server that wants it back ticks it."""
        from utils.ticket_views import build_ticket_message

        assert "moddy:tickets:ctrl:close_request" not in self._ids(
            build_ticket_message(self.ticket, self.category, "Hello", "fr"))

        category = normalize_category({
            'name': "Support", 'buttons': ["close", "close_request"]})
        assert self._ids(build_ticket_message(self.ticket, category, "Hi", "fr")) == [
            "moddy:tickets:ctrl:close",
            "moddy:tickets:ctrl:close_request",
            "moddy:tickets:ctrlmenu:claim",
            "moddy:tickets:ctrlmenu:escalate",
            "moddy:tickets:ctrlmenu:staff_thread",
            "moddy:tickets:ctrlmenu:participants",
            "moddy:tickets:ctrlmenu:nudge",
        ]

    def test_the_menu_is_never_alone_on_a_second_row(self):
        from discord import ui
        from utils.ticket_views import build_ticket_message

        category = normalize_category({'name': "Support", 'buttons': [
            "close", "claim", "escalate", "staff_thread", "participants"]})
        view = build_ticket_message(self.ticket, category, "Hello", "fr")
        rows = [i for i in view.children if isinstance(i, ui.ActionRow)]
        assert [len(r.children) for r in rows] == [4, 2]

    def test_no_menu_when_nothing_is_hidden(self):
        from modules.tickets import TICKET_BUTTONS
        from utils.ticket_views import build_ticket_message

        category = normalize_category({
            'name': "Support", 'buttons': list(TICKET_BUTTONS)})
        view = build_ticket_message(self.ticket, category, "Hi", "fr")
        assert self._ids(view) == [f"moddy:tickets:ctrl:{k}" for k in TICKET_BUTTONS]
        assert not any(isinstance(i, OverflowMenu) for i in view.walk_children())

    def test_a_menu_action_does_what_its_button_does(self):
        from utils.ticket_views import TicketControlView

        by_id = {getattr(i, 'custom_id', None): i
                 for i in TicketControlView().walk_children()}
        for key in ("close", "claim", "escalate", "staff_thread", "participants",
                    "nudge", "close_request"):
            assert (by_id[f"moddy:tickets:ctrlmenu:{key}"].callback
                    == by_id[f"moddy:tickets:ctrl:{key}"].callback)

    def test_a_message_with_no_room_left_opens_without_the_menu(self):
        from utils.ticket_views import build_ticket_message

        category = normalize_category({'name': "Support", 'buttons': []})
        for blocks in range(1, 20):
            view = build_ticket_message(
                self.ticket, category, "\n---\n".join(["x"] * blocks), "fr")
            assert view.to_components()
        assert self._ids(view) == []

    def test_an_empty_button_list_is_a_real_answer(self):
        from modules.tickets import TICKET_BUTTONS
        from utils.ticket_views import build_ticket_message

        category = normalize_category({'name': "Support", 'buttons': []})
        assert self._ids(build_ticket_message(self.ticket, category, "Hi", "fr")) == [
            f"moddy:tickets:ctrlmenu:{key}" for key in TICKET_BUTTONS]

    def test_the_claim_button_follows_the_category_switch(self):
        from utils.ticket_views import build_ticket_message

        category = normalize_category({'name': "Support", 'claim_enabled': False})
        assert not any("claim" in cid for cid in self._ids(
            build_ticket_message(self.ticket, category, "Hi", "fr")))

    def test_the_persistent_shell_declares_every_button(self):
        """A registered view matches on custom_id: an id the shell never
        declared would be a dead button after a restart, whatever the guild
        configured."""
        from modules.tickets import TICKET_BUTTONS
        from utils.ticket_views import TicketControlView

        assert self._ids(TicketControlView()) == [
            f"moddy:tickets:{where}:{key}"
            for where in ("ctrl", "ctrlmenu") for key in TICKET_BUTTONS]

    def test_buttons_live_outside_the_container(self):
        """The card is the container; the actions belong under it."""
        from discord import ui

        from utils.ticket_views import build_ticket_message

        view = build_ticket_message(self.ticket, self.category, "Hello", "fr")
        rows = [item for item in view.children if isinstance(item, ui.ActionRow)]
        assert rows, "the control bar has no top-level ActionRow"
        for container in (i for i in view.children if isinstance(i, ui.Container)):
            assert not any(isinstance(child, ui.ActionRow)
                           for child in container.children)

    def test_the_body_is_the_whole_message(self):
        """No title and no footer of the module's own: the admin writes it all."""
        from utils.ticket_views import build_ticket_message

        body = "### Ticket #42\nHello there\n-# Opened by · <@7>"
        view = build_ticket_message(self.ticket, self.category, body, "fr")
        rendered = [getattr(i, 'content', None) for i in view.walk_children()]
        assert body in rendered

    def test_a_separator_line_becomes_a_real_separator(self):
        from discord import ui

        from utils.ticket_views import build_ticket_message

        view = build_ticket_message(
            self.ticket, self.category, "Top\n---\nBottom", "fr")
        children = list(view.walk_children())
        texts = [getattr(i, 'content', None) for i in children]
        assert "Top" in texts and "Bottom" in texts
        assert "---" not in texts
        assert any(isinstance(i, ui.Separator) for i in children)

    def test_archiving_card_has_no_buttons(self):
        """The pre-deletion spinner card is purely informational."""
        from utils.ticket_views import build_archiving_message

        view = build_archiving_message("fr")
        assert self._ids(view) == []

    def test_closing_card_offers_reopen_and_delete(self):
        """Only posted when SETTING_KEEP_CHANNEL is on — see close_ticket()."""
        from utils.ticket_views import build_closed_message

        view = build_closed_message(self.ticket, self.category, self.actor,
                                    "solved", "Bye", "fr")
        assert self._ids(view) == ["moddy:tickets:closed:reopen",
                                   "moddy:tickets:closed:delete"]

    def test_close_request_card(self):
        from utils.ticket_views import build_close_request_message

        view = build_close_request_message(self.ticket, self.actor, None, "fr")
        assert self._ids(view) == ["moddy:tickets:request:accept",
                                   "moddy:tickets:request:refuse"]

    def test_the_close_request_card_is_worded_for_the_side_that_answers(self):
        """One card, two directions: a member asking the staff and the staff
        offering the closure to the opener do not read the same."""
        from utils.i18n import t
        from utils.ticket_views import build_close_request_message

        def rendered(to_staff):
            view = build_close_request_message(self.ticket, self.actor, None, "fr",
                                               to_staff)
            return "\n".join(getattr(item, "content", "") or ""
                              for item in view.walk_children())

        to_staff = rendered(True)
        to_member = rendered(False)
        assert t('modules.tickets.close_request.card_title_to_staff',
                 locale="fr") in to_staff
        assert t('modules.tickets.close_request.card_title_to_member',
                 locale="fr") in to_member
        assert to_staff != to_member

    def test_escalation_notice_can_be_undone(self):
        from utils.ticket_views import build_escalation_notice

        view = build_escalation_notice(self.ticket, self.actor, "abuse", "fr")
        assert self._ids(view) == ["moddy:tickets:escalated:cancel"]

    def test_the_participants_form_says_who_is_in(self):
        """Discord does not render pre-selected values inside a modal."""
        from utils.ticket_views import TicketParticipantsModal

        modal = TicketParticipantsModal("fr", self.ticket, self.category, _noop)
        rendered = "\n".join(getattr(child, 'content', '') or '' for child in modal.children)
        assert "<@8>" in rendered and "<@&10>" in rendered
        assert [o.value for o in modal.mode_select.options if o.default] == ["add"]

    def test_in_a_modmail_where_to_add_is_always_a_choice(self):
        from utils.ticket_views import TicketParticipantsModal, build_add_choice

        ticket = {**self.ticket, 'source': "modmail"}
        modal = TicketParticipantsModal("fr", ticket, self.category, _noop)
        assert [o.value for o in modal.mode_select.options] == ["add", "add_dm", "remove"]
        assert not [o for o in modal.mode_select.options if o.default]
        assert self._ids(build_add_choice(_member(4), "fr")) == [
            "moddy:tickets:addvia:channel:4", "moddy:tickets:addvia:dm:4"]

    def test_the_closing_dm_has_nothing_to_click(self):
        from types import SimpleNamespace

        from utils.ticket_views import build_close_dm

        view = build_close_dm(SimpleNamespace(name="S"), self.ticket, self.category,
                              self.actor, "solved", "fr")
        assert self._ids(view) == []


# =========================================================================== #
# Every translation key the code asks for actually exists
#
# A missing key does not raise — `t()` returns "[the.key.path]", which ships to
# a user as visible gibberish. Scanning the source is the only way to catch it
# before they do.
# =========================================================================== #
_SOURCE_FILES = (
    "modules/tickets.py",
    "services/ticket_service.py",
    "utils/ticket_views.py",
    "cogs/tickets.py",
    "modules/configs/tickets_config.py",
    "modules/configs/tickets_panel_config.py",
    "modules/configs/tickets_category_config.py",
)

# Keys built with an f-string cannot be read off the source, so every value the
# interpolation can take is listed here. A new permission or action added
# without a line here is a gap this test cannot see — see docs/features/TICKETS.md
# "Extending the module".
_INTERPOLATED_KEYS = (
    [f"modules.tickets.actions.{a}" for a in
     ("close", "close_request", "claim", "unclaim", "escalate", "staff_thread",
      "participants", "nudge", "reopen", "delete", "deescalate", "rename")]
    + [f"modules.tickets.buttons.{b}_hint" for b in TICKET_BUTTONS]
    + [f"modules.tickets.close_request.{k}_{s}"
       for k in ("sent_description", "card_title", "card_description")
       for s in ("to_staff", "to_member")]
    + [f"modules.tickets.options.{o}_{k}" for o in
       ("ping_staff_roles", "claim_enabled", "claim_lock")
       for k in ("label", "hint")]
    + [f"modules.tickets.category.summary_claim_{s}" for s in
       ("on", "off", "locked")]
    + [f"modules.tickets.claim.{c}_{k}" for c in ("claimed", "released")
       for k in ("title", "description", "done")]
    + [f"modules.tickets.permissions.{p}.{k}" for p in TICKET_PERMISSIONS
       for k in ("name", "description")]
    + [f"modules.tickets.status.{s}" for s in ("open", "closed", "escalated")]
    + [f"modules.tickets.panel.style_{s}" for s in ("buttons", "select")]
    + [f"modules.tickets.category.color_{c}" for c in
       ("primary", "secondary", "success", "danger")]
    + [f"modules.tickets.messages.ph_{p.strip('{}')}" for p in PLACEHOLDERS]
    + [f"modules.tickets.participants.{k}" for k in ("added", "added_dm", "removed")]
    + [f"modules.tickets.participants.mode_{m}" for m in
       ("add", "add_hint", "add_channel", "add_dm", "add_dm_hint", "remove")]
    + [f"modules.tickets.participants.via_{v}{h}" for v in ("channel", "dm")
       for h in ("", "_hint")]
    + [f"modules.tickets.participants.why.{w}" for w in
       ("opener", "manual", "by_dm", "category")]
    + [f"modules.tickets.participants.already.{w}" for w in
       ("owner", "manual", "manual_role", "category", "category_role", "admin", "dm")]
    + [f"modules.tickets.participants.cannot_remove.{w}" for w in
       ("owner", "manual_role", "category", "category_role", "admin", "absent")]
    # Picked from a variable in _close_done_description, not a literal t(...)
    # call the regex scan below can see.
    + ["modules.tickets.close.done_description",
       "modules.tickets.close.done_description_kept"]
)


def _referenced_keys():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    pattern = re.compile(
        r"""t\(\s*f?['"]((?:modules\.tickets|languages)[^'"{}]*)['"]""")
    keys = set(_INTERPOLATED_KEYS)
    for name in _SOURCE_FILES:
        keys |= set(pattern.findall((root / name).read_text(encoding="utf-8")))
    return sorted(keys)


@pytest.mark.parametrize("locale", LOCALES)
def test_every_referenced_key_resolves(locale):
    from utils.i18n import t

    keys = _referenced_keys()
    assert len(keys) > 150, "the source scan found suspiciously few keys"

    missing = [k for k in keys
               if (v := t(k, locale=locale)).startswith("[") and v.endswith("]")]
    assert not missing, f"locales/{locale}.json is missing: {missing}"


# =========================================================================== #
# Components V2 + content
#
# Discord rejects any message that carries both the IS_COMPONENTS_V2 flag and
# a `content` field, and discord.py sets that flag automatically for every
# LayoutView. `channel.send(content=..., view=SomeLayoutView())` is therefore
# a guaranteed 400 that only shows up at runtime — it shipped once already.
# =========================================================================== #
class TestNoContentWithLayoutView:
    def test_the_service_never_sends_content_alongside_a_view(self):
        """Static guard: the send calls in the service must have no content=."""
        import re
        from pathlib import Path

        source = (Path(__file__).resolve().parent.parent
                  / "services" / "ticket_service.py").read_text(encoding="utf-8")
        # Every `.send(` call and its argument list, up to the closing paren of
        # the call (good enough: no nested `send(` in this file).
        #
        # `content=NotificationContent(...)` is NOT a message content: it is the
        # uniform payload handed to `bot.notifications.send_dm` (see
        # docs/guides/NOTIFICATIONS.md), which never reaches Discord as a `content`
        # field. Only a bare `content=` next to a `view=` is the 400 this
        # guards against.
        offenders = [
            call for call in re.findall(r"\.send\((.*?)\n\s*\)", source, re.S)
            if "view=" in call
            and re.search(r"\bcontent\s*=(?!\s*NotificationContent)", call)
        ]
        assert not offenders, (
            "a send() passes both content= and view=; put the text inside the "
            f"view instead:\n{offenders}"
        )

    def test_no_card_carries_a_mention_of_its_own(self):
        """Pings go out as their own message, which the service deletes at once
        (TicketService.ping): a mention printed in a card would stay there
        forever, and Discord would reject it in `content` anyway."""
        from utils.ticket_views import (
            build_close_request_message, build_escalation_notice,
            build_ticket_message,
        )

        category = normalize_category({'name': "Support", 'locale': "fr"})
        ticket = {'number': 1, 'owner_id': 7, 'status': 'open', 'escalated': False,
                  'participants': [], 'participant_roles': []}
        actor = FakeMember(3)

        views = [
            build_ticket_message(ticket, category, "hello", "fr"),
            build_close_request_message(ticket, actor, None, "fr"),
            build_escalation_notice(ticket, actor, None, "fr"),
        ]
        for view in views:
            rendered = "\n".join(
                getattr(item, "content", "") or "" for item in view.walk_children())
            assert "<@&" not in rendered, type(view).__name__

    def test_the_ping_message_is_deleted_right_after_it_is_sent(self):
        """Static guard: `ping` must not leave the mention behind."""
        import re
        from pathlib import Path

        source = (Path(__file__).resolve().parent.parent
                  / "services" / "ticket_service.py").read_text(encoding="utf-8")
        body = re.search(r"async def ping\(.*?\n    # ", source, re.S)
        assert body, "TicketService.ping is gone"
        assert "await message.delete()" in body.group(0)

    def test_the_views_still_build_as_persistent_shells(self):
        from utils.ticket_views import (
            TicketCloseRequestView, TicketControlView, TicketEscalationView,
        )

        for cls in (TicketControlView, TicketCloseRequestView, TicketEscalationView):
            view = cls()
            assert view.is_persistent(), cls.__name__


# =========================================================================== #
# Default wording is offered, not hidden
# =========================================================================== #
class TestDefaultsArePrefilled:
    def test_messages_modal_prefills_both_messages_in_the_category_language(self):
        from modules.configs.tickets_category_config import CategoryMessagesModal
        from modules.tickets import default_close_message, default_open_message

        category = normalize_category({'name': "Support"})
        # Admin reads German, the server speaks French: the member-facing
        # wording is pre-filled in the server language.
        modal = CategoryMessagesModal("de", category, _noop, "fr")
        assert modal.open_input.default == default_open_message("fr")
        assert modal.close_input.default == default_close_message("fr")

    def test_an_existing_message_is_not_overwritten_by_the_default(self):
        from modules.configs.tickets_category_config import CategoryMessagesModal

        category = normalize_category({
            'name': "Support", 'locale': "fr",
            'open_message': "Bonjour !", 'close_message': "Au revoir !"})
        modal = CategoryMessagesModal("fr", category, _noop)
        assert modal.open_input.default == "Bonjour !"
        assert modal.close_input.default == "Au revoir !"

    def test_panel_modal_prefills_title_and_description(self):
        from modules.configs.tickets_config import PanelAppearanceModal
        from modules.tickets import default_panel_description, default_panel_title

        modal = PanelAppearanceModal("fr", {'id': 'p_a', 'name': "Support"}, _noop)
        assert modal.title_input.default == default_panel_title("fr")
        assert modal.description_input.default == default_panel_description("fr")

    @pytest.mark.parametrize("locale", LOCALES)
    def test_every_default_is_translated(self, locale):
        from modules.tickets import (
            default_close_message, default_open_message,
            default_panel_description, default_panel_title,
        )

        for fn in (default_open_message, default_close_message,
                   default_panel_title, default_panel_description):
            value = fn(locale)
            assert value and not value.startswith("["), f"{locale}: {fn.__name__}"


def test_entry_ids_with_hyphens_can_be_published():
    """Brocoli wrote `support-panel` ids: the whole panel refresh crashed on them."""
    from modules.configs import tickets_category_config, tickets_config, tickets_panel_config
    from utils import ticket_views

    button = ticket_views.TicketOpenButton("support-panel", "general-support", {"name": "Support"})
    assert button.custom_id == "moddy:tickets:open:support-panel:general-support"
    for module in (ticket_views, tickets_config, tickets_category_config, tickets_panel_config):
        assert re.fullmatch(module._ENTRY_ID, "support-panel"), module.__name__
