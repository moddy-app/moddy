"""Shared fakes for the P1-05 tests: LLM, Discord channel / guild, bot."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Callable, List, Optional, Union

import discord

from gateway.llm.types import LLMResponse, ModerationVerdict, Usage
from shades.perception import PerceivedMessage

GUILD = 111
CHANNEL = 10
BOT_ID = 999
ALICE, BOB, CAROL = 42, 43, 44


def perceived(message_id=100, content="Moddy, ça va ?", author_id=ALICE, author_name="Alice",
              created_at=None, channel_id=CHANNEL, reply_to_id=None, reply_to_author_id=None,
              mentions_bot=False, mentions_users=()):
    return PerceivedMessage(
        message_id=message_id, channel_id=channel_id, guild_id=GUILD, author_id=author_id,
        author_name=author_name, content=content,
        created_at=created_at if created_at is not None else message_id * 1000,
        channel_kind="text", reply_to_id=reply_to_id, reply_to_author_id=reply_to_author_id,
        mentions_bot=mentions_bot, mentions_users=tuple(mentions_users))


def response(text="", *, tool_calls=None, cost=10, tokens=(100, 20, 50), tier=1):
    return LLMResponse(text=text, tool_calls=tool_calls or [],
                       usage=Usage(input_tokens=tokens[0], output_tokens=tokens[1],
                                   cached_input_tokens=tokens[2]),
                       provider="fake", model="fake-1", cost_micros=cost, latency_ms=5,
                       tier=tier, catalog_version="cat-1")


Reply = Union[str, LLMResponse, Exception, Callable]


class FakeLLM:
    """``bot.gateway.llm`` stand-in. ``replies[role]`` is consumed in order."""

    def __init__(self, turn: Optional[List[Reply]] = None, gate: Optional[List[Reply]] = None,
                 summary: Optional[List[Reply]] = None, flagged=False, moderation_error=None,
                 tier=1, moderation=None):
        self.replies = {"turn": list(turn or []), "gate": list(gate or []),
                        "summary": list(summary or [])}
        self.requests = []
        self.moderated = []
        self.flagged = flagged
        self.moderation_error = moderation_error
        self.tier = tier
        #: P1-06: ``moderation(text, feature) -> dict categories`` (flagged when not empty)
        self.moderation = moderation
        self.features = []

    def by_role(self, role):
        return [r for r in self.requests if r.role == role]

    async def complete(self, req):
        self.requests.append(req)
        queue = self.replies.get(req.role) or []
        item = queue.pop(0) if queue else ""
        if callable(item) and not isinstance(item, LLMResponse):
            item = await item(req)
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, LLMResponse) else response(item)

    async def moderate(self, text, **kw):
        self.moderated.append(text)
        self.features.append(kw.get("feature"))
        if self.moderation_error:
            raise self.moderation_error
        if self.moderation is not None:
            categories = self.moderation(text, kw.get("feature")) or {}
            return ModerationVerdict(flagged=bool(categories), categories=categories,
                                     provider="fake", model="mod-1")
        return ModerationVerdict(flagged=self.flagged,
                                 categories={"harassment": 0.9} if self.flagged else {},
                                 provider="fake", model="mod-1")

    async def tier_state(self, guild_id):
        return SimpleNamespace(tier=self.tier)


class Perms:
    def __init__(self, **denied):
        self._denied = set(k for k, v in denied.items() if v is False)

    def __getattr__(self, name):
        return name not in self._denied


class FakeChannel:
    def __init__(self, channel_id=CHANNEL, *, denied=(), send_error=None, name="general",
                 guild=None):
        self.id = channel_id
        self.name = name
        self.guild = guild
        self.denied = set(denied)
        self.send_error = send_error
        self.sent = []
        self.typing_calls = 0
        self._next = 5000
        self.reactions = []
        self.react_error = None

    def permissions_for(self, member):
        return Perms(**{k: False for k in self.denied})

    async def send(self, **kwargs):
        if self.send_error is not None:
            raise self.send_error
        self._next += 1
        self.sent.append(kwargs)
        return SimpleNamespace(id=self._next)

    async def typing(self):
        self.typing_calls += 1

    def get_partial_message(self, message_id):
        channel = self

        class Partial:
            id = message_id

            async def add_reaction(self, emoji):
                if getattr(channel, "react_error", None) is not None:
                    raise channel.react_error
                channel.reactions.append((message_id, str(emoji)))

        return Partial()


def http_error(cls=discord.Forbidden, status=403):
    resp = SimpleNamespace(status=status, reason="x")
    return cls(resp, "nope")


from shades.eval.memdb import FakeRepo  # noqa: E402,F401 (re-exported)


def make_bot(redis, llm=None, *, channel=None, repo=None, available=True):
    guild = SimpleNamespace(id=GUILD, name="Test server", me=SimpleNamespace(id=BOT_ID),
                            features=[], preferred_locale="fr")
    channel = channel or FakeChannel(guild=guild)
    channel.guild = guild
    guild.get_channel_or_thread = lambda cid: channel if cid == channel.id else None
    tasks = []

    def spawn(coro, name=None):
        tasks.append(coro)

    gateway = SimpleNamespace(llm=llm, llm_available=lambda: available)
    bot = SimpleNamespace(redis=redis, user=SimpleNamespace(id=BOT_ID), gateway=gateway,
                          get_guild=lambda gid: guild if gid == GUILD else None,
                          db=SimpleNamespace(shades=repo or FakeRepo()), spawn=spawn,
                          tasks=tasks, channel=channel, guild=guild,
                          tech_logger=FakeTechLogger(), get_cog=lambda name: None)
    if isinstance(getattr(redis, "values", None), dict):
        redis.values.setdefault("shades:blocks:loaded", "1")  # block caches warmed
        redis.values.setdefault("shades:optout:loaded", "1")  # opt-out caches warmed
    return bot


class FakeTechLogger:
    def __init__(self):
        self.alerts = []
        self.cards = []

    async def log_shades_alert(self, title, lines):
        self.alerts.append((title, lines))

    async def log_shades_error(self, title, lines):
        self.cards.append((title, lines))


async def drain(bot):
    while bot.tasks:
        await bot.tasks.pop(0)


async def _nosleep(_):
    return None


async def call_shade(bot, msg):
    """Push ``msg`` to the ring, then run the service like the cog does."""
    from services import shades_service
    from shades import perception, wake
    from shades.builtin import MODDY

    await perception.push(bot.redis, msg)
    signal = wake.detect(msg, MODDY.wake_names(), BOT_ID)
    if signal is None:
        decision = await shades_service.on_message(bot, msg, sleep=_nosleep)
    else:
        decision = await shades_service.on_wake(bot, msg, signal, sleep=_nosleep)
    await drain(bot)
    return decision
