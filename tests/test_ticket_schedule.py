"""Opening hours of a ticket panel."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from modules.ticket_schedule import format_hour, is_open, next_opening, normalize_schedule, week
from modules.tickets import normalize_modmail, normalize_panel

PARIS = ZoneInfo("Europe/Paris")


def at(day: int, hour: int, minute: int = 0) -> datetime:
    """A Paris time in the week of Monday 2026-03-02."""
    return datetime(2026, 3, 2 + day, hour, minute, tzinfo=PARIS)


def schedule(days, start, end):
    return normalize_schedule(
        {"days": days, "start": start, "end": end, "timezone": "Europe/Paris"})


def test_every_day_all_day_is_no_restriction():
    assert schedule(list(range(7)), 0, 0) is None
    assert schedule(list(range(7)), 8, 8) is None
    assert schedule([], 0, 0) is None
    assert is_open(None)


def test_daytime_window_excludes_the_end_hour():
    s = schedule([0], 9, 18)
    assert not is_open(s, at(0, 8, 59))
    assert is_open(s, at(0, 9))
    assert is_open(s, at(0, 17, 59))
    assert not is_open(s, at(0, 18))
    assert not is_open(s, at(1, 12))


def test_overnight_window_belongs_to_the_day_it_starts():
    s = schedule([4], 18, 10)  # Friday evening
    assert is_open(s, at(4, 23))
    assert is_open(s, at(5, 9))
    assert not is_open(s, at(5, 10))
    assert not is_open(s, at(4, 9))
    assert not is_open(s, at(5, 19))


def test_sunday_night_reaches_monday():
    assert is_open(schedule([6], 22, 2), at(0, 1))


def test_whole_days():
    s = schedule([5, 6], 0, 0)
    assert is_open(s, at(5, 0))
    assert not is_open(s, at(4, 23))


def test_timezone_is_applied():
    s = schedule([0], 9, 10)
    assert is_open(s, datetime(2026, 3, 2, 8, 30, tzinfo=ZoneInfo("UTC")))


@pytest.mark.parametrize("now, expected", [
    (at(0, 8), at(0, 9)),
    (at(0, 18), at(2, 9)),
    (at(3, 12), at(7, 9)),
])
def test_next_opening(now, expected):
    assert next_opening(schedule([0, 2], 9, 18), now) == expected


def test_bad_values_are_tamed():
    s = normalize_schedule(
        {"days": [1, 1, 9, "2"], "start": 99, "end": 5, "timezone": "../etc"})
    assert s == {"days": [1], "start": 0, "end": 5, "timezone": "Europe/Paris"}
    assert normalize_schedule("x") is None


def test_display_follows_the_language():
    assert week("en-US")[0] == 6 and week("fr")[0] == 0
    assert [format_hour(h, "en-US") for h in (0, 12, 18)] == ["12 AM", "12 PM", "6 PM"]
    assert format_hour(8, "fr") == "08h"
    assert format_hour(8, "de") == "08:00"


def test_stored_on_panels_only():
    raw = {"name": "Support", "schedule": {"days": [0], "start": 1, "end": 2}}
    assert normalize_panel(raw)["schedule"]["days"] == [0]
    assert "schedule" not in normalize_modmail(raw)


@pytest.mark.parametrize("locale, first_day, noon", [("fr", "0", "12h"), ("en-US", "6", "12 PM")])
def test_modal_fits_discord_and_follows_the_server_language(locale, first_day, noon):
    import asyncio

    from modules.configs.tickets_panel_config import PanelHoursModal

    async def go():
        modal = PanelHoursModal(locale, locale, {}, None)
        assert len(modal.children) == 5
        assert modal.days_group.options[0].value == first_day
        assert modal.start_select.options[12].label == noon
        assert len(modal.start_select.options) == 24
        modal.to_dict()

    asyncio.run(go())