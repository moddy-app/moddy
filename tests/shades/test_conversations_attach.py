"""shades/conversations.py: the four attachment rules (PLAN §4.6), pure + store."""

from __future__ import annotations

import pytest

from shades import conversations as cv
from shades.perception import PerceivedMessage
from shades.wake import KIND_MENTION, KIND_NAME, STRONG, AMBIGUOUS, WakeSignal

S = cv.ConversationSettings()
BOT, CH, G = 999, 10, 5
NAMES = ("Moddy",)
T0 = 1_000_000.0
_ids = iter(range(1000, 10**6))


def msg(author, content="hello", reply_to=None, reply_author=None, mentions=(), channel=CH):
    return PerceivedMessage(message_id=next(_ids), channel_id=channel, guild_id=G,
                            author_id=author, author_name=f"u{author}", content=content,
                            created_at=int(T0 * 1000), channel_kind="text",
                            reply_to_id=reply_to, reply_to_author_id=reply_author,
                            mentions_users=tuple(mentions))


CALL = WakeSignal(KIND_NAME, STRONG, "Moddy")
MAYBE_CALL = WakeSignal(KIND_NAME, AMBIGUOUS, "Moddy")


def live_conv(*users, shade_ids=(500,), member_ids=(), conv_id="c1", now=T0):
    c = cv.Conversation(id=conv_id, guild_id=G, channel_id=CH, started_at=now,
                        last_activity_at=now)
    for u in users:
        c.participants[u] = cv.Participant(u, now, now + S.attention_s)
    c.shade_message_ids = list(shade_ids)
    c.message_ids = list(member_ids)
    return c


def decide(convs, m, signal=None, now=T0 + 10, busy=False):
    return cv.decide(convs, m, signal, now, S, bot_user_id=BOT, names=NAMES, busy=busy)


class TestRules:
    def test_rule1_reply_to_shade(self):
        c = live_conv(1)
        att, changed = decide([c], msg(2, "et moi ?", reply_to=500, reply_author=BOT))
        assert (att.conversation_id, att.addressed, att.reason) == ("c1", "yes", "reply_shade")
        assert 2 in changed.participants  # whoever answers the shade joins

    def test_rule1_reply_to_participant_is_context(self):
        c = live_conv(1, member_ids=(700,))
        att, _ = decide([c], msg(2, "d'accord avec toi", reply_to=700, reply_author=1))
        assert (att.conversation_id, att.addressed, att.reason) == ("c1", "no", "reply_participant")
        assert 2 not in c.participants

    def test_rule1_wins_over_rule2(self):
        a, b = live_conv(1, conv_id="a", shade_ids=(500,)), live_conv(2, conv_id="b", shade_ids=(600,))
        att, _ = decide([a, b], msg(2, "moddy, et ça ?", reply_to=500, reply_author=BOT), CALL)
        assert att.conversation_id == "a"

    def test_rule2_call_goes_to_the_callers_conversation(self):
        a, b = live_conv(1, conv_id="a"), live_conv(2, conv_id="b")
        att, _ = decide([a, b], msg(2, "moddy tu peux ?"), CALL)
        assert (att.conversation_id, att.addressed, att.reason) == ("b", "yes", "call")

    def test_rule2_call_without_conversation_is_new(self):
        att, changed = decide([live_conv(1)], msg(3, "moddy ?"), CALL)
        assert (att.conversation_id, att.addressed, att.reason) == (None, "yes", "call_new")
        assert changed is None

    def test_rule2_ambiguous_name_is_maybe(self):
        att, _ = decide([live_conv(1)], msg(1, "j'aime bien moddy"), MAYBE_CALL)
        assert att.addressed == "maybe"

    def test_rule3_attentive_participant_is_maybe(self):
        att, _ = decide([live_conv(1)], msg(1, "et sinon ?"))
        assert (att.conversation_id, att.addressed, att.reason) == ("c1", "maybe", "attentive")

    def test_rule3_needs_attention(self):
        c = live_conv(1)
        att, _ = decide([c], msg(1, "et sinon ?"), now=T0 + S.attention_s + 1)
        assert (att.conversation_id, att.addressed) == (None, "no")

    def test_rule4_channel_context(self):
        att, changed = decide([live_conv(1)], msg(3, "rien à voir"))
        assert (att.conversation_id, att.addressed, att.reason) == (None, "no", "channel")
        assert changed is None

    def test_several_conversations_in_one_channel(self):
        a, b = live_conv(1, conv_id="a"), live_conv(2, conv_id="b")
        assert decide([a, b], msg(1, "ok et après"))[0].conversation_id == "a"
        assert decide([a, b], msg(2, "ok et après"))[0].conversation_id == "b"

    def test_asleep_conversation_is_not_attached(self):
        c = live_conv(1)
        c.asleep_at = T0
        att, _ = decide([c], msg(1, "hello", reply_to=500, reply_author=BOT))
        assert att.conversation_id is None


class TestStore:
    async def test_attach_saves_and_expires(self, fake_redis):
        c = live_conv(1)
        await cv.save(fake_redis, c, S)
        att = await cv.attach(fake_redis, msg(1, "et sinon"), None, now=T0 + 5, bot_user_id=BOT,
                              names=NAMES, settings=S)
        assert att.reason == "attentive"
        stored = await cv.get(fake_redis, CH, "c1")
        assert len(stored.transcript) == 1 and stored.transcript[0].text == "et sinon"
        assert fake_redis.ttls[cv.conv_key(CH, "c1")] == S.conversation_ttl_s
        assert fake_redis.ttls[cv.index_key(CH)] == S.conversation_ttl_s

    async def test_threads_are_their_own_channel(self, fake_redis):
        await cv.save(fake_redis, live_conv(1), S)
        att = await cv.attach(fake_redis, msg(1, "et sinon", channel=77), None, now=T0 + 5,
                              bot_user_id=BOT, names=NAMES, settings=S)
        assert att.conversation_id is None

    async def test_no_redis_and_broken_redis(self, broken_redis):
        for redis in (None, broken_redis):
            att = await cv.attach(redis, msg(1, "moddy ?"), CALL, now=T0, bot_user_id=BOT)
            assert (att.conversation_id, att.addressed, att.reason) == (None, "yes", "no_redis")
            att = await cv.attach(redis, msg(1, "x"), None, now=T0, bot_user_id=BOT)
            assert att.addressed == "no"

    async def test_index_is_bounded(self, fake_redis):
        convs = []
        for i in range(S.max_conversations_per_channel + 3):
            c = live_conv(i, conv_id=f"c{i}", now=T0 + i)
            await cv.save(fake_redis, c, S, siblings=convs)
            convs.append(c)
        assert len(await cv.load(fake_redis, CH)) == S.max_conversations_per_channel
