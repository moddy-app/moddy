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
from actions.spec import ActionContext, Actor
from cogs.custom_messages import CustomMessages, _REFERENCE
from core.custommessages import model
from services.custom_message_service import CustomMessageService, allowed_mentions
from tests.actions.fakes import FakeActionsRepo, Guild, Member
from utils import custom_message_views as views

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
        model.parse({"blocks": [row] * 5})          # 31 components
    assert error.value.code == "too_many_components"
    assert model.component_count(model.parse({"blocks": [row] * 4})) == 25
    with pytest.raises(model.InvalidMessage) as error:
        model.parse({"blocks": [{"type": "text", "content": "x" * 2000}] * 2})
    assert error.value.code == "text_too_long"


def test_the_simple_editor_round_trips_and_refuses_what_it_would_lose():
    message = model.from_simple(content="Hi", image_url="https://a.fr/i.png", label="Go",
                                url="https://a.fr", accent_color=10)
    assert model.simple_fields(message) == {
        "content": "Hi", "image_url": "https://a.fr/i.png", "label": "Go",
        "url": "https://a.fr", "accent_color": 10}
    assert model.simple_fields(model.parse(FULL)) is None
    with pytest.raises(model.InvalidMessage):
        model.from_simple(content="Hi", label="Go")          # a label without its link


def test_one_text_is_replaced_without_touching_the_rest():
    message = model.parse(FULL)
    slots = model.text_slots(message)
    assert [(s["block"], s["item"]) for s in slots] == [(0, 0), (3, 0), (3, 1), (4, 0)]
    changed = model.with_text(message, 3, 1, "Deux").stored()
    assert changed["blocks"][3]["texts"] == ["One", "Deux"]
    assert changed["blocks"][0] == message.stored()["blocks"][0]


def test_summary_is_the_first_line_without_markdown():
    assert model.summary(FULL) == "Hello"
    assert model.summary({"blocks": [{"type": "separator"}]}) == ""
    assert model.summary(_text("> -# **Big** news " + "a" * 80), 20).endswith("…")


# -- rendering -------------------------------------------------------------- #

def test_the_message_is_one_container_with_link_buttons():
    components = views.layout(model.parse(FULL)).to_components()
    assert len(components) == 1 and components[0]["type"] == 17
    assert [c["type"] for c in components[0]["components"]] == [10, 14, 12, 9, 9, 1]
    buttons = components[0]["components"][-1]["components"]
    assert [b["style"] for b in buttons] == [5, 5]


def _draft(payload, message_id=None):
    return {"payload": payload, "channel_id": 500, "message_id": message_id,
            "guild_id": 900, "user_id": 10}


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("payload", [_text(), FULL])
def test_every_composer_control_has_a_registered_template(locale, payload):
    view = views.draft_card("a" * 32, _draft(model.parse(payload).stored()), locale)
    ids = [i.custom_id for i in view.walk_children()
           if isinstance(i, discord.ui.DynamicItem)]
    templates = [cls.__discord_ui_compiled_template__ for cls in (
        views.SendDraftButton, views.EditDraftButton, views.CancelDraftButton,
        views.DraftTextSelect)]
    assert ids and all(any(t.fullmatch(i) for t in templates) for i in ids)
    # A simple message is edited in the modal, a richer one text by text.
    assert any(":edit:" in i for i in ids) == (model.simple_fields(model.parse(payload)) is not None)
    assert "commands." not in json.dumps(view.to_components())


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
    assert model.simple_fields(message) is None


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
    (_menu({"label": "x"}), "shape", "blocks.0.options.0.reply"),
    (_menu(*[{"label": "x", "reply": _reply()}] * 26), "item_count", "blocks.0.options"),
    ({"blocks": _menu(*[{"label": "x", "reply": _reply()}] * 13)["blocks"] * 2},
     "too_many_replies", ""),
])
def test_what_a_reply_cannot_be(payload, code, field):
    with pytest.raises(model.InvalidMessage) as error:
        model.parse(payload)
    assert (error.value.code, error.value.field) == (code, field)


@pytest.mark.parametrize("draft", [None, "a" * 32])
def test_every_reply_control_outlives_a_restart(draft):
    view = discord.ui.LayoutView()
    view.add_item(views.container(model.parse(INTERACTIVE), draft))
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
        await views.ReplySelect(3, options=None).__class__.callback(
            SimpleNamespace(draft_id=None, block=3, item=SimpleNamespace(values=["0"])),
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
    assert args[:3] == (7001, 900, 500) and kwargs == {"author_id": 10, "source": "command"}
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


def test_a_message_is_found_from_its_link_or_its_id():
    link = "https://discord.com/channels/111111111111111111/222222222222222222/333333333333333333"
    assert _REFERENCE.search(link).group(1) == "333333333333333333"
    assert _REFERENCE.search("333333333333333333").group(1) == "333333333333333333"
    assert _REFERENCE.search("hello") is None


# -- texts ------------------------------------------------------------------ #

def _keys(node, prefix=""):
    if not isinstance(node, dict):
        return {prefix}
    return set().union(*(_keys(v, f"{prefix}.{k}") for k, v in node.items()))


def test_every_text_exists_in_every_language():
    source = "".join((ROOT / path).read_text(encoding="utf-8") for path in (
        "utils/custom_message_views.py", "cogs/custom_messages.py"))
    used = set(re.findall(r"_tm\(\"([a-z_.]+)\"", source))
    codes = set(re.findall(r'raise ValueError\("([a-z_]+)"\)',
                           (ROOT / "core/custommessages/model.py").read_text(encoding="utf-8")))
    reference = None
    for locale in LOCALES:
        data = json.loads((ROOT / f"locales/{locale}.json").read_text(encoding="utf-8"))
        block = data["commands"]["message"]
        keys = _keys(block)
        reference = reference or keys
        assert keys == reference, locale
        assert not {f".{k}" for k in used} - keys, locale
        assert codes <= set(block["invalid"]), locale
        assert data["actions"]["custom_messages"]["send"]["description"]
        for reason in ("unavailable", "channel_type", "invalid_message", "not_custom",
                       "message_gone", "rejected"):
            assert data["actions"]["reasons"][f"custom_message_{reason}"], (locale, reason)


def test_the_command_is_named_in_every_discord_language():
    for path in (ROOT / "locales/commands").glob("*.json"):
        commands = json.loads(path.read_text(encoding="utf-8"))["commands"]
        for name in ("message", "message send", "message edit"):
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
    assert model.simple_fields(message) is None
    changed = model.with_text(message, "2.0.0", 0, "Changed")
    assert changed.blocks[2].items[0].blocks[0].content == "Changed"
    assert model.summary({"blocks": [_fold({"type": "text", "content": "Folded"})]}) == "Folded"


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


def test_a_typed_command_saves_no_draft_before_the_click():
    from cogs.custom_messages import CustomMessages

    class Typed:
        is_text_interaction = True
        handed_off = False

        async def hand_off(self):
            self.handed_off = True

    typed = Typed()
    cog = CustomMessages.__new__(CustomMessages)
    cog._db = lambda: pytest.fail("a draft was saved before the click")
    asyncio.run(cog._preview(typed, 1, NEXT, "fr"))
    assert typed.handed_off
