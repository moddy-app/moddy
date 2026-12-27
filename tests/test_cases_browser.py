"""/cases, /mycases and the staff case panels: list, opening a case, limits, icons."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from PIL import Image

from staff.commands.mod.case._shared import build_case_panel
from staff.commands.mod.case.list import build_list_panel
from utils import cases_views, emojis, sanction_icons
from utils.app_emojis import ASSETS
from utils.components_v2 import last_that_fit, one_line
from utils.moderation_cases import Case, Sanction

NOW = datetime.now(timezone.utc)
CASE_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
GUILD, MEMBER = 9, 42


def _row(**changes):
    return {"id": CASE_ID, "reference": "A7F2K9", "type": "guild", "subject_type": "discord_user",
            "subject_id": str(MEMBER), "issuer_type": "discord_user", "issuer_id": "7",
            "scope_type": "discord_guild", "scope_id": str(GUILD), "reason": "Spam", "status": "open",
            "created_at": NOW, "actions": ["ban"], "appeal_status": None, **changes}


def _sanction(action="ban", status="active", **changes):
    return {"id": uuid.uuid4(), "case_id": CASE_ID, "action": action, "status": status,
            "issued_by_type": "discord_user", "issued_by_id": "7", "created_at": NOW, **changes}


def _event(kind="comment", content=None, /, **payload):
    return {"id": uuid.uuid4(), "case_id": CASE_ID, "type": kind, "author_type": "discord_user",
            "author_id": "7", "content": content, "payload": payload or None, "created_at": NOW}


def _bot(data=None):
    return SimpleNamespace(
        get_guild=lambda _id: None, get_user=lambda _id: None,
        db=SimpleNamespace(get_case_by_id=AsyncMock(return_value=data),
                           list_case_appeal_summaries=AsyncMock(return_value=[])))


def _browser(mode="server", bot=None, **kwargs):
    kwargs.setdefault("viewer_id", MEMBER)
    if mode == "user":
        kwargs.update(subject_type="discord_user", subject_id=MEMBER)
    else:
        kwargs.update(scope_type="discord_guild", scope_id=GUILD)
    return cases_views.CasesBrowserView(bot or _bot(), mode=mode, locale="en-US", **kwargs)


def _text(view):
    return "\n".join(c.content for c in view.walk_children() if hasattr(c, "content"))


def _ids(view):
    return [c.custom_id for c in view.walk_children() if getattr(c, "custom_id", None)]


def _interaction(user_id=MEMBER):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id), locale="en-US", guild_id=GUILD, client=_bot(),
        response=SimpleNamespace(is_done=lambda: True, defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()), edit_original_response=AsyncMock())


# ------------------------------------------------------------------- list

def test_each_case_has_its_own_open_button():
    view = _browser()
    view.rows, view.total = [_row(id=str(uuid.UUID(int=n))) for n in range(5)], 23
    view._build_list()
    opens = [i for i in _ids(view) if ":case:" in i]
    assert len(opens) == 5 and all(len(i) <= 100 for i in opens)
    template = cases_views.CaseOpenButton.__discord_ui_compiled_template__
    assert all(template.fullmatch(i) for i in opens)
    assert view.total_children_count <= 40
    assert "**Ban** • <@42>" in _text(view)


def test_arrows_only_with_several_pages():
    view = _browser()
    view.rows, view.total = [_row()], 1
    view._build_list()
    assert not [i for i in _ids(view) if ":prev:" in i or ":next:" in i]
    view.total = 6
    view._build_list()
    assert [i for i in _ids(view) if ":next:" in i]


async def test_open_uses_the_live_browser():
    case = {"case": _row(), "sanctions": [_sanction()], "events": []}
    view = _browser(bot=_bot(case))
    view.f_status = "open"
    interaction = _interaction()
    await cases_views.CaseOpenButton("server", view.token, CASE_ID).callback(interaction)
    assert view.detail.reference == "A7F2K9" and view.f_status == "open"
    interaction.edit_original_response.assert_awaited_once_with(view=view)


async def test_someone_else_cannot_open_from_a_live_browser():
    view = _browser(bot=_bot({"case": _row(), "sanctions": [], "events": []}))
    interaction = _interaction(user_id=1)
    await cases_views.CaseOpenButton("server", view.token, CASE_ID).callback(interaction)
    assert view.detail is None
    interaction.edit_original_response.assert_not_awaited()


@pytest.mark.parametrize("mode, foreign", [("server", {"scope_id": "10"}), ("user", {"subject_id": "43"})])
async def test_a_case_from_elsewhere_never_opens(mode, foreign):
    view = _browser(mode, _bot({"case": _row(**foreign), "sanctions": [], "events": []}))
    interaction = _interaction()
    await view.show_detail(interaction, CASE_ID)
    assert view.detail is None
    interaction.edit_original_response.assert_not_awaited()


# ------------------------------------------------------------------- case

def _detail(mode="server", sanctions=(), events=(), **row):
    view = _browser(mode)
    view.detail = Case.from_db(_row(**row), list(sanctions), list(events))
    view._build_detail()
    return view


def test_a_case_is_named_after_the_sanction_that_applies():
    view = _detail(sanctions=[_sanction("ban"), _sanction("warn", "expired")])
    title = _text(view).splitlines()[0]
    assert title.startswith("### ") and title.endswith("Ban")


def test_revoke_only_with_something_to_revoke():
    revoke = "moddy:cases:browser:revoke:server"
    assert revoke in _ids(_detail(sanctions=[_sanction()]))
    assert revoke not in _ids(_detail(sanctions=[_sanction(status="revoked")]))


def test_the_member_never_reads_who_did_it():
    text = _text(_detail("user", [_sanction(note="internal")], [_event("comment", "between us")]))
    assert "<@7>" not in text and "internal" not in text and "between us" not in text


def _huge():
    return ([_sanction("ban", note="n" * 900) for _ in range(30)],
            [_event("comment", "c" * 1500) for _ in range(30)]
            + [_event("evidence", source="automod", extrait="e" * 2000)])


def test_a_huge_case_still_fits_in_a_message():
    sanctions, events = _huge()
    view = _detail(sanctions=sanctions, events=events, reason="r" * 2000)
    case = Case.from_db(_row(reason="r" * 2000), sanctions, events)
    staff = build_case_panel(SimpleNamespace(bot=_bot(), locale="de"), case)
    for screen in (view, staff):
        assert screen.content_length() <= 4000 and screen.total_children_count <= 40


def test_staff_panel_speaks_human():
    case = Case.from_db(_row(), [_sanction("mute", "revoked")], [
        _event("evidence", kind="message_link", jump_url="https://discord.com/channels/1/2/3", content="hello"),
        _event("status_change", **{"from": "open", "to": "closed", "trigger": "manual"})])
    text = _text(build_case_panel(SimpleNamespace(bot=_bot(), locale="en-US"), case))
    assert "[Evidence](https://discord.com/channels/1/2/3)" in text and "> hello" in text
    assert "Open → Closed" in text and "Revoked" in text
    for raw in ("message_link", "discord_guild", "`revoked`", "manual"):
        assert raw not in text


def test_staff_list():
    rows = [_row(reason="Spam " * 60) for _ in range(10)]
    view = build_list_panel(SimpleNamespace(bot=_bot(), locale="fr", author=SimpleNamespace(id=1)), rows, 25, "someone")
    assert view.content_length() <= 4000 and view.total_children_count <= 40
    assert "10" in _text(view) and "25" in _text(view)


# ------------------------------------------------------------------- texts

def test_one_line():
    assert one_line("## **Hello**\n\nthere") == "Hello there"
    assert one_line(None) == ""
    cut = one_line("a" * 80 + " <:name:123456789012345678>", 90)
    assert "<" not in cut and cut.endswith("…")


def test_last_that_fit():
    assert last_that_fit(["aaa", "bb", "c"], 5) == ["bb", "c"]
    assert last_that_fit(["aaa"], 0) == []


# ------------------------------------------------------------------- icons

@pytest.fixture
def uploaded():
    """The icons as once uploaded, put back after the test."""
    shared = [emojis.SANCTION_ACTION_EMOJIS, emojis.LIGHT_TO_DARK, sanction_icons.STATUS]
    before = [dict(d) for d in shared]          # changed in place: other modules hold them
    names = [*sanction_icons.STATUS, *(f"{n}{end}" for n in sanction_icons.NAMES.values() for end in ("", "_dark"))]
    found = {name: discord.PartialEmoji(name=name, id=1000 + i) for i, name in enumerate(names)}
    sanction_icons.use(found.get)
    yield found
    for current, old in zip(shared, before):
        current.clear()
        current.update(old)


def test_every_icon_has_its_picture():
    for name in [*sanction_icons.STATUS, *(f"{n}{end}" for n in sanction_icons.NAMES.values() for end in ("", "_dark"))]:
        with Image.open(ASSETS / "sanctions" / f"{name}.png") as image:
            assert image.size == (128, 128) and image.mode == "RGBA"


def test_uploaded_icons_replace_the_usual_ones(uploaded):
    assert sanction_icons.icon("timeout") == sanction_icons.icon("mute") == str(uploaded["sanction_mute"])
    assert sanction_icons.icon("kick") == str(uploaded["sanction_kick"])
    dark = uploaded["sanction_ban_dark"]
    assert emojis.LIGHT_TO_DARK[uploaded["sanction_ban"].id] == (dark.name, dark.id)


def test_every_message_shows_the_same_icon(uploaded):
    from modules.configs.automod_ai_common import action_icon
    from utils.expiration_views import build_expiration_dm_view
    from utils.global_sanctions import GlobalLevel, level_emoji
    from utils.sanction_cards import sanction_confirmation

    ban = str(uploaded["sanction_ban"])
    assert action_icon("ban") == level_emoji(GlobalLevel.SUSPENDED) == ban
    results = [{"user": SimpleNamespace(id=1), "case": None}]
    assert ban in _text(sanction_confirmation("ban", results, "r", None, "en-US"))
    assert ban in _text(build_expiration_dm_view(locale="en-US", action="ban", guild_name="G", guild_id=1))
    view = _detail(sanctions=[_sanction()])
    assert ban in _text(view)


def test_without_upload_the_usual_icons_stay():
    before = dict(emojis.SANCTION_ACTION_EMOJIS)
    sanction_icons.use(lambda _name: None)
    assert emojis.SANCTION_ACTION_EMOJIS == before


@pytest.mark.parametrize("gone, name", [(0, "25"), (0.24, "25"), (0.5, "50"), (0.8, "75"), (0.99, "75"), (3, "75")])
def test_a_temporary_sanction_fills_up(uploaded, gone, name):
    length = timedelta(days=10)
    start = NOW - length * gone
    sanction = Sanction.from_db(_sanction(created_at=start, expires_at=start + length))
    assert sanction_icons.sanction_status_icon(sanction) == str(uploaded[f"sanction_active_{name}"])


def test_the_other_statuses(uploaded):
    def shown(**kw):
        return sanction_icons.sanction_status_icon(Sanction.from_db(_sanction(**kw)))
    assert shown() == str(uploaded["sanction_active"])
    assert shown(status="expired") == str(uploaded["sanction_expired"])
    assert shown(status="revoked") == str(uploaded["sanction_revoked"])
    assert sanction_icons.case_status_icon("open") == str(uploaded["case_open"])
    assert sanction_icons.case_status_icon("closed") == str(uploaded["case_closed"])
