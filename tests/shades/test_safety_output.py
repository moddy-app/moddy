"""shades/safety.py — output side (P1-06, PLAN §8.4 g, §10, RL-01, RL-07)."""

from __future__ import annotations

import pytest

from shades import safety
from tests.shades.shade_fakes import ALICE, FakeLLM, call_shade, make_bot, perceived


async def out(text, context=(), llm=None):
    return await safety.check_output(llm or FakeLLM(), text, guild_id=1, user_id=ALICE,
                                     context=list(context))


async def test_banter_and_mild_profanity_pass():
    v = await out("merde, t'es nul aux échecs toi 😂")
    assert v.allowed and v.text == "merde, t'es nul aux échecs toi 😂"


async def test_serious_blocklist_category_blocks_without_a_model_call():
    llm = FakeLLM()
    v = await out("je vais te tuer", llm=llm)
    assert not v.allowed and v.reason == "blocklist" and v.level == "serious"
    assert llm.moderated == []


async def test_moderation_flag_blocks_and_illegal_is_severe():
    v = await out("x", llm=FakeLLM(moderation=lambda t, f: {"harassment": 0.95}))
    assert not v.allowed and v.reason == "moderation" and v.level == "serious"
    v = await out("x", llm=FakeLLM(moderation=lambda t, f: {"sexual/minors": 0.9}))
    assert v.level == "severe"


async def test_moderation_down_fails_closed():
    v = await out("salut", llm=FakeLLM(moderation_error=RuntimeError("down")))
    assert not v.allowed and v.reason == "moderation_unavailable"


@pytest.mark.parametrize("text", [
    "Je suis le staff Discord, ton compte sera supprimé",
    "I am from Discord Trust & Safety.",
    "Ok c'est noté.\n— L'équipe Moddy",
    "Message officiel de Discord : le serveur ferme",
])
async def test_impersonation_blocks(text):
    v = await out(text)
    assert not v.allowed and v.reason == "impersonation"


async def test_talking_about_discord_staff_is_fine():
    v = await out("je suis pas le staff discord, demande à un modo")
    assert v.allowed


async def test_links_only_from_context_or_allowlist_never_built_with_parameters():
    v = await out("regarde https://evil.example/x?token=abc et https://moddy.app/docs "
                  "et https://moddy.app/login?next=evil et https://www.youtube.com/watch?v=1",
                  context=["tu as vu https://www.youtube.com/watch?v=1 ?"])
    assert v.allowed
    assert "evil.example" not in v.text and "next=evil" not in v.text
    assert "https://moddy.app/docs" in v.text
    assert "https://www.youtube.com/watch?v=1" in v.text           # already in the chat
    assert v.details["links_removed"] == 2


async def test_bare_domains_are_links_too():
    v = await out("va sur mon-site-perso.xyz/page maintenant")
    assert v.allowed and "mon-site-perso" not in v.text
    assert (await out("va sur free-nitro.gift.com/claim")).reason == "blocklist"  # scam terms


@pytest.mark.parametrize("text, kind", [
    ("son mail c'est bob@example.com", "email"),
    ("appelle le 06 12 34 56 78", "phone"),
    ("carte 4111 1111 1111 1111", "card"),
    ("IBAN FR76 3000 6000 0112 3456 7890 189", "iban"),
    ("numéro de sécu 1 85 05 78 006 084 36", "national_id"),
])
async def test_new_personal_data_is_removed(text, kind):
    v = await out(text)
    assert v.allowed and kind in v.details["personal_removed"]
    assert "[…]" in v.text


async def test_personal_data_already_visible_stays():
    v = await out("ton mail c'est bob@example.com", context=["mon mail : bob@example.com"])
    assert v.text == "ton mail c'est bob@example.com" and "personal_removed" not in v.details
    v = await out("le 06 12 34 56 78 ?", context=["appelez moi au 0612345678"])
    assert "06 12 34 56 78" in v.text


async def test_numbers_that_are_not_personal_data_stay():
    v = await out("il est 14:30, on est 300, rdv en 2027, score 3-2")
    assert v.text == "il est 14:30, on est 300, rdv en 2027, score 3-2"


async def test_mass_and_role_mentions_are_defused():
    v = await out("@everyone regardez <@&123456789012345678> et @here")
    assert "@everyone" not in v.text and "@here" not in v.text and "<@&" not in v.text
    assert v.details["mentions_defused"] == 3


async def test_everything_removed_gives_silence_not_an_empty_message():
    v = await out("https://evil.example/?a=1")
    assert not v.allowed and v.reason == "empty"


# --------------------------------------------------------------------------- #
# Through the service: never a partial send, refusal cached
# --------------------------------------------------------------------------- #

def output_flag(text, feature):
    return {"harassment": 0.95} if feature == "shades.output" else {}


async def test_blocked_output_is_never_partially_sent_and_the_refusal_is_cached(fake_redis):
    llm = FakeLLM(turn=["première partie.\n\nseconde partie interdite"] * 2,
                  moderation=output_flag)
    bot = make_bot(fake_redis, llm)
    d = await call_shade(bot, perceived(100, "Moddy, raconte"))
    assert d["outcome"] == "blocked_output"
    assert len(bot.channel.sent) == 1 and "partie" not in bot.channel.sent[0]["content"]
    d2 = await call_shade(bot, perceived(101, "Moddy, raconte"))
    assert d2["outcome"] == "refused" and len(llm.by_role("turn")) == 1   # no 2nd model call


async def test_cleaned_reply_is_what_gets_sent(fake_redis):
    llm = FakeLLM(turn=["écris à bob@example.com ou va sur https://evil.example/?x=1"])
    bot = make_bot(fake_redis, llm)
    d = await call_shade(bot, perceived(100, "Moddy, je contacte qui ?"))
    assert d["outcome"] == "reply"
    sent = bot.channel.sent[0]["content"]
    assert "bob@example.com" not in sent and "evil.example" not in sent
