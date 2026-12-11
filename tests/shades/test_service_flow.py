"""End to end, Discord and LLM simulated: call → gate → turn → send → turn recorded."""

from __future__ import annotations

import asyncio

import discord
import pytest

from gateway.errors import GatewayError
from services import shades_service
from shades import charter, conversations as conv, perception, wake
from shades.builtin import MODDY
from shades.prompt import prompt_version

from tests.shades.shade_fakes import (ALICE, BOT_ID, CHANNEL, FakeChannel, FakeLLM, FakeRepo,
                                      drain, http_error, make_bot, perceived, response)


async def nosleep(_):
    return None


async def yielding(text):
    async def reply(req):
        await asyncio.sleep(0.01)  # let the typing indicator run
        return response(text)
    return reply


async def call(bot, msg):
    await perception.push(bot.redis, msg)
    signal = wake.detect(msg, MODDY.wake_names(), BOT_ID)
    if signal is None:
        decision = await shades_service.on_message(bot, msg, sleep=nosleep)
    else:
        decision = await shades_service.on_wake(bot, msg, signal, sleep=nosleep)
    await drain(bot)
    return decision


async def test_called_by_name_answers_in_voice_and_records_the_turn(fake_redis):
    llm = FakeLLM(turn=[await yielding("Tranquille. Et toi, toujours debout ?")])
    bot = make_bot(fake_redis, llm)
    d = await call(bot, perceived(100, "Moddy, ça va ?"))
    assert d["outcome"] == "reply" and d["gate"]["reason"] == "strong"
    assert llm.by_role("gate") == []                       # strong: no AI in the gate
    sent = bot.channel.sent
    assert [s["content"] for s in sent] == ["Tranquille. Et toi, toujours debout ?"]
    assert sent[0]["allowed_mentions"].everyone is False and sent[0]["suppress_embeds"]
    assert bot.channel.typing_calls >= 1

    # The conversation exists and knows the shade's message.
    convs = await conv.load(fake_redis, CHANNEL)
    assert len(convs) == 1 and convs[0].shade_message_ids == d["sent"]
    assert convs[0].turn_count == 1

    (turn,) = bot.db.shades.turns
    assert turn["outcome"] == "reply" and turn["kind"] == "reply"
    assert turn["prompt_version"] == prompt_version(MODDY)
    assert turn["charter_version"] == charter.version()
    assert turn["catalog_version"] == "cat-1" and turn["cost_micros"] == 10
    assert turn["model"] == "fake-1" and turn["tokens_cached"] == 50
    assert turn["conversation_id"] == convs[0].id
    assert turn["input_data"]["messages"][0]["role"] == "system"
    assert turn["output_data"]["final"] == "Tranquille. Et toi, toujours debout ?"
    assert turn["verdicts"]["send"]["status"] == "sent"
    assert (turn["expires_at"] - __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc)).days in (4, 5)


async def test_talking_about_the_shade_goes_through_the_gate(fake_redis):
    llm = FakeLLM(gate=['{"addressed": false, "confidence": 0.9}'])
    bot = make_bot(fake_redis, llm)
    d = await call(bot, perceived(100, "le bot moddy est cool"))
    assert d["gate"]["used_llm"] and d["outcome"] == "gate_not_addressed"
    assert llm.by_role("turn") == [] and bot.channel.sent == []
    assert bot.channel.typing_calls == 0          # never typing during the gate
    assert bot.db.shades.turns == []              # a gate refusal is not a turn


async def test_ambiguous_but_addressed_gets_an_answer(fake_redis):
    llm = FakeLLM(gate=['{"addressed": true, "confidence": 0.9}'], turn=["merci, je sais"])
    bot = make_bot(fake_redis, llm)
    d = await call(bot, perceived(100, "franchement j'aime bien moddy"))
    assert d["outcome"] == "reply" and bot.channel.sent[0]["content"] == "merci, je sais"


async def test_provider_down_one_short_phrase_then_silence(fake_redis):
    llm = FakeLLM(turn=[GatewayError("down"), GatewayError("down")])
    bot = make_bot(fake_redis, llm)
    await call(bot, perceived(100, "Moddy, ça va ?"))
    await call(bot, perceived(101, "Moddy, t'es là ?"))
    assert len(bot.channel.sent) == 1                       # one phrase only
    assert "GatewayError" not in bot.channel.sent[0]["content"]
    assert [t["outcome"] for t in bot.db.shades.turns] == ["error", "error"]


async def test_discord_refusal_does_not_crash(fake_redis):
    bot = make_bot(fake_redis, FakeLLM(turn=["salut"]),
                   channel=FakeChannel(send_error=http_error(discord.Forbidden)))
    d = await call(bot, perceived(100, "Moddy, ça va ?"))
    assert d["outcome"] == "error" and d["sent"] == []
    assert bot.db.shades.turns[0]["verdicts"]["send"]["status"] == "forbidden"
    assert await conv.load(fake_redis, CHANNEL) == []      # no conversation started


async def test_missing_permission_spends_nothing(fake_redis):
    llm = FakeLLM(turn=["salut"])
    bot = make_bot(fake_redis, llm, channel=FakeChannel(denied={"send_messages"}))
    d = await call(bot, perceived(100, "Moddy, ça va ?"))
    assert d["outcome"] == "cannot_speak" and llm.requests == []


async def test_blocked_output_is_recorded_not_sent(fake_redis):
    output_only = lambda text, feature: {"harassment": 0.9} if feature == "shades.output" else {}
    bot = make_bot(fake_redis, FakeLLM(turn=["quelque chose"], moderation=output_only))
    d = await call(bot, perceived(100, "Moddy, dis un truc"))
    # P1-06: a short in-voice refusal, never the blocked text.
    assert d["outcome"] == "blocked_output"
    assert len(bot.channel.sent) == 1 and bot.channel.sent[0]["content"] in _refusals()
    assert "quelque chose" not in str(bot.channel.sent)
    assert bot.db.shades.blocks == []  # the member asked nothing wrong: not blamed
    turn = bot.db.shades.turns[0]
    assert turn["flagged"] and turn["flag_reason"] == "moderation"


def _refusals():
    from utils.i18n import t

    return {t("shades.voice.refuse", locale=loc) for loc in ("fr", "en-US")}


async def test_silence_is_recorded(fake_redis):
    bot = make_bot(fake_redis, FakeLLM(turn=["[silence]"]))
    d = await call(bot, perceived(100, "Moddy."))
    assert d["outcome"] == "silence" and bot.channel.sent == []
    assert bot.db.shades.turns[0]["outcome"] == "silence"


async def test_record_failure_never_affects_the_answer(fake_redis):
    bot = make_bot(fake_redis, FakeLLM(turn=["salut"]), repo=FakeRepo(fail=True))
    d = await call(bot, perceived(100, "Moddy, ça va ?"))
    assert d["outcome"] == "reply" and len(bot.channel.sent) == 1


async def test_follow_up_in_the_conversation_is_answered(fake_redis):
    llm = FakeLLM(turn=["oui ?", "le tournoi c'est samedi"],
                  gate=['{"addressed": true, "confidence": 0.8}'])
    bot = make_bot(fake_redis, llm)
    await call(bot, perceived(100, "Moddy ?"))
    d = await call(bot, perceived(101, "c'est quand le tournoi ?"))  # attentive, no name
    assert d["reason"] == "attentive" and d["outcome"] == "reply"
    user = llm.by_role("turn")[1].messages[1].content
    assert "oui ?" in user                      # the shade's previous words are in context


async def test_no_redis_no_answer():
    bot = make_bot(None, FakeLLM(turn=["salut"]))
    msg = perceived(100, "Moddy, ça va ?")
    d = await shades_service.on_wake(bot, msg, wake.detect(msg, ("Moddy",), BOT_ID),
                                     sleep=nosleep)
    assert d["outcome"] == "no_redis" and bot.channel.sent == []


async def test_language_follows_the_requester(fake_redis):
    from types import SimpleNamespace

    llm = FakeLLM(turn=["Mir geht's gut."])
    bot = make_bot(fake_redis, llm)

    async def detect(text):
        return SimpleNamespace(language="de", confidence=0.99)
    bot.translate_button = SimpleNamespace(detect=detect)
    await call(bot, perceived(100, "Moddy, wie geht's dir heute?"))
    assert "answer in German" in llm.by_role("turn")[0].messages[1].content


async def test_a_refused_access_gets_a_clear_card_and_the_team_the_reason(fake_redis):
    """403 from the provider (a key without the right): not "ask me again"."""
    from gateway.errors import APIUnavailableError, ProviderError
    from shades import errors

    errors.reset()
    body = '{"Message":"User ... is not authorized to perform: bedrock:InvokeModel"}'
    llm = FakeLLM(turn=[ProviderError("bedrock", 403, body), APIUnavailableError("bedrock")])
    bot = make_bot(fake_redis, llm)
    d = await call(bot, perceived(100, "Moddy, ça va ?"))
    assert d["outcome"] == "error"
    (card,) = bot.channel.sent
    assert "view" in card and not card.get("content")       # a Components V2 card
    text = str([c.content for c in card["view"].walk_children() if hasattr(c, "content")])
    assert "bedrock" not in text and "403" not in text       # no provider detail for members
    # The team has the provider's own answer, at the first failure.
    for coro in list(bot.tasks):
        await coro
    titles = [title for title, _ in bot.tech_logger.cards]
    assert "Shades provider refuses access" in titles
    lines = next(lines for title, lines in bot.tech_logger.cards
                 if title == "Shades provider refuses access")
    assert any("HTTP 403" in line and "not authorized" in line for line in lines)

    # Right after: no "is typing" that ends in nothing, the open circuit is
    # still the refusal, one card per channel only.
    typing_before = bot.channel.typing_calls
    await call(bot, perceived(101, "Moddy, t'es là ?"))
    assert bot.channel.typing_calls == typing_before
    assert len(bot.channel.sent) == 1
    assert bot.db.shades.turns[-1]["verdicts"]["error_kind"] == "config"
    errors.reset()


def test_errors_are_classified_config_or_transient():
    from gateway.errors import (APIUnavailableError, ConfigurationError, GatewayError,
                                ProviderError)
    from shades import errors

    errors.reset()
    assert errors.classify(APIUnavailableError("bedrock"), now=0.0)[0] == errors.TRANSIENT
    for status in (500, 503, 429, 400):
        assert errors.classify(ProviderError("bedrock", status, "x"), now=0.0)[0] == "transient"
    assert errors.classify(GatewayError("down"), now=0.0)[0] == errors.TRANSIENT
    kind, detail = errors.classify(ProviderError("bedrock", 403, "denied"), now=100.0)
    assert kind == errors.CONFIG and detail == "HTTP 403: denied"
    assert errors.classify(ConfigurationError("no role"), now=100.0)[0] == errors.CONFIG
    assert errors.config_failure_active(now=100.0 + errors.CONFIG_HOLD_S - 1)
    assert not errors.config_failure_active(now=100.0 + errors.CONFIG_HOLD_S + 1)
    # An open circuit right after a refusal is that refusal; much later, not.
    assert errors.classify(APIUnavailableError("bedrock"), now=200.0)[0] == errors.CONFIG
    assert errors.classify(APIUnavailableError("bedrock"),
                           now=100.0 + errors.CONFIG_MEMORY_S + 1)[0] == errors.TRANSIENT
    assert errors.classify(APIUnavailableError("openai"), now=200.0)[0] == errors.TRANSIENT
    errors.reset()


def test_the_refusal_card_exists_in_the_five_locales():
    from utils.i18n import t

    for locale in ("fr", "en-US", "es-ES", "pt-BR", "de"):
        for key in ("title", "body"):
            text = t(f"shades.provider_refused.{key}", locale=locale)
            assert text and not text.startswith("["), (locale, key)
