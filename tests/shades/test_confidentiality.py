"""shades/confidentiality.py — audiences and inclusion (P1-07, PLAN §8.8)."""

from __future__ import annotations

from types import SimpleNamespace

import discord
import pytest

from shades import confidentiality as conf
from shades.confidentiality import Audience, ChannelPerms, Overwrite, audience, is_included

G = 1000          # guild id = @everyone role id
STAFF, MEMBER, ADMIN, VIP = 1, 2, 3, 4
VIEW = conf.VIEW_CHANNEL
ADMIN_BIT = conf.ADMINISTRATOR
ALICE, BOB = 42, 43

ROLES = {G: VIEW, STAFF: VIEW, MEMBER: VIEW, ADMIN: ADMIN_BIT, VIP: 0}


def perms(cid, *overwrites, roles=None, parent=None, private=False):
    return ChannelPerms(cid, G, roles or ROLES, tuple(overwrites), owner_id=7, parent=parent,
                        private_thread=private)


def deny_everyone():
    return Overwrite(G, True, 0, VIEW)


def allow(target, role=True):
    return Overwrite(target, role, VIEW, 0)


def deny(target, role=True):
    return Overwrite(target, role, 0, VIEW)


GENERAL = audience(perms(10))
STAFF_CH = audience(perms(20, deny_everyone(), allow(STAFF)))
STAFF_2 = audience(perms(21, deny_everyone(), allow(STAFF)))
VIP_CH = audience(perms(22, deny_everyone(), allow(VIP)))


def test_admin_asks_in_general_what_was_said_in_staff():
    """The plan's example: #general readers could not read #staff."""
    assert not is_included(GENERAL, STAFF_CH)
    assert is_included(STAFF_CH, GENERAL)           # public → anywhere


def test_same_roles_are_included_and_more_roles_are_not():
    assert is_included(STAFF_2, STAFF_CH)
    assert not is_included(VIP_CH, STAFF_CH)
    both = audience(perms(23, deny_everyone(), allow(STAFF), allow(VIP)))
    assert not is_included(both, STAFF_CH)
    assert is_included(STAFF_CH, both)               # STAFF holders read "both"


def test_administrators_read_everything():
    admin_only = audience(perms(24, deny_everyone()))          # only admins (and owner)
    assert is_included(admin_only, STAFF_CH)
    assert ADMIN in admin_only.grant_roles and not admin_only.grants_everyone


def test_member_overwrites():
    alice_only = audience(perms(25, deny_everyone(), allow(ALICE, role=False)))
    assert not is_included(alice_only, STAFF_CH)               # Alice may not be staff
    with_alice = audience(perms(26, deny_everyone(), allow(STAFF), allow(ALICE, role=False)))
    assert is_included(alice_only, with_alice)
    # Bob denied in the origin could read dest through @everyone: not provable.
    general_minus_bob = audience(perms(27, deny(BOB, role=False)))
    assert not general_minus_bob.public
    assert not is_included(STAFF_CH, general_minus_bob)
    staff_minus_bob = audience(perms(28, deny_everyone(), allow(STAFF), deny(BOB, role=False)))
    assert is_included(staff_minus_bob, general_minus_bob)


def test_everyone_denied_then_role_allowed_and_role_deny():
    # Base view from MEMBER is removed by the @everyone deny: only STAFF grants.
    assert STAFF_CH.grant_roles - {ADMIN} == {STAFF}
    # A role deny makes the channel non-public even though @everyone sees it.
    no_vip = audience(perms(29, deny(MEMBER)))
    assert not no_vip.public
    assert not is_included(STAFF_CH, no_vip)


def test_never_more_permissive_than_discord_on_random_setups():
    """Brute force: for every member role set, readers(dest) ⊆ readers(origin)."""
    import itertools
    import random

    def can_view(p: ChannelPerms, roles, member_id):
        if member_id == p.owner_id:
            return True
        value = p.role_values[G]
        for r in roles:
            value |= p.role_values[r]
        if value & ADMIN_BIT:
            return True
        ows = {(o.target_id, o.is_role): o for o in p.overwrites}
        e = ows.get((G, True))
        if e:
            value = (value & ~e.deny) | e.allow
        d = a = 0
        for r in roles:
            o = ows.get((r, True))
            if o:
                d |= o.deny
                a |= o.allow
        value = (value & ~d) | a
        m = ows.get((member_id, False))
        if m:
            value = (value & ~m.deny) | m.allow
        return bool(value & VIEW)

    rng = random.Random(7)
    role_sets = [set(c) for n in range(4) for c in itertools.combinations((STAFF, MEMBER, VIP, ADMIN), n)]
    members = (ALICE, BOB, 50)

    def random_perms(cid):
        ows = []
        for target, role in ((G, True), (STAFF, True), (MEMBER, True), (VIP, True),
                             (ALICE, False), (BOB, False)):
            pick = rng.choice(("none", "none", "allow", "deny"))
            if pick == "allow":
                ows.append(allow(target, role))
            elif pick == "deny":
                ows.append(deny(target, role))
        roles = {G: rng.choice((0, VIEW)), STAFF: rng.choice((0, VIEW)),
                 MEMBER: rng.choice((0, VIEW)), VIP: 0, ADMIN: ADMIN_BIT}
        return ChannelPerms(cid, G, roles, tuple(ows), owner_id=7)

    checked = 0
    for _ in range(400):
        a = random_perms(1)
        b = random_perms(2)
        b = ChannelPerms(2, G, a.role_values, b.overwrites, owner_id=7)  # same guild roles
        if not is_included(audience(a), audience(b)):
            continue
        checked += 1
        for rs in role_sets:
            for m in members:
                if can_view(a, rs, m):
                    assert can_view(b, rs, m), (a, b, rs, m)
    assert checked > 10


def test_threads():
    parent = perms(30, deny_everyone(), allow(STAFF))
    public_thread = audience(perms(31, parent=parent))
    private_thread = audience(perms(32, parent=parent, private=True))
    parent_aud = audience(parent)
    assert is_included(public_thread, parent_aud)       # thread readers read the parent
    assert is_included(private_thread, parent_aud)
    assert is_included(parent_aud, public_thread)       # public thread = parent's readers
    assert not is_included(parent_aud, private_thread)  # nothing leaves a private thread
    assert not is_included(STAFF_2, private_thread)
    assert is_included(STAFF_2, public_thread)


def test_unknown_deleted_or_other_guild_is_never_included():
    assert not is_included(GENERAL, conf.unknown(99, G))
    assert not is_included(conf.unknown(99, G), GENERAL)
    assert not is_included(None, GENERAL)
    other = Audience.from_dict({**GENERAL.to_dict(), "guild_id": 5, "channel_id": 77})
    assert not is_included(other, GENERAL)


def test_audience_round_trips():
    again = Audience.from_dict(STAFF_CH.to_dict())
    assert again == STAFF_CH


def test_result_visible_in():
    mods = {**ROLES, STAFF: VIEW | discord.Permissions(moderate_members=True).value}
    staff = audience(perms(40, deny_everyone(), allow(STAFF), roles=mods))
    general = audience(perms(41, roles=mods))
    assert conf.result_visible_in(staff, "moderate_members")
    assert not conf.result_visible_in(general, "moderate_members")
    assert conf.result_visible_in(general, None)
    assert not conf.result_visible_in(conf.unknown(1), "moderate_members")
    assert not conf.result_visible_in(staff, "not_a_permission")


# --------------------------------------------------------------------------- #
# Discord adapter + cache
# --------------------------------------------------------------------------- #

def fake_guild():
    roles = [SimpleNamespace(id=rid, permissions=discord.Permissions(v)) for rid, v in ROLES.items()]
    return SimpleNamespace(id=G, roles=roles, owner_id=7)


def fake_channel(cid, guild, overwrites=None, type_name="text", parent=None, name="general",
                 members=()):
    return SimpleNamespace(id=cid, guild=guild, type=SimpleNamespace(name=type_name),
                           overwrites=overwrites or {}, parent=parent, name=name,
                           members=list(members))


def test_snapshot_reads_discord_overwrites():
    guild = fake_guild()
    everyone = discord.Object(id=G)
    staff = discord.Object(id=STAFF)
    ch = fake_channel(20, guild, {everyone: discord.PermissionOverwrite(view_channel=False),
                                  staff: discord.PermissionOverwrite(view_channel=True)})
    aud = audience(conf.snapshot(ch))
    assert aud.channel_id == 20 and not aud.grants_everyone and STAFF in aud.grant_roles
    thread = fake_channel(21, guild, type_name="private_thread", parent=ch)
    t_aud = audience(conf.snapshot(thread))
    assert t_aud.private_thread and t_aud.parent_id == 20


def test_snapshot_doubt_gives_unknown():
    assert conf.snapshot(None) is None
    orphan = fake_channel(5, fake_guild(), type_name="public_thread", parent=None)
    assert conf.snapshot(orphan) is None


def test_cache_computes_once_and_is_invalidated():
    cache = conf.AudienceCache()
    guild = fake_guild()
    ch = fake_channel(20, guild)
    first = cache.get(ch)
    cache.get(ch)
    assert cache.computed == 1 and first.public
    ch.overwrites = {discord.Object(id=G): discord.PermissionOverwrite(view_channel=False)}
    assert cache.get(ch).public                         # cached until an event
    cache.invalidate_channel(20)
    assert not cache.get(ch).public and cache.computed == 2
    cache.get(fake_channel(21, guild))
    cache.invalidate_guild(G)
    assert len(cache) == 0


async def test_cog_events_invalidate(fake_redis):
    from cogs.shades import ShadesListener

    guild = fake_guild()
    conf.audiences.clear()
    conf.audiences.get(fake_channel(20, guild))
    listener = ShadesListener(SimpleNamespace(redis=fake_redis))
    await listener.on_guild_role_update(None, SimpleNamespace(guild=guild))
    assert len(conf.audiences) == 0
    conf.audiences.get(fake_channel(20, guild))
    await listener.on_guild_channel_update(None, fake_channel(20, guild))
    assert len(conf.audiences) == 0
    conf.audiences.get(fake_channel(22, guild))
    await listener.on_thread_member_join(SimpleNamespace(thread_id=22))
    assert len(conf.audiences) == 0


def test_member_can_view_private_thread_needs_membership():
    class Ch:
        def __init__(self, type_name, members=()):
            self.type = SimpleNamespace(name=type_name)
            self.members = [SimpleNamespace(id=m) for m in members]

        def permissions_for(self, member):
            return SimpleNamespace(view_channel=True, manage_threads=False)

    alice = SimpleNamespace(id=ALICE)
    assert conf.member_can_view(Ch("text"), alice)
    assert not conf.member_can_view(Ch("private_thread"), alice)
    assert conf.member_can_view(Ch("private_thread", [ALICE]), alice)
    assert not conf.member_can_view(Ch("text"), None)


@pytest.mark.parametrize("name, staff", [
    ("staff", True), ("mod-chat", True), ("admins", True), ("équipe", True),
    ("général", False), ("memes", False), ("modding-help", False),
])
def test_staff_names(name, staff):
    assert conf.looks_like_staff(name) is staff


def test_staff_channels_visible_to_everyone():
    guild = fake_guild()
    public_staff = fake_channel(1, guild, name="staff")
    hidden_staff = fake_channel(2, guild, {discord.Object(id=G):
                                           discord.PermissionOverwrite(view_channel=False)},
                                name="mod-chat")
    other = fake_channel(3, guild, name="general")
    assert conf.staff_channels_visible_to_everyone([public_staff, hidden_staff, other]) == [1]


def test_config_panel_warns_about_public_staff_channels():
    from modules.configs.shades_config import ShadesConfigView

    guild = fake_guild()
    guild.channels = [fake_channel(1, guild, name="staff"), fake_channel(3, guild, name="general")]
    bot = SimpleNamespace(get_guild=lambda gid: guild if gid == G else None,
                          get_channel=lambda cid: None)
    view = ShadesConfigView(bot, G, 9, "fr", current_config={"state": "paused"})
    texts = [c.content for c in view.walk_children() if isinstance(c, discord.ui.TextDisplay)]
    warning = [x for x in texts if "<#1>" in x]
    assert warning and "<#3>" not in warning[0] and "staff" not in warning[0].split("<#1>")[0][-6:]
