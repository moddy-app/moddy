"""Social notifications: variables, content types, delivery to many servers."""

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from cogs import social_notifications as cog_module
from cogs.social_notifications import SocialNotifications
from core.social.message import (
    MAX_MESSAGE_LENGTH, PLATFORM_VARIABLES, VARIABLES, fill_template, format_duration, normalize_description_length,
    truncate_words,
)
from modules import social_notifications as social
from modules.configs.social_notifications_config import (
    AddSubscriptionView, ManageSubscriptionView, SocialNotificationsConfigView, _placeholder_help,
)
from services.feeds_client import FeedsClient

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")

EVENT = {
    "event_id": "youtube:abc", "platform": "youtube", "type": "video", "target_id": "UC1",
    "author_name": "Kurzgesagt", "title": "Why?", "description": "A long story.",
    "url": "https://www.youtube.com/watch?v=abc", "duration": 754,
    "thumbnail": "https://i.ytimg.com/vi/abc/hq.jpg",
    "author_url": "https://www.youtube.com/channel/UC1",
    "published_at": "2026-12-31T10:00:00Z", "detected_at": "2026-12-31T10:00:05Z",
}


def texts(view):
    return [c.content for c in view.walk_children() if isinstance(c, discord.ui.TextDisplay)]


def render(message=None, event=None, locale="en-US", **sub):
    view, allowed = social.build_notification_view(
        {**EVENT, **(event or {})}, {"message": message, "show_avatar": False, **sub}, locale)
    label = [c.label for c in view.walk_children() if isinstance(c, discord.ui.Button)]
    return "\n".join(texts(view)), label, allowed


# --------------------------------------------------------------------------- text

def test_duration():
    assert format_duration(754) == "12:34"
    assert format_duration(3723) == "1:02:03"
    assert format_duration(None) == format_duration(0) == ""


def test_truncate_never_cuts_a_word():
    assert truncate_words("one two three", 9) == "one two…"
    assert truncate_words("one two three", 8) == "one two…"
    assert truncate_words("one two\nthree four", 9) == "one two…"
    assert truncate_words("one two", 7) == "one two"
    assert truncate_words("x" * 50, 10) == "x" * 9 + "…"


@pytest.mark.parametrize("template, expected", [
    ("A\n{game}\nB", "A\nB"),
    ("A\n-# {game}\nB", "A\nB"),
    ("A\nGame: {game}\nB", "A\nB"),             # the label goes with it
    ("{game} · {duration}", "· 12:34"),           # one has a value: the line stays
    ("New: « {title} »", "New: «  »"),           # words around: as before
    ("« {title} »\nB", "B"),
    ("A\n\nB", "A\n\nB"),
])
def test_empty_variables(template, expected):
    assert fill_template(template, {"duration": "12:34"}) == expected


def test_a_value_is_never_a_template():
    assert fill_template("{title}", {"title": "{url}", "url": "x"}) == "{url}"


def test_description_takes_the_room_left():
    template = "x" * 1300 + " {description}"
    text = fill_template(template, {"description": "word " * 100})
    assert len(text) <= MAX_MESSAGE_LENGTH and text.endswith("word…")
    assert fill_template("x" * 1495 + "\n{description}", {"description": "word " * 100}) == "x" * 1495


def test_description_length_is_chosen():
    values = {"description": "word " * 390}
    assert len(fill_template("{description}", values)) <= 500
    assert fill_template("{description}", values, 50) == "word " * 9 + "word…"
    assert 1400 < len(fill_template("{description}", values, 1500)) <= MAX_MESSAGE_LENGTH
    text, _, _ = render("{description}", {"description": "word " * 390}, description_length=100)
    assert 90 < len(text) <= 100


@pytest.mark.parametrize("value, stored", [(None, 500), (20, 20), (1500, 1500)])
def test_description_length_bounds(value, stored):
    assert normalize_description_length(value) == stored


@pytest.mark.parametrize("value", [19, 1501, True, "200", 50.5])
def test_wrong_description_lengths(value):
    with pytest.raises(ValueError):
        normalize_description_length(value)


def test_the_modal_keeps_a_length_set_on_the_dashboard():
    from modules.configs.social_notifications_config import MessageCustomizationModal
    modal = MessageCustomizationModal("fr", "youtube", None, None, True, True, None, 240)
    assert [o.value for o in modal.length_select.options if o.default] == ["240"]
    assert len(modal.children) == 5
    assert MessageCustomizationModal("fr", "twitch", None, None, True, True, None).length_select is None


def test_every_line_of_a_quoted_description_is_quoted():
    assert fill_template("> {description}", {"description": "a\nb"}) == "> a\n> b"


# --------------------------------------------------------------------------- message

def test_new_variables():
    text, _, _ = render("{description}|{duration}|{type}|{thumbnail}|{author_url}")
    assert text == ("A long story.|12:34|New video|https://i.ytimg.com/vi/abc/hq.jpg|"
                    "https://www.youtube.com/channel/UC1")
    text, _, _ = render("{game}|{viewers}|{type}", {
        "platform": "twitch", "type": "live", "game": "Chess", "viewers": 12345}, locale="de")
    assert text.startswith("Chess|12.345|")


def test_description_cannot_change_the_layout():
    text, _, _ = render("{description}", {
        "description": "# Big\n[free](https://evil.example) **x** https://a.b/c_d_e\n\n\n\nend"})
    assert "\\# Big" in text and "\\[free]" in text and "\\*\\*x" in text
    assert "https://a.b/c_d_e" in text and "\n\n\n" not in text


def test_a_post_can_only_ping_the_chosen_roles():
    _, _, allowed = render("{description}", {"description": "<@&999> @everyone"},
                           mention_role_ids=[5])
    assert allowed.to_dict()["parse"] == [] and allowed.to_dict()["roles"] == [5]


def test_default_text_and_button_follow_the_type():
    for kind, title, button in (("video", "New video!", "Watch"),
                                ("short", "New short!", "Watch the short"),
                                ("live", "Live now!", "Watch live")):
        text, labels, _ = render(None, {"type": kind})
        assert title in text and labels == [button]


def test_a_default_text_saved_untouched_still_follows_the_type():
    saved = social.get_default_message("youtube")
    assert social.custom_message("youtube", saved) is None
    assert social.custom_message("youtube", "Mine {url}") == "Mine {url}"
    assert "New short!" in render(saved, {"type": "short"})[0]


def test_existing_messages_are_unchanged():
    text, _, _ = render("## Hey\n{author} · {title}\n{link} {platform} <t:{timestamp}:R>")
    assert text == ("## Hey\nKurzgesagt · Why?\nhttps://www.youtube.com/watch?v=abc Youtube "
                    "<t:1798711200:R>")


def test_event_without_a_known_type_still_renders():
    """An older service sends no type we know."""
    text, labels, _ = render(None, {"type": None})
    assert "New video!" in text and labels == ["Watch"]


# --------------------------------------------------------------------------- types

def test_content_types_storage():
    assert social.normalize_content_types("youtube", None) == []
    assert social.normalize_content_types("youtube", ["live", "short", "video"]) == []
    assert social.normalize_content_types("youtube", ["live", "video"]) == ["video", "live"]
    for platform, bad in (("youtube", ["article"]), ("twitch", ["video"])):
        with pytest.raises(ValueError):
            social.normalize_content_types(platform, bad)


def test_accepts_event():
    assert social.accepts_event({}, {"type": "short"})
    assert social.accepts_event({"content_types": ["live"]}, {"type": "live"})
    assert not social.accepts_event({"content_types": ["live"]}, {"type": "short"})


# --------------------------------------------------------------------------- /config

SUB = {"id": 1, "platform": "youtube", "target_id": "UC1", "display_name": "K", "channel_id": 5,
       "content_types": ["video", "live"], "mention_role_ids": [], "enabled": True}


def type_select(view, action):
    return next((c for c in view.walk_children()
                 if getattr(c, "custom_id", None) == f"moddy:social:{action}:types"), None)


def test_types_are_offered_only_where_there_is_a_choice():
    bot = MagicMock(get_channel=lambda _: None)
    select = type_select(ManageSubscriptionView(bot, 1, "fr", SUB), "manage")
    assert select.min_values == 1
    assert [o.value for o in select.options if o.default] == ["video", "live"]
    assert type_select(ManageSubscriptionView(bot, 1, "fr", {**SUB, "platform": "twitch"}),
                       "manage") is None
    form = AddSubscriptionView(bot, 1, "fr")
    assert type_select(form, "add") is None
    form.platform = "youtube"
    form._build_view()
    assert all(o.default for o in type_select(form, "add").options)
    # After a restart, the shells must still answer.
    assert type_select(AddSubscriptionView(), "add") and type_select(ManageSubscriptionView(), "manage")


async def test_the_editor_opens_on_the_text_of_the_first_type():
    bot = MagicMock(get_channel=lambda _: None)
    view = ManageSubscriptionView(bot, 1, "fr", {**SUB, "content_types": ["live"]})
    interaction = MagicMock()
    interaction.response.send_modal = AsyncMock()
    with patch("modules.configs.social_notifications_config._check_perms",
               AsyncMock(return_value=True)):
        await view.on_edit_message(interaction)
    modal = interaction.response.send_modal.await_args.args[0]
    assert "Live now!" in json.dumps(modal.to_dict())


def test_the_list_names_the_types_only_when_filtered():
    view = SocialNotificationsConfigView(MagicMock(), 1, 2, "fr", [SUB])
    assert "Vidéos, Lives" in view._render_entry(SUB)
    assert "Vidéos" not in view._render_entry({**SUB, "content_types": []})


@pytest.mark.parametrize("locale", LOCALES)
def test_every_text_exists(locale):
    root = json.loads((Path(__file__).parent.parent / f"locales/{locale}.json").read_text())
    data = root["modules"]["social_notifications"]
    for platform, names in PLATFORM_VARIABLES.items():
        assert set(names) <= set(VARIABLES)
        help_text = _placeholder_help(platform, locale)
        assert "[modules" not in help_text and help_text.count("\n") == len(names) + 1
        for kind in social.content_types(platform):
            assert data["notify"]["type"][kind] and data["notify"]["open"][kind]
    assert {"title", "description", "video", "short", "live"} <= set(data["types"])
    assert data["errors"]["invalid_content_types"] and data["test"]["sample_description"]


def test_a_test_send_fills_every_variable():
    event = social.sample_event({**SUB, "content_types": ["live"]}, "fr")
    assert event["type"] == "live"
    assert all(event[name] for name in ("description", "duration", "game", "viewers", "author_url"))


# --------------------------------------------------------------------------- delivery

def make_cog(followers, send):
    guilds = {}
    for sub in followers:
        channel = MagicMock(spec=discord.TextChannel)
        channel.send = lambda view, allowed_mentions, gid=sub["guild_id"]: send(gid)
        guilds[sub["guild_id"]] = SimpleNamespace(
            id=sub["guild_id"], me=None, get_channel_or_thread=lambda _, c=channel: c)
    bot = SimpleNamespace(db=MagicMock(), get_guild=guilds.get)
    bot.db.get_target_followers = AsyncMock(return_value=followers)
    return SocialNotifications(bot)


@pytest.fixture(autouse=True)
def quick_lookups(monkeypatch):
    monkeypatch.setattr(cog_module, "guild_locale", AsyncMock(return_value="fr"))
    monkeypatch.setattr(cog_module, "is_guild_paused", AsyncMock(return_value=False))


def follower(guild_id, **extra):
    return {**SUB, "guild_id": guild_id, "message": None, "content_types": [], **extra}


async def test_a_slow_or_broken_server_does_not_delay_the_others(caplog):
    sent = {}

    async def send(guild_id):
        if guild_id == 1:
            await asyncio.sleep(0.3)
        if guild_id == 2:
            raise RuntimeError("boom")
        sent[guild_id] = time.monotonic()

    cog = make_cog([follower(n) for n in range(1, 31)], send)
    start = time.monotonic()
    with caplog.at_level("INFO"):
        await cog._dispatch_event(EVENT)
    assert set(sent) == set(range(1, 31)) - {2}
    assert max(at for gid, at in sent.items() if gid != 1) - start < 0.25
    line = next(r for r in caplog.records if "delivered" in r.message)
    assert "29/30" in line.message and line.detection_seconds == 5.0
    assert line.published_at and line.detected_at and line.sent_at


async def test_unchecked_types_are_not_sent():
    sent = []

    async def send(guild_id):
        sent.append(guild_id)

    cog = make_cog([follower(1), follower(2, content_types=["live"]),
                    follower(3, content_types=["video", "short"])], send)
    await cog._dispatch_event(EVENT)
    assert sorted(sent) == [1, 3]


async def test_backend_can_set_the_types_and_not_unknown_ones():
    cog = make_cog([], None)
    cog.bot.db.update_social_subscription = AsyncMock(return_value=True)
    payload = {"platform": "youtube", "target_id": "UC1", "content_types": ["live"]}
    assert (await cog.handle_backend_task("update", 1, payload))["ok"]
    cog.bot.db.update_social_subscription.assert_awaited_once_with(
        1, "youtube", "UC1", content_types=["live"])
    payload["content_types"] = ["article"]
    assert (await cog.handle_backend_task("update", 1, payload))["error"] == "invalid_content_types"


async def test_events_run_side_by_side_but_stay_in_order_per_account():
    client = FeedsClient(SimpleNamespace(redis=SimpleNamespace(xack=AsyncMock())))
    done = []

    async def handler(event):
        await asyncio.sleep(event["wait"])
        done.append(event["event_id"])

    def fields(eid, target, wait):
        return {"data": json.dumps({"event_id": eid, "platform": "p", "target_id": target,
                                    "wait": wait})}

    await asyncio.gather(
        client._handle_event(handler, "1", fields("a1", "a", 0.05)),
        client._handle_event(handler, "2", fields("a2", "a", 0)),
        client._handle_event(handler, "3", fields("b1", "b", 0)),
        client._handle_event(handler, "4", {"data": "not json"}))
    assert done == ["b1", "a1", "a2"]
    assert client.redis.xack.await_count == 4
    assert len(client._target_locks) == 0
