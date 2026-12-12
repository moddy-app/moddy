"""A small Discord server for the server actions tests (P2-04).

Real ``discord.Permissions`` / ``PermissionOverwrite`` / ``ChannelType``;
``permissions_for`` follows Discord's order (base, @everyone overwrite, role
overwrites, member overwrite, administrator). Every write is recorded.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Dict, Iterable, List, Optional

import discord

from actions.spec import ActionContext, Actor
from shades.eval.memdb import FakeActionsRepo
from shades.eval.memredis import FakeRedis

GUILD = 900
OWNER = 1
ADMIN = 10           # Manage Channels + Manage Roles (+ a few), position 30
MOD = 11             # Manage Messages + Pin Messages, position 20
MEMBER = 20          # nothing special, position 1
BOT = 99             # position 50

GENERAL = 500
STAFF = 501          # named like a staff channel
GAMES = 600          # a category
SECRET = 700         # a private category (@everyone cannot see it)

ROLE_LOW = 4001      # position 5, nothing
ROLE_STAFF = 4002    # position 25, manage_messages (dangerous)
ROLE_TOP = 4003      # position 60, above the bot
ROLE_BOT = 4004      # managed (bot role)


def perms(*keys: str) -> discord.Permissions:
    p = discord.Permissions.none()
    for key in keys:
        setattr(p, key, True)
    return p


EVERYONE_PERMS = perms("view_channel", "send_messages", "read_message_history",
                       "add_reactions")


class Role:
    def __init__(self, guild, role_id: int, position: int, *, name: str = "",
                 permissions: Optional[discord.Permissions] = None, managed: bool = False,
                 mentionable: bool = False, hoist: bool = False, colour: int = 0):
        self.guild = guild
        self.id, self.position, self.managed = role_id, position, managed
        self.name = name or f"role-{role_id}"
        self.permissions = permissions or discord.Permissions.none()
        self.mentionable, self.hoist = mentionable, hoist
        self.colour = discord.Colour(colour)
        self.mention = f"<@&{role_id}>"
        self.edits: List[dict] = []
        self.deleted = False

    @property
    def members(self):
        return [m for m in self.guild.members.values() if self in m.roles]

    def __ge__(self, other):
        return self.position >= other.position

    def __lt__(self, other):
        return self.position < other.position

    def __hash__(self):
        return hash(("role", self.id))

    async def edit(self, *, reason=None, **kwargs):
        self.edits.append({"reason": reason, **kwargs})
        if self.guild.fail is not None:
            raise self.guild.fail
        for key, value in kwargs.items():
            setattr(self, key, value)

    async def delete(self, *, reason=None):
        self.guild.log.append(("delete_role", self.id, reason))
        self.deleted = True
        self.guild.roles.pop(self.id, None)


class Member:
    def __init__(self, guild, member_id: int, *, position: int = 1, keys: Iterable[str] = (),
                 roles: Iterable[Role] = ()):
        self.guild = guild
        self.id = member_id
        self.top_role = Role(guild, member_id * 1000, position)
        self._keys = tuple(keys)
        self.roles: List[Role] = list(roles)
        self.mention = f"<@{member_id}>"
        self.name = f"member-{member_id}"

    @property
    def guild_permissions(self) -> discord.Permissions:
        if self.id == self.guild.owner_id:
            return discord.Permissions.all()
        value = EVERYONE_PERMS.value | perms(*self._keys).value
        for role in self.roles:
            value |= role.permissions.value
        p = discord.Permissions(value)
        return discord.Permissions.all() if p.administrator else p

    def __hash__(self):
        return hash(("member", self.id))

    async def add_roles(self, role, *, reason=None):
        self.guild.log.append(("add_role", self.id, role.id, reason))
        if role not in self.roles:
            self.roles.append(role)

    async def remove_roles(self, role, *, reason=None):
        self.guild.log.append(("remove_role", self.id, role.id, reason))
        if role in self.roles:
            self.roles.remove(role)


class Message:
    def __init__(self, channel, message_id: int, content: str = "", author=None,
                 pinned: bool = False):
        self.channel, self.id, self.content, self.author = channel, message_id, content, author
        self.pinned = pinned

    async def pin(self, *, reason=None):
        if self.channel.pin_error is not None:
            raise self.channel.pin_error
        self.channel.guild.log.append(("pin", self.id, reason))
        self.pinned = True

    async def unpin(self, *, reason=None):
        self.channel.guild.log.append(("unpin", self.id, reason))
        self.pinned = False


class Channel:
    def __init__(self, guild, channel_id: int, name: str, *, kind=discord.ChannelType.text,
                 category_id: Optional[int] = None, position: int = 0):
        self.guild = guild
        self.id, self.name, self.type = channel_id, name, kind
        self.category_id = category_id
        self.position = position
        self.topic: Optional[str] = None
        self.nsfw = False
        self.slowmode_delay = 0
        self.last_message_id: Optional[int] = None
        self._overwrites: Dict = {}
        self.messages: Dict[int, Message] = {}
        self.sent: List[dict] = []
        self.pin_error = None
        self.parent_id = None

    @property
    def overwrites(self):
        return dict(self._overwrites)

    @property
    def channels(self):
        return [c for c in self.guild.channel_map.values() if c.category_id == self.id]

    @property
    def mention(self):
        return f"<#{self.id}>"

    def permissions_for(self, obj) -> discord.Permissions:
        if getattr(obj, "id", None) == self.guild.owner_id:
            return discord.Permissions.all()
        if isinstance(obj, Role):
            value = EVERYONE_PERMS.value | obj.permissions.value
            if discord.Permissions(value).administrator:
                return discord.Permissions.all()
            roles = [obj]
        else:
            base = obj.guild_permissions
            if base.administrator:
                return discord.Permissions.all()
            value = base.value
            roles = list(obj.roles)
        default = self.guild.default_role
        ow = self._overwrites.get(default)
        if ow is not None:
            allow, deny = ow.pair()
            value = (value & ~deny.value) | allow.value
        allow_all = deny_all = 0
        for role in roles:
            if role is default:
                continue
            ow = self._overwrites.get(role)
            if ow is not None:
                allow, deny = ow.pair()
                allow_all |= allow.value
                deny_all |= deny.value
        value = (value & ~deny_all) | allow_all
        if not isinstance(obj, Role):
            ow = self._overwrites.get(obj)
            if ow is not None:
                allow, deny = ow.pair()
                value = (value & ~deny.value) | allow.value
        return discord.Permissions(value)

    async def set_permissions(self, target, *, overwrite=None, reason=None):
        self.guild.log.append(("set_permissions", self.id, target.id, reason))
        if self.guild.fail is not None:
            raise self.guild.fail
        if overwrite is None or overwrite.is_empty():
            self._overwrites.pop(target, None)
        else:
            self._overwrites[target] = overwrite

    async def edit(self, *, reason=None, **kwargs):
        self.guild.log.append(("edit_channel", self.id, kwargs, reason))
        if self.guild.fail is not None:
            raise self.guild.fail
        for key, value in kwargs.items():
            if key == "category":
                self.category_id = getattr(value, "id", None)
            else:
                setattr(self, key, value)

    async def delete(self, *, reason=None):
        self.guild.log.append(("delete_channel", self.id, reason))
        if self.guild.fail is not None:
            raise self.guild.fail
        self.guild.channel_map.pop(self.id, None)

    async def fetch_message(self, message_id):
        try:
            return self.messages[message_id]
        except KeyError:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"),
                                   {"code": 10008, "message": "Unknown Message"}) from None

    async def send(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(id=8000 + len(self.sent))


def http_error(cls=discord.Forbidden, code: int = 50013, status: int = 403):
    return cls(SimpleNamespace(status=status, reason="x"), {"code": code, "message": "x"})


class Guild:
    def __init__(self):
        self.id = GUILD
        self.name = "Test server"
        self.owner_id = OWNER
        self.log: List[tuple] = []
        self.fail = None               # an exception every write raises (2FA, ...)
        self.next_id = 10_000
        self.default_role = Role(self, GUILD, 0, name="@everyone", permissions=EVERYONE_PERMS)
        self.roles: Dict[int, Role] = {GUILD: self.default_role}
        for role in (Role(self, ROLE_LOW, 5, name="Joueurs", mentionable=False),
                     Role(self, ROLE_STAFF, 25, name="Modos", permissions=perms("manage_messages")),
                     Role(self, ROLE_TOP, 60, name="Top"),
                     Role(self, ROLE_BOT, 49, name="Botrole", managed=True)):
            self.roles[role.id] = role
        self.me = Member(self, BOT, position=50, keys=(
            "manage_channels", "manage_roles", "pin_messages", "manage_messages",
            "mention_everyone", "embed_links", "read_message_history"))
        self.members: Dict[int, Member] = {m.id: m for m in (
            Member(self, OWNER, position=100),
            Member(self, ADMIN, position=30, keys=("manage_channels", "manage_roles",
                                                   "manage_messages", "pin_messages",
                                                   "mention_everyone", "embed_links")),
            Member(self, MOD, position=20, keys=("manage_messages", "pin_messages")),
            Member(self, MEMBER, position=1),
            self.me)}
        self.channel_map: Dict[int, Channel] = {}
        for channel in (Channel(self, GENERAL, "general"), Channel(self, STAFF, "staff"),
                        Channel(self, GAMES, "Jeux", kind=discord.ChannelType.category),
                        Channel(self, SECRET, "Secret", kind=discord.ChannelType.category)):
            self.channel_map[channel.id] = channel
        self.channel_map[STAFF]._overwrites[self.default_role] = discord.PermissionOverwrite(
            view_channel=False)
        self.channel_map[SECRET]._overwrites[self.default_role] = discord.PermissionOverwrite(
            view_channel=False)

    @property
    def channels(self):
        return list(self.channel_map.values())

    def get_channel(self, channel_id):
        return self.channel_map.get(channel_id)

    def get_member(self, member_id):
        return self.members.get(member_id)

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def _new_id(self) -> int:
        self.next_id += 1
        return self.next_id

    async def _create(self, kind, name, *, reason=None, category=None, overwrites=None,
                      position=None, topic=None, **kwargs):
        if self.fail is not None:
            raise self.fail
        channel = Channel(self, self._new_id(), name, kind=kind,
                          category_id=getattr(category, "id", None), position=position or 0)
        channel.topic = topic
        channel._overwrites = dict(overwrites or {})
        for key, value in kwargs.items():
            setattr(channel, "slowmode_delay" if key == "slowmode_delay" else key, value)
        self.channel_map[channel.id] = channel
        self.log.append(("create_channel", channel.id, kind.name, reason))
        return channel

    async def create_text_channel(self, name, *, news=False, **kwargs):
        kind = discord.ChannelType.news if news else discord.ChannelType.text
        return await self._create(kind, name, **kwargs)

    async def create_voice_channel(self, name, **kwargs):
        return await self._create(discord.ChannelType.voice, name, **kwargs)

    async def create_category(self, name, **kwargs):
        return await self._create(discord.ChannelType.category, name, **kwargs)

    async def create_role(self, *, name, reason=None, permissions=None, colour=None,
                          hoist=False, mentionable=False):
        if self.fail is not None:
            raise self.fail
        role = Role(self, self._new_id(), 1, name=name, permissions=permissions,
                    hoist=hoist, mentionable=mentionable,
                    colour=getattr(colour, "value", 0) or 0)
        self.roles[role.id] = role
        self.log.append(("create_role", role.id, reason))
        return role


class Moderation:
    """``services.module_config_actions._moderate`` stand-in."""

    def __init__(self, allowed: bool = True):
        self.allowed = allowed
        self.texts: List[str] = []

    async def __call__(self, ctx, text):
        from shades import safety

        self.texts.append(text)
        return safety.SafetyVerdict(self.allowed, "ok" if self.allowed else "moderation")


def make_bot(*, redis: bool = True):
    tasks = []

    def spawn(coro, name=None):
        tasks.append(coro)

    return SimpleNamespace(db=SimpleNamespace(actions=FakeActionsRepo()), spawn=spawn,
                           tasks=tasks, redis=FakeRedis() if redis else None,
                           module_manager=SimpleNamespace(active_modules={GUILD: {}}),
                           get_cog=lambda name: None, gateway=SimpleNamespace(llm=None))


async def drain(bot):
    while bot.tasks:
        await bot.tasks.pop(0)


def ctx_for(bot, guild: Guild, member_id: Optional[int] = ADMIN, *, surface: str = "slash",
            channel_id: int = GENERAL, **kwargs) -> ActionContext:
    member = guild.get_member(member_id) if member_id is not None else None
    if surface == "shade":
        kwargs.setdefault("via_shade", "moddy")
    return ActionContext(bot=bot, guild=guild, channel=guild.get_channel(channel_id),
                         actor=Actor(surface=surface, member=member, user_id=member_id),
                         **kwargs)
