"""Attention, sleep, resume, chapters, closers, stop (PLAN §4.6, CR-08). Injected clock."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from shades import conversations as cv
from shades.perception import PerceivedMessage
from shades.wake import KIND_NAME, STRONG, WakeSignal

S = cv.ConversationSettings()
BOT, CH, G = 999, 10, 5
NAMES = ("Moddy",)
T0 = 2_000_000.0
_ids = iter(range(1, 10**6))


def msg(author, content="hello", reply_to=None, reply_author=None, mentions=()):
    return PerceivedMessage(message_id=next(_ids), channel_id=CH, guild_id=G, author_id=author,
                            author_name="x", content=content, created_at=0, channel_kind="text",
                            reply_to_id=reply_to, reply_to_author_id=reply_author,
                            mentions_users=tuple(mentions))


def started(*users, now=T0):
    conv, how = cv.start_or_resume_in([], guild_id=G, channel_id=CH, participants=users,
                                      now=now, settings=S)
    cv.apply_shade_message(conv, message_id=500, text="salut !", now=now,
                           addressed_user_ids=users, settings=S)
    return conv


def decide(convs, m, now, signal=None, busy=False):
    return cv.decide(convs, m, signal, now, S, bot_user_id=BOT, names=NAMES, busy=busy)[0]


class TestAttention:
    def test_expires(self):
        c = started(1)
        assert decide([c], msg(1, "et donc"), T0 + 60).addressed == "maybe"
        assert decide([c], msg(1, "et donc"), T0 + S.attention_s + 1).addressed == "no"

    def test_reply_to_another_member_cuts_it(self):
        c = started(1)
        att = decide([c], msg(1, "t'as raison", reply_to=42, reply_author=2), T0 + 5)
        assert att.addressed == "no"
        assert decide([c], msg(1, "bref"), T0 + 6).addressed == "no"

    def test_mentioning_another_member_cuts_it(self):
        c = started(1)
        assert decide([c], msg(1, "<@2> regarde", mentions=[2]), T0 + 5).addressed == "no"
        assert decide([c], msg(1, "bref"), T0 + 6).addressed == "no"

    @pytest.mark.parametrize("text", ["merci", "ok cool", "Bonne nuit !", "laisse tomber",
                                      "thanks", "gracias", "valeu", "danke schön", "merci moddy"])
    def test_closers_by_language(self, text):
        c = started(1)
        att = decide([c], msg(1, text), T0 + 5)
        assert (att.addressed, att.reason) == ("no", "closer")
        assert decide([c], msg(1, "au fait"), T0 + 6).addressed == "no"

    @pytest.mark.parametrize("text", ["merci mais pourquoi ?", "merci pour l'aide, et du coup "
                                      "comment je configure les logs du serveur", "mercier"])
    def test_not_closers(self, text):
        assert not cv.is_closer(text, NAMES, S)

    def test_busy_channel_shortens_attention(self):
        c = started(1)
        assert decide([c], msg(1, "et donc"), T0 + 40).addressed == "maybe"
        assert decide([c], msg(1, "et donc"), T0 + 40, busy=True).addressed == "no"


class TestStop:
    @pytest.mark.parametrize("text", ["stop", "Moddy, stop", "laisse-nous", "tais toi",
                                      "shut up", "cállate", "hör auf"])
    def test_stop_silences_the_conversation(self, text):
        c = started(1, 2)
        att = decide([c], msg(1, text), T0 + 5)
        assert (att.addressed, att.reason) == ("no", "stop")
        assert c.silenced and c.asleep_at == T0 + 5
        assert not any(p.attentive(T0 + 6, S) for p in c.participants.values())

    def test_stop_is_the_whole_message(self):
        assert not cv.is_stop_request("para mim isso é ótimo", NAMES)
        assert not cv.is_stop_request("stop the music bot please now", NAMES)

    def test_called_again_after_stop_starts_fresh_or_resumes(self):
        c = started(1)
        decide([c], msg(1, "stop"), T0 + 5)
        conv, how = cv.start_or_resume_in([c], guild_id=G, channel_id=CH, participants=[1],
                                          now=T0 + 100, settings=S)
        assert how == "resumed" and not conv.silenced


class TestSleepResumeChapters:
    def test_falls_asleep_without_activity(self):
        c = started(1)
        assert not cv.is_asleep(c, T0 + 60, S)
        assert cv.is_asleep(c, T0 + S.sleep_after_s + 1, S)

    def test_resume_within_an_hour_with_a_participant(self):
        c = started(1, 2)
        c.summary = "they talked about logs"
        later = T0 + S.sleep_after_s + 30 * 60
        conv, how = cv.start_or_resume_in([c], guild_id=G, channel_id=CH, participants=[2],
                                          now=later, settings=S)
        assert (conv.id, how, conv.summary) == (c.id, "resumed", "they talked about logs")

    def test_new_after_an_hour_or_other_people(self):
        c = started(1)
        late = T0 + S.sleep_after_s + S.resume_within_s + 1
        assert cv.start_or_resume_in([c], guild_id=G, channel_id=CH, participants=[1],
                                     now=late, settings=S)[1] == "new"
        soon = T0 + S.sleep_after_s + 60
        assert cv.start_or_resume_in([c], guild_id=G, channel_id=CH, participants=[3],
                                     now=soon, settings=S)[1] == "new"

    def test_live_conversation_is_reused(self):
        c = started(1)
        conv, how = cv.start_or_resume_in([c], guild_id=G, channel_id=CH, participants=[1],
                                          now=T0 + 30, settings=S)
        assert (conv.id, how) == (c.id, "live")

    def test_chapter_by_turns_and_by_age(self):
        c = started(1)
        c.turn_count = S.chapter_max_turns
        c.transcript.append(cv.TranscriptEntry(1, 1, "member", "x", T0, CH))
        conv, how = cv.start_or_resume_in([c], guild_id=G, channel_id=CH, participants=[1],
                                          now=T0 + 10, settings=S)
        assert (how, conv.chapter, conv.turn_count, conv.transcript) == ("chapter", 2, 0, [])
        assert conv.fold_queue  # folded into the summary at the next refresh
        c2 = started(1)
        c2.started_at = T0 - S.chapter_max_age_s
        assert cv.start_or_resume_in([c2], guild_id=G, channel_id=CH, participants=[1],
                                     now=T0 + 10, settings=S)[1] == "chapter"


class TestStoreLifecycle:
    async def test_record_sleep_reaction(self, fake_redis):
        conv, how = await cv.start_or_resume(fake_redis, guild_id=G, channel_id=CH,
                                             participants=[1], now=T0, settings=S)
        assert how == "new"
        await cv.record_shade_message(fake_redis, channel_id=CH, conversation_id=conv.id,
                                      message_id=900, text="hey", addressed_user_ids=[1],
                                      now=T0, settings=S)
        stored = await cv.get(fake_redis, CH, conv.id)
        assert stored.turn_count == 1 and stored.last_shade_message_id == 900
        assert await cv.on_reaction(fake_redis, channel_id=CH, message_id=900, user_id=1,
                                    now=T0 + 1, settings=S)
        assert not (await cv.get(fake_redis, CH, conv.id)).participants[1].attentive(T0 + 2, S)
        assert not await cv.on_reaction(fake_redis, channel_id=CH, message_id=123, user_id=1)
        await cv.put_to_sleep(fake_redis, channel_id=CH, conversation_id=conv.id, now=T0 + 3,
                              settings=S)
        assert cv.is_asleep(await cv.get(fake_redis, CH, conv.id), T0 + 4, S)


def test_closers_file_covers_the_five_languages():
    data = json.loads((Path(cv.__file__).parent / "data" / "closers.json").read_text("utf-8"))
    for section in ("closers", "stop"):
        assert set(data[section]) == {"fr", "en", "es", "pt", "de"}


def test_settings_from_env():
    s = cv.ConversationSettings.from_env({"SHADES_CONV_ATTENTION_S": "45",
                                          "SHADES_CONV_CHAPTER_MAX_TURNS": "10",
                                          "SHADES_CONV_SLEEP_AFTER_S": "oops"})
    assert (s.attention_s, s.chapter_max_turns, s.sleep_after_s) == (45.0, 10, 900.0)
