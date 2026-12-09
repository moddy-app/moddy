"""shades/render.py: splitting, mentions, link previews, permissions, typing."""

from __future__ import annotations

import asyncio

import discord

from shades import render

from tests.shades.shade_fakes import ALICE, BOB, BOT_ID, FakeChannel, http_error, perceived

ME = object()


def test_short_text_is_one_message():
    assert render.split_for_discord("salut") == ["salut"]
    assert render.split_for_discord("  ") == []


def test_long_text_split_under_the_limit_without_breaking_words():
    words = ("mot " * 1200).strip()
    parts = render.split_for_discord(words, long_request=True)
    assert all(len(p) <= 2000 for p in parts) and len(parts) == 3
    assert " ".join(parts).split() == words.split()


def test_code_blocks_are_never_cut_open():
    code = "```py\n" + "\n".join(f"x_{i} = {i}" for i in range(400)) + "\n```"
    text = "Voici le script :\n\n" + code + "\n\nVoilà."
    parts = render.split_for_discord(text, long_request=True)
    assert all(len(p) <= 2000 for p in parts)
    assert all(p.count("```") % 2 == 0 for p in parts)
    assert all(p.startswith("```py") for p in parts if "x_0" not in p and "x_" in p)
    lines = [l for p in parts for l in p.split("\n") if l.startswith("x_")]
    assert lines == [f"x_{i} = {i}" for i in range(400)]


def test_small_code_block_kept_whole():
    text = ("intro " * 300).strip() + "\n\n```\nshort\nblock\n```"
    parts = render.split_for_discord(text, long_request=True)
    assert any(p.startswith("```\nshort\nblock\n```") or p.endswith("```\nshort\nblock\n```")
               for p in parts)


def test_long_chat_answer_becomes_two_or_three_messages():
    text = "\n\n".join(["phrase " * 40] * 4)
    parts = render.split_for_discord(text)
    assert 2 <= len(parts) <= 3
    assert render.split_for_discord("court\n\nsuite") == ["court\n\nsuite"]


def test_anti_spam_cap():
    parts = render.split_for_discord("x " * 20000, long_request=True)
    assert len(parts) == render.MAX_PARTS


async def test_mentions_always_neutralized_and_previews_suppressed():
    ch = FakeChannel()
    res = await render.send(ch, ["@everyone <@&1> <@42> https://x.y", "deux"], me=ME, reply_to=77)
    assert res.status == "sent" and len(res.sent_ids) == 2
    for kwargs in ch.sent:
        m = kwargs["allowed_mentions"]
        assert (m.everyone, m.users, m.roles, m.replied_user) == (False, False, False, False)
        assert kwargs["suppress_embeds"] is True
    assert ch.sent[0]["reference"].message_id == 77 and ch.sent[0]["mention_author"] is False
    assert "reference" not in ch.sent[1]


async def test_missing_permissions_means_silence():
    ch = FakeChannel(denied={"send_messages"})
    res = await render.send(ch, ["x"], me=ME)
    assert res.status == "missing_permissions" and ch.sent == []
    ch = FakeChannel(denied={"read_message_history"})
    assert (await render.send(ch, ["x"], me=ME, reply_to=1)).status == "missing_permissions"
    assert (await render.send(ch, ["x"], me=ME)).status == "sent"  # no reply → not needed


async def test_threads_need_send_in_threads(monkeypatch):
    ch = FakeChannel(denied={"send_messages_in_threads"})
    monkeypatch.setattr("utils.bot_permissions._is_thread", lambda c: True)
    assert (await render.send(ch, ["x"], me=ME)).status == "missing_permissions"


async def test_discord_errors_are_caught():
    for exc, status in ((http_error(discord.Forbidden), "forbidden"),
                        (http_error(discord.NotFound, 404), "not_found"),
                        (http_error(discord.HTTPException, 500), "http_error"),
                        (OSError("reset"), "http_error")):
        res = await render.send(FakeChannel(send_error=exc), ["x"], me=ME)
        assert res.status == status and res.sent_ids == []
    assert (await render.send(None, ["x"], me=ME)).status == "no_channel"


async def test_typing_indicator_runs_until_stopped():
    ch = FakeChannel()
    typing = render.TypingIndicator(ch, every=0.01)
    assert ch.typing_calls == 0  # nothing before start (the gate runs before)
    typing.start()
    await asyncio.sleep(0.035)
    await typing.stop()
    calls = ch.typing_calls
    assert calls >= 2 and not typing.running
    await asyncio.sleep(0.03)
    assert ch.typing_calls == calls


async def test_typing_failure_ends_quietly():
    class Broken(FakeChannel):
        async def typing(self):
            raise http_error(discord.Forbidden)
    typing = render.TypingIndicator(Broken(), every=0.01)
    typing.start()
    await asyncio.sleep(0.02)
    assert not typing.running
    await typing.stop()


def test_reply_when_ambiguous():
    q = perceived(10, "Moddy ?", ALICE)
    assert not render.should_reply([q], q, bot_user_id=BOT_ID)
    assert render.should_reply([perceived(9, "yo", BOB), q], q, bot_user_id=BOT_ID)
    assert render.should_reply([q, perceived(11, "et sinon", BOB)], q, bot_user_id=BOT_ID)


def test_stale_answer_in_busy_channel():
    after = [perceived(10 + i, "autre sujet", 500 + i) for i in range(1, 6)]
    assert render.is_stale(after, 10, participants={ALICE}, conversation_ids=set())
    assert not render.is_stale(after[:4], 10, participants={ALICE}, conversation_ids=set())
    related = [perceived(11 + i, "suite", ALICE) for i in range(5)]
    assert not render.is_stale(related, 10, participants={ALICE}, conversation_ids=set())
