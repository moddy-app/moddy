"""Small Discord stand-ins for the actions tests (P1-08)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Iterable, Optional

import discord

from actions.spec import ActionContext, Actor

GUILD = 900
OWNER = 1
ALICE = 10          # moderator-ish requester
BOB = 20            # plain member
BOT = 99
CHANNEL = 500


class Perms:
    """``discord.Permissions``-like: only the listed names are True."""

    def __init__(self, *allowed: str):
        self.allowed = set(allowed) | {"view_channel"}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return name in self.allowed or "administrator" in self.allowed


class Role:
    def __init__(self, role_id: int, position: int):
        self.id, self.position = role_id, position


class Member:
    def __init__(self, member_id: int, *, position: int = 1, perms: Iterable[str] = ()):
        self.id = member_id
        self.top_role = Role(member_id * 1000, position)
        self.guild_permissions = Perms(*perms)
        self.mention = f"<@{member_id}>"


class PartialMessage:
    def __init__(self, channel, message_id):
        self.channel, self.id = channel, message_id

    async def add_reaction(self, emoji):
        if self.channel.react_error is not None:
            raise self.channel.react_error
        self.channel.reactions.append((self.id, str(emoji)))


class Channel:
    def __init__(self, channel_id: int = CHANNEL, *, overrides: Optional[dict] = None):
        self.id = channel_id
        self.name = "general"
        self.overrides = overrides or {}       # member id -> Perms
        self.reactions = []
        self.sent = []
        self.react_error = None
        self.flags = SimpleNamespace(value=0)

    def permissions_for(self, member):
        return self.overrides.get(getattr(member, "id", None), member.guild_permissions)

    def get_partial_message(self, message_id):
        return PartialMessage(self, message_id)

    async def send(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(id=7000 + len(self.sent))


class Guild:
    def __init__(self, *members: Member, me: Optional[Member] = None, roles=()):
        self.id = GUILD
        self.name = "Test server"
        self.owner_id = OWNER
        self.member_count = 42
        self.created_at = datetime(2020, 5, 17, tzinfo=timezone.utc)
        self.me = me or Member(BOT, position=50, perms=("add_reactions", "read_message_history",
                                                        "send_messages", "manage_roles"))
        self.members = {m.id: m for m in members}
        self.members[self.me.id] = self.me
        self.roles = {r.id: r for r in roles}
        self.emojis = []
        self.channels = []
        self.default_role = Member(GUILD)

    def get_member(self, member_id):
        return self.members.get(member_id)

    def get_role(self, role_id):
        return self.roles.get(role_id)


class FakeActionsRepo:
    def __init__(self):
        self.runs = []

    async def insert_run(self, **row):
        self.runs.append(row)
        return len(self.runs)


def make_bot(*, modules: Optional[dict] = None, repo=None):
    tasks = []

    def spawn(coro, name=None):
        tasks.append(coro)

    active = {GUILD: {mid: SimpleNamespace(enabled=True, is_simulation=(state == "simulation"))
                      for mid, state in (modules or {}).items()}}
    return SimpleNamespace(db=SimpleNamespace(actions=repo or FakeActionsRepo()), spawn=spawn,
                           tasks=tasks, module_manager=SimpleNamespace(active_modules=active),
                           get_cog=lambda name: None)


async def drain(bot):
    while bot.tasks:
        await bot.tasks.pop(0)


def context(bot, guild, member, *, surface="shade", channel=None, **kwargs) -> ActionContext:
    return ActionContext(bot=bot, guild=guild, channel=channel or Channel(),
                         actor=Actor(surface=surface, member=member,
                                     user_id=getattr(member, "id", None)), **kwargs)
