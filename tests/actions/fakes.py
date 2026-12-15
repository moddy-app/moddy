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
    """In-memory ``bot.db.actions`` (same methods as ``db/repositories/actions.py``)."""

    PENDING = ("pending_confirmation", "pending_approval")

    def __init__(self):
        self.runs = []

    async def insert_run(self, **row):
        from datetime import datetime, timezone

        row = dict(row)
        row["id"] = len(self.runs) + 1
        row.setdefault("created_at", datetime.now(timezone.utc))
        self.runs.append(row)
        return row["id"]

    def _get(self, run_id):
        for row in self.runs:
            if row.get("id") == run_id:
                return row
        return None

    async def get_run(self, run_id):
        row = self._get(run_id)
        return dict(row) if row is not None else None

    async def claim_run(self, run_id, from_status):
        row = self._get(run_id)
        if row is None or from_status not in self.PENDING or row.get("status") != from_status:
            return None
        row["status"] = "running"
        return dict(row)

    async def finish_run(self, run_id, *, status, result=None, refusal_reason=None,
                         approved_by=None, confirmed_by=None, snapshot=None):
        row = self._get(run_id)
        if row is None:
            return
        row["status"] = status
        if result is not None:
            row["result"] = result
        if snapshot is not None:
            row["snapshot"] = snapshot
        row["refusal_reason"] = refusal_reason
        if approved_by is not None:
            row["approved_by"] = approved_by
        if confirmed_by is not None:
            row["confirmed_by"] = confirmed_by
        row["resolved"] = True

    async def open_request_of(self, guild_id, user_id):
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        for row in reversed(self.runs):
            if (row.get("guild_id") == guild_id and row.get("requested_by") == user_id
                    and row.get("status") == "pending_approval"
                    and (row.get("expires_at") is None or row["expires_at"] > now)):
                return dict(row)
        return None

    async def set_approval_message(self, run_id, message_id):
        row = self._get(run_id)
        if row is not None:
            row["approval_message_id"] = message_id

    async def undone_by(self, run_id):
        for row in self.runs:
            if row.get("undo_of") == run_id and row.get("status") == "ok":
                return dict(row)
        return None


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
