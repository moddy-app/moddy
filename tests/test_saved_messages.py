"""/library: search kept in the buttons, redraw of private answers, confirmed deletion."""

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cogs import saved_messages as sm
from db.repositories.saved_messages import SavedMessageRepository

OWNER = 12345678901234567890
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _message(n=1, **changes):
    return {"id": n, "message_id": n, "author_id": 2, "author_username": "leo", "channel_id": 3, "guild_id": 4,
            "content": "hello", "attachments": [], "embeds": [], "note": None, "saved_at": NOW,
            "created_at": NOW, "message_url": "https://discord.com/channels/4/3/1", **changes}


def _bot(messages=(), total=None):
    return SimpleNamespace(get_guild=lambda _id: None, get_user=lambda _id: None, db=SimpleNamespace(
        count_saved_messages=AsyncMock(return_value=len(messages) if total is None else total),
        get_saved_messages=AsyncMock(return_value=list(messages)),
        get_saved_message=AsyncMock(return_value=messages[0] if messages else None),
        delete_saved_message=AsyncMock(return_value=True)))


def _interaction(bot, user_id=OWNER):
    return SimpleNamespace(
        client=bot, user=SimpleNamespace(id=user_id), locale="en-US",
        response=SimpleNamespace(defer=AsyncMock(), send_modal=AsyncMock(), is_done=lambda: True),
        followup=SimpleNamespace(send=AsyncMock()), edit_original_response=AsyncMock(),
        message=SimpleNamespace(edit=AsyncMock(side_effect=AssertionError("ephemeral: not editable this way"))))


def _ids(view):
    out = []
    for child in view.walk_children():
        item = getattr(child, "item", child)
        if getattr(item, "custom_id", None):
            out.append(item.custom_id)
    return out


@pytest.mark.parametrize("query", ["projet", "réunion d'équipe", "🎉" * 30, "a:b/c%_", " x "])
def test_a_search_survives_the_round_trip(query):
    encoded = sm.encode_query(query)
    assert query.strip().startswith(sm.decode_query(encoded)) and sm.decode_query(encoded)
    detail = sm.SavedMessagesLibraryView(_bot(), OWNER, [], "en-US", page=99, show_detail=True,
                                         detail_msg=_message(2 ** 31 - 1), query=query)
    assert all(len(i) <= 100 for i in _ids(detail))


def test_every_button_finds_its_way_back_after_a_restart():
    for action in ("view", "prev", "next", "search", "all"):
        item = sm.SavedMessagesListButton(action, OWNER, 1, query="x").item
        assert sm.SavedMessagesListButton.__discord_ui_compiled_template__.fullmatch(item.custom_id)
    for action in ("open", "back", "edit_note", "export", "delete", "confirm"):
        item = sm.SavedMessagesDetailButton(action, OWNER, 1, 1, query="x").item
        assert sm.SavedMessagesDetailButton.__discord_ui_compiled_template__.fullmatch(item.custom_id)


def test_a_broken_search_is_no_search():
    assert sm.decode_query(None) == sm.decode_query("_") == ""


def test_the_list_fits():
    rows = [_message(n, content="x" * 2000, note="n" * 500) for n in range(sm.PAGE_SIZE)]
    view = sm.SavedMessagesLibraryView(_bot(), OWNER, rows, "fr", total_count=50, query="x")
    assert view.total_children_count <= 40 and view.content_length() <= 4000
    assert len([i for i in _ids(view) if ":open:" in i]) == sm.PAGE_SIZE


async def test_open_redraws_through_the_interaction():
    bot = _bot([_message()])
    interaction = _interaction(bot)
    await sm.SavedMessagesDetailButton("open", OWNER, 1, 0).callback(interaction)
    interaction.edit_original_response.assert_awaited_once()


async def test_a_page_that_no_longer_exists_shows_the_last_one():
    bot = _bot([_message()], total=6)
    view = await sm.library_page(bot, OWNER, "en-US", page=9)
    assert view.page == 1
    assert bot.db.get_saved_messages.await_args.kwargs["offset"] == sm.PAGE_SIZE


async def test_deleting_asks_first():
    bot = _bot([_message()])
    await sm.SavedMessagesDetailButton("delete", OWNER, 1, 0).callback(_interaction(bot))
    bot.db.delete_saved_message.assert_not_awaited()
    interaction = _interaction(bot)
    await sm.SavedMessagesDetailButton("confirm", OWNER, 1, 0).callback(interaction)
    bot.db.delete_saved_message.assert_awaited_once()
    interaction.edit_original_response.assert_awaited()


async def test_only_the_owner(monkeypatch):
    bot = _bot([_message()])
    monkeypatch.setattr("cogs.error_handler.report_component_error", AsyncMock())
    for action in ("open", "delete", "confirm"):
        interaction = _interaction(bot, user_id=1)
        await sm.SavedMessagesDetailButton(action, OWNER, 1, 0).callback(interaction)
        interaction.edit_original_response.assert_not_awaited()
    bot.db.delete_saved_message.assert_not_awaited()


def test_the_search_is_escaped():
    where, params = SavedMessageRepository._search_filter(1, r"50%_\o")
    assert params == [1, r"%50\%\_\\o%"] and "$2" in where
    assert SavedMessageRepository._search_filter(1, None) == ("user_id = $1", [1])


@pytest.mark.parametrize("path", [("commands", "saved_messages"), ("commands", "cases"), ("staff", "mod", "case")])
def test_every_language_has_the_texts(path):
    def keys(node, prefix=""):
        return {k for n, v in node.items() for k in
                (keys(v, f"{prefix}{n}.") if isinstance(v, dict) else {prefix + n})}
    trees = {}
    for name in ("fr", "en-US", "es-ES", "pt-BR", "de"):
        node = json.loads((Path("locales") / f"{name}.json").read_text("utf-8"))
        for part in path:
            node = node[part]
        trees[name] = keys(node)
    assert all(k == trees["fr"] for k in trees.values())
