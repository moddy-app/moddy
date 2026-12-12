"""shades/gate.py: strong → yes without AI, ambiguous → gate role, cooldowns, pause."""

from __future__ import annotations

import json

from shades import gate
from shades.conversations import Attachment
from shades.gate import GateSettings

from tests.shades.shade_fakes import ALICE, BOB, BOT_ID, CAROL, FakeLLM, perceived

S = GateSettings(channel_per_min=2, guild_per_min=3, notice_window_s=300)


def att(addressed, reason="call"):
    return Attachment("c1", addressed, reason, False)


async def run(llm, redis, msg=None, a=None, ring=(), tier=1, now=1_000_000.0, settings=S):
    return await gate.decide(llm=llm, redis=redis, perceived=msg or perceived(), attachment=a
                             or att("yes"), ring=list(ring), tier=tier, name="Moddy",
                             bot_user_id=BOT_ID, now=now, settings=settings)


async def test_strong_call_speaks_without_ai(fake_redis):
    llm = FakeLLM()
    d = await run(llm, fake_redis)
    assert d.speak and d.reason == "strong" and not d.used_llm
    assert llm.requests == []


async def test_not_called_never_speaks(fake_redis):
    llm = FakeLLM()
    d = await run(llm, fake_redis, a=att("no", "channel"))
    assert not d.speak and d.reason == "not_called" and llm.requests == []


async def test_ambiguous_asks_the_gate_role_in_english_json(fake_redis):
    llm = FakeLLM(gate=['{"addressed": true, "confidence": 0.9}'])
    d = await run(llm, fake_redis, msg=perceived(content="le bot moddy est cool"),
                  a=att("maybe", "call_new"))
    assert d.speak and d.used_llm and d.reason == "addressed"
    req = llm.by_role("gate")[0]
    assert req.response_format == "json" and req.json_schema == gate.GATE_SCHEMA
    assert "addressed to Moddy" in req.messages[0].content
    payload = json.loads(req.messages[1].content.split("\n", 1)[1])
    assert payload[-1] == {"author": "Alice", "text": "le bot moddy est cool", "last": True}
    assert llm.by_role("turn") == []


async def test_talking_about_the_shade_stays_silent(fake_redis):
    llm = FakeLLM(gate=['{"addressed": false, "confidence": 0.95}'])
    d = await run(llm, fake_redis, a=att("maybe", "call_new"))
    assert not d.speak and d.reason == "not_addressed"


async def test_threshold_raised_mid_exchange(fake_redis):
    ring = [perceived(1, "t'es où", ALICE), perceived(2, "chez moi", BOB),
            perceived(3, "ok j'arrive", ALICE), perceived(4, "grouille", BOB)]
    msg = perceived(5, "moddy il est lent aussi", ALICE)
    assert gate.in_exchange(ring, msg, bot_user_id=BOT_ID, settings=S)
    llm = FakeLLM(gate=['{"addressed": true, "confidence": 0.7}',
                        '{"addressed": true, "confidence": 0.7}'])
    d = await run(llm, fake_redis, msg=msg, a=att("maybe"), ring=ring)
    assert not d.speak and d.exchange and d.threshold == S.exchange_threshold
    d = await run(llm, fake_redis, msg=msg, a=att("maybe"), ring=ring[:2])
    assert d.speak and not d.exchange


def test_exchange_needs_exactly_two_people():
    ring = [perceived(1, "a", ALICE), perceived(2, "b", BOB), perceived(3, "c", CAROL),
            perceived(4, "d", ALICE)]
    assert not gate.in_exchange(ring, perceived(5, "x", BOB), bot_user_id=BOT_ID, settings=S)


async def test_gate_provider_failure_is_silence(fake_redis):
    for reply in (RuntimeError("down"), "not json", '{"addressed": "yes", "confidence": 2}'):
        d = await run(FakeLLM(gate=[reply]), fake_redis, a=att("maybe"))
        assert not d.speak
    assert gate.parse_gate('```json\n{"addressed": true, "confidence": 3}\n```') == (True, 1.0)


async def test_cooldown_one_notice_then_silence(fake_redis):
    llm = FakeLLM()
    outcomes = [await run(llm, fake_redis) for _ in range(5)]
    assert [o.speak for o in outcomes] == [True, True, False, False, False]
    assert [o.notice for o in outcomes[2:]] == ["cooldown", None, None]
    # Next minute: speaks again; the notice window still holds.
    later = await run(llm, fake_redis, now=1_000_000.0 + 61)
    assert later.speak


async def test_guild_cooldown_spans_channels(fake_redis):
    llm = FakeLLM()
    for i, ch in enumerate((1, 2, 3, 4)):
        d = await run(llm, fake_redis, msg=perceived(100 + i, channel_id=ch))
    assert not d.speak and d.reason == "cooldown"


async def test_pause_tier_one_notice_per_day(fake_redis):
    llm = FakeLLM()
    first = await run(llm, fake_redis, tier=5)
    second = await run(llm, fake_redis, tier=5)
    next_day = await run(llm, fake_redis, tier=5, now=1_000_000.0 + 86400)
    assert (first.notice, second.notice, next_day.notice) == ("pause", None, "pause")
    assert not first.speak and llm.requests == []


async def test_minimum_tier_ignores_attentive_without_call(fake_redis):
    d = await run(FakeLLM(), fake_redis, a=att("maybe", "attentive"), tier=4)
    assert not d.speak and d.reason == "not_called"


async def test_broken_redis_does_not_crash(broken_redis):
    d = await run(FakeLLM(), broken_redis)
    assert d.speak
    d = await run(FakeLLM(), broken_redis, tier=5)
    assert not d.speak and d.notice is None
