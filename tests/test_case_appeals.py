"""The appeals of a case on every case screen: /cases, /mycases and the staff view."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import sanction_appeal_service
from staff.commands.mod.case._shared import build_case_panel
from utils import case_appeals, cases_views
from utils.moderation_cases import Case

NOW = datetime.now(timezone.utc)
CASE_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


def _event(kind, author="42", content=None, **payload):
    return {"id": uuid.uuid4(), "case_id": CASE_ID, "type": "comment", "author_type": "discord_user",
            "author_id": author, "content": content, "payload": {"kind": kind, **payload}, "created_at": NOW}


def _case(*events):
    row = {"id": CASE_ID, "reference": "A7F2K9", "type": "guild", "subject_type": "discord_user",
           "subject_id": "42", "issuer_type": "discord_user", "issuer_id": "7",
           "scope_type": "discord_guild", "scope_id": "9", "reason": "Spam", "status": "open",
           "created_at": NOW}
    return Case.from_db(row, [], list(events))


def _appeal(status="refused", source="server", **changes):
    return {"source": source, "status": status, "guild_id": "9", "thread_id": "555", "decided_by": "7",
            "reason": "Too *early*", "next_appeal_at": NOW + timedelta(days=20),
            "submitted_at": NOW - timedelta(days=2), "decided_at": NOW, **changes}


def _browser(mode, case, appeals=(), link=None):
    view = cases_views.CasesBrowserView(SimpleNamespace(get_guild=lambda _id: None), mode=mode, viewer_id=42,
                                        locale="en-US", scope_type="discord_guild", scope_id=9)
    view.detail, view.appeals, view.appeal_link = case, list(appeals), link
    view._build_detail()
    return view


def _text(view):
    return "\n".join(c.content for c in view.walk_children() if hasattr(c, "content"))


def test_moderators_read_the_appeal_and_its_decision():
    view = _browser("server", _case(_event("appeal_opened"), _event("appeal_refused", "7", "Too early")), [_appeal()])
    text = _text(view)
    assert "Appeal refused" in text and "<@7>" in text and "Can appeal again" in text
    assert "https://discord.com/channels/9/555" in text
    assert "> Too \\*early\\*" in text
    # An appeal is not a comment: the comments section stays empty.
    assert "No public comments" in text
    assert view.total_children_count <= 40


def test_written_comments_stay():
    comment = _event("x", content="Seen with the team")
    comment["payload"] = None
    assert "Seen with the team" in _text(_browser("server", _case(comment, _event("appeal_opened"))))


def test_the_member_sees_the_state_not_who_decided():
    view = _browser("user", _case(), [_appeal(), _appeal("accepted", "automod", reason="internal")],
                    ("appeal_again", "https://moddy.app/appels/9/42"))
    text = _text(view)
    assert "Appeal refused" in text and "Too \\*early\\*" in text
    assert "<@7>" not in text and "/channels/" not in text and "internal" not in text
    assert any(getattr(c, "url", None) == "https://moddy.app/appels/9/42" for c in view.walk_children())


def test_a_case_without_appeal_is_unchanged():
    assert "ppeal" not in _text(_browser("server", _case()))


def test_many_appeals_are_capped():
    text = case_appeals.appeals_text([_appeal()] * 5, "en-US", staff=True)
    assert text.count("Appeal refused") == case_appeals.MAX_SHOWN and "+2" in text


def test_the_list_names_the_appeal_and_filters_on_it():
    view = _browser("server", _case())
    row = {"status": "open", "type": "guild", "reference": "A7F2K9", "actions": ["ban"], "subject_type":
           "discord_user", "subject_id": "42", "reason": "Spam", "created_at": NOW, "scope_type": "discord_guild"}
    assert "Appeal pending" in view._list_line({**row, "appeal_status": "pending"})
    assert "ppeal" not in view._list_line({**row, "appeal_status": None})
    assert "appeal" not in view._query_kwargs()
    view.f_appeal = "pending"
    assert view._query_kwargs()["appeal"] == "pending"
    assert view._has_active_filters() and "Appeal pending" in view._filter_summary()
    assert len(cases_views.CaseFilterModal(view).children) <= 5


def test_staff_timeline_names_the_events():
    case = _case(_event("appeal_opened"), _event("appeal_accepted", "7"),
                 _event("appeal_decision", "7", status="transformed"))
    case.appeals = [_appeal("accepted", next_appeal_at=None, reason=None)]
    text = _text(build_case_panel(SimpleNamespace(bot=SimpleNamespace(
        get_user=lambda _id: None, get_guild=lambda _id: None), locale="en-US"), case))
    for expected in ("Appeal sent", "Appeal accepted", "Sanction changed on appeal"):
        assert expected in text


async def test_a_failed_read_costs_only_the_section():
    bot = SimpleNamespace(db=SimpleNamespace(list_case_appeal_summaries=AsyncMock(side_effect=OSError)))
    assert await case_appeals.load_case_appeals(bot, CASE_ID) == []


@pytest.mark.parametrize("state, latest, label", [
    ("open", None, "button"), ("open", "refused", "appeal_again"), ("pending", "pending", "open_page"),
    (None, None, None)])
async def test_the_member_link(state, latest, label):
    bot = SimpleNamespace(get_guild=lambda _id: object(), db=SimpleNamespace(
        get_latest_sanction_appeal=AsyncMock(return_value=latest and {"status": latest})))
    service = sanction_appeal_service.SanctionAppealService(bot)
    service.module_for = AsyncMock(return_value=None)
    service._page_item = AsyncMock(return_value=state and {"state": state})
    link = await service.case_link(9, 42, CASE_ID)
    assert link == (label and (label, "https://moddy.app/appels/9/42"))


def test_every_language_has_the_texts():
    def keys(node, path=""):
        return {k for n, v in node.items() for k in
                (keys(v, f"{path}{n}.") if isinstance(v, dict) else {path + n})}
    trees = {f: keys(json.loads((Path("locales") / f"{f}.json").read_text("utf-8"))["commands"]["cases"]["appeals"])
             for f in ("fr", "en-US", "es-ES", "pt-BR", "de")}
    assert all(k == trees["fr"] for k in trees.values())
