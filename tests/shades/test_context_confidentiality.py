"""Confidentiality applied before the prompt, and the private answer (P1-07, PLAN §8.8)."""

from __future__ import annotations

from types import SimpleNamespace

import discord
import pytest

from services import shades_service
from shades import confidentiality as conf
from shades import context as context_mod
from shades import prompt as prompt_mod
from shades.config import ShadesConfig
from shades.context import ContextBundle, ContextChunk
from tests.shades.shade_fakes import ALICE, CHANNEL, GUILD, FakeLLM, call_shade, make_bot, perceived
from utils.i18n import t

STAFF_CHANNEL = 20
SECRET = "on bannit Bob demain"


@pytest.fixture(autouse=True)
def fresh_audiences():
    conf.audiences.clear()
    yield
    conf.audiences.clear()


def chunk(origin, text="x", author=7, source="member", trusted=False):
    return ContextChunk(source, author, origin, 1, text, trusted)


def aud(cid, *, public=True, parent=None, private=False):
    if public:
        return conf.Audience(cid, GUILD, grants_everyone=True, public=True, parent_id=parent,
                             private_thread=private)
    return conf.Audience(cid, GUILD, grant_roles=frozenset({1}),
                         guaranteed_roles=frozenset({1}), parent_id=parent,
                         private_thread=private)


def run_filter(chunks, *, dest, audiences, can_view=lambda c: True, confidential=(),
               blind=(), private=False):
    return conf.filter_chunks(
        chunks, dest=dest, audience_of=audiences.get, requester_can_view=can_view,
        is_confidential=lambda c, p=None: c in confidential or p in confidential,
        is_blind=lambda c, p=None: c in blind or p in blind, private=private)


def test_filter_keeps_the_channel_and_what_it_may_see():
    dest = aud(CHANNEL)
    audiences = {CHANNEL: dest, 30: aud(30), STAFF_CHANNEL: aud(STAFF_CHANNEL, public=False)}
    out = run_filter([chunk(CHANNEL), chunk(30), chunk(STAFF_CHANNEL)], dest=dest,
                     audiences=audiences)
    assert [c.origin_channel_id for c in out.kept] == [CHANNEL, 30]
    assert out.reasons == {"audience": 1}


def test_confidential_never_leaves_even_to_an_identical_audience():
    dest = aud(21, public=False)
    audiences = {21: dest, STAFF_CHANNEL: aud(STAFF_CHANNEL, public=False)}
    out = run_filter([chunk(STAFF_CHANNEL)], dest=dest, audiences=audiences,
                     confidential={STAFF_CHANNEL})
    assert not out.kept and out.reasons == {"confidential": 1}
    # ... but the confidential channel's own conversation uses its messages.
    out = run_filter([chunk(STAFF_CHANNEL)], dest=audiences[STAFF_CHANNEL], audiences=audiences,
                     confidential={STAFF_CHANNEL})
    assert len(out.kept) == 1


def test_blind_unknown_requester_and_origin_less_chunks():
    dest = aud(CHANNEL)
    audiences = {CHANNEL: dest, 30: aud(30)}
    out = run_filter([chunk(30), chunk(99), chunk(None), chunk(None, trusted=True,
                                                                source="system_info")],
                     dest=dest, audiences=audiences, blind={30})
    assert [c.source for c in out.kept] == ["system_info"]
    assert out.reasons == {"blind": 1, "unknown": 1, "no_origin": 1}
    out = run_filter([chunk(30)], dest=dest, audiences=audiences, can_view=lambda c: False)
    assert out.reasons == {"requester": 1}       # the requester must see the origin (§8.4 g)


def test_private_mode_counts_only_the_requester():
    audiences = {STAFF_CHANNEL: aud(STAFF_CHANNEL, public=False)}
    out = run_filter([chunk(STAFF_CHANNEL)], dest=None, audiences=audiences, private=True)
    assert len(out.kept) == 1
    out = run_filter([chunk(STAFF_CHANNEL)], dest=None, audiences=audiences, private=True,
                     confidential={STAFF_CHANNEL})
    assert not out.kept


# --------------------------------------------------------------------------- #
# Through the service
# --------------------------------------------------------------------------- #

def staff_channel(guild):
    roles = [SimpleNamespace(id=GUILD, permissions=discord.Permissions(view_channel=True)),
             SimpleNamespace(id=1, permissions=discord.Permissions(view_channel=True))]
    guild.roles, guild.owner_id = roles, 7

    class Ch:
        id = STAFF_CHANNEL
        name = "staff"
        type = SimpleNamespace(name="text")
        overwrites = {discord.Object(id=GUILD): discord.PermissionOverwrite(view_channel=False),
                      discord.Object(id=1): discord.PermissionOverwrite(view_channel=True)}

        def __init__(self):
            self.guild = guild

        def permissions_for(self, member):
            return SimpleNamespace(view_channel=True, manage_threads=False)

    return Ch()


class Notifications:
    def __init__(self, delivered=True, forbidden=False):
        self.sent = []
        self.delivered, self.forbidden = delivered, forbidden

    async def send_dm(self, user, **kw):
        self.sent.append((user, kw))
        return SimpleNamespace(delivered=self.delivered, forbidden=self.forbidden)


def setup_bot(fake_redis, llm, monkeypatch, *, confidential=()):
    bot = make_bot(fake_redis, llm)
    staff = staff_channel(bot.guild)
    alice = SimpleNamespace(id=ALICE, send=None)  # .send must never be used (rule 11)
    bot.guild.get_channel_or_thread = lambda cid: {CHANNEL: bot.channel,
                                                   STAFF_CHANNEL: staff}.get(cid)
    bot.guild.get_member = lambda uid: alice if uid == ALICE else None
    bot.notifications = Notifications()
    settings = ShadesConfig(channels={"confidential": list(confidential)})
    import modules.shades as module
    monkeypatch.setattr(module, "cached_settings", lambda b, gid: settings)

    real = context_mod.build_context

    def build(conversation, ring, budget, **kw):
        bundle = real(conversation, ring, budget, **kw)
        bundle.chunks.append(ContextChunk("channel_preview", 7, STAFF_CHANNEL, 555,
                                          f"Mod: {SECRET}", False))
        return bundle

    monkeypatch.setattr(context_mod, "build_context", build)
    return bot


def prompt_texts(request):
    return "\n".join(m.content or "" for m in request.messages)


async def test_withheld_context_never_reaches_the_prompt(fake_redis, monkeypatch):
    llm = FakeLLM(turn=["salut !"])
    bot = setup_bot(fake_redis, llm, monkeypatch)
    d = await call_shade(bot, perceived(100, "Moddy, ils ont dit quoi en staff ?"))
    assert d["outcome"] == "reply" and d["withheld"] == {"audience": 1}
    text = prompt_texts(llm.by_role("turn")[0])
    assert SECRET not in text and prompt_mod.PRIVATE_NOTE in text


async def test_private_answer_goes_through_notifications(fake_redis, monkeypatch):
    llm = FakeLLM(turn=["[private]", f"En privé : {SECRET}."])
    bot = setup_bot(fake_redis, llm, monkeypatch)
    d = await call_shade(bot, perceived(100, "Moddy, ils ont dit quoi en staff ?"))
    assert d["outcome"] == "private"
    first, second = llm.by_role("turn")
    assert SECRET not in prompt_texts(first) and SECRET in prompt_texts(second)
    assert prompt_mod.PRIVATE_DM_NOTE in prompt_texts(second)
    (user, kw), = bot.notifications.sent
    assert user.id == ALICE
    source = kw["source"]
    assert source.service_id == "shades" and source.guild_id == GUILD
    assert source.kind.value == "service_guild"
    assert SECRET in kw["variables"]["answer"] and kw["content"].body == "{answer}"
    said = [m["content"] for m in bot.channel.sent]
    assert said == [t("shades.voice.private_sent", locale="fr")] or \
        said == [t("shades.voice.private_sent", locale="en-US")]
    assert all(SECRET not in s for s in said)                 # nothing leaks in the channel


async def test_closed_dms_are_said_without_revealing_anything(fake_redis, monkeypatch):
    llm = FakeLLM(turn=["[private]", f"En privé : {SECRET}."])
    bot = setup_bot(fake_redis, llm, monkeypatch)
    bot.notifications = Notifications(delivered=False, forbidden=True)
    d = await call_shade(bot, perceived(100, "Moddy, ils ont dit quoi en staff ?"))
    assert d["outcome"] == "silence"
    said = " ".join(m["content"] for m in bot.channel.sent)
    assert SECRET not in said
    assert said in (t("shades.voice.private_closed", locale="fr"),
                    t("shades.voice.private_closed", locale="en-US"))


async def test_confidential_origin_is_not_even_sent_privately(fake_redis, monkeypatch):
    llm = FakeLLM(turn=["[private]", "je ne sais pas"])
    bot = setup_bot(fake_redis, llm, monkeypatch, confidential=[STAFF_CHANNEL])
    await call_shade(bot, perceived(100, "Moddy, ils ont dit quoi en staff ?"))
    assert all(SECRET not in prompt_texts(r) for r in llm.by_role("turn"))


async def test_private_marker_is_ignored_when_nothing_was_withheld(fake_redis):
    llm = FakeLLM(turn=["[private]"])
    bot = make_bot(fake_redis, llm)
    bot.notifications = Notifications()
    d = await call_shade(bot, perceived(100, "Moddy, ça va ?"))
    # No DM, and the bare marker is never posted in the channel either (leak check).
    assert d["outcome"] != "private" and not bot.notifications.sent
    assert "[private]" not in (d.get("text") or "")


async def test_turn_record_lists_every_author_whose_words_reached_the_prompt(fake_redis,
                                                                             monkeypatch):
    llm = FakeLLM(turn=["ok"])
    bot = setup_bot(fake_redis, llm, monkeypatch)
    await call_shade(bot, perceived(100, "Moddy, ça va ?"))
    row = bot.db.shades.turns[-1]
    assert ALICE in row["participants"] and 7 in row["participants"]
