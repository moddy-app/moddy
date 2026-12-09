"""shades/context.py: parts never overflow, the bundle is bounded, provenance set."""

from __future__ import annotations

import pytest

from shades import context, conversations as cv
from shades.perception import PerceivedMessage

CH, G = 10, 5


def conversation(n_entries, text="word " * 200, requester=1):
    conv = cv.Conversation(id="c", guild_id=G, channel_id=CH)
    s = cv.ConversationSettings()
    for i in range(n_entries):
        kind = "shade" if i % 2 else "member"
        cv.record_entry(conv, cv.TranscriptEntry(i, 0 if kind == "shade" else requester + i % 3,
                                                 kind, f"{i} {text}", float(i), CH), s)
    conv.participants[requester] = cv.Participant(requester, 0.0)
    conv.summary = "summary " * 2000
    return conv


def ring(n, text="channel chatter " * 100):
    return [PerceivedMessage(message_id=100_000 + i, channel_id=CH, guild_id=G, author_id=50 + i,
                             author_name=f"user{i}", content=text, created_at=i,
                             channel_kind="text") for i in range(n)]


@pytest.mark.parametrize("tier", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("size", [0, 10, 10_000])
def test_bundle_is_bounded_whatever_the_input(tier, size):
    budget = context.budget_for(tier)
    bundle = context.build_context(conversation(size), ring(min(size, 50)) * max(1, size // 50),
                                   budget, requester_id=1)
    assert bundle.tokens["recent"] <= budget.recent_tokens
    assert bundle.tokens["summary"] <= budget.summary_tokens
    assert bundle.tokens["channel_preview"] <= budget.preview_tokens
    assert bundle.tokens["memory"] == 0
    assert bundle.total_tokens <= budget.total_tokens
    assert len(bundle.part("requester", "member", "shade")) <= budget.recent_max_messages
    assert len(bundle.part("channel_preview")) <= budget.preview_max_messages
    for c in bundle.chunks:
        assert len(c.text) <= budget.message_max_chars or c.source == "summary"


def test_conversation_storage_is_bounded():
    conv = conversation(10_000)
    s = cv.ConversationSettings()
    assert len(conv.transcript) == s.transcript_max
    assert len(conv.fold_queue) <= s.fold_queue_max
    assert all(len(e.text) <= s.entry_max_chars for e in conv.transcript)
    assert len(conv.message_ids) <= s.message_ids_max
    assert len(conv.shade_message_ids) <= s.shade_ids_max


def test_provenance_and_order():
    conv = conversation(4, text="short")
    bundle = context.build_context(conv, ring(3, "around"), context.budget_for(1), requester_id=1)
    sources = [c.source for c in bundle.chunks]
    assert sources[0] == "summary"
    assert set(sources) >= {"summary", "channel_preview", "requester", "shade"}
    first_recent = sources.index("requester")
    assert all(s != "channel_preview" for s in sources[first_recent:])
    for c in bundle.chunks:
        assert c.origin_channel_id == CH
        assert c.trusted is False
        if c.source in ("requester", "member", "shade", "channel_preview"):
            assert c.message_id is not None
    recent = [c.message_id for c in bundle.part("requester", "member", "shade")]
    assert recent == sorted(recent)


def test_preview_excludes_the_conversations_own_messages():
    conv = conversation(2, text="short")
    shared = ring(2, "dup")
    conv.message_ids.append(shared[0].message_id)
    bundle = context.build_context(conv, shared, context.budget_for(1))
    assert shared[0].message_id not in {c.message_id for c in bundle.part("channel_preview")}


def test_truncation_keeps_a_marker():
    conv = conversation(1, text="x" * 5000)
    bundle = context.build_context(conv, [], context.budget_for(4))
    (chunk,) = bundle.part("requester", "member")
    assert chunk.text.endswith("…")


def test_token_estimate():
    assert context.estimate_tokens("") == 0
    assert context.estimate_tokens("a" * 400) >= 100
    assert context.estimate_tokens("漢字" * 50) >= 100  # one token per CJK character


def test_unknown_tier_falls_back_to_tier_3():
    assert context.budget_for(0) == context.TIER_BUDGETS[3]
    assert context.budget_for(42) == context.TIER_BUDGETS[3]
