"""`/manage badge`: the menu gives and takes back badges, and /user shows them."""

import asyncio
from types import SimpleNamespace

from staff.commands.manage import badge
from utils import emojis


class Db:
    def __init__(self, attributes=None):
        self.attributes = dict(attributes or {})
        self.data = []

    async def get_user(self, uid):
        return {"attributes": self.attributes, "data": {}}

    async def set_attribute(self, kind, uid, name, value, *args):
        if value:
            self.attributes[name] = True
        else:
            self.attributes.pop(name, None)

    async def update_user_data(self, uid, path, value):
        self.data.append(path)


def test_the_selection_is_what_the_user_has():
    db = Db({"CERTIF": True, "PARTNER": True, "TEAM": True})
    assert badge.held_badges(db.attributes) == ["verified", "partner"]

    asyncio.run(badge.apply_selection(db, 1, ["contributor", "manage_legacy"], 2))

    assert db.attributes == {"TEAM": True, "CONTRIBUTOR": True, "MANAGE_LEGACY": True}


def test_a_badge_already_held_is_not_written_again():
    db = Db({"VERIFIED": True})
    asyncio.run(badge.apply_selection(db, 1, ["verified"], 2))
    assert db.data == []


def test_every_menu_badge_is_shown_by_user():
    for attribute, _icon in badge.BADGES.values():
        assert attribute.startswith("VERIFIED") or attribute in emojis.MODDY_BADGES


def test_the_automatic_badges_are_not_given_by_hand():
    menu = {attribute for attribute, _icon in badge.BADGES.values()}
    assert not menu & set(emojis.AUTOMATIC_BADGES)
