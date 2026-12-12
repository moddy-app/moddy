"""shades/perception.py: the record, cleaning, the ring buffer, Redis down."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from shades import perception as p

BOT = 999


def channel(cid=10, type_name="text", parent=None, parent_id=None):
    return SimpleNamespace(id=cid, type=SimpleNamespace(name=type_name),
                           parent=parent, parent_id=parent_id)


def message(mid=1, content="hello", ch=None, author_name="Alice", mentions=(),
            role_mentions=(), reference=None, attachments=(), voice=False):
    return SimpleNamespace(
        id=mid, content=content, channel=ch or channel(), guild=SimpleNamespace(id=5),
        author=SimpleNamespace(id=42, display_name=author_name, name="alice", bot=False),
        mentions=list(mentions), role_mentions=list(role_mentions), reference=reference,
        attachments=list(attachments), flags=SimpleNamespace(voice=voice),
        created_at=datetime(2026, 12, 8, tzinfo=timezone.utc),
    )


class TestRecord:
    def test_conversion_keeps_no_discord_object(self):
        m = message(mentions=[SimpleNamespace(id=BOT), SimpleNamespace(id=7)],
                    reference=SimpleNamespace(message_id=55,
                                              resolved=SimpleNamespace(author=SimpleNamespace(id=BOT))),
                    attachments=[SimpleNamespace(content_type="image/png")])
        rec = p.perceive(m, BOT)
        assert rec.mentions_bot and rec.mentions_users == (7,)
        assert (rec.reply_to_id, rec.reply_to_author_id) == (55, BOT)
        assert rec.has_image and rec.has_attachment and not rec.has_voice
        assert rec.channel_kind == p.KIND_TEXT and rec.thread_parent_id is None
        for value in vars(rec).values() if hasattr(rec, "__dict__") else ():
            assert isinstance(value, (int, str, bool, tuple, type(None)))
        assert p.PerceivedMessage.from_json(rec.to_json()) == rec

    def test_bot_role_mention_counts(self):
        role = SimpleNamespace(tags=SimpleNamespace(bot_id=BOT))
        assert p.perceive(message(role_mentions=[role]), BOT).mentions_bot
        other = SimpleNamespace(tags=None)
        assert not p.perceive(message(role_mentions=[other]), BOT).mentions_bot

    def test_truncation_and_cleaning(self):
        rec = p.perceive(message(content="a​" * 2000, author_name="Ev‮il\nName" + "x" * 80), BOT)
        assert len(rec.content) == p.MAX_CONTENT and rec.content.endswith("…")
        assert "​" not in rec.content
        assert len(rec.author_name) <= p.MAX_NAME
        assert "‮" not in rec.author_name and "\n" not in rec.author_name
        assert p.clean_name("​​") == "?"
        assert p.clean_text("ﬁne \U000E0041tag") == "fine tag"

    def test_channel_kinds(self):
        forum = channel(1, "forum")
        assert p.channel_kind(channel(type_name="news")) == p.KIND_NEWS
        assert p.channel_kind(channel(type_name="voice")) == p.KIND_VOICE
        assert p.channel_kind(channel(type_name="stage_voice")) == p.KIND_STAGE
        assert p.channel_kind(channel(type_name="public_thread", parent=forum)) == p.KIND_FORUM_POST
        assert p.channel_kind(channel(type_name="private_thread", parent=channel())) == p.KIND_THREAD
        assert p.channel_kind(channel(type_name="category")) is None
        rec = p.perceive(message(ch=channel(type_name="public_thread", parent=forum, parent_id=1)), BOT)
        assert rec.thread_parent_id == 1


class TestRing:
    async def test_ten_thousand_messages_keep_fifty(self, fake_redis):
        for i in range(10_000):
            assert await p.push(fake_redis, p.perceive(message(mid=i), BOT))
        ring = fake_redis.lists[p.buffer_key(10)]
        assert len(ring) == p.RING_SIZE
        assert json.loads(ring[0])["message_id"] == 9_999  # newest first
        assert fake_redis.ttls[p.buffer_key(10)] == p.RING_TTL
        recent = await p.recent(fake_redis, 10)
        assert [r.message_id for r in recent][:2] == [9_999, 9_998]
        assert await p.rate(fake_redis, 10) == 10_000

    async def test_edit_and_delete(self, fake_redis):
        for i in range(3):
            await p.push(fake_redis, p.perceive(message(mid=i), BOT))
        assert await p.update(fake_redis, p.perceive(message(mid=1, content="edited"), BOT))
        assert [r.content for r in await p.recent(fake_redis, 10)] == ["hello", "edited", "hello"]
        assert not await p.update(fake_redis, p.perceive(message(mid=77), BOT))  # not in ring
        assert await p.remove(fake_redis, 10, 1)
        assert [r.message_id for r in await p.recent(fake_redis, 10)] == [2, 0]
        assert not await p.remove(fake_redis, 10, 1)

    @pytest.mark.parametrize("redis_name", ["none", "broken"])
    async def test_redis_absent_or_down_never_raises(self, redis_name, broken_redis):
        redis = None if redis_name == "none" else broken_redis
        rec = p.perceive(message(), BOT)
        assert await p.push(redis, rec) is False
        assert await p.update(redis, rec) is False
        assert await p.remove(redis, 10, 1) is False
        assert await p.recent(redis, 10) == []
        assert await p.rate(redis, 10) == 0
