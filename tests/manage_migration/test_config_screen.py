"""modules/configs/manage_migration_config.py: every state, and who may click."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from modules.configs import manage_migration_config as screen
from utils.i18n import t

from .service_fakes import ADMIN, GUILD, MEMBER, build

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


def _row(state, modules=None, **kwargs):
    row = {"state": state, "modules": modules or {}, "report": {}, "choices": {},
           "error": None, "finished_at": datetime.now(timezone.utc)}
    row.update(kwargs)
    return row


def _ids(view):
    return {i.custom_id for i in view.walk_children() if getattr(i, "custom_id", None)}


def _texts(view):
    return "\n".join(i.content for i in view.walk_children() if hasattr(i, "content"))


def _button(action):
    return f"moddy:manage_migration:screen:{action}"


@pytest.mark.parametrize("locale", LOCALES)
def test_every_state_is_translated(locale):
    states = [None, _row("importing"), _row("cancelled"), _row("failed", error="internal"),
              _row("done", {"welcome": "done", "logs": "kept", "voice": "later"},
                   report={"not_taken": ["bingo", "surveillance"], "modules": {
                       "welcome": {"missing": [{"code": "welcome_background", "params": {}}]}}})]
    for row in states:
        view = screen.ManageMigrationView(GUILD, locale, {"transfer": row, "configured": ["logs"]})
        assert "manage_migration." not in _texts(view)
        labels = [getattr(i, "label", "") or "" for i in view.walk_children()]
        assert not any(label.startswith("[") for label in labels)
    for view in (screen.build_confirm(locale), screen.build_choice("logs", locale)):
        assert "manage_migration." not in _texts(view)


def test_every_manage_module_has_a_name():
    from core.managemigration.registry import NOT_TAKEN, ORDER
    for locale in LOCALES:
        for key in ORDER + NOT_TAKEN:
            assert not t(f"manage_migration.modules.{key}", locale=locale).startswith("[")


def test_buttons_follow_the_state(monkeypatch):
    monkeypatch.setenv("MANAGE_MIGRATION_CANCEL_UNTIL", "2999-01-01")
    done = screen.ManageMigrationView(GUILD, "fr", {"transfer": _row(
        "done", {"logs": "kept", "voice": "later"})})
    assert {_button("finish"), _button("cancel"), _button("pick:module")} <= _ids(done)
    never = screen.ManageMigrationView(GUILD, "fr", {"transfer": None, "configured": ["logs"]})
    assert _button("start") in _ids(never) and _button("cancel") not in _ids(never)
    monkeypatch.setenv("MANAGE_MIGRATION_CANCEL_UNTIL", "2020-01-01")
    late = screen.ManageMigrationView(GUILD, "fr", {"transfer": _row("done", {"logs": "done"})})
    assert _button("cancel") not in _ids(late)


def test_says_when_manage_can_be_removed():
    def text(modules, **kwargs):
        return _texts(screen.ManageMigrationView(
            GUILD, "fr", {"transfer": _row("done", modules, **kwargs)}))

    waiting = text({"logs": "done", "automod": "later", "antiraid": "later"})
    assert "Gardez Manage pour l'instant" in waiting and "vous pouvez retirer Manage" not in waiting
    assert "vous pouvez retirer Manage" in text({"logs": "done"})
    for modules, extra in (({"logs": "done", "welcome": "kept"}, {}), ({}, {}),
                           ({"logs": "done"}, {"report": {"not_taken": ["bingo"]}})):
        result = text(modules, **extra)
        assert "retirer Manage" not in result and "Gardez Manage" not in result


def _click(bot, user_id):
    member = bot.guild.get_member(user_id)
    response = SimpleNamespace(is_done=lambda: False, send_message=AsyncMock(),
                               defer=AsyncMock(), edit_message=AsyncMock())
    return SimpleNamespace(
        client=bot, guild=bot.guild, guild_id=GUILD, response=response, locale="fr",
        user=SimpleNamespace(id=user_id, guild_permissions=member.guild_permissions),
        followup=SimpleNamespace(send=AsyncMock()), message=None, data={},
        edit_original_response=AsyncMock())


async def test_clicks_need_manage_server(monkeypatch):
    service, bot, _ = build(monkeypatch)
    monkeypatch.setattr("utils.staff_config_views.is_staff_config_session",
                        AsyncMock(return_value=False))
    interaction = _click(bot, MEMBER)
    await screen.ManageMigrationButton("start", "fr").callback(interaction)
    assert bot.db.manage_migrations.rows == []
    interaction.response.send_message.assert_awaited()


async def test_start_button_runs_the_transfer(monkeypatch):
    service, bot, _ = build(monkeypatch)
    shown = AsyncMock()
    monkeypatch.setattr(screen, "show", shown)
    monkeypatch.setattr(screen, "ack", AsyncMock())
    await screen.ManageMigrationButton("start", "fr").callback(_click(bot, ADMIN))
    assert bot.db.manage_migrations.rows[0]["state"] == "done"
    assert shown.await_count == 2  # "in progress", then the result


async def test_config_home_shows_the_entry_only_when_there_is_data(monkeypatch):
    from cogs.config import _migration_data
    service, bot, client = build(monkeypatch)
    await service.lookup(GUILD)
    data = await _migration_data(bot, GUILD)
    assert data["configured"] == ["welcome", "logs"]
    assert _button("open") in {i.custom_id for row in screen.config_banner_items(data, "fr")
                               if hasattr(row, "children") for i in row.children}
    service.enabled = False
    assert await _migration_data(bot, GUILD) is None
