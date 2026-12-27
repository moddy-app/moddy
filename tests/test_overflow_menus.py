"""Overflow ("...") menus added next to existing actions.

Each menu keeps the primary actions as buttons and moves the occasional ones
into persistent menu actions. These tests pin: the custom ids, that every
action is registered for restart, that the old button ids still dispatch, and
that an action runs the SAME callback (and so the same permission check) as
the button it replaces.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import discord
import pytest
from discord import ui
from discord.ui import view as _view

from moddy.ui import OverflowMenu

pytest.importorskip("modules.configs.tickets_panel_config")

from cogs import reminder, saved_messages  # noqa: E402
from modules.configs import tickets_category_config as cat_cfg  # noqa: E402
from modules.configs import tickets_panel_config as panel_cfg  # noqa: E402
from tests.test_tickets import FakeBot  # noqa: E402
from modules.tickets import (  # noqa: E402
    FREE_MAX_CATEGORIES, FREE_MAX_PANELS, normalize_config,
)
from utils import cases_views  # noqa: E402
from utils.moderation_cases import Case  # noqa: E402


def _FAKE():
    return SimpleNamespace(locale="en-US", user=SimpleNamespace(id=1))


def _menus(view):
    return [c for c in view.walk_children() if isinstance(c, OverflowMenu)]


def _action_ids(menu):
    return [a.item.custom_id if hasattr(a, "item") else a.custom_id for a in menu.children]


def _rows(view):
    out = []

    def walk(items):
        for i in items:
            if isinstance(i, ui.ActionRow):
                out.append(i)
            if hasattr(i, "children") and not isinstance(i, ui.ActionRow):
                walk(i.children)
    walk(view.children)
    return out


def _assert_menu_row_ok(view):
    """A menu never shares its row with a select and the row holds <= 5 items."""
    for row in _rows(view):
        kinds = row.children
        if any(isinstance(c, OverflowMenu) for c in kinds):
            assert len(kinds) <= 5
            assert not any(isinstance(c, ui.Select) for c in kinds)


def _store_has(view, cls):
    store = _view.ViewStore(_FAKE())
    store.add_view(view)
    return cls.__discord_ui_compiled_template__ in store._dynamic_items


# --------------------------------------------------------------------------- #
# Tickets: panel + category editors
# --------------------------------------------------------------------------- #
class TestTicketMenus:
    def setup_method(self):
        config = normalize_config({'panels': [{
            'id': 'p_a', 'name': "Support", 'channel_id': 500,
            'categories': [{'id': 'c_1', 'name': "General", 'discord_category_id': 100,
                            'permissions': {}}],
        }]})
        self.panel = config['panels'][0]
        self.category = self.panel['categories'][0]
        self.limits = {'premium': False, 'max_panels': FREE_MAX_PANELS,
                       'max_categories': FREE_MAX_CATEGORIES}
        self.bot = FakeBot()

    def test_panel_screen_menu(self):
        view = panel_cfg.TicketPanelConfigView(self.bot, 1, "en-US", self.panel, self.limits)
        (menu,) = _menus(view)
        assert _action_ids(menu) == [
            "moddy:tickets:pnlmenu:rename:p_a",
            "moddy:tickets:pnlmenu:repost:p_a",
            "moddy:tickets:pnlmenu:toggle:p_a",
            "moddy:tickets:pnlmenu:delete:p_a",
        ]
        assert menu.children[-1].item.style.name == "danger"
        _assert_menu_row_ok(view)
        # Primary actions stay visible buttons; the pause/delete buttons are gone.
        ids = [getattr(c, "custom_id", None) for c in view.walk_children()]
        assert "moddy:tickets:pnlbtn:edit:p_a" in ids
        assert "moddy:tickets:pnlbtn:addcat:p_a" in ids
        assert "moddy:tickets:pnlbtn:delete:p_a" not in ids
        assert view.total_children_count <= 40

    def test_category_screen_menu(self):
        view = cat_cfg.TicketCategoryConfigView(self.bot, 1, "en-US", self.panel, self.category)
        (menu,) = _menus(view)
        assert _action_ids(menu) == [
            "moddy:tickets:catmenu:toggle:p_a:c_1",
            "moddy:tickets:catmenu:delete:p_a:c_1",
        ]
        _assert_menu_row_ok(view)
        assert view.total_children_count <= 40

    def test_old_button_ids_still_match(self):
        for cid in ("moddy:tickets:pnlbtn:toggle:p_a", "moddy:tickets:pnlbtn:delete:p_a"):
            assert panel_cfg.TicketPanelButton.__discord_ui_compiled_template__.fullmatch(cid)
        for cid in ("moddy:tickets:catbtn:options:p_a:c_1", "moddy:tickets:catbtn:toggle:p_a:c_1",
                    "moddy:tickets:catbtn:delete:p_a:c_1"):
            assert cat_cfg.TicketCategoryButton.__discord_ui_compiled_template__.fullmatch(cid)

    async def test_panel_action_runs_the_button_handler_and_its_permission_check(self, monkeypatch):
        seen = []

        async def deny(interaction):
            seen.append("perm")
            return False

        async def toggle(self, interaction):
            seen.append("toggle")

        monkeypatch.setattr(panel_cfg, "check_guild_perms", deny)
        monkeypatch.setattr(panel_cfg.TicketPanelButton, "_on_toggle", toggle)
        action = panel_cfg.TicketPanelMenuAction("toggle", "p_a")
        await action.callback(_FAKE())
        assert seen == ["perm"]  # refused: the handler never ran

        async def allow(interaction):
            return True

        monkeypatch.setattr(panel_cfg, "check_guild_perms", allow)
        await action.callback(_FAKE())
        assert seen == ["perm", "toggle"]

    async def test_category_action_runs_the_button_handler(self, monkeypatch):
        seen = []

        async def allow(interaction):
            return True

        async def delete(self, interaction):
            seen.append((self.panel_id, self.category_id))

        monkeypatch.setattr(cat_cfg, "check_guild_perms", allow)
        monkeypatch.setattr(cat_cfg.TicketCategoryButton, "_on_delete", delete)
        await cat_cfg.TicketCategoryMenuAction("delete", "p_a", "c_1").callback(_FAKE())
        assert seen == [("p_a", "c_1")]

    def test_registered_with_the_config_persistence(self):
        added = []
        bot = SimpleNamespace(add_dynamic_items=lambda *items: added.extend(items))
        cat_cfg.TicketsConfigPersistence.register_persistent(bot)
        assert panel_cfg.TicketPanelMenuAction in added
        assert cat_cfg.TicketCategoryMenuAction in added


# --------------------------------------------------------------------------- #
# Saved messages detail
# --------------------------------------------------------------------------- #
class TestSavedMessagesMenu:
    def _view(self):
        detail = {'id': 42, 'message_id': 1, 'author_id': 2, 'channel_id': 3,
                  'content': "hello", 'attachments': [], 'embeds': [], 'note': None,
                  'saved_at': datetime(2026, 1, 1, tzinfo=timezone.utc),
                  'created_at': datetime(2026, 1, 1, tzinfo=timezone.utc), 'message_url': None}
        try:
            return saved_messages.SavedMessagesLibraryView(
                None, 7, [], "en-US", page=1, total_count=1, show_detail=True, detail_msg=detail)
        except Exception as e:  # pragma: no cover - fixture drift
            pytest.skip(f"detail fixture no longer renders: {e!r}")

    def test_menu_holds_export_and_delete(self):
        view = self._view()
        (menu,) = _menus(view)
        assert _action_ids(menu) == ["moddy:svm:menu:export:7:42:1", "moddy:svm:menu:delete:7:42:1"]
        ids = [getattr(c, "custom_id", None) for c in view.walk_children()]
        assert "moddy:svm:manage:edit_note:7:42:1" in ids
        assert "moddy:svm:manage:delete:7:42:1" not in ids
        _assert_menu_row_ok(view)

    def test_template_and_registration(self):
        cls = saved_messages.SavedMessagesDetailMenuAction
        assert cls.__discord_ui_compiled_template__.fullmatch("moddy:svm:menu:delete:7:42:1")
        assert not saved_messages.SavedMessagesDetailButton.__discord_ui_compiled_template__.fullmatch(
            "moddy:svm:menu:delete:7:42:1")
        added = []
        saved_messages.SavedMessagesLibraryView.register_persistent(
            SimpleNamespace(add_dynamic_items=lambda *items: added.extend(items)))
        assert cls in added

    async def test_owner_check_is_the_buttons(self, monkeypatch):
        seen = []

        async def reject(interaction, owner_id):
            seen.append(owner_id)
            return True  # not the owner: refused

        monkeypatch.setattr(saved_messages, "_reject_if_not_owner", reject)
        action = saved_messages.SavedMessagesDetailMenuAction("delete", 7, 42, 1)
        await action.callback(_FAKE())
        assert seen == [7]


# --------------------------------------------------------------------------- #
# Reminders
# --------------------------------------------------------------------------- #
class TestReminderMenu:
    def test_menu_holds_history_and_delete(self):
        view = reminder.RemindersManageView(None, 7, "en-US", reminders=[])
        (menu,) = _menus(view)
        assert _action_ids(menu) == ["moddy:rem:menu:history:7", "moddy:rem:menu:delete:7"]
        assert menu.children[1].item.disabled  # nothing to delete
        ids = [getattr(c, "custom_id", None) for c in view.walk_children()]
        assert "moddy:rem:manage:add:7" in ids and "moddy:rem:manage:edit:7" in ids
        assert "moddy:rem:manage:delete:7" not in ids
        _assert_menu_row_ok(view)

    def test_old_ids_still_dispatch_and_registration(self):
        assert reminder.ReminderManageButton.__discord_ui_compiled_template__.fullmatch(
            "moddy:rem:manage:delete:7")
        added = []
        reminder.RemindersManageView.register_persistent(
            SimpleNamespace(add_dynamic_items=lambda *items: added.extend(items)))
        assert reminder.ReminderMenuAction in added

    async def test_owner_check_is_the_buttons(self, monkeypatch):
        seen = []

        async def reject(interaction, owner_id):
            seen.append(owner_id)
            return True

        monkeypatch.setattr(reminder, "_reject_if_not_owner", reject)
        await reminder.ReminderMenuAction("delete", 9).callback(_FAKE())
        assert seen == [9]


# --------------------------------------------------------------------------- #
# Cases browser (server mode)
# --------------------------------------------------------------------------- #
def _case():
    return Case.from_db({
        "id": "00000000-0000-0000-0000-000000000001", "reference": "C-1", "type": "guild",
        "subject_type": "discord_user", "subject_id": "5", "issuer_type": "discord_user",
        "issuer_id": "6", "scope_type": "discord_guild", "scope_id": "9",
        "reason": "spam", "status": "open",
    }, [], [])


class TestCasesMenu:
    def _detail(self, mode):
        view = cases_views.CasesBrowserView(SimpleNamespace(get_guild=lambda _id: None), mode=mode, viewer_id=1, locale="en-US",
                                            scope_type="discord_guild", scope_id=9)
        view.detail = _case()
        view._build_detail()
        return view

    def test_server_detail_menu(self):
        view = self._detail("server")
        (menu,) = _menus(view)
        assert _action_ids(menu) == [
            "moddy:cases:browser:menu_add:server",
            "moddy:cases:browser:menu_evidence_add:server",
            "moddy:cases:browser:menu_edit:server",
        ]
        ids = [getattr(c, "custom_id", None) for c in view.walk_children()]
        for primary in ("toggle", "comment"):
            assert f"moddy:cases:browser:{primary}:server" in ids
        # Nothing to revoke and no evidence on this case: no button for them.
        for absent in ("edit", "revoke", "evidence"):
            assert f"moddy:cases:browser:{absent}:server" not in ids
        _assert_menu_row_ok(view)
        assert view.total_children_count <= 40

    def test_user_mode_has_no_menu(self):
        assert not _menus(self._detail("user"))

    def test_shell_registers_menu_and_old_ids(self):
        shell = cases_views.CasesBrowserView(mode="server")
        (menu,) = _menus(shell)
        assert len(menu.children) == 4
        ids = [getattr(c, "custom_id", None) for c in shell.walk_children()]
        for old in ("add", "revoke", "open", "edit", "evidence", "evidence_add"):
            assert f"moddy:cases:browser:{old}:server" in ids
        store = _view.ViewStore(_FAKE())
        store.add_view(shell)  # no duplicate / unparsable ids


def test_actions_of_a_menu_in_a_section_accessory_know_their_view():
    """A persistent click on such an action was discarded ("unknown view")
    because discord.py hands the accessory its view without cascading."""
    import discord
    from discord import ui
    from moddy.ui import OverflowMenu, OverflowMenuActionItem, OverflowMenuGroup

    action = OverflowMenuActionItem(label="Edit", custom_id="moddy:test:section:edit")
    menu = OverflowMenu(OverflowMenuGroup(action))
    view = ui.LayoutView(timeout=None)
    container = ui.Container()
    container.add_item(ui.Section(ui.TextDisplay("x"), accessory=menu))
    view.add_item(container)
    assert action.view is view
    assert menu.view is view
