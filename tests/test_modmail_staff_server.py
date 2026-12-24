"""The modmail answered from another server: members on one, staff on the other."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from modules.tickets import (
    MODMAIL_PANEL_ID, TicketsModule, clear_staff_side, normalize_config, presence_of,
    staff_side_added,
)
from services.ticket_service import TicketService
from tests.test_modmail import (
    ALICE, CHANNEL, GUILD, STAFF, Click, full_world, run, text_of, ticket,
)

HQ = 900  # where the staff are


def modmail(**over):
    return {'enabled': True, 'staff_guild_id': HQ, 'categories': [
        {'id': 'c_a', 'name': "Help", 'discord_category_id': 1, 'permissions': {'5': ['view']},
         'ping_role_ids': [5]}], **over}


def config(**over):
    return normalize_config({'modmail': modmail(**over)})


def role(rid, name, *, managed=False, default=False):
    return SimpleNamespace(id=rid, name=name, managed=managed, is_default=lambda: default)


def hq_guild(roles=3, categories=1, owner=STAFF):
    roles = [role(HQ, "@everyone", default=True), role(50, "Moddy", managed=True)] + [
        role(100 + i, f"Role {i}") for i in range(roles)]
    return SimpleNamespace(
        id=HQ, name="Staff HQ", owner_id=owner, roles=roles, unavailable=False,
        get_role={r.id: r for r in roles}.get, get_member=lambda _uid: None,
        fetch_member=AsyncMock(side_effect=discord.NotFound(
            SimpleNamespace(status=404, reason=""), "")),
        categories=[SimpleNamespace(id=700 + i, name=f"Cat {i}") for i in range(categories)])


# --------------------------------------------------------------------------- #
# Stored configuration
# --------------------------------------------------------------------------- #
def test_the_staff_server_is_kept_and_forgotten_with_its_ids():
    stored = config()['modmail']
    assert stored['staff_guild_id'] == HQ
    assert normalize_config({})['modmail']['staff_guild_id'] is None
    clear_staff_side(stored)
    category = stored['categories'][0]
    assert (category['discord_category_id'], category['permissions'],
            category['ping_role_ids']) == (None, {}, [])
    assert category['name'] == "Help"


def test_what_takes_rights_on_the_staff_server():
    before = config()['modmail']
    assert not staff_side_added(before, config()['modmail'], GUILD)
    # Members' side, or taking something away: no.
    after = config(enabled=False)['modmail']
    after['categories'][0].update(name="Other", allowed_role_ids=[9], permissions={})
    assert not staff_side_added(before, after, GUILD)
    for key, value in (('discord_category_id', 2), ('ping_role_ids', [6]),
                       ('permissions', {'5': ['admin']})):
        after = config()['modmail']
        after['categories'][0][key] = value
        assert staff_side_added(before, after, GUILD), key
    # Another server is a right to ask for, coming back here is not.
    assert staff_side_added(before, config(staff_guild_id=901)['modmail'], GUILD)
    assert not staff_side_added(before, config(staff_guild_id=None)['modmail'], GUILD)


def test_a_save_is_refused_without_rights_or_with_open_conversations():
    async def go():
        hq = hq_guild()
        opened = AsyncMock(return_value=0)
        bot = SimpleNamespace(get_guild={HQ: hq}.get, db=SimpleNamespace(
            count_open_modmails=opened))
        module = TicketsModule(bot, GUILD)

        async def attempt(before, after, actor):
            return await module.authorize_change(before, after, actor, "en-US")

        assert await attempt({}, config(), STAFF) is None
        assert "Manage Server" in await attempt({}, config(), ALICE)
        assert "Manage Server" in await attempt({}, config(), None)
        assert "not on that server" in await attempt({}, config(staff_guild_id=1234), STAFF)
        assert await attempt(config(), config(), ALICE) is None  # nothing changed over there
        opened.return_value = 2
        assert "still open" in await attempt(config(), config(staff_guild_id=None), STAFF)
        bot.get_guild = {901: hq}.get  # Moddy left the old one: nothing to close there
        assert await attempt(config(), config(staff_guild_id=901), STAFF) is None
        # Deleting the whole modmail stays possible.
        assert await attempt(config(), {}, ALICE) is None
    run(go())


def test_the_modmail_closes_when_moddy_left_the_staff_server():
    async def go():
        guilds = {HQ: hq_guild()}
        module = TicketsModule(SimpleNamespace(get_guild=guilds.get), GUILD)
        await module.load_config({'modmail': modmail()})
        assert module.modmail_active and module.command_hosts() == {HQ}
        guilds.clear()
        assert module.enabled and not module.modmail_active
    run(go())


def test_ticket_commands_follow_the_staff_server():
    from modules.module_manager import ModuleManager

    async def go():
        synced = []

        async def resync(gid):
            synced.append(gid)
        bot = SimpleNamespace(get_guild=lambda gid: SimpleNamespace(id=gid),
                              module_slash_commands={'tickets': []},
                              resync_module_commands=resync)
        manager = ModuleManager(bot)
        module = TicketsModule(bot, GUILD)
        manager.active_modules = {GUILD: {'tickets': module}}
        await module.load_config({'modmail': modmail()})
        await manager._sync_module_commands(GUILD, 'tickets')
        assert synced == [GUILD, HQ]
        await manager._sync_module_commands(GUILD, 'tickets')  # nothing new over there
        assert synced == [GUILD, HQ, GUILD]
        await module.load_config({'modmail': modmail(staff_guild_id=None)})
        await manager._sync_module_commands(GUILD, 'tickets')
        assert synced[-2:] == [GUILD, HQ]
    run(go())


# --------------------------------------------------------------------------- #
# A whole conversation over two servers
# --------------------------------------------------------------------------- #
def test_the_channel_is_over_there_and_everything_else_stays_home(monkeypatch):
    from utils.modmail_views import _on_ticket, _open
    w = full_world(monkeypatch)
    hq = SimpleNamespace(
        id=HQ, name="Staff HQ", unavailable=False, me=w.guild.me, filesize_limit=5,
        get_channel=w.guild.get_channel, get_role=lambda _r: None, get_member=lambda _u: None,
        create_text_channel=w.guild.create_text_channel)
    w.guild.get_channel = lambda _cid: None
    w.channel.guild = hq
    w.bot.get_guild = {GUILD: w.guild, HQ: hq}.get
    run(w.module.load_config({'modmail': modmail()}))
    logged = []

    async def log(guild, *_a, **_k):
        logged.append(guild.id)
    w.bot.tickets.post_ticket_log = log

    async def go():
        await w.member_says("hello")
        await _open(Click(w, next(x for x in w.dm.messages.values() if x.view)), GUILD, "c_a")
        row = w.db.tickets[CHANNEL]
        assert (row['guild_id'], row['channel_guild_id']) == (GUILD, HQ)
        assert w.channel.texts() == ["hello"]
        assert "Writing from** `Moddy HQ`" in text_of(w.channel.views()[0])
        assert "Staff HQ" not in text_of(w.dm.views()[-1])
        await w.staff_says("hi")
        assert w.dm.texts()[-1].endswith("hi")
        # One conversation at a time, wherever its channel is.
        again = Click(w, None)
        again.message = next(iter(w.dm.messages.values()))
        await _open(again, GUILD, "c_a")
        assert "Moddy HQ" in again.told[0]

        monkeypatch.setattr("utils.modmail_views._drop_buttons", lambda _i: asyncio.sleep(0))
        await _on_ticket(Click(w, None), 'close', CHANNEL)
        assert w.channel.deleted and logged == [GUILD]
        assert "Staff HQ" not in "".join(text_of(v) for v in w.dm.views())
    run(go())


# --------------------------------------------------------------------------- #
# People
# --------------------------------------------------------------------------- #
def person(uid, guild_id, *, admin=False, roles=()):
    member = MagicMock(spec=discord.Member)
    member.id, member.bot, member.mention = uid, False, f"<@{uid}>"
    member.guild = SimpleNamespace(id=guild_id)
    member.roles = [SimpleNamespace(id=r) for r in roles]
    member.guild_permissions = discord.Permissions(administrator=admin)
    return member


def test_somebody_of_the_members_server_joins_by_dm_only():
    row = {**ticket(), 'channel_guild_id': HQ, 'participants': [], 'participant_roles': []}
    category = config()['modmail']['categories'][0]
    # An administrator over there sees nothing here.
    outsider = person(77, GUILD, admin=True, roles=(5,))
    assert presence_of(outsider, category, row) is None
    assert TicketService.check_add(outsider, category, row, 'channel').message("en-US") \
        .startswith("<@77> is not on this server")
    assert TicketService.check_add(outsider, category, row, 'dm') is None
    assert presence_of(person(78, HQ, roles=(5,)), category, row)[0] == 'category'


def test_finding_somebody_by_name_or_id():
    async def go():
        known = person(123456789012345678, GUILD)
        known.name = "alice.b"
        home = SimpleNamespace(
            id=GUILD, get_member=lambda uid: known if uid == known.id else None,
            fetch_member=AsyncMock(side_effect=discord.NotFound(
                SimpleNamespace(status=404, reason=""), "")),
            query_members=AsyncMock(return_value=[SimpleNamespace(name="alice.bis", id=2), known]))
        hq = hq_guild()
        service = TicketService(SimpleNamespace(get_guild={GUILD: home, HQ: hq}.get))
        channel = SimpleNamespace(guild=hq)
        row = {**ticket(), 'channel_guild_id': HQ}
        for text in ("Alice.B", "@alice.b", str(known.id), f"<@{known.id}>"):
            assert await service.find_member(channel, row, text) is known, text
        assert await service.find_member(channel, row, "alice") is None
        # On both servers: their access is judged where the channel is.
        here = person(known.id, HQ)
        hq.get_member = lambda _uid: here
        assert await service.find_member(channel, row, "alice.b") is here
    run(go())


def test_the_form_asks_for_the_other_server_only_when_there_is_one():
    from utils.ticket_views import TicketParticipantsModal
    row = {**ticket(), 'participants': [], 'participant_roles': [], 'participant_info': {}}
    category = config()['modmail']['categories'][0]
    assert len(TicketParticipantsModal("en-US", row, category, None).children) == 4
    form = TicketParticipantsModal("en-US", row, category, None,
                                   home=SimpleNamespace(name="A" * 100))
    assert len(form.children) == 5  # what Discord allows


def test_a_remote_modmail_cannot_go_to_a_category_of_the_members_server():
    from services.ticket_service import TicketError

    async def go():
        module = TicketsModule(SimpleNamespace(get_guild=lambda _g: None), GUILD)
        await module.load_config({'panels': [{'id': 'p_a', 'categories': [
            {'id': 'c_z', 'name': "Z", 'discord_category_id': 1}]}], 'modmail': modmail()})
        service = TicketService(SimpleNamespace())
        category = module.modmail['categories'][0]
        row = {**ticket(), 'channel_guild_id': HQ}
        service.resolve = AsyncMock(return_value=(row, module.modmail, category))
        service.get_module = AsyncMock(return_value=module)
        service.require = lambda *_a: None
        with pytest.raises(TicketError) as refused:
            await service.move_ticket(SimpleNamespace(guild=None), None, 'p_a', 'c_z')
        assert refused.value.key.endswith('unknown_category')
    run(go())


# --------------------------------------------------------------------------- #
# /config
# --------------------------------------------------------------------------- #
def screens(side):
    from modules.configs.tickets_category_config import (
        CategoryCreateModal, CategoryOptionsModal, TicketCategoryConfigView,
        TicketPermissionsConfigView)
    from modules.configs.tickets_panel_config import TicketPanelConfigView
    entry = config()['modmail']
    entry['categories'][0]['permissions'] = {'101': ['view']}
    category = entry['categories'][0]
    bot = SimpleNamespace(get_channel=lambda cid: SimpleNamespace(id=cid, name="Support"),
                          get_guild=lambda _gid: side.guild)
    limits = {'premium': False, 'max_panels': 3, 'max_categories': 5}
    return SimpleNamespace(
        panel=TicketPanelConfigView(bot, GUILD, "en-US", entry, limits, side),
        category=TicketCategoryConfigView(bot, GUILD, "en-US", entry, category, side),
        staff=TicketPermissionsConfigView(bot, GUILD, "en-US", entry, category, side),
        create=CategoryCreateModal("en-US", None, side),
        options=CategoryOptionsModal("en-US", category, None, modmail=True, side=side))


def items(view):
    return [getattr(i, 'item', i) for i in view.walk_children()]


def native(view):
    return [i for i in items(view)
            if isinstance(i, (discord.ui.RoleSelect, discord.ui.ChannelSelect))]


def lists(view):
    return [i for i in items(view) if isinstance(i, discord.ui.Select)]


def test_no_native_select_and_no_mention_for_the_staff_server():
    from modules.configs.tickets_config import StaffSide
    s = screens(StaffSide(True, hq_guild(roles=130, categories=30), True))
    for view in (s.panel, s.category, s.staff, s.create, s.options):
        assert not native(view), view
    for view in (s.panel, s.category, s.staff):
        assert "<@&" not in text_of(view) and "<#" not in text_of(view)
        assert view.total_children_count <= 40 and view.to_components()
    assert "`@Role 1`" in text_of(s.category) and "`Staff HQ`" in text_of(s.panel)
    assert [len(x.options) for x in lists(s.category)] == [25, 5]
    assert [len(x.options) for x in lists(s.staff)] == [25] * 4
    shown = {o.label for x in lists(s.staff) for o in x.options}
    assert "Role 129" in shown and not {"@everyone", "Moddy"} & shown
    assert len(s.create.children) == 4


def test_without_rights_over_there_nothing_can_be_picked():
    from modules.configs.tickets_config import StaffSide
    for guild in (hq_guild(), None):
        s = screens(StaffSide(True, guild, False))
        for view in (s.category, s.staff, s.create, s.options):
            assert not native(view) and not lists(view), view
        notice = "manage the staff server" if guild else "no longer on"
        assert notice in text_of(s.category) and notice in text_of(s.staff)
        assert len(s.create.children) == 2 and s.options.ping_select is None


def test_an_empty_staff_server_does_not_break_the_forms():
    from modules.configs.tickets_config import StaffSide
    s = screens(StaffSide(True, hq_guild(roles=0, categories=0), True))
    assert len(s.create.children) == 2
    assert "no Discord category" in text_of(s.category)


def test_at_home_the_native_selects_stay():
    from modules.configs.tickets_config import LOCAL
    s = screens(LOCAL)
    assert native(s.category) and native(s.staff) and len(native(s.create)) == 2
    assert native(s.options)


def test_the_server_list_only_holds_servers_the_person_manages():
    from modules.configs.tickets_panel_config import StaffServerModal

    def guild(gid, owner, member=None):
        return SimpleNamespace(id=gid, name=f"G{gid}", owner_id=owner,
                               get_member=lambda _uid: member)
    boss = SimpleNamespace(guild_permissions=discord.Permissions(manage_guild=True))
    guest = SimpleNamespace(guild_permissions=discord.Permissions.none())
    bot = SimpleNamespace(guilds=[guild(GUILD, ALICE), guild(2, ALICE), guild(3, 0, boss),
                                  guild(4, 0, guest), guild(5, 0), guild(6, 0)])
    form = StaffServerModal(bot, "en-US", GUILD, ALICE, 6, None)
    assert [o.value for o in form.server_select.options] == ["here", "6", "2", "3"]
    assert [o.value for o in form.server_select.options if o.default] == ["6"]


@pytest.mark.parametrize("chosen, reset", [(HQ, False), (None, True), (901, True), (GUILD, True)])
def test_changing_the_server_forgets_the_old_one(monkeypatch, chosen, reset):
    import modules.configs.tickets_panel_config as screen
    saved = {}

    async def save(_bot, _gid, new, _actor, **_kw):
        saved.update(new)
        return True, None

    async def load(_bot, _gid):
        return config()
    monkeypatch.setattr(screen, "save_config", save)
    monkeypatch.setattr(screen, "load_config", load)
    monkeypatch.setattr(screen, "render_panel", AsyncMock())
    monkeypatch.setattr(screen, "ack", AsyncMock())
    run(screen._set_staff_server(SimpleNamespace(
        client=None, guild_id=GUILD, user=SimpleNamespace(id=1), locale="en-US"), chosen))
    entry = saved.get('modmail')
    if not reset:
        assert entry is None or entry['categories'][0]['permissions']
        return
    assert entry['staff_guild_id'] == (None if chosen == GUILD else chosen)
    assert entry['categories'][0]['discord_category_id'] is None
    assert entry['id'] == MODMAIL_PANEL_ID
