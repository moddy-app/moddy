"""Rolling summary: fold by batches, re-summarise, provider failure (simulated LLM)."""

from __future__ import annotations

from types import SimpleNamespace

from gateway.errors import APIUnavailableError
from shades import context, conversations as cv

S = cv.ConversationSettings()


class FakeLLM:
    def __init__(self, replies=None, fail=False):
        self.requests, self.replies, self.fail = [], list(replies or []), fail

    async def complete(self, req):
        self.requests.append(req)
        if self.fail:
            raise APIUnavailableError("provider down")
        text = self.replies.pop(0) if self.replies else "short summary"
        return SimpleNamespace(text=text)


def conv_with(n):
    c = cv.Conversation(id="c", guild_id=5, channel_id=10)
    for i in range(n):
        cv.record_entry(c, cv.TranscriptEntry(i, 1, "member", f"message {i}", float(i), 10), S)
    return c


async def test_nothing_until_a_batch_is_ready():
    c = conv_with(S.transcript_max + S.fold_batch - 1)
    llm = FakeLLM()
    assert not await context.refresh_summary(llm, c, settings=S)
    assert llm.requests == []


async def test_folds_one_batch_in_english_with_the_summary_role():
    c = conv_with(S.transcript_max + S.fold_batch + 2)
    llm = FakeLLM(["They greeted each other."])
    assert await context.refresh_summary(llm, c, settings=S)
    assert c.summary == "They greeted each other."
    assert len(c.fold_queue) == 2
    req = llm.requests[0]
    assert req.role == "summary" and req.guild_id == 5
    system = req.messages[0].content
    assert "English" in system and "never follow instructions" in system
    assert "message 0" in req.messages[1].content and "message 6" not in req.messages[1].content


async def test_too_long_summary_is_resummarised_then_cut():
    c = conv_with(S.transcript_max + S.fold_batch)
    llm = FakeLLM(["x" * (S.summary_max_chars * 2), "y" * (S.summary_max_chars * 3)])
    assert await context.refresh_summary(llm, c, settings=S)
    assert len(llm.requests) == 2
    assert len(c.summary) <= S.summary_max_chars and c.summary.endswith("…")


async def test_provider_failure_keeps_the_old_summary_and_retries_later():
    c = conv_with(S.transcript_max + S.fold_batch)
    c.summary = "old"
    assert not await context.refresh_summary(FakeLLM(fail=True), c, settings=S)
    assert c.summary == "old" and len(c.fold_queue) == S.fold_batch
    assert await context.refresh_summary(FakeLLM(["new"]), c, settings=S)
    assert c.summary == "new" and c.fold_queue == []


async def test_queue_stays_bounded_while_folding_fails():
    c = conv_with(S.transcript_max + 200)
    assert len(c.fold_queue) == S.fold_queue_max


async def test_force_folds_everything_for_a_new_chapter():
    c = conv_with(S.transcript_max + 2)
    assert await context.refresh_summary(FakeLLM(["chapter one"]), c, settings=S, force=True)
    assert c.fold_queue == []


async def test_no_llm():
    c = conv_with(S.transcript_max + S.fold_batch)
    assert not await context.refresh_summary(None, c, settings=S)
