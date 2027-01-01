"""The staff hub: who may do what, and the cards it is made of.

What these guard:

* **The role matrix.** Each role opens what the team decided, nothing more;
  ``/dev`` commands are Admin or picked one by one.
* **The layout.** Every button points to a command that exists, with options
  that exist, and every text it shows is written in the five locales.
* **The clicks.** Rights are read again on each one, a card belongs to who
  opened it, a form asks what is missing, a section opens in place.
* **Silence.** "@Moddy t.user…" said by somebody outside the team is not answered.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

os.environ.setdefault("DISCORD_TOKEN", "test-token")

import discord  # noqa: E402
from discord import ui  # noqa: E402

from staff.framework import cards, registry  # noqa: E402
from staff.framework.cog import StaffCommandsRouter  # noqa: E402
from staff.framework.layout import ACTIONS, CARDS  # noqa: E402
from utils import staff_permissions as sp  # noqa: E402
from utils.i18n import t  # noqa: E402
from utils.errors import InvalidInput, NotYours  # noqa: E402
from utils.staff_permissions import CommandType, StaffAccess, StaffRole, normalize_roles  # noqa: E402
from utils.staff_role_permissions import (  # noqa: E402
    DEVELOPER_COMMAND_PERMISSIONS, DEVELOPER_PERMISSIONS, ROLE_PERMISSIONS_MAP,
    SENSITIVE_DEVELOPER_PERMISSIONS, default_permissions,
)

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
STAFFER, OTHER, TARGET = 111111111111111111, 222222222222222222, 333333333333333333
BIG = 1373916203814490194  # as long as ids get

HUB = {"user", "server", "find", "send", "site", "automod", "members", "flex", "help"}


def _access(*roles, dev=(), denied=()):
    """Somebody holding ``roles`` with everything a new role starts with."""
    granted = {node for role in roles for node in default_permissions(role)}
    return StaffAccess(team=True, roles=frozenset(roles), granted=frozenset(granted | set(dev)),
                       denied=frozenset(denied))


ADMIN = StaffAccess(admin=True, team=True, roles=frozenset({"Admin"}))


class FakeStaffDB:
    """Just the staff table."""

    def __init__(self, members=None):
        self.members = members or {}
        self.written = []

    def _row(self, user_id):
        return self.members.setdefault(user_id, {
            "roles": [], "role_permissions": {}, "denied_commands": [], "created_at": None})

    async def get_user(self, user_id):
        return {"attributes": {"TEAM": bool(self._row(user_id)["roles"])}, "data": {}}

    async def get_staff_permissions(self, user_id):
        row = self._row(user_id)
        return {**row, "roles": normalize_roles(row["roles"])}

    async def set_staff_roles(self, user_id, roles, by):
        self._row(user_id)["roles"] = list(roles)
        self.written.append(("roles", user_id, list(roles)))

    async def set_role_permissions(self, user_id, role, nodes, by):
        self._row(user_id)["role_permissions"][role] = list(nodes)
        self.written.append(("nodes", user_id, list(nodes)))

    async def remove_staff_permissions(self, user_id):
        self.members.pop(user_id, None)
        self.written.append(("removed", user_id))

    async def set_attribute(self, *args):
        pass


def _bot(members=None, admins=()):
    db = FakeStaffDB(members)
    people = {uid: SimpleNamespace(id=uid, name=f"u{uid}", display_name=f"u{uid}",
                                   mention=f"<@{uid}>", bot=False)
              for uid in (STAFFER, OTHER, TARGET)}
    return SimpleNamespace(
        db=db, user=SimpleNamespace(id=42, display_name="Moddy"), app_id=None,
        is_developer=lambda uid: uid in admins,
        get_user=people.get, fetch_user=AsyncMock(side_effect=lambda uid: people[uid]),
        get_guild=lambda gid: None, get_cog=lambda name: None, guilds=[],
        staff_logger=SimpleNamespace(log_command=AsyncMock()), redis=None)


@pytest.fixture
async def router(monkeypatch):
    """A real router with every real command."""
    bot = _bot({STAFFER: {"roles": ["Manager"], "role_permissions": {}, "denied_commands": [],
                          "created_at": None}})
    monkeypatch.setattr(sp, "staff_permissions", sp.StaffPermissionManager(bot))
    router = StaffCommandsRouter(bot)
    await router.setup()
    return router


def _interaction(router, user_id=STAFFER, *, guild_id=None, message=None, values=None, locale="en-US"):
    state = SimpleNamespace(done=False)

    def answers(name):
        async def answer(*args, **kwargs):
            assert not state.done, "answered twice"
            state.done = True
            calls.append((name, args, kwargs))
        return answer
    calls = []
    return SimpleNamespace(
        client=router.bot, user=SimpleNamespace(id=user_id, name="x"), guild_id=guild_id, guild=None,
        channel=None, locale=locale, message=message, data={"values": values or []}, calls=calls,
        response=SimpleNamespace(is_done=lambda: state.done, defer=answers("defer"),
                                 send_message=answers("send_message"), send_modal=answers("send_modal"),
                                 edit_message=answers("edit_message")),
        followup=SimpleNamespace(send=AsyncMock()), original_response=AsyncMock(),
        edit_original_response=AsyncMock())


def _walk(node):
    for child in getattr(node, "children", None) or []:
        yield child
        yield from _walk(child)


def _ids(items):
    found = []
    for item in items:
        for leaf in [item, *_walk(item)]:
            custom_id = getattr(getattr(leaf, "item", leaf), "custom_id", None)
            if isinstance(custom_id, str) and custom_id.startswith("moddy:"):
                found.append(custom_id)
    return found


def _texts(view):
    return "\n".join(i.content for i in _walk(view) if isinstance(i, ui.TextDisplay))


# --------------------------------------------------------------------------- #
# Who may do what
# --------------------------------------------------------------------------- #

class TestRoles:
    def test_the_hub_is_nine_commands_and_dev(self, router):
        typed = {(c.command_type, c.name) for c in router.actions.values() if c.exposed}
        assert {name for kind, name in typed if kind is CommandType.STAFF} == HUB
        assert {group.name for group in router.groups} == {"team", "dev"}

    def test_every_developer_command_has_a_permission(self, router):
        real = {c.name for c in router.actions.values() if c.command_type is CommandType.DEV}
        assert real == set(DEVELOPER_COMMAND_PERMISSIONS)
        assert set(DEVELOPER_COMMAND_PERMISSIONS.values()) == set(DEVELOPER_PERMISSIONS)
        assert SENSITIVE_DEVELOPER_PERMISSIONS <= set(DEVELOPER_PERMISSIONS)

    def test_a_developer_starts_with_nothing(self):
        assert default_permissions("Dev") == []
        assert default_permissions("Support") == ROLE_PERMISSIONS_MAP["Support"]

    def test_an_unpicked_permission_is_refused(self):
        access = StaffAccess(team=True, roles=frozenset({"Moderator"}), granted=frozenset({"case_view"}))
        assert access.has_node("case_view") and not access.has_node("global_sanction")

    def test_picks_count_only_for_a_held_role(self):
        picks = {"Moderator": ["case_view", "dev_code"], "Dev": ["dev_code"]}
        assert sp.granted_permissions(["Moderator"], picks) == {"case_view"}

    @pytest.mark.parametrize("role, opens, closed", [
        ("Manager", ["staff.send", "staff.site", "staff.automod", "m.staff", "mod.global.apply",
                     "m.stripe.refund", "m.badge"], ["d.sql", "d.stats"]),
        ("Moderator", ["staff.user", "staff.automod", "mod.case.create", "mod.global.apply", "mod.notif"],
         ["staff.send", "staff.site", "m.staff", "m.stripe.refund", "d.stats"]),
        ("Support", ["staff.user", "t.subscription", "m.stripe.refund", "m.refresh_subscription"],
         ["mod.case.create", "staff.send", "m.badge", "m.staff", "d.stats"]),
        ("Communication", ["staff.send", "staff.site", "m.banner.add", "m.redirect.add"],
         ["mod.case.create", "m.stripe.refund", "m.staff", "staff.automod", "d.stats"]),
        ("Dev", ["staff.user", "staff.members"],
         ["d.sql", "d.stats", "m.staff", "staff.send", "mod.case.create"]),
    ])
    def test_matrix(self, router, role, opens, closed):
        access = _access(role)

        def refused(identity):
            command = router.actions[identity]
            return access.refusal(command.command_type, command.name, command.permission)
        assert [i for i in opens if refused(i)] == []
        assert [i for i in closed if not refused(i)] == []

    def test_admin_may_run_everything(self, router):
        for command in router.actions.values():
            assert not ADMIN.refusal(command.command_type, command.name, command.permission)

    def test_a_developer_gets_only_what_was_picked(self):
        access = _access("Dev", dev=["dev_database"])
        assert not access.refusal(CommandType.DEV, "sql")
        assert access.refusal(CommandType.DEV, "eval") == "role"
        # Picks left behind by a role taken away open nothing.
        assert _access("Support").refusal(CommandType.DEV, "sql") == "role"

    def test_a_denial_recorded_under_the_old_name_still_holds(self):
        access = _access("Communication", denied=["com.send"])
        assert access.refusal(CommandType.STAFF, "send", "broadcast") == "denied"

    def test_outside_the_team(self):
        assert StaffAccess().refusal(CommandType.STAFF, "user") == "not_staff"

    def test_former_roles_are_translated(self):
        assert normalize_roles(["Supervisor_Mod", "Supervisor_Sup"]) == ["Team_Manager"]
        assert normalize_roles(["Supervisor_Com", "Developer", "Admin"]) == \
            ["Community_Manager", "Dev", "Admin"]
        assert normalize_roles(["nonsense"]) == []

    async def test_who_may_edit_whom(self, monkeypatch):
        row = lambda role: {"roles": [role], "role_permissions": {}, "denied_commands": []}  # noqa: E731
        bot = _bot({1: row("Manager"), 2: row("Manager"), 3: row("Dev"), 4: row("Support")}, admins={9})
        perms = sp.StaffPermissionManager(bot)
        assert await perms.can_modify_user(1, 4)
        assert not await perms.can_modify_user(1, 2)      # another manager
        assert not await perms.can_modify_user(1, 1)      # oneself
        assert await perms.can_modify_user(1, 3)          # a developer, a member like any other
        assert not await perms.can_modify_user(1, 9)      # the developer team
        assert not await perms.can_modify_user(3, 4)      # a developer runs nobody
        assert await perms.can_modify_user(9, 3)
        assert await perms.can_assign_role(1, StaffRole.SUPPORT)
        assert not await perms.can_assign_role(1, StaffRole.DEV)
        assert await perms.can_assign_role(9, StaffRole.DEV)
        assert await perms.can_assign_role(9, StaffRole.ADMIN)
        assert not await perms.can_assign_role(1, StaffRole.ADMIN)


# --------------------------------------------------------------------------- #
# The layout
# --------------------------------------------------------------------------- #

def _get(data, key):
    for part in key.split("."):
        data = data.get(part) if isinstance(data, dict) else None
    return data


class TestLayout:
    def test_every_button_points_to_something_real(self, router):
        for name, card in CARDS.items():
            assert card.command in router.actions, name
            for action in card.every_action():
                command = router.actions.get(action.command)
                assert command, action.key
                declared = {o.name for o in command.options}
                asked = {*action.ask, *action.fixed, *([action.option] if action.option else [])}
                assert asked <= declared, action.key
                missing = {o.name for o in command.options if o.required} - asked
                assert not missing, f"{action.key} never gives {missing}"

    def test_action_keys_are_unique(self):
        assert len(ACTIONS) == sum(len(list(card.every_action())) for card in CARDS.values())

    def test_every_action_command_is_reachable(self, router):
        """Nothing that could be typed before was lost on the way to buttons."""
        used = {a.command for a in ACTIONS.values()} | {c.command for c in CARDS.values()}
        assert {i for i, c in router.actions.items() if not c.exposed} - used == set()

    @pytest.mark.parametrize("locale", LOCALES)
    def test_every_text_exists(self, router, locale):
        with open(f"locales/{locale}.json", encoding="utf-8") as handle:
            data = json.load(handle)
        keys = {"staff.hub.back", "staff.hub.here_only"}
        for card in CARDS.values():
            for section in card.sections:
                keys.add(f"staff.hub.sections.{section.key}.label")
                keys |= {f"staff.hub.actions.{a.key}.hint" for a in section.actions}
            for action in card.every_action():
                keys.add(f"staff.hub.actions.{action.key}.label")
                if action.confirm:
                    keys.add(f"staff.hub.actions.{action.key}.hint")
                options = {o.name: o for o in router.actions[action.command].options}
                for name in action.ask:
                    keys |= {f"staff.hub.options.{name}", f"staff.hub.option_hints.{name}"}
                    keys |= {f"staff.hub.choices.{c}" for c in options[name].choices or ()}
        keys |= {f"staff.team.help.lines.{name}" for name in HUB}
        keys |= {f"staff.permissions.{node}" for nodes in ROLE_PERMISSIONS_MAP.values() for node in nodes}
        keys |= {f"staff.roles.{role.value.lower()}.{part}" for role in StaffRole for part in ("name", "summary")}
        keys |= {f"staff.common.permission_denied.reasons.{r}" for r in ("not_staff", "role", "denied", "database")}
        missing = sorted(k for k in keys if not isinstance(_get(data, k), str))
        assert missing == [], " ".join(missing)

    @pytest.mark.parametrize("locale", LOCALES)
    def test_everything_fits(self, router, locale):
        """Discord: 100 characters per custom_id, 5 buttons per row, 5 fields per form."""
        for name, card in CARDS.items():
            target = str(BIG) if len(name) < 12 else "-"
            views = [cards.home_items(router, ADMIN, name, target, BIG, locale, BIG)]
            views += [cards.section_items(router, ADMIN, name, s, target, BIG, locale, BIG)
                      for s in card.sections]
            for items in views:
                assert all(len(i) <= 100 for i in _ids(items))
            for section in card.sections:
                view = ui.LayoutView()
                for item in cards.section_items(router, ADMIN, name, section, target, BIG, locale, BIG):
                    view.add_item(item)
                assert view.total_children_count <= 30 and view.content_length() <= 1500
        for action in ACTIONS.values():
            assert len(action.ask) <= 5
            if action.ask:
                form = cards.ActionForm(router, action, str(BIG), locale)
                assert len(form.children) == len(action.ask)
        # A reference is a uuid: the longest target there is.
        for name in ("global", "notif", "altguard"):
            items = cards.home_items(router, ADMIN, name, "0" * 36, BIG, locale, None)
            assert all(len(i) <= 100 for i in _ids(items))


# --------------------------------------------------------------------------- #
# Clicks
# --------------------------------------------------------------------------- #

class TestCards:
    def test_only_what_one_may_use_is_shown(self, router):
        support = _ids(cards.home_items(router, _access("Support"), "user", str(TARGET), STAFFER, "en-US", None))
        assert any(":subscription:" in i for i in support)
        assert not any(":moderation:" in i or ":badges:" in i for i in support)
        assert not any("user_staff" in i for i in support)

    def test_what_only_works_there_is_announced(self, router):
        section = next(s for s in CARDS["server"].sections if s.key == "access")
        away = cards.section_items(router, ADMIN, "server", section, str(TARGET), STAFFER, "en-US", OTHER)
        here = cards.section_items(router, ADMIN, "server", section, str(TARGET), STAFFER, "en-US", TARGET)
        assert not any("server_config" in i for i in _ids(away))
        assert any("server_config" in i for i in _ids(here))

    async def test_a_card_belongs_to_who_opened_it(self, router):
        with pytest.raises(NotYours):
            await cards.start_action(_interaction(router, OTHER), ACTIONS["sub_view"], str(TARGET), STAFFER)

    async def test_a_role_taken_away_stops_the_button(self, router):
        router.bot.db.members[STAFFER]["roles"] = ["Communication"]
        interaction = _interaction(router)
        await cards.start_action(interaction, ACTIONS["user_cases"], str(TARGET), STAFFER)
        (name, _, kwargs), = interaction.calls
        assert name == "send_message" and kwargs["ephemeral"]
        assert "Your role does not open this" in _texts(kwargs["view"])

    async def test_a_form_asks_what_is_missing_then_runs(self, router):
        interaction = _interaction(router)
        action = ACTIONS["automod_term"]
        await cards.start_action(interaction, action, "-", STAFFER)
        (name, (form,), _), = interaction.calls
        assert name == "send_modal"

        ran = {}

        async def execute(ctx):
            ran.update(ctx.options)
        router.actions[action.command].execute = execute
        form.inputs["id"]._value = "12"
        await form.on_submit(_interaction(router))
        assert ran == {"kind": "term", "id": 12}

    async def test_a_form_refuses_what_is_not_a_number(self, router):
        form = cards.ActionForm(router, ACTIONS["automod_term"], "-", "en-US")
        form.inputs["id"]._value = "twelve"
        with pytest.raises(InvalidInput):
            await form.on_submit(_interaction(router))

    async def test_what_costs_something_is_confirmed_first(self, router):
        ran = []

        async def execute(ctx):
            ran.append(ctx.options)
        action = ACTIONS["sub_cancel_now"]
        router.actions[action.command].execute = execute
        interaction = _interaction(router)
        await cards.start_action(interaction, action, str(TARGET), STAFFER)
        assert ran == [] and interaction.calls[0][0] == "send_message"
        view = interaction.calls[0][2]["view"]
        await view.on_confirm(_interaction(router))
        assert ran and ran[0]["immediate"] is True and ran[0]["user"].id == TARGET

    async def test_a_section_opens_privately_and_leaves_the_card(self, router):
        interaction = _interaction(router, message=object())
        await cards.CardNavButton("user", "moderation", str(TARGET), STAFFER).callback(interaction)
        (name, _, kwargs), = interaction.calls
        assert name == "send_message" and kwargs["ephemeral"] is True
        assert "Moderation" in _texts(kwargs["view"])
        assert not any(":home:" in i for i in _ids(kwargs["view"].children))


# --------------------------------------------------------------------------- #
# Messages
# --------------------------------------------------------------------------- #

class TestMessages:
    def _message(self, author, content):
        return SimpleNamespace(content=content, guild=None, channel=None, id=5,
                               author=SimpleNamespace(id=author, bot=False, name="x"))

    async def _send(self, router, author, content):
        router.reply_with_tracking = AsyncMock()
        router.begin_command = lambda message: None
        await router.on_message(self._message(author, content))
        return router.reply_with_tracking

    async def test_help_by_mention(self, router):
        reply = await self._send(router, STAFFER, "<@42> t.help")
        text = _texts(reply.await_args.kwargs["view"])
        assert "t.user" in text and "d.eval" not in text      # a manager has no /dev

    @pytest.mark.parametrize("content", ["<@42> help", "<@42> user 123", "<@42> hello"])
    async def test_a_bare_word_is_left_to_the_text_commands(self, router, content):
        """``/help`` and ``/user`` are text commands: staff must not answer too."""
        (await self._send(router, STAFFER, content)).assert_not_awaited()

    async def test_outside_the_team_is_refused(self, router):
        reply = await self._send(router, OTHER, "<@42> t.help")
        assert "/team user" not in _texts(reply.await_args.args[1])


# --------------------------------------------------------------------------- #
# The member panel
# --------------------------------------------------------------------------- #

class TestMemberPanel:
    @pytest.fixture(autouse=True)
    def _quiet(self, monkeypatch):
        from staff.commands.manage import staff as panel
        self.panel, self.told = panel, AsyncMock()
        monkeypatch.setattr(panel, "notify_staff_change", self.told)

    async def _pick(self, router, cls, values, by=STAFFER, target=TARGET):
        interaction = _interaction(router, by, values=values)
        await cls(target, by).callback(interaction)
        return interaction

    async def test_a_manager_gives_a_role(self, router):
        interaction = await self._pick(router, self.panel.StaffPanelRolesSelect, ["Support"])
        assert router.bot.db.members[TARGET]["roles"] == ["Support"]
        self.told.assert_awaited_once()
        assert interaction.calls[0][0] == "edit_message"

    async def test_a_manager_cannot_make_a_developer(self, router):
        await self._pick(router, self.panel.StaffPanelRolesSelect, ["Dev"])
        assert router.bot.db.written == []
        shown = self.panel.StaffPanelRolesSelect(
            TARGET, STAFFER, grantable=await self.panel.grantable_roles(STAFFER))
        assert "Dev" not in [o.value for o in shown.item.options]

    async def test_no_role_left_leaves_the_team(self, router):
        router.bot.db._row(TARGET)["roles"] = ["Support"]
        await self._pick(router, self.panel.StaffPanelRolesSelect, [])
        assert ("removed", TARGET) in router.bot.db.written

    async def test_an_admin_picks_the_permissions_of_a_developer(self, router):
        router.bot.is_developer = lambda uid: uid == OTHER
        router.bot.db._row(TARGET)["roles"] = ["Dev"]
        await self._perms(router, "Dev", ["dev_database", "made_up"], by=OTHER)
        assert router.bot.db.members[TARGET]["role_permissions"]["Dev"] == ["dev_database"]

    async def test_a_forged_click_by_a_manager_picks_nothing(self, router):
        router.bot.db._row(TARGET)["roles"] = ["Support"]
        router.bot.db._row(TARGET)["roles"] = ["Dev"]
        await self._perms(router, "Dev", ["dev_database"])
        assert router.bot.db.written == []

    async def test_a_new_role_starts_with_its_permissions(self, router):
        await self._pick(router, self.panel.StaffPanelRolesSelect, ["Support"])
        picks = router.bot.db.members[TARGET]["role_permissions"]
        assert picks["Support"] == ROLE_PERMISSIONS_MAP["Support"]

    async def _perms(self, router, role, values, by=STAFFER):
        interaction = _interaction(router, by, values=values)
        await self.panel.StaffPanelPermsSelect(TARGET, by, role).callback(interaction)
        return interaction


# --------------------------------------------------------------------------- #
# find
# --------------------------------------------------------------------------- #

class TestFind:
    UUID = "0b8f8d3a-5a3b-4c55-9d6b-2f1f0a7f7c11"

    def _bot(self, **found):
        def reads(name):
            async def read(reference):
                return found.get(name)
            return read
        return SimpleNamespace(
            get_guild=lambda gid: object() if gid == TARGET else None, get_cog=lambda name: None,
            notifications=SimpleNamespace(get=reads("notif"), get_report=reads("report")),
            db=SimpleNamespace(**{name: reads(name) for name in (
                "list_group_cases", "get_altguard_verification", "get_case_by_reference",
                "get_error", "get_interserver_message")}))

    @pytest.mark.parametrize("text, found, expected", [
        (str(TARGET), {}, ("server", str(TARGET))),
        (f"<@{OTHER}>", {}, ("user", str(OTHER))),
        (UUID.upper(), {"notif": {"id": 1}}, ("notif", UUID)),
        (f"id: {UUID}", {"list_group_cases": [1]}, ("global", UUID)),
        (UUID, {"get_altguard_verification": {"id": 1}}, ("altguard", UUID)),
        (UUID, {}, None),
        ("a1b2c3d4", {"get_error": {"id": 1}}, ("error", "A1B2C3D4")),
        ("A1B2C3D4", {"get_interserver_message": {"id": 1}}, ("interserver", "A1B2C3D4")),
        ("whatever this is", {}, None),
    ])
    async def test_an_id_leads_to_its_card(self, text, found, expected):
        from staff.commands.hub.find import identify
        assert await identify(self._bot(**found), text) == expected

    async def test_a_case_reference(self):
        from staff.commands.hub.find import identify
        from utils.moderation_cases import REFERENCE_ALPHABET, REFERENCE_LENGTH
        reference = REFERENCE_ALPHABET[:REFERENCE_LENGTH]
        assert await identify(self._bot(get_case_by_reference={"id": 1}), f"#{reference.lower()}") \
            == ("case", reference)

    async def test_an_unreadable_table_does_not_stop_the_search(self):
        from staff.commands.hub.find import identify
        bot = self._bot(get_interserver_message={"id": 1})

        async def down(code):
            raise RuntimeError("down")
        bot.db.get_error = down
        assert await identify(bot, "A1B2C3D4") == ("interserver", "A1B2C3D4")


async def test_help_lists_every_button_by_role_and_fits(router, monkeypatch):
    """An Admin sees every button of every card, under Discord's 4000 characters."""
    router.reply_with_tracking = AsyncMock()
    router.begin_command = lambda message: None
    from utils import staff_badges
    monkeypatch.setattr(staff_badges, "_loaded", {
        name: f"<:{name}:1234567890123456789>"
        for name in staff_badges.ROLE_BADGE_NAMES.values()})     # as long as in production
    router.load_access = AsyncMock(return_value=ADMIN)
    message = SimpleNamespace(content="<@42> t.help", guild=None, channel=None, id=5,
                              author=SimpleNamespace(id=STAFFER, bot=False, name="x"))
    await router.on_message(message)
    view = router.reply_with_tracking.await_args.kwargs["view"]
    text = _texts(view)
    assert "t.user" in text and "d.eval" in text and "/team user" not in text
    from staff.framework.typed import TYPED, typed_words
    for action in ACTIONS.values():
        label = t(f"staff.hub.actions.{action.key}.label", locale="en-US")
        shown = (typed_words(router.actions[action.command])
                 if action.command in TYPED else label)
        assert shown in text, action.key
    assert view.content_length() <= 3900


class TestTypedActions:
    """The card actions kept as typed commands (staff/framework/typed.py)."""

    async def test_each_one_is_reachable_by_message(self, router):
        from staff.framework.typed import TYPED, typed_words
        for identity in TYPED:
            command = router.actions[identity]
            prefix, _, rest = typed_words(command).partition(".")
            assert router.message_index[(prefix, rest)] is command

    @pytest.mark.parametrize("content, identity, options", [
        ("<@42> mod.case view ABC123", "mod.case.view", {"reference": "ABC123"}),
        ("<@42> mod.global lift ABC123 wrong person", "mod.global.lift",
         {"target": "ABC123", "reason": "wrong person"}),
        (f"<@42> m.rank <@{TARGET}> support", "m.rank", {"role": "Support"}),
        (f"<@42> m.stripe cancel {TARGET} now", "m.stripe.cancel",
         {"user_id": str(TARGET), "immediate": True}),
        (f"<@42> mod.altguard link <@{TARGET}> 123", "mod.altguard.link",
         {"user": f"<@{TARGET}>", "guild": "123"}),
        # Written with dots, as the docs and the staff name them
        (f"<@42> mod.altguard.link <@{TARGET}> 123", "mod.altguard.link",
         {"user": f"<@{TARGET}>", "guild": "123"}),
        ("<@42> mod.case.view ABC123", "mod.case.view", {"reference": "ABC123"}),
    ])
    async def test_typed_arguments_reach_the_command(self, router, content, identity, options):
        router.load_access = AsyncMock(return_value=ADMIN)
        router._invoke = AsyncMock()
        router.begin_command = lambda message: None
        router.bot.get_user = lambda uid: SimpleNamespace(id=uid, bot=False)
        await router.on_message(SimpleNamespace(
            content=content, guild=None, channel=None, id=5,
            author=SimpleNamespace(id=STAFFER, bot=False, name="x")))
        command, ctx = router._invoke.await_args.args
        assert command.identity == identity
        assert {k: ctx.options[k] for k in options} == options
        if identity == "m.rank":
            assert ctx.options["user"].id == TARGET

    async def test_a_typed_action_keeps_its_permission(self, router):
        router.load_access = AsyncMock(return_value=StaffAccess(team=True))
        for written in ("m.stripe refund", "m.stripe.refund", "mod.altguard.link"):
            reply = await self._refused(router, f"<@42> {written} {TARGET}")
            reply.assert_awaited_once()
        router._invoke.assert_not_awaited()

    async def _refused(self, router, content):
        router._invoke = AsyncMock()
        router.reply_with_tracking = AsyncMock()
        router.begin_command = lambda message: None
        await router.on_message(SimpleNamespace(
            content=content, guild=None, channel=None, id=5,
            author=SimpleNamespace(id=STAFFER, bot=False, name="x")))
        return router.reply_with_tracking


def test_every_card_button_has_an_icon():
    for name, card in CARDS.items():
        for section in card.sections:
            assert section.emoji, (name, section.key)
        for action in card.every_action():
            assert action.emoji, (name, action.key)


async def test_joining_the_team_sends_the_welcome_dm():
    from utils.staff_welcome import welcome_staff_member
    send_dm = AsyncMock()
    bot = SimpleNamespace(user=SimpleNamespace(display_name="Moddy"),
                          get_user=lambda uid: SimpleNamespace(id=uid),
                          notifications=SimpleNamespace(send_dm=send_dm))
    await welcome_staff_member(bot, TARGET, ["Support"], STAFFER)
    kwargs = send_dm.await_args.kwargs
    assert "`@Moddy t.help`" in _texts(kwargs["view"])
    assert "Moddy Max" in _texts(kwargs["view"])
    assert f"moddy:staffpage:open:{TARGET}" in _ids(kwargs["view"].children)
    assert kwargs["source"].service_id == "moddy"


async def test_a_closed_dm_does_not_undo_the_rank():
    from utils.staff_welcome import welcome_staff_member
    bot = SimpleNamespace(user=None, get_user=lambda uid: SimpleNamespace(id=uid),
                          notifications=SimpleNamespace(send_dm=AsyncMock(side_effect=RuntimeError)))
    await welcome_staff_member(bot, TARGET, ["Support"], STAFFER)
