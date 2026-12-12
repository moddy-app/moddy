"""Busy channel mode: threshold, hysteresis, effects (PLAN §4.6)."""

from __future__ import annotations

from shades import context, conversations as cv, perception

S = cv.ConversationSettings()
CH = 10
NOW = 60 * 1_000_000 + 30.0  # mid-minute


async def set_rate(redis, value, minute=None):
    redis.values[perception.rate_key(CH, int(NOW // 60) if minute is None else minute)] = value


class TestThreshold:
    def test_pure_transition(self):
        assert cv.busy_transition(False, S.busy_enter_per_min, S)
        assert not cv.busy_transition(False, S.busy_enter_per_min - 1, S)
        assert cv.busy_transition(True, S.busy_exit_per_min + 1, S)      # hysteresis
        assert not cv.busy_transition(True, S.busy_exit_per_min, S)

    async def test_enters_stays_and_leaves(self, fake_redis):
        await set_rate(fake_redis, 25)
        st = await cv.busy_state(fake_redis, CH, NOW, S)
        assert st.busy and st.rate == 25 and fake_redis.ttls[cv.busy_key(CH)] == S.busy_ttl_s
        await set_rate(fake_redis, 15)
        assert (await cv.busy_state(fake_redis, CH, NOW, S)).busy        # still above exit
        await set_rate(fake_redis, 5)
        fake_redis.values.pop(perception.rate_key(CH, int(NOW // 60) - 1), None)
        assert not (await cv.busy_state(fake_redis, CH, NOW, S)).busy
        assert cv.busy_key(CH) not in fake_redis.values

    async def test_previous_minute_counts(self, fake_redis):
        await set_rate(fake_redis, 30, minute=int(NOW // 60) - 1)
        assert (await cv.busy_state(fake_redis, CH, NOW, S)).busy

    async def test_no_redis(self, broken_redis):
        assert not (await cv.busy_state(None, CH, NOW, S)).busy
        assert not (await cv.busy_state(broken_redis, CH, NOW, S)).busy


class TestEffects:
    def test_flags(self):
        busy, calm = cv.BusyState(True, 30), cv.BusyState(False, 3)
        assert not busy.initiatives_allowed and busy.may_drop_stale_reply
        assert calm.initiatives_allowed and not calm.may_drop_stale_reply

    def test_attention_shrinks(self):
        p = cv.Participant(1, 0.0, attentive_until=S.attention_s)
        assert p.attentive(S.busy_attention_s + 1, S, busy=False)
        assert not p.attentive(S.busy_attention_s + 1, S, busy=True)

    def test_preview_shrinks_and_keeps_reply_chains(self):
        for tier in range(1, 6):
            calm, busy = context.budget_for(tier), context.budget_for(tier, busy=True)
            assert busy.preview_tokens <= calm.preview_tokens
            assert busy.preview_max_messages <= min(3, calm.preview_max_messages)
            assert busy.recent_tokens == calm.recent_tokens
        conv = cv.Conversation(id="c", guild_id=1, channel_id=CH)
        conv.participants[1] = cv.Participant(1, 0.0)
        conv.message_ids = [100]
        ring = [perception.PerceivedMessage(message_id=i, channel_id=CH, guild_id=1,
                                            author_id=a, author_name="x", content=f"m{i}",
                                            created_at=i, channel_kind="text", reply_to_id=r)
                for i, a, r in [(200, 7, None), (201, 1, None), (202, 8, 100), (203, 9, None)]]
        bundle = context.build_context(conv, ring, context.budget_for(1, busy=True), busy=True)
        assert {c.message_id for c in bundle.part("channel_preview")} == {201, 202}
