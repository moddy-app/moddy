"""Temporary team Debug button (shades/debug_button.py, utils/shades_debug_views.py):
under every shade message, a "no answer" card when a call gets nothing, team-only
click answering privately with a .md + .json of everything known about the turn."""

from __future__ import annotations

import json
from types import SimpleNamespace

import discord
import pytest

from shades import debug_button, debug_export, render
from utils.i18n import i18n
from utils.shades_debug_views import (DebugButton, DebugResultCard, ShadesDebugPersistence,
                                      carrier, no_answer_card)

from tests.shades.shade_fakes import (ALICE, CHANNEL, GUILD, FakeChannel, FakeLLM, FakeRepo,
                                      call_shade, drain, make_bot, perceived)


@pytest.fixture(autouse=True)
def _debug_on(monkeypatch):
    monkeypatch.setenv("SHADES_DEBUG_BUTTON", "1")


class Repo(FakeRepo):
    async def get_turn(self, turn_id):
        row = dict(self.turns[turn_id - 1])
        row["id"] = turn_id
        row["input"] = json.dumps(row.pop("input_data", None))
        row["output"] = json.dumps(row.pop("output_data", None))
        return row


def _debug_items(kwargs):
    view = kwargs.get("view")
    if view is None:
        return []
    items = list(view.walk_children()) if hasattr(view, "walk_children") else list(view.children)
    return [i for i in items if isinstance(i, DebugButton)]


# --------------------------------------------------------------------------- #
# Switch and binding
# --------------------------------------------------------------------------- #

def test_switch_and_binding(monkeypatch):
    token = debug_button.bind("abc123")
    try:
        assert debug_button.current().id == "abc123"
        assert debug_button.bind("other999") is None      # an outer turn owns it
        debug_button.set_locale("fr")
        assert debug_button.current().locale == "fr"
        monkeypatch.setenv("SHADES_DEBUG_BUTTON", "off")
        assert debug_button.current() is None and not debug_button.enabled()
    finally:
        debug_button.unbind(token)
    monkeypatch.setenv("SHADES_DEBUG_BUTTON", "1")
    assert debug_button.current() is None
    monkeypatch.setenv("SHADES_DEBUG_BUTTON", "0")
    assert debug_button.bind("abc123") is None


def test_explanations_cover_the_usual_outcomes():
    for outcome in ("reply", "silence", "crashed", "gate_cooldown", "gate_whatever",
                    "observed_speak", "filtered_blocked", "notice_cooldown"):
        assert debug_button.explain(outcome) != "Unknown outcome."


def test_wants_card_only_when_nothing_was_sent():
    trace = debug_button.Trace(id="x" * 8)
    assert debug_button.wants_card({"outcome": "gate_cooldown"}, trace)
    assert not debug_button.wants_card({"outcome": "observed_speak"}, trace)
    assert not debug_button.wants_card({"outcome": "gate_not_addressed"}, trace)
    assert not debug_button.wants_card({"outcome": "reply", "sent": [1]}, trace)
    trace.sent.append(5)                                   # a notice went out
    assert not debug_button.wants_card({"outcome": "notice_cooldown"}, trace)
    assert debug_button.called(None, SimpleNamespace(addressed="yes"))
    assert not debug_button.called(None, SimpleNamespace(addressed="maybe"))


# --------------------------------------------------------------------------- #
# Under the shade's messages
# --------------------------------------------------------------------------- #

async def test_render_puts_the_button_on_the_last_part_only():
    channel = FakeChannel(guild=SimpleNamespace(id=GUILD))
    token = debug_button.bind("feedface01")
    try:
        result = await render.send(channel, ["one", "two"], me=SimpleNamespace(id=1))
        trace = debug_button.current()
    finally:
        debug_button.unbind(token)
    assert result.status == "sent"
    assert "view" not in channel.sent[0]
    (button,) = _debug_items(channel.sent[1])
    assert button.item.custom_id == "moddy:shades:debug:feedface01"
    assert trace.sent == result.sent_ids
    # Without a bound turn (or switched off): no button at all.
    await render.send(channel, ["three"], me=SimpleNamespace(id=1))
    assert "view" not in channel.sent[-1]


async def test_a_reply_carries_the_button_and_stores_the_turn(fake_redis):
    llm = FakeLLM(turn=["Tranquille, et toi ?"])
    bot = make_bot(fake_redis, llm, repo=Repo())
    d = await call_shade(bot, perceived(100, "Moddy, ça va ?"))
    await drain(bot)
    assert d["outcome"] == "reply"
    (sent,) = bot.channel.sent
    assert sent["content"] == "Tranquille, et toi ?"
    (button,) = _debug_items(sent)
    assert button.debug_id == d["trace_id"]
    snapshot, row_id = await debug_button.load(fake_redis, d["trace_id"])
    assert snapshot["outcome"] == "reply" and snapshot["message_id"] == 100
    assert snapshot["sent"] == d["sent"] and snapshot["excerpt"] == "Moddy, ça va ?"
    assert row_id == 1                                     # linked to shade_turns


async def test_a_silent_call_gets_the_no_answer_card(fake_redis):
    # The model chose silence: nothing said, the card explains.
    llm = FakeLLM(turn=["[silence]"])
    bot = make_bot(fake_redis, llm, repo=Repo())
    d = await call_shade(bot, perceived(100, "Moddy ?"))
    assert d["outcome"] == "silence" and d.get("debug_card") is True
    (card,) = bot.channel.sent
    assert "content" not in card and card["reference"].message_id == 100
    (button,) = _debug_items(card)
    assert button.debug_id == d["trace_id"]
    text = " ".join(getattr(i, "content", "") for i in card["view"].walk_children())
    assert "`silence`" in text


async def test_talking_about_the_shade_without_calling_it_gets_no_card(fake_redis):
    llm = FakeLLM(gate=['{"addressed": false, "confidence": 0.9}'])
    bot = make_bot(fake_redis, llm)
    d = await call_shade(bot, perceived(100, "j'aime bien la couleur de moddy"))
    # A name in passing that the gate judged was not for the shade: no card.
    assert d["outcome"] == "gate_not_addressed" and bot.channel.sent == []


async def test_switched_off_nothing_changes(fake_redis, monkeypatch):
    monkeypatch.setenv("SHADES_DEBUG_BUTTON", "0")
    llm = FakeLLM(turn=["[silence]"])
    bot = make_bot(fake_redis, llm)
    d = await call_shade(bot, perceived(100, "Moddy ?"))
    assert d["outcome"] == "silence" and bot.channel.sent == []
    assert await debug_button.load(fake_redis, d["trace_id"]) == (None, None)


# --------------------------------------------------------------------------- #
# The click
# --------------------------------------------------------------------------- #

class Followup:
    def __init__(self):
        self.sent = []

    async def send(self, **kw):
        self.sent.append(kw)


class Response:
    def __init__(self):
        self.messages, self.deferred = [], False

    async def send_message(self, **kw):
        self.messages.append(kw)

    async def defer(self, **kw):
        self.deferred = True


def _interaction(bot, user_id):
    return SimpleNamespace(client=bot, user=SimpleNamespace(id=user_id), locale="fr",
                           guild_locale="fr", guild=None, guild_id=None,
                           response=Response(), followup=Followup())


async def test_the_click_is_team_only_and_answers_with_two_files(fake_redis, monkeypatch):
    llm = FakeLLM(turn=["Tranquille, et toi ?"])
    bot = make_bot(fake_redis, llm, repo=Repo())
    d = await call_shade(bot, perceived(100, "Moddy, ça va ?"))
    await drain(bot)
    team = {7}

    async def is_team(_bot, user_id):
        return user_id in team

    monkeypatch.setattr("utils.shades_debug_views.is_team", is_team)
    monkeypatch.setattr(i18n, "get_user_locale", lambda interaction: "fr")
    button = DebugButton(d["trace_id"])

    outsider = _interaction(bot, ALICE)
    await button.callback(outsider)
    # Acknowledged at once (the team check reads the database), refused privately.
    assert outsider.response.deferred and not outsider.response.messages
    (refusal,) = outsider.followup.sent
    assert refusal["ephemeral"] is True and "files" not in refusal

    member = _interaction(bot, 7)
    await button.callback(member)
    (answer,) = member.followup.sent
    assert answer["ephemeral"] is True and isinstance(answer["view"], DebugResultCard)
    md, js = answer["files"]
    assert md.filename.endswith(".md") and js.filename.endswith(".json")
    report = json.loads(js.fp.getvalue().decode())
    assert report["outcome"] == "reply" and report["decision"]["message_id"] == 100
    assert report["turn"]["sent_text"] == "Tranquille, et toi ?"
    assert report["live_state"]["breaker_tripped"] is False
    assert any(m["message_id"] == 100 for m in report["channel_messages"])
    text = md.fp.getvalue().decode()
    assert "Answered normally." in text and "**← this call**" in text

    # Expired (or never stored): a clear error, no file.
    late = _interaction(bot, 7)
    await DebugButton("0123456789abcdef").callback(late)
    (answer,) = late.followup.sent
    assert "files" not in answer


def test_single_markdown_without_a_recorded_turn():
    report = debug_export.build_single(
        debug_id="abcdef12", meta={"channel_id": CHANNEL},
        snapshot={"outcome": "gate_cooldown", "message_id": 5, "wake": "name"},
        live={"breaker_tripped": False})
    text = debug_export.single_to_markdown(report)
    assert "gate_cooldown" in text and "No recorded turn" in text
    assert report["why"].startswith("The gate")


# --------------------------------------------------------------------------- #
# Listener filters: the call never became a turn
# --------------------------------------------------------------------------- #

async def test_a_filtered_call_still_gets_the_card(fake_redis, monkeypatch):
    from cogs.shades import ShadesListener

    bot = make_bot(fake_redis, FakeLLM())
    cog = ShadesListener.__new__(ShadesListener)
    cog.bot = bot
    author = SimpleNamespace(id=ALICE, display_name="Alice", bot=False)
    message = SimpleNamespace(id=321, content="Moddy tu es là ?", author=author,
                              guild=bot.guild, channel=bot.channel, mentions=[],
                              role_mentions=[], reference=None)
    await cog._debug_filtered(message, "blocked")
    (card,) = bot.channel.sent
    (button,) = _debug_items(card)
    snapshot, _ = await debug_button.load(fake_redis, button.debug_id)
    assert snapshot["outcome"] == "filtered_blocked" and "excerpt" not in snapshot
    # Again right away: one card per channel every few seconds.
    await cog._debug_filtered(message, "blocked")
    assert len(bot.channel.sent) == 1
    # Not a call: nothing.
    await fake_redis.delete(f"shades:debug:filtered:{CHANNEL}")
    message.content = "il fait beau"
    await cog._debug_filtered(message, "blocked")
    assert len(bot.channel.sent) == 1


# --------------------------------------------------------------------------- #
# Persistence, i18n
# --------------------------------------------------------------------------- #

def test_persistent_and_carriers():
    registered = []
    ShadesDebugPersistence.register_persistent(SimpleNamespace(
        add_dynamic_items=lambda *items: registered.extend(items)))
    assert registered == [DebugButton]
    assert DebugButton.__discord_ui_compiled_template__.fullmatch(
        "moddy:shades:debug:" + "a" * 32)
    view = carrier("a" * 32)
    assert isinstance(view, discord.ui.View) and not isinstance(view, discord.ui.LayoutView)
    card = no_answer_card("a" * 32, "crashed", locale="fr")
    assert isinstance(card, discord.ui.LayoutView)


@pytest.mark.parametrize("locale", ["fr", "en-US", "es-ES", "pt-BR", "de"])
def test_i18n_keys(locale):
    data = json.load(open(f"locales/{locale}.json", encoding="utf-8"))
    keys = data["shades"]["debug"]
    for key in ("button", "title", "no_answer", "not_team", "expired", "body", "problems",
                "footer"):
        assert keys[key]
    assert "{outcome}" in keys["no_answer"] and "{name}" in keys["no_answer"]


async def test_a_blocked_call_says_until_when_with_the_bots_nickname(fake_redis):
    from datetime import datetime, timedelta, timezone

    from cogs.shades import ShadesListener

    repo = Repo()
    bot = make_bot(fake_redis, FakeLLM(), repo=repo)
    bot.guild.me.display_name = "Noddy"
    ends = datetime.now(timezone.utc) + timedelta(hours=1)
    await repo.add_block(user_id=ALICE, source="auto", guild_id=GUILD, level="serious",
                         reason="insults", expires_at=ends)
    cog = ShadesListener.__new__(ShadesListener)
    cog.bot = bot
    author = SimpleNamespace(id=ALICE, display_name="Alice", bot=False)
    message = SimpleNamespace(id=321, content="Moddy ???", author=author, guild=bot.guild,
                              channel=bot.channel, mentions=[], role_mentions=[],
                              reference=None)
    await cog._debug_filtered(message, "blocked")
    (card,) = bot.channel.sent
    text = " ".join(getattr(i, "content", "") for i in card["view"].walk_children())
    assert "Noddy" in text and f"<t:{int(ends.timestamp())}:R>" in text
