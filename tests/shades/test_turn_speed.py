"""Cheaper / faster turns with the same answers (2026-12-12).

- the request moderation started during the batch window is the one the turn
  awaits (one call, same verdict);
- the skills embedding is computed during the window;
- a request with tools gets a second cache point at the end of its messages;
- the chosen tools keep the declaration order (stable cached prefix).
"""

from __future__ import annotations

import asyncio

from actions import registry
from gateway.llm import bedrock_wire as wire
from gateway.llm.types import LLMRequest, ToolSpec
from shades import safety
from tests.shades.shade_fakes import (ALICE, GUILD, FakeLLM, call_shade, make_bot,
                                      perceived)

CACHE = {"cachePoint": {"type": "default"}}


# ------------------------------------------------------------- moderation shared

async def test_prewarmed_moderation_is_the_one_the_turn_uses(fake_redis):
    llm = FakeLLM()
    await safety.prewarm_request(llm, "bonjour toi", guild_id=GUILD, user_id=ALICE)
    v = await safety.check_request(llm, fake_redis, "bonjour toi", guild_id=GUILD,
                                   user_id=ALICE)
    assert v.allowed and llm.moderated == ["bonjour toi"]


async def test_in_flight_moderation_is_awaited_not_repeated(fake_redis):
    llm = FakeLLM()
    gate = asyncio.Event()
    inner = llm.moderate

    async def slow(text, **kw):
        await gate.wait()
        return await inner(text, **kw)
    llm.moderate = slow
    warm = asyncio.ensure_future(safety.prewarm_request(llm, "lent", guild_id=GUILD,
                                                        user_id=ALICE))
    await asyncio.sleep(0)
    check = asyncio.ensure_future(safety.check_request(llm, fake_redis, "lent",
                                                       guild_id=GUILD, user_id=ALICE))
    await asyncio.sleep(0)
    gate.set()
    await warm
    assert (await check).allowed and llm.moderated == ["lent"]


async def test_a_failed_prewarm_is_not_kept(fake_redis):
    llm = FakeLLM(moderation_error=RuntimeError("down"))
    await safety.prewarm_request(llm, "panne", guild_id=GUILD, user_id=ALICE)
    llm.moderation_error = None
    v = await safety.check_request(llm, fake_redis, "panne", guild_id=GUILD, user_id=ALICE)
    assert v.details["moderation"] == "ok" and llm.moderated == ["panne", "panne"]


async def test_another_client_never_reuses_a_verdict(fake_redis):
    first, second = FakeLLM(), FakeLLM(moderation=lambda t, f: {"illicit/violent": 0.9})
    await safety.prewarm_request(first, "même texte", guild_id=GUILD, user_id=ALICE)
    v = await safety.check_request(second, fake_redis, "même texte", guild_id=GUILD,
                                   user_id=ALICE)
    assert v.reason == "illegal_request" and second.moderated == ["même texte"]


async def test_a_called_turn_moderates_the_request_once(fake_redis):
    llm = FakeLLM(turn=["ça roule"])
    bot = make_bot(fake_redis, llm)
    msg = perceived(content="Moddy, ça va ?")
    await call_shade(bot, msg)
    assert llm.moderated.count("Moddy, ça va ?") == 1
    assert "shades.input" in llm.features


# ------------------------------------------------------------- skills embedding

async def test_skills_embedding_is_ready_before_the_turn(fake_redis, monkeypatch):
    from shades import skills

    calls = []

    async def suggest(bot, redis, text, readable, **kw):
        calls.append(text)
        return []
    monkeypatch.setattr(skills, "suggest", suggest)
    bot = make_bot(fake_redis, FakeLLM())
    guild = bot.get_guild(GUILD)
    channel = guild.get_channel_or_thread(perceived().channel_id)
    await skills.prewarm(bot, fake_redis, guild, channel, "comment je fais un event ?")
    assert calls == ["comment je fais un event ?"]


async def test_skills_prewarm_never_raises(fake_redis, monkeypatch):
    from shades import skills

    async def boom(*a, **kw):
        raise RuntimeError("x")
    monkeypatch.setattr(skills, "suggest", boom)
    await skills.prewarm(make_bot(fake_redis, FakeLLM()), fake_redis, None, None, "x")


# ------------------------------------------------------------- prompt cache

def _req(tools):
    return LLMRequest(role="turn", cache_hint="shade:v1", tools=tools, messages=[
        {"role": "system", "content": "PREFIX"},
        {"role": "user", "content": "CONTEXT"},
        {"role": "system", "content": "REMINDER"},
    ])


TOOL = ToolSpec(name="shades__react", description="react", parameters={"type": "object"})


def test_a_request_with_tools_caches_its_end_too():
    body = wire.build_converse_body(_req([TOOL]), max_output_tokens=100)
    assert body["system"][-1] == CACHE
    assert body["messages"][-1]["content"][-1] == CACHE
    cache_points = sum(1 for m in body["messages"] for b in m["content"] if "cachePoint" in b)
    assert cache_points == 1   # 2 in total: the provider allows 4


def test_no_tail_cache_point_without_tools_hint_or_caching():
    assert all("cachePoint" not in b
               for b in wire.build_converse_body(_req([]), max_output_tokens=100)
               ["messages"][-1]["content"])
    off = wire.build_converse_body(_req([TOOL]), max_output_tokens=100, prompt_cache=False)
    assert all("cachePoint" not in b for b in off["messages"][-1]["content"])
    switched = wire.build_converse_body(_req([TOOL]), max_output_tokens=100, tail_cache=False)
    assert all("cachePoint" not in b for b in switched["messages"][-1]["content"])
    assert switched["system"][-1] == CACHE   # the prefix point stays
    nohint = _req([TOOL]).model_copy(update={"cache_hint": None})
    assert all("cachePoint" not in b for b in wire.build_converse_body(
        nohint, max_output_tokens=100)["messages"][-1]["content"])


def test_tool_loop_follow_up_still_ends_with_one_cache_point():
    req = LLMRequest(role="turn", cache_hint="shade:v1", tools=[TOOL], messages=[
        {"role": "system", "content": "PREFIX"},
        {"role": "user", "content": "CONTEXT"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "name": "shades__react", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "{\"status\": \"ok\"}"},
    ])
    body = wire.build_converse_body(req, max_output_tokens=100)
    assert body["messages"][-1]["role"] == "user"
    assert body["messages"][-1]["content"][-1] == CACHE


# ------------------------------------------------------------- stable tool list

def test_same_tools_same_order_whatever_the_ranking():
    specs = registry.all_specs()
    a = registry.select_relevant(specs, "réagis avec un emoji", 6)
    b = registry.select_relevant(specs, "emoji réagis", 6, context="un emoji")
    index = {s.id: i for i, s in enumerate(specs)}
    for picked in (a, b):
        assert [index[s.id] for s in picked] == sorted(index[s.id] for s in picked)
    if {s.id for s in a} == {s.id for s in b}:
        assert [s.id for s in a] == [s.id for s in b]


# ------------------------------------------------------------- sticky tool list

class _Ctx:
    def __init__(self, channel=5, user=42):
        from types import SimpleNamespace
        self.guild = SimpleNamespace(id=1)
        self.channel = SimpleNamespace(id=channel)
        self.actor = SimpleNamespace(id=user)


def _pick(ctx, message, context=""):
    from actions.adapters import ai_tools
    specs = [s for s in registry.all_specs() if s.id not in ai_tools.EXTRA_TOOLS]
    return [s.id for s in ai_tools._stable_pick(ctx, specs, message, 8, context)]


def test_spare_tools_stay_the_same_from_one_turn_to_the_next():
    from actions.adapters import ai_tools
    ai_tools._STICKY.clear()
    ctx = _Ctx()
    first = _pick(ctx, "crée un rôle testeur", context="")
    # a chat message: nothing pointed, the previous list (roles tools) is kept
    assert _pick(ctx, "merci beaucoup", context="le rôle est créé") == first


def test_a_new_relevant_tool_replaces_the_list():
    from actions.adapters import ai_tools
    ai_tools._STICKY.clear()
    ctx = _Ctx()
    _pick(ctx, "merci")
    after = _pick(ctx, "crée un rôle testeur")
    assert any(i.startswith("roles.") for i in after)


def test_the_list_is_shared_in_a_channel_and_kept_by_another_channel():
    from actions.adapters import ai_tools
    ai_tools._STICKY.clear()
    roles = _pick(_Ctx(user=1), "crée un rôle testeur")
    assert _pick(_Ctx(user=2), "merci") == roles          # same channel, another member
    assert _pick(_Ctx(channel=6, user=1), "merci") != roles


def test_the_shades_own_words_never_force_a_new_list():
    from actions.adapters import ai_tools
    ai_tools._STICKY.clear()
    ctx = _Ctx()
    first = _pick(ctx, "salut")
    assert _pick(ctx, "ok cool", context="j'ai épinglé le message et créé le salon") == first


def test_a_tool_this_member_may_not_use_drops_the_kept_list():
    from actions.adapters import ai_tools
    ai_tools._STICKY.clear()
    specs = [s for s in registry.all_specs() if s.id not in ai_tools.EXTRA_TOOLS]
    first = ai_tools._stable_pick(_Ctx(user=1), specs, "crée un rôle testeur", 8, "")
    fewer = [s for s in specs if s.id != first[-1].id]
    again = ai_tools._stable_pick(_Ctx(user=2), fewer, "merci", 8, "")
    assert first[-1].id not in {s.id for s in again}


def test_a_chat_message_gets_no_spare_tool():
    from actions.adapters import ai_tools
    ai_tools._STICKY.clear()
    picked = _pick(_Ctx(), "tu vas bien aujourd'hui ?")
    always = {s.id for s in registry.all_specs() if s.always_offer}
    assert set(picked) == always
