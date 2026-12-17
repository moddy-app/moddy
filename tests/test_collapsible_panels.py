"""Collapsible in the UI: server logs home, welcome lists, social notifications
list and /moddy. Each screen keeps its primary actions outside the folded part
and stays inside the 40-component limit."""

from discord import ui

from cogs.moddy import ModdyMainView
from moddy.ui import Collapsible
from modules.configs.logs_config import LogsConfigView
from modules.configs.social_notifications_config import SocialNotificationsConfigView
from modules.configs.welcome_channel_config import WelcomeChannelConfigView
from modules.configs.welcome_dm_config import WelcomeDmConfigView
from modules.logs import config_from_raw
from serverlogs import registry


def _collapsibles(view):
    return [c for c in view.walk_children() if isinstance(c, Collapsible)]


def _count(view):
    return len(list(view.walk_children()))


def _logs_view(categories):
    module = config_from_raw(None, 1, {"categories": categories})
    return LogsConfigView(None, 1, 2, "en-US", module)


def test_logs_home_folds_the_category_overview():
    cats = {c.id: {"channel_ids": [111], "disabled_events": []}
            for c in registry.ordered_categories()}
    view = _logs_view(cats)
    [coll] = _collapsibles(view)
    [item] = coll.items
    assert item.expanded is False
    assert str(len(cats)) in item.label and "*" not in item.label
    assert "<#111>" in item.children[0].content
    assert _count(view) <= 40
    # the picker and mass channel select stay outside the fold
    ids = [getattr(c, "custom_id", None) for c in view.walk_children()]
    assert any(i and "category" in i for i in ids)


def test_logs_home_without_category_has_no_collapsible():
    assert _collapsibles(_logs_view({})) == []


def test_welcome_channel_one_item_per_message():
    msgs = [{"id": f"m{i}", "channel_id": 100 + i, "message": f"Hello {i}", "enabled": i != 1}
            for i in range(3)]
    view = WelcomeChannelConfigView(None, 1, 2, "en-US", msgs)
    [coll] = _collapsibles(view)
    assert len(coll.items) == 3
    assert all(not i.expanded for i in coll.items)
    assert all(len(i.label) <= 100 for i in coll.items)
    assert _count(view) <= 40
    single = WelcomeChannelConfigView(None, 1, 2, "en-US", msgs[:1])
    assert _collapsibles(single)[0].items[0].expanded is True


def test_welcome_dm_one_item_per_message():
    msgs = [{"id": f"m{i}", "message": f"Hi {i}"} for i in range(3)]
    view = WelcomeDmConfigView(None, 1, 2, "en-US", msgs)
    [coll] = _collapsibles(view)
    assert len({i.label for i in coll.items}) == 3
    assert len(coll.items) == 3
    assert _count(view) <= 40


def test_social_list_grouped_by_platform():
    subs = [{"platform": "youtube", "target_id": "a", "channel_id": 1, "display_name": "A"},
            {"platform": "youtube", "target_id": "b", "channel_id": 1, "display_name": "B"},
            {"platform": "twitch", "target_id": "c", "channel_id": 1, "display_name": "C"}]
    view = SocialNotificationsConfigView(None, 1, 2, "en-US", subs, True, False)
    [coll] = _collapsibles(view)
    assert len(coll.items) == 2
    assert any("(2)" in i.label for i in coll.items)
    assert _count(view) <= 40


def test_social_list_at_the_display_cap_stays_within_the_limit():
    subs = [{"platform": "rss", "target_id": str(i), "channel_id": 1, "display_name": f"S{i}"}
            for i in range(25)]
    view = SocialNotificationsConfigView(None, 1, 2, "en-US", subs, True, False)
    assert _count(view) <= 40


def test_moddy_about_folds_info_and_links():
    class _Bot:
        version = "1.0"
        guilds = [1, 2]
        users = [1]
    for bot, expected in ((None, 1), (_Bot(), 2)):
        view = ModdyMainView(bot, "en-US", 1)
        [coll] = _collapsibles(view)
        assert len(coll.items) == expected
        assert coll.items[-1].expanded is True
        assert _count(view) <= 40
