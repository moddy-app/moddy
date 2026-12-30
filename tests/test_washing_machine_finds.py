"""Bugs found by the washing machine (docs/guides/WASHING_MACHINE.md), kept fixed."""

from __future__ import annotations

import types
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
import pytest

from cogs.error_handler import answers_deleted_channel
from cogs.moderation_commands import _parse_duration
from cogs.reminder import parse_time_string
from core.channelmod import lock
from modules.configs import adaptive_slowmode_config as slowmode
from modules.configs import social_notifications_config as social
from modules.logs import LogsModule
from utils.errors import Unavailable, build_error_card
from utils.tools_text_views import build_regex_card, compute_regex


def _interaction(custom_id: str, guild_id: int = 1, **data):
    async def premium(_guild_id):
        return False
    everything = discord.Permissions.all()
    return SimpleNamespace(
        guild_id=guild_id, guild=SimpleNamespace(id=guild_id), locale="fr",
        user=SimpleNamespace(id=5, guild_permissions=everything), permissions=everything,
        client=SimpleNamespace(db=SimpleNamespace(is_guild_premium=premium)),
        data={"custom_id": custom_id, **data})


@pytest.fixture
def shown(monkeypatch):
    views = []

    async def show(_interaction, view):
        views.append(view)

    async def nothing(*_args, **_kwargs):
        return True
    monkeypatch.setattr(social, "show", show)
    monkeypatch.setattr(social, "ack", nothing)
    monkeypatch.setattr(social, "_check_perms", nothing)
    return views


async def test_the_shell_of_a_new_subscription_is_never_shared_between_servers(shown):
    shell = social.AddSubscriptionView()
    before = shell.to_components()
    for guild_id in (1, 2):
        click = _interaction(social._CID_ADD_PLATFORM, guild_id, values=["youtube"])
        assert await shell.interaction_check(click) is False
    assert [view.guild_id for view in shown] == [1, 2]
    assert shown[0] is not shown[1] and shell not in shown
    assert shell.platform is None and shell.to_components() == before


async def test_managing_a_subscription_after_a_restart_goes_back_to_the_list(shown, monkeypatch):
    opened = []

    async def main(interaction):
        opened.append(interaction.guild_id)
    monkeypatch.setattr(social, "_render_main", main)
    assert await social.ManageSubscriptionView().interaction_check(_interaction("x", 7)) is False
    assert opened == [7]


@pytest.mark.parametrize("action", ["edit", "remove"])
async def test_a_slowmode_channel_that_is_not_saved_says_so(monkeypatch, action):
    async def allowed(*_args, **_kwargs):
        return True

    async def config(*_args, **_kwargs):
        return {"channels": {}}
    for name in ("_check_perms", "ack"):
        if hasattr(slowmode, name):
            monkeypatch.setattr(slowmode, name, allowed)
    click = _interaction("x")
    click.client.module_manager = SimpleNamespace(get_module_config=config)
    button = slowmode.SlowmodeListButton(action, 123)
    # The callback of a dynamic item hands its errors to the shared handler.
    reported = []

    async def report(_interaction, error, **_kwargs):
        reported.append(error)
    monkeypatch.setattr("cogs.error_handler.report_interaction_error", report)
    await button.callback(click)
    assert [type(error) for error in reported] == [Unavailable]


@pytest.mark.parametrize("parse", [_parse_duration, lock.parse_duration])
def test_a_huge_duration_is_an_invalid_one(parse):
    with pytest.raises(ValueError):
        parse("9" * 25 + "d")


def test_a_huge_reminder_is_an_invalid_one():
    assert parse_time_string("9" * 20 + "d", ZoneInfo("UTC")) is None
    assert parse_time_string("9999999d", ZoneInfo("UTC")) is None


def test_an_error_card_quoting_a_novel_still_fits():
    card = build_error_card("Title", "x" * 9000)
    assert sum(len(item.content) for item in card.walk_children()
               if isinstance(item, discord.ui.TextDisplay)) < 4000


async def test_a_regex_on_spaces_has_no_empty_text():
    result = await compute_regex(" ", "  ", [])
    result = SimpleNamespace(**{**{k: getattr(result, k) for k in ("matches", "total", "capped")}, "spans": []})
    view, _ = build_regex_card(" ", "  ", [], result, "fr", token="a" * 10)
    assert all(item.content.strip() for item in view.walk_children()
               if isinstance(item, discord.ui.TextDisplay))


def test_a_thread_whose_channel_is_gone_can_still_be_ignored():
    thread = discord.Thread.__new__(discord.Thread)
    thread.id, thread.parent_id = 10, 20
    thread.guild = SimpleNamespace(get_channel=lambda _id: None)
    module = SimpleNamespace(ignored_channel_ids=[20])
    assert LogsModule.is_ignored_channel(module, thread)
    module.ignored_channel_ids = [30]
    assert not LogsModule.is_ignored_channel(module, thread)


def test_an_answer_in_a_deleted_channel_is_not_a_bug():
    response = types.SimpleNamespace(status=404, reason="Not Found",
                                     url="https://discord.com/api/v10/webhooks/1/token")
    error = discord.NotFound(response, {"code": 10003, "message": "Unknown Channel"})
    assert answers_deleted_channel(error)
    response.url = "https://discord.com/api/v10/channels/1/messages"
    assert not answers_deleted_channel(error)
