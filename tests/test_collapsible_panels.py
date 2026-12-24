"""Collapsible in the UI: /moddy; server logs and social
notifications homes stay unfolded. Each screen keeps its primary actions
outside the folded part and stays inside the 40-component limit."""

from discord import ui

from cogs.moddy import ModdyMainView
from moddy.ui import Collapsible
from modules.configs.logs_config import LogsConfigView
from modules.configs.social_notifications_config import SocialNotificationsConfigView
from modules.logs import config_from_raw
from core.serverlogs import registry


def _collapsibles(view):
    return [c for c in view.walk_children() if isinstance(c, Collapsible)]


def _count(view):
    return len(list(view.walk_children()))


def _logs_view(categories):
    module = config_from_raw(None, 1, {"categories": categories})
    return LogsConfigView(None, 1, 2, "en-US", module)


def test_logs_home_shows_the_category_overview_unfolded():
    cats = {c.id: {"channel_ids": [111], "disabled_events": []}
            for c in registry.ordered_categories()}
    view = _logs_view(cats)
    assert _collapsibles(view) == []
    texts = [c.content for c in view.walk_children() if isinstance(c, ui.TextDisplay)]
    assert any(text.count("<#111>") == len(cats) for text in texts)
    assert _count(view) <= 40


def test_social_list_shows_every_account_unfolded():
    subs = [{"platform": "youtube", "target_id": "a", "channel_id": 1, "display_name": "Ada"},
            {"platform": "twitch", "target_id": "c", "channel_id": 1, "display_name": "Cleo"}]
    view = SocialNotificationsConfigView(None, 1, 2, "en-US", subs, True, False)
    assert _collapsibles(view) == []
    texts = " ".join(c.content for c in view.walk_children() if isinstance(c, ui.TextDisplay))
    assert "Ada" in texts and "Cleo" in texts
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
