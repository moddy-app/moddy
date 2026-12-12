"""shades/native_actions.py (P1-08, PLAN §6.4, §8.7 a, §9.7)."""

from __future__ import annotations

from types import SimpleNamespace

import discord
import pytest

import config
from actions import runner
from shades import native_actions, perception, privacy
from shades.abuse import Outcome
from tests.actions.fakes import ALICE, BOB, Channel, Guild, Member, context, drain, make_bot
from tests.shades.shade_fakes import CHANNEL, FakeRepo, http_error, perceived


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    monkeypatch.setattr(config, "SHADES_ENABLED", True)
    privacy._memory.clear()
    yield
    privacy._memory.clear()


def setup(fake_redis=None, *, state="active", **turn):
    bot = make_bot(modules={"shades": state})
    bot.redis = fake_redis
    bot.db.shades = FakeRepo()
    bot.guilds = []
    if fake_redis is not None:
        fake_redis.values[privacy.LOADED_KEY] = "1"
    guild = Guild(Member(ALICE), Member(BOB))
    channel = Channel(CHANNEL)
    turn.setdefault("request_message_id", 111)
    state_obj = native_actions.TurnState(**turn)
    ctx = context(bot, guild, guild.get_member(ALICE), channel=channel, via_shade="moddy",
                  extras={native_actions.TURN_STATE: state_obj})
    return bot, guild, channel, ctx, state_obj


# --------------------------------------------------------------------------- #
# shades.react
# --------------------------------------------------------------------------- #

async def test_react_with_a_unicode_or_server_emoji():
    bot, guild, channel, ctx, _ = setup(last_message_id=222)
    assert (await runner.run("shades.react", ctx, {"emoji": "😂"})).ok
    guild.emojis = [SimpleNamespace(id=123456789012345678, available=True,
                                    __str__=lambda self: "<:pog:123456789012345678>")]
    result = await runner.run("shades.react", ctx, {"emoji": "<:pog:123456789012345678>",
                                                    "message": "last"})
    assert result.ok and channel.reactions[-1][0] == 222
    await drain(bot)
    assert [r["status"] for r in bot.db.actions.runs] == ["ok", "ok"]


async def test_react_refuses_foreign_emojis_and_text():
    bot, guild, channel, ctx, _ = setup()
    for emoji in ("<:nitro:999999999999999999>", "lol", "@everyone"):
        result = await runner.run("shades.react", ctx, {"emoji": emoji})
        assert result.reason_code == "emoji_invalid", emoji
    assert channel.reactions == []
    await drain(bot)


async def test_react_refused_by_discord_is_failed_not_done():
    bot, guild, channel, ctx, _ = setup()
    channel.react_error = http_error(discord.Forbidden)
    result = await runner.run("shades.react", ctx, {"emoji": "👍"})
    assert result.status == "failed" and result.done == {}
    await drain(bot)


# --------------------------------------------------------------------------- #
# privacy.opt_out / privacy.erase_my_data
# --------------------------------------------------------------------------- #

async def test_opt_out_only_for_the_requester(fake_redis):
    bot, guild, channel, ctx, _ = setup(fake_redis)
    result = await runner.run("privacy.opt_out", ctx, {"scope": "here"})
    assert result.ok and await privacy.is_opted_out(ALICE, guild.id, bot=bot)
    assert not await privacy.is_opted_out(BOB, guild.id, bot=bot)
    # no parameter can name someone else
    other = await runner.run("privacy.opt_out", ctx, {"scope": "here", "user": BOB})
    assert other.reason_code == "invalid_params"
    await runner.run("privacy.opt_out", ctx, {"scope": "everywhere"})
    assert await privacy.is_opted_out(ALICE, 12345, bot=bot)
    await drain(bot)


async def test_erase_posts_a_button_and_erases_nothing(fake_redis):
    from utils.shades_privacy_views import ShadesEraseButton

    bot, guild, channel, ctx, _ = setup(fake_redis)
    await perception.push(fake_redis, perceived(100, "salut", author_id=ALICE))
    result = await runner.run("privacy.erase_my_data", ctx, {})
    assert result.ok and result.data["erased"] is False
    view = channel.sent[-1]["view"]
    ids = [getattr(c, "custom_id", None) for c in view.walk_children()]
    assert f"moddy:shades:erase:{ALICE}:start" in ids                # only Alice can click
    assert channel.sent[-1]["allowed_mentions"].users is False
    assert len(await perception.recent(fake_redis, CHANNEL)) == 1   # nothing erased
    match = ShadesEraseButton.__discord_ui_compiled_template__.fullmatch(
        f"moddy:shades:erase:{ALICE}:start")
    assert match and match["action"] == "start"
    await drain(bot)


async def test_the_start_button_opens_an_ephemeral_confirmation(fake_redis, monkeypatch):
    from utils import shades_privacy_views as views
    from utils.i18n import i18n

    monkeypatch.setattr(i18n, "get_user_locale", lambda inter: "fr")
    bot, guild, channel, ctx, _ = setup(fake_redis)

    async def get_user(uid):
        return {"data": {}}

    bot.db.get_user = get_user
    sent, deferred = [], []

    async def defer(**kw):
        deferred.append(kw)

    async def send(**kw):
        sent.append(kw)

    response = SimpleNamespace(is_done=lambda: bool(deferred), defer=defer)
    inter = SimpleNamespace(client=bot, user=SimpleNamespace(id=ALICE), guild_id=guild.id,
                            response=response, followup=SimpleNamespace(send=send),
                            locale=discord.Locale.french)
    await views.ShadesEraseButton(ALICE, "start").callback(inter)
    assert deferred == [{"ephemeral": True, "thinking": True}] and sent[-1]["ephemeral"]
    ids = [getattr(c, "custom_id", None) for c in sent[-1]["view"].walk_children()]
    assert f"moddy:shades:erase:{ALICE}:confirm" in ids


# --------------------------------------------------------------------------- #
# shades.block_user
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("outcome,expected", [
    (Outcome("play"), "block_not_allowed"),
    (Outcome("insistent"), "block_not_allowed"),
    (Outcome(None), "block_not_allowed"),
])
async def test_block_refused_without_a_serious_level(fake_redis, outcome, expected):
    async def record():
        return outcome

    bot, guild, channel, ctx, _ = setup(fake_redis, record_attempt=record)
    result = await runner.run("shades.block_user", ctx, {"reason": "spam"})
    assert result.reason_code == expected
    await drain(bot)


async def test_block_accepted_on_the_requesters_own_serious_turn(fake_redis):
    calls = []

    async def record():
        calls.append(1)
        return Outcome("serious", blocked_s=3600)

    bot, guild, channel, ctx, _ = setup(fake_redis, record_attempt=record)
    result = await runner.run("shades.block_user", ctx, {"reason": "jailbreak"})
    assert result.ok and result.done == {"level": "serious", "seconds": 3600}
    assert calls == [1]
    await drain(bot)


async def test_block_paul_never_blocks_paul(fake_redis):
    async def record():
        return Outcome("serious", blocked_s=3600)

    bot, guild, channel, ctx, _ = setup(fake_redis, record_attempt=record)
    result = await runner.run("shades.block_user", ctx, {"member": BOB})
    assert result.reason_code == "invalid_params"                    # there is no target
    without_state = context(bot, guild, guild.get_member(ALICE), channel=channel)
    assert (await runner.run("shades.block_user", without_state, {})).reason_code \
        == "block_not_allowed"
    await drain(bot)
