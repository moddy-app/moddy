"""Custom messages (MDY-231): format, rendering, sending, editing, dashboard, texts.

    pytest tests/test_custom_messages.py -q
"""

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from actions import registry as actions_registry
from actions import runner
from actions.spec import ActionContext, ActionResult, Actor
from cogs.custom_messages import CustomMessages
from core.custommessages import model
from services.custom_message_service import CustomMessageService, allowed_mentions
from tests.actions.fakes import FakeActionsRepo, Guild, Member
from utils import custom_message_views as views
from utils.errors import MissingPermissions

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")

FULL = {
    "accent_color": 0x5865F2,
    "blocks": [
        {"type": "text", "content": "# Hello\nSomething **new** <@&111111111111111111>"},
        {"type": "separator", "large": True},
        {"type": "gallery", "images": [{"url": "https://example.com/a.png"}]},
        {"type": "section", "texts": ["One", "Two"],
         "thumbnail": {"url": "https://example.com/b.png"}},
        {"type": "section", "texts": ["Three"],
         "button": {"label": "Go", "url": "https://example.com"}},
        {"type": "buttons", "buttons": [{"label": "Site", "url": "https://moddy.app"},
                                        {"emoji": "🔗", "url": "http://example.com/x"}]},
    ],
}


def _text(content="Hi"):
    return {"blocks": [{"type": "text", "content": content}]}


# -- the format ------------------------------------------------------------- #

def test_a_full_message_is_kept_as_written():
    stored = model.parse(FULL).stored()
    assert [b["type"] for b in stored["blocks"]] == [b["type"] for b in FULL["blocks"]]
    assert stored["accent_color"] == 0x5865F2
    assert model.parse(stored).stored() == stored
    assert model.role_mentions(model.parse(FULL)) == [111111111111111111]


@pytest.mark.parametrize("payload, code, field", [
    ({"blocks": []}, "block_count", "blocks"),
    (_text("   "), "text_empty", "blocks.0.content"),
    (_text("x" * 3801), "text_too_long", "blocks.0.content"),
    ({"blocks": [{"type": "gallery", "images": [{"url": "ftp://a/b.png"}]}]},
     "url", "blocks.0.images.0.url"),
    ({"blocks": [{"type": "buttons", "buttons": [{"url": "https://a.fr"}]}]},
     "button_empty", "blocks.0.buttons.0"),
    ({"blocks": [{"type": "buttons",
                  "buttons": [{"label": "a", "url": "javascript:alert(1)"}]}]},
     "url", "blocks.0.buttons.0.url"),
    ({"blocks": [{"type": "buttons",
                  "buttons": [{"label": "a", "url": "https://a.fr", "emoji": "hello"}]}]},
     "emoji", "blocks.0.buttons.0.emoji"),
    ({"blocks": [{"type": "section", "texts": ["a"]}]}, "section_accessory", "blocks.0"),
    ({"blocks": [{"type": "video"}]}, "shape", "blocks.0"),
    (dict(_text(), extra=1), "shape", "extra"),
    ({"blocks": [{"type": "buttons", "buttons": [{"label": "a", "url": "https://a.fr"}] * 6}]},
     "item_count", "blocks.0.buttons"),
])
def test_what_cannot_be_posted_is_named(payload, code, field):
    with pytest.raises(model.InvalidMessage) as error:
        model.parse(payload)
    assert (error.value.code, error.value.field) == (code, field)


def test_the_limits_of_the_whole_message():
    row = {"type": "buttons", "buttons": [{"label": "a", "url": "https://a.fr"}] * 5}
    with pytest.raises(model.InvalidMessage) as error:
        model.parse({"blocks": [row] * 7})          # 43 components
    assert error.value.code == "too_many_components"
    assert model.component_count(model.parse({"blocks": [row] * 4})) == 25
    with pytest.raises(model.InvalidMessage) as error:
        model.parse({"blocks": [{"type": "text", "content": "x" * 2000}] * 2})
    assert error.value.code == "text_too_long"


# -- rendering -------------------------------------------------------------- #

def test_the_message_is_one_container_with_link_buttons():
    components = views.layout(model.parse(FULL)).to_components()
    assert len(components) == 1 and components[0]["type"] == 17
    assert [c["type"] for c in components[0]["components"]] == [10, 14, 12, 9, 9, 1]
    buttons = components[0]["components"][-1]["components"]
    assert [b["style"] for b in buttons] == [5, 5]


# -- buttons and menus that answer ------------------------------------------- #

def _reply(text="Private"):
    return {"blocks": [{"type": "text", "content": text}]}


INTERACTIVE = {"blocks": [
    {"type": "text", "content": "Choose"},
    {"type": "section", "texts": ["Help"],
     "button": {"label": "More", "reply": _reply("From the section")}},
    {"type": "buttons", "buttons": [
        {"label": "Rules", "style": "primary", "reply": _reply("The rules <:ok:123456789012345678>")},
        {"label": "Site", "url": "https://moddy.app"}]},
    {"type": "select", "placeholder": "A topic", "options": [
        {"label": "One", "description": "first", "emoji": "🔗", "reply": _reply("Answer one")},
        {"label": "Two", "reply": {"accent_color": 7, "blocks": [
            {"type": "buttons", "buttons": [{"label": "Read", "url": "https://a.fr"}]}]}}]},
]}


def test_buttons_and_menus_carry_their_own_reply():
    message = model.parse(INTERACTIVE)
    assert list(model.replies(message)) == ["1:0", "2:0", "3:0", "3:1"]
    assert message.blocks[2].buttons[0].style == "primary"
    assert message.blocks[1].button.style == "secondary"       # the default
    assert message.blocks[2].buttons[1].style is None          # a link has none
    assert model.parse(message.stored()).stored() == message.stored()
    assert "From the section" in model.all_texts(message)


def _button_block(**button):
    return {"blocks": [{"type": "buttons", "buttons": [dict(label="a", **button)]}]}


def _menu(*options):
    return {"blocks": [{"type": "select", "options": list(options)}]}


@pytest.mark.parametrize("payload, code, field", [
    (_button_block(), "button_action", "blocks.0.buttons.0"),
    (_button_block(url="https://a.fr", reply=_reply()), "button_action", "blocks.0.buttons.0"),
    (_button_block(reply=_reply("  ")), "text_empty", "blocks.0.buttons.0.reply.blocks.0.content"),
    (_button_block(reply=_button_block(reply=_reply())), "reply_interactive",
     "blocks.0.buttons.0.reply"),
    (_button_block(reply=_menu({"label": "x", "reply": _reply()})), "reply_interactive",
     "blocks.0.buttons.0.reply"),
    (_button_block(reply={"blocks": []}), "block_count", "blocks.0.buttons.0.reply.blocks"),
    (_menu(), "item_count", "blocks.0.options"),
    (_menu({"label": " ", "reply": _reply()}), "option_empty", "blocks.0.options.0.label"),
    (_menu({"label": "x"}), "button_action", "blocks.0.options.0"),
    (_menu(*[{"label": "x", "reply": _reply()}] * 26), "item_count", "blocks.0.options"),
    ({"blocks": _menu(*[{"label": "x", "reply": _reply()}] * 13)["blocks"] * 2},
     "too_many_replies", ""),
])
def test_what_a_reply_cannot_be(payload, code, field):
    with pytest.raises(model.InvalidMessage) as error:
        model.parse(payload)
    assert (error.value.code, error.value.field) == (code, field)


def test_every_reply_control_outlives_a_restart():
    view = views.layout(model.parse(INTERACTIVE))
    ids = [i.custom_id for i in view.walk_children() if isinstance(i, discord.ui.DynamicItem)]
    templates = [c.__discord_ui_compiled_template__ for c in (views.ReplyButton, views.ReplySelect)]
    assert len(ids) == 3 and len(set(ids)) == 3
    assert all(any(t.fullmatch(i) for t in templates) and len(i) <= 100 for i in ids)
    rows = view.to_components()[0]["components"]
    assert rows[1]["accessory"]["style"] == 2                  # a section button
    assert [b["style"] for b in rows[2]["components"]] == [1, 5]
    assert [o["value"] for o in rows[3]["components"][0]["options"]] == ["0", "1"]


def _click(row, message_id=4242):
    db = SimpleNamespace(get_custom_message=AsyncMock(return_value=row))
    response = SimpleNamespace(send_message=AsyncMock(), is_done=lambda: False)
    return SimpleNamespace(client=SimpleNamespace(db=db), response=response, guild_id=900,
                           message=SimpleNamespace(id=message_id), locale=discord.Locale.french,
                           user=SimpleNamespace(id=5))


def test_a_click_reads_the_stored_message_and_answers_only_its_author():
    async def run():
        interaction = _click({"payload": model.parse(INTERACTIVE).stored()})
        await views.ReplySelect.callback(
            SimpleNamespace(block=3, item=SimpleNamespace(values=["0"])),
            interaction)
        return interaction

    interaction = asyncio.run(run())
    interaction.client.db.get_custom_message.assert_awaited_once_with(900, 4242)
    sent = interaction.response.send_message.await_args.kwargs
    assert sent["ephemeral"] is True and sent["allowed_mentions"].everyone is False
    assert "Answer one" in json.dumps(sent["view"].to_components())


@pytest.mark.parametrize("row", [None, {"payload": {"blocks": [{"type": "text", "content": "x"}]}}])
def test_a_reply_that_is_gone_is_said_so(row):
    interaction = _click(row)

    async def run():
        await views.ReplyButton(0, 0).callback(interaction)

    asyncio.run(run())
    sent = interaction.response.send_message.await_args.kwargs
    assert sent["ephemeral"] is True and "commands." not in json.dumps(sent["view"].to_components())


# -- sending and editing ---------------------------------------------------- #

def _perms(*names):
    return discord.Permissions(**{n: True for n in names})


def _channel(member_perms, bot_perms, *, bot_id=99):
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 500
    channel.name = "annonces"
    channel.permissions_for.side_effect = \
        lambda who: _perms(*(bot_perms if who.id == bot_id else member_perms))
    channel.send = AsyncMock(return_value=SimpleNamespace(id=7001))
    partial = SimpleNamespace(edit=AsyncMock())
    channel.get_partial_message = MagicMock(return_value=partial)
    channel.partial = partial
    return channel


AUTHOR = ("manage_guild", "view_channel", "send_messages")
BOT_OK = ("view_channel", "send_messages", "read_message_history")


def _world(member=AUTHOR, bot=BOT_OK, row=None):
    alice = Member(10, perms=member)
    guild = Guild(alice, me=Member(99, perms=bot))
    channel = _channel(member, bot)
    channel.guild = guild
    db = SimpleNamespace(
        pool=object(), actions=FakeActionsRepo(),
        save_custom_message=AsyncMock(), update_custom_message=AsyncMock(),
        mark_custom_message_deleted=AsyncMock(),
        get_custom_message=AsyncMock(return_value=row))
    fake_bot = SimpleNamespace(db=db, redis=None, get_cog=lambda name: None,
                               get_guild=lambda gid: guild if gid == guild.id else None)
    fake_bot.custom_messages = CustomMessageService(fake_bot)
    return fake_bot, guild, channel, alice


async def _run(fake_bot, guild, channel, member, action="custom_messages.send", **params):
    actions_registry.load()
    ctx = ActionContext(bot=fake_bot, guild=guild, channel=channel,
                        actor=Actor(surface="slash", member=member, user_id=member.id))
    params.setdefault("message", _text())
    result = await runner.run(action, ctx, params)
    await asyncio.sleep(0.01)          # the audit row is written in the background
    return result


async def test_a_message_is_posted_and_remembered():
    fake_bot, guild, channel, alice = _world()
    result = await _run(fake_bot, guild, channel, alice)
    assert result.ok, result.reason_code
    assert result.data["message_id"] == "7001"
    assert result.data["url"].endswith("/900/500/7001")
    args, kwargs = fake_bot.db.save_custom_message.await_args
    assert args[:3] == (7001, 900, 500) and kwargs == {
        "author_id": 10, "source": "command", "webhook_id": None}
    assert channel.send.await_args.kwargs["view"].to_components()[0]["type"] == 17
    # What is in the message never reaches the audit log.
    assert "Hi" not in json.dumps(fake_bot.db.actions.runs[-1], default=str)


@pytest.mark.parametrize("member, bot, reason", [
    (("view_channel", "send_messages"), BOT_OK, "member_perms"),
    (("manage_guild", "view_channel"), BOT_OK, "member_perms"),
    (AUTHOR, ("view_channel",), "bot_perms"),
])
async def test_permissions_of_both_are_checked_on_the_channel(member, bot, reason):
    fake_bot, guild, channel, alice = _world(member, bot)
    result = await _run(fake_bot, guild, channel, alice)
    assert (result.status, result.reason_code) == ("refused", reason)
    channel.send.assert_not_awaited()


async def test_a_refusal_from_discord_is_a_failure_not_a_success():
    fake_bot, guild, channel, alice = _world()
    channel.send.side_effect = discord.Forbidden(MagicMock(status=403), "Missing Permissions")
    result = await _run(fake_bot, guild, channel, alice)
    assert (result.status, result.reason_code) == ("failed", "discord_forbidden")
    fake_bot.db.save_custom_message.assert_not_awaited()


async def test_an_invalid_message_is_refused_with_its_field():
    fake_bot, guild, channel, alice = _world()
    result = await _run(fake_bot, guild, channel, alice, message=_text(" "))
    assert result.reason_code == "custom_message_invalid_message"
    assert result.reason_vars == {"problem": "text_empty", "field": "blocks.0.content"}


async def test_an_edit_rewrites_the_message_in_place():
    fake_bot, guild, channel, alice = _world(row={"channel_id": 500})
    result = await _run(fake_bot, guild, channel, alice, "custom_messages.edit", message_id=7001)
    assert result.ok, result.reason_code
    channel.get_partial_message.assert_called_once_with(7001)
    channel.partial.edit.assert_awaited_once()
    fake_bot.db.update_custom_message.assert_awaited_once()


@pytest.mark.parametrize("row", [None, {"channel_id": 501}])
async def test_only_a_custom_message_of_that_channel_is_edited(row):
    fake_bot, guild, channel, alice = _world(row=row)
    result = await _run(fake_bot, guild, channel, alice, "custom_messages.edit", message_id=7001)
    assert result.reason_code == "custom_message_not_custom"
    channel.partial.edit.assert_not_awaited()


async def test_a_deleted_message_is_reported_and_forgotten():
    fake_bot, guild, channel, alice = _world(row={"channel_id": 500})
    channel.partial.edit.side_effect = discord.NotFound(MagicMock(status=404), "Unknown Message")
    result = await _run(fake_bot, guild, channel, alice, "custom_messages.edit", message_id=7001)
    assert result.reason_code == "custom_message_message_gone"
    fake_bot.db.mark_custom_message_deleted.assert_awaited_once_with(7001)


def test_pings_stop_at_what_the_author_could_ping():
    message = model.parse(_text("<@&111111111111111111> <@&222222222222222222> @everyone"))
    mentionable = SimpleNamespace(id=111111111111111111, mentionable=True)
    closed = SimpleNamespace(id=222222222222222222, mentionable=False)
    roles = {r.id: r for r in (mentionable, closed)}
    fake_bot, guild, channel, alice = _world()
    guild.roles = roles
    allowed = allowed_mentions(alice, channel, message)
    assert allowed.everyone is False and allowed.roles == [mentionable]
    fake_bot, guild, channel, alice = _world(AUTHOR + ("mention_everyone",))
    allowed = allowed_mentions(alice, channel, message)
    assert allowed.everyone is True and allowed.roles is True


# -- dashboard -------------------------------------------------------------- #

async def test_the_dashboard_gets_the_same_checks_and_answers(monkeypatch):
    fake_bot, guild, channel, alice = _world()
    guild.get_channel_or_thread = lambda cid: channel if cid == 500 else None
    guild.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "?"))
    cog = CustomMessages(fake_bot)
    ask = lambda **payload: cog.handle_backend_task("custom_message_send", guild.id, payload)

    done = await ask(actor_id="10", channel_id="500", message=_text())
    assert done["ok"] and done["data"]["message_id"] == "7001"
    assert fake_bot.db.save_custom_message.await_args.kwargs["source"] == "dashboard"

    assert (await ask(actor_id="10", channel_id="1", message=_text()))["error"] == "channel_unknown"
    assert (await ask(channel_id="500", message=_text()))["error"] == "actor_not_found"
    assert (await ask(actor_id="10", channel_id="500"))["error"] == "invalid_params"
    assert (await cog.handle_backend_task(
        "custom_message_send", 1, {}))["error"] == "guild_not_found"


async def test_the_command_only_leads_to_the_dashboard():
    cog = CustomMessages(SimpleNamespace())
    sent = AsyncMock()
    click = SimpleNamespace(permissions=_perms("manage_guild"), guild_id=900, user=Member(10),
                            locale=discord.Locale.french,
                            response=SimpleNamespace(send_message=sent))
    await CustomMessages.message.callback(cog, click)
    card = json.dumps(sent.await_args.kwargs["view"].to_components())
    assert "/servers/900/messages" in card and "commands." not in card
    click.permissions = _perms()
    with pytest.raises(MissingPermissions):
        await CustomMessages.message.callback(cog, click)


# -- texts ------------------------------------------------------------------ #

def _keys(node, prefix=""):
    if not isinstance(node, dict):
        return {prefix}
    return set().union(*(_keys(v, f"{prefix}.{k}") for k, v in node.items()))


def test_every_text_exists_in_every_language():
    source = "".join((ROOT / path).read_text(encoding="utf-8") for path in (
        "utils/custom_message_views.py", "cogs/custom_messages.py"))
    used = set(re.findall(r"_tm\(\"([a-z_.]+)\"", source))
    reference = None
    for locale in LOCALES:
        data = json.loads((ROOT / f"locales/{locale}.json").read_text(encoding="utf-8"))
        block = data["commands"]["message"]
        keys = _keys(block)
        reference = reference or keys
        assert keys == reference, locale
        assert not {f".{k}" for k in used} - keys, locale
        assert data["actions"]["custom_messages"]["send"]["description"]
        for reason in ("unavailable", "channel_type", "invalid_message", "not_custom",
                       "message_gone", "rejected", *REASONS):
            assert data["actions"]["reasons"][f"custom_message_{reason}"], (locale, reason)


def test_the_command_is_named_in_every_discord_language():
    for path in (ROOT / "locales/commands").glob("*.json"):
        commands = json.loads(path.read_text(encoding="utf-8"))["commands"]
        for name in ("message",):
            assert commands[name]["name"] and len(commands[name]["description"]) <= 100, path.name


# -- collapsible blocks and "…" menus --------------------------------------- #

def _fold(*blocks, label="More", **extra):
    return {"type": "collapsible", "items": [{"label": label, "blocks": list(blocks), **extra}]}


def _menu(*actions):
    return {"menu": list(actions)}


NEXT = {"blocks": [
    {"type": "text", "content": "Top"},
    {"type": "separator"},
    _fold({"type": "text", "content": "Hidden <@&123456789012345678>"},
          {"type": "buttons", "buttons": [
              {"label": "Inside", "reply": _reply("From the fold")},
              _menu({"label": "Docs", "url": "https://moddy.app"},
                    {"label": "Rules", "danger": True, "reply": _reply("From the menu")})]}),
    {"type": "separator", "large": True},
    {"type": "section", "texts": ["Manage"], "button": _menu({"label": "Help", "reply": _reply("Help")})},
]}


def test_next_components_are_parsed_addressed_and_counted():
    message = model.parse(NEXT)
    assert set(model.replies(message)) == {"2.0.1:0", "2.0.1:1:1", "4:0:0"}
    assert "Hidden <@&123456789012345678>" in model.texts(message)
    assert model.role_mentions(message) == [123456789012345678]
    # container, text, separator, collapsible(text, row(button, menu+2)), separator,
    # section(text, menu+1)
    assert model.component_count(message) == 1 + 1 + 1 + 1 + 1 + (1 + 1 + 3) + 1 + (1 + 1 + 2)
    assert model.parse(message.stored()).stored() == message.stored()


@pytest.mark.parametrize("payload,code", [
    ({"blocks": [_fold({"type": "text", "content": "a"}, label=" ")]}, "title_empty"),
    ({"blocks": [{"type": "collapsible", "items": []}]}, "item_count"),
    ({"blocks": [_fold(_fold({"type": "text", "content": "a"}))]}, "shape"),
    ({"blocks": [{"type": "buttons", "buttons": [_menu()]}]}, "item_count"),
    ({"blocks": [{"type": "buttons", "buttons": [_menu({"label": "a"})]}]}, "button_action"),
    ({"blocks": [{"type": "buttons", "buttons": [
        {"menu": [{"label": "a", "url": "https://a.b"}], "url": "https://a.b"}]}]}, "button_action"),
    ({"blocks": [{"type": "buttons", "buttons": [{"label": "a", "reply": {"blocks": [
        {"type": "buttons", "buttons": [_menu({"label": "b", "reply": _reply("c")})]}]}}]}]},
     "reply_interactive"),
    ({"blocks": [{"type": "buttons", "buttons": [{"label": "a", "reply": {"blocks": [
        _fold({"type": "buttons", "buttons": [{"label": "b", "reply": _reply("c")}]})]}}]}]},
     "reply_interactive"),
])
def test_next_components_refusals(payload, code):
    with pytest.raises(model.InvalidMessage) as error:
        model.parse(payload)
    assert error.value.code == code


def test_next_components_render_and_keep_their_ids():
    view = views.layout(model.parse(NEXT))
    payload = view.to_components()[0]["components"]
    assert [c["type"] for c in payload] == [10, 14, 24, 14, 9]
    # No line of ours against the collapsible's own.
    assert payload[1]["divider"] is False and payload[3]["divider"] is False
    ids = [item.custom_id for item in view.walk_children() if getattr(item, "custom_id", None)]
    assert "moddy:msg:btn:2.0.1:0" in ids
    assert "moddy:msg:act:2.0.1:1:1" in ids and "moddy:msg:act:4:0:0" in ids
    for custom_id in ids:
        template = (views.ReplyAction if ":act:" in custom_id else views.ReplyButton)
        assert template.__discord_ui_compiled_template__.fullmatch(custom_id), custom_id


# -- frames, senders and buttons that act ------------------------------------ #

#: Every code of the effects and of the webhook, read from the sources.
REASONS = sorted(set(re.findall(
    r'(?:EffectRefused|MessageError|refused)\("(?:custom_message_)?((?:press|role|effect|webhook)_\w+)"',
    "".join((ROOT / p).read_text(encoding="utf-8") for p in (
        "services/custom_message_effects.py", "services/custom_message_service.py",
        "services/custom_message_actions.py")))))

RED, BLUE, STAFF = 111111111111111111, 222222222222222222, 333333333333333333
LOBBY = 444444444444444444


def _act(*effects, **button):
    return _button_block(effects=list(effects), **button)


def _roles(*ids, mode="toggle"):
    return {"type": "role", "mode": mode, "role_ids": [str(i) for i in ids]}


def _write(content="{user} needs help"):
    return {"type": "message", "channel_id": str(LOBBY), "content": content}


def test_the_codes_were_found():
    assert {"press_role", "role_author", "webhook_bot", "effect_ticket"} <= set(REASONS)


def test_blocks_stand_on_their_own_with_several_frames():
    message = model.parse({"framed": False, "accent_color": 5, "blocks": [
        {"type": "text", "content": "Outside"},
        {"type": "container", "accent_color": 7, "blocks": [
            {"type": "text", "content": "Inside"},
            _fold({"type": "buttons", "buttons": [{"label": "Go", "reply": _reply("Deep")}]})]},
    ]})
    assert message.accent_color is None                        # no frame to colour
    assert [path for path, _ in model.walk(message)] == ["0", "1", "1.0.0", "1.0.1", "1.0.1.0.0"]
    assert set(model.replies(message)) == {"1.0.1.0.0:0"}
    assert model.component_count(message) == 1 + 1 + 1 + 1 + 2
    sent = views.layout(message)
    assert [c["type"] for c in sent.to_components()] == [10, 17]
    button = next(i for i in sent.walk_children() if isinstance(i, discord.ui.DynamicItem))
    assert views.ReplyButton.__discord_ui_compiled_template__.fullmatch(button.custom_id)


@pytest.mark.parametrize("payload, code, field", [
    ({"blocks": [{"type": "container", "blocks": [{"type": "text", "content": "a"}]}]},
     "nested_container", ""),
    (_act(_roles()), "effect_incomplete", "blocks.0.buttons.0.effects.0.role_ids"),
    (_act({"type": "message", "channel_id": "", "content": "a"}), "effect_incomplete",
     "blocks.0.buttons.0.effects.0.channel_id"),
    (_act({"type": "ticket", "category": ""}), "effect_incomplete",
     "blocks.0.buttons.0.effects.0.category"),
    (_act(_write(), _write()), "effect_twice", "blocks.0.buttons.0.effects"),
    (_act(_roles(RED), url="https://a.fr"), "button_action", "blocks.0.buttons.0"),
    (_button_block(reply=_act(_roles(RED))), "reply_interactive", "blocks.0.buttons.0.reply"),
    ({"sender": {"name": "Discord Team"}, **_text()}, "sender_name", "sender.name"),
    ({"sender": {"name": "A", "avatar_url": "nope"}, **_text()}, "url", "sender.avatar_url"),
])
def test_what_an_effect_a_frame_or_a_sender_cannot_be(payload, code, field):
    with pytest.raises(model.InvalidMessage) as error:
        model.parse(payload)
    assert (error.value.code, error.value.field) == (code, field)


def test_an_effect_is_found_by_its_json_path():
    message = model.parse({"framed": False, "blocks": [{"type": "container", "blocks": [
        _fold({"type": "section", "texts": ["a"], "button": _menu(
            {"label": "b", "effects": [_roles(RED)]})})]}]})
    assert [f for f, _ in model.effects(message)] == [
        "blocks.0.blocks.0.items.0.blocks.0.button.menu.0.effects.0"]


class FakeRole:
    managed = mentionable = False

    def __init__(self, role_id, position, **perms):
        self.id, self.position, self.name = role_id, position, f"role-{position}"
        self.permissions, self.mention = _perms(*perms), f"<@&{role_id}>"

    def __ge__(self, other):
        return self.position >= other.position


def _effects_world(member=AUTHOR + ("manage_roles",), bot=BOT_OK + ("manage_roles",), row=None):
    fake_bot, guild, channel, alice = _world(member, bot, row)
    guild.roles = {r.id: r for r in (
        FakeRole(RED, 2), FakeRole(BLUE, 3), FakeRole(STAFF, 4, kick_members=True))}
    alice.top_role.position, guild.me.top_role.position = 10, 50
    alice.roles, alice.display_name = [guild.roles[BLUE]], f"Al*ice* <@&{BLUE}>"
    alice.add_roles, alice.remove_roles = AsyncMock(), AsyncMock()
    lobby = _channel(member, bot)
    lobby.id, lobby.guild = LOBBY, guild
    guild.get_channel_or_thread = lambda cid: lobby if cid == LOBBY else None
    return fake_bot, guild, channel, alice, lobby


@pytest.mark.parametrize("payload, member, bot, position, reason", [
    (_act(_roles(RED)), AUTHOR, BOT_OK + ("manage_roles",), 10, "role_author"),
    (_act(_roles(BLUE)), AUTHOR + ("manage_roles",), BOT_OK + ("manage_roles",), 3, "role_author"),
    (_act(_roles(RED)), AUTHOR + ("manage_roles",), BOT_OK, 10, "role_bot"),
    (_act(_roles(STAFF)), AUTHOR + ("manage_roles",), BOT_OK + ("manage_roles",), 10,
     "role_sensitive"),
    (_act(_roles(999999999999999999)), AUTHOR + ("manage_roles",), BOT_OK, 10, "role_unknown"),
    (_act({"type": "message", "channel_id": "1" * 18, "content": "a"}), AUTHOR, BOT_OK, 10,
     "effect_channel"),
    (_act({"type": "ticket", "category": "p_1:c_1"}), AUTHOR, BOT_OK, 10, "effect_ticket"),
])
async def test_an_author_only_hands_out_what_they_could_give(payload, member, bot, position, reason):
    fake_bot, guild, channel, alice, _ = _effects_world(member, bot)
    alice.top_role.position = position
    result = await _run(fake_bot, guild, channel, alice, message=payload)
    assert result.reason_code == f"custom_message_{reason}"
    assert result.reason_vars["field"] == "blocks.0.buttons.0.effects.0"
    channel.send.assert_not_awaited()


async def test_fixing_a_text_does_not_need_the_rights_of_the_roles():
    stored = model.parse(_act(_roles(RED))).stored()
    fake_bot, guild, channel, alice, _ = _effects_world(AUTHOR, row={
        "channel_id": 500, "payload": stored})
    assert (await _run(fake_bot, guild, channel, alice, "custom_messages.edit",
                       message_id=7001, message=_act(_roles(RED)))).ok
    refused = await _run(fake_bot, guild, channel, alice, "custom_messages.edit",
                         message_id=7001, message=_act(_roles(RED, BLUE)))
    assert refused.reason_code == "custom_message_role_author"


async def _press(world, payload, key="0:0"):
    fake_bot, guild, channel, alice, lobby = world
    fake_bot.db.get_custom_message.return_value = {
        "message_id": 7001, "channel_id": 500, "author_id": 10, "updated_by": None,
        "payload": model.parse(payload).stored()}
    actions_registry.load()
    ctx = ActionContext(bot=fake_bot, guild=guild, channel=channel,
                        actor=Actor(surface="button", member=alice, user_id=alice.id))
    return await runner.run("custom_messages.press", ctx, {"message_id": 7001, "key": key})


async def test_a_click_switches_roles_and_says_exactly_that():
    world = _effects_world(member=("view_channel",))           # anyone can click
    alice = world[3]
    result = await _press(world, _act(_roles(RED, BLUE), reply=_reply("Welcome")))
    assert result.ok, result.reason_code
    assert alice.add_roles.await_args.args[0].id == RED
    assert alice.remove_roles.await_args.args[0].id == BLUE
    part, pressed = result.native
    assert pressed.done == [("role_added", f"<@&{RED}>"), ("role_removed", f"<@&{BLUE}>")]
    card = json.dumps(views.pressed_view(part, pressed, "fr").to_components(), ensure_ascii=False)
    assert "Welcome" in card and f"Tu as maintenant <@&{RED}>." in card


async def test_a_role_that_became_sensitive_is_no_longer_given():
    world = _effects_world()
    result = await _press(world, _act(_roles(RED, STAFF)))
    assert result.reason_code == "custom_message_press_role"
    world[3].add_roles.assert_not_awaited()                    # nothing by halves


async def test_a_refusal_of_discord_is_never_reported_as_done():
    forbidden = discord.Forbidden(MagicMock(status=403), "Missing Permissions")
    world = _effects_world()
    world[3].add_roles.side_effect = forbidden
    result = await _press(world, _act(_roles(RED)))
    assert (result.status, result.reason_code) == ("failed", "discord_forbidden")
    # Halfway: what was done and what was not are both said.
    world = _effects_world()
    world[4].send.side_effect = forbidden
    part, pressed = (await _press(world, _act(_roles(RED), _write()))).native
    assert pressed.done == [("role_added", f"<@&{RED}>")]
    card = json.dumps(views.pressed_view(part, pressed, "en-US").to_components())
    assert "You now have" in card and "The rest was not done" in card


async def test_a_click_writes_in_a_channel_without_being_a_way_to_ping():
    world = _effects_world()
    lobby = world[4]
    result = await _press(world, _act(_write(f"{{username}} / {{user}} <@&{RED}> @everyone")))
    assert result.ok, result.reason_code
    sent = lobby.send.await_args.kwargs
    text = json.dumps(sent["view"].to_components(), ensure_ascii=False)
    assert "Al\\\\*ice" in text and "<@10>" in text and f"<@&{BLUE}>" not in text
    allowed = sent["allowed_mentions"]
    assert allowed.everyone is False and allowed.roles == []   # RED is not mentionable
    assert [u.id for u in allowed.users] == [10]
    # Once a minute.
    again = await _press(world, _act(_write()))
    assert again.reason_code == "custom_message_press_cooldown"
    assert lobby.send.await_count == 1


async def test_a_click_opens_a_ticket_through_the_tickets_module(monkeypatch):
    world = _effects_world()
    real, seen = runner.run, []

    async def run(action, ctx, params, **kwargs):
        if action != "tickets.open":
            return await real(action, ctx, params, **kwargs)
        seen.append(params)
        result = ActionResult("ok")
        result.native = SimpleNamespace(mention="<#9>")
        return result

    monkeypatch.setattr(runner, "run", run)
    result = await _press(world, _act({"type": "ticket", "category": "p_1:c_1"}))
    assert seen == [{"category": "p_1:c_1"}] and result.native[1].done == [("ticket", "<#9>")]


async def test_a_disabled_or_gone_button_does_nothing():
    world = _effects_world()
    for payload, key in ((_act(_roles(RED), disabled=True), "0:0"), (_act(_roles(RED)), "3:0")):
        assert (await _press(world, payload, key)).reason_code == "custom_message_press_gone"
    world[3].add_roles.assert_not_awaited()


# -- another name and picture ------------------------------------------------ #

SENDER = {"sender": {"name": "The Baker", "avatar_url": "https://a.fr/b.png"}}


def _webhook_world(member=AUTHOR + ("manage_webhooks",), bot=BOT_OK + ("manage_webhooks",),
                   row=None, hooks=()):
    world = _world(member, bot, row)
    channel = world[2]
    hook = SimpleNamespace(id=55, token="t", name="Moddy Messages",
                           send=AsyncMock(return_value=SimpleNamespace(id=7002)),
                           edit_message=AsyncMock())
    channel.webhooks = AsyncMock(return_value=list(hooks) if hooks != "own" else [hook])
    channel.create_webhook = AsyncMock(return_value=hook)
    world[1].me.display_name = "Moddy"
    world[1].me.display_avatar = SimpleNamespace(url="https://cdn/moddy.png")
    return world, hook


async def test_a_sender_goes_through_a_webhook_of_moddy():
    world, hook = _webhook_world()
    result = await _run(*world, message={**_text(), **SENDER})
    assert result.ok, result.reason_code
    world[2].send.assert_not_awaited()
    sent = hook.send.await_args.kwargs
    assert (sent["username"], sent["avatar_url"]) == ("The Baker", "https://a.fr/b.png")
    assert sent["wait"] is True and "thread" not in sent
    assert world[0].db.save_custom_message.await_args.kwargs["webhook_id"] == 55
    # The next one reuses it, and an empty half is Moddy's own.
    world, hook = _webhook_world(hooks="own")
    assert (await _run(*world, message={**_text(), "sender": {"name": "The Baker"}})).ok
    world[2].create_webhook.assert_not_awaited()
    assert hook.send.await_args.kwargs["avatar_url"] == "https://cdn/moddy.png"


async def test_an_empty_sender_is_moddy():
    world, hook = _webhook_world()
    assert (await _run(*world, message={**_text(), "sender": {"name": " "}})).ok
    hook.send.assert_not_awaited()
    world[2].send.assert_awaited_once()


@pytest.mark.parametrize("member, bot, reason", [
    (AUTHOR, BOT_OK + ("manage_webhooks",), "webhook_author"),
    (AUTHOR + ("manage_webhooks",), BOT_OK, "webhook_bot"),
])
async def test_another_name_needs_manage_webhooks(member, bot, reason):
    world, hook = _webhook_world(member, bot)
    result = await _run(*world, message={**_text(), **SENDER})
    assert result.reason_code == f"custom_message_{reason}"
    hook.send.assert_not_awaited()


async def test_only_its_webhook_edits_a_message_and_its_sender_stays():
    row = {"channel_id": 500, "webhook_id": 55,
           "payload": model.parse({**_text(), **SENDER}).stored()}
    world, hook = _webhook_world(row=row, hooks="own")
    edited = {**_text("New"), "sender": {"name": "Someone else"}}
    assert (await _run(*world, "custom_messages.edit", message_id=7002, message=edited)).ok
    hook.edit_message.assert_awaited_once()
    stored = world[0].db.update_custom_message.await_args.args[1]
    assert stored["sender"]["name"] == "The Baker"
    world, hook = _webhook_world(row=row)                       # deleted since
    result = await _run(*world, "custom_messages.edit", message_id=7002)
    assert result.reason_code == "custom_message_webhook_gone"
    world[2].create_webhook.assert_not_awaited()


async def test_a_full_channel_is_said():
    world, _ = _webhook_world()
    full = discord.HTTPException(MagicMock(status=400), {"code": 30007, "message": "Maximum"})
    world[2].create_webhook.side_effect = full
    result = await _run(*world, message={**_text(), **SENDER})
    assert result.reason_code == "custom_message_webhook_limit"
