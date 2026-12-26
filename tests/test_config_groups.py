"""/config groups: small modules listed under one entry (ModuleBase.CONFIG_GROUP)."""

import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import cogs.config as cfg
from modules.configs import _common
from modules.module_manager import ModuleManager

UTILITIES = {"voice_transcription", "ai_detector", "translate_button", "music_links"}
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


@pytest.fixture
def bot():
    bot = SimpleNamespace(db=None, get_guild=lambda _id: None, get_channel=lambda _id: None)
    manager = ModuleManager(bot)
    manager.discover_modules()
    manager.get_module_statuses = AsyncMock(return_value={"ai_detector": "paused"})
    manager.get_foreign_modules = AsyncMock(return_value={})
    manager.get_module_config = AsyncMock(return_value=None)
    bot.module_manager = manager
    return bot


def _interaction(bot, values=None, manage_guild=True):
    inter = SimpleNamespace(
        client=bot, guild_id=1, guild=None, locale="fr", message=None,
        data={"values": values or []},
        user=SimpleNamespace(id=2, guild_permissions=SimpleNamespace(manage_guild=manage_guild)),
        response=SimpleNamespace(is_done=lambda: True),
        edit_original_response=AsyncMock(), followup=SimpleNamespace(send=AsyncMock()))
    return inter


def _select(view):
    items = (getattr(i, "item", i) for i in view.walk_children())  # unwrap DynamicItem
    return next(i for i in items if getattr(i, "options", None))


def _shown(inter):
    return inter.edit_original_response.await_args.kwargs["view"]


async def test_main_menu_has_one_line_for_the_group(bot):
    view = await cfg.ConfigMainView.create(bot, 1, 2, "fr")
    values = [o.value for o in _select(view).options]
    assert values.count("__group__:utilities") == 1
    assert not UTILITIES & set(values)
    # Nothing is lost: every available module is in the menu or in a group.
    # (welcome_dm is configured from its parent's entry, welcome_channel).
    available = bot.module_manager.get_available_modules(1)
    assert {m["id"] for m in available if m["parent"]} == {"welcome_dm", "recruitment"}
    listed = {m["id"] for m in available if not m["parent"]}
    assert listed == (set(values) - {cfg.SETTINGS_OPTION, "__group__:utilities"}) | UTILITIES
    # Nothing silently cut by Discord's 25-option cap.
    assert len(values) == len(listed) - len(UTILITIES) + 2 <= 25


@pytest.mark.parametrize("locale", LOCALES)
async def test_main_menu_names_the_modules_in_the_users_language(bot, locale):
    """The menu showed ``MODULE_NAME`` (English) whatever the language."""
    view = await cfg.ConfigMainView.create(bot, 1, 2, locale)
    modules = json.load(open(f"locales/{locale}.json", encoding="utf-8"))["modules"]
    for option in _select(view).options:
        if option.value != cfg.SETTINGS_OPTION and not option.value.startswith("__group__:"):
            assert option.label == modules[option.value]["name"]


async def test_group_entry_opens_the_group_screen(bot):
    inter = _interaction(bot, ["__group__:utilities"])
    await cfg.ConfigMainView(bot, 1, 2, "fr").on_module_select(inter)
    view = _shown(inter)
    assert isinstance(view, cfg.ConfigGroupView)
    assert {o.value for o in _select(view).options} == UTILITIES
    text = "\n".join(getattr(i, "content", "") for i in view.walk_children())
    assert "Détecteur IA** · " + _common.state_label("paused", "fr") in text


async def test_group_select_opens_the_module_and_back_returns(bot, monkeypatch):
    monkeypatch.setattr(cfg, "check_bot_perms", AsyncMock(return_value=True))
    inter = _interaction(bot, ["music_links"])
    await cfg.ConfigGroupSelect("utilities").callback(inter)
    module_view = _shown(inter)
    assert type(module_view).__name__ == "MusicLinksConfigView"

    await module_view.on_back(inter)
    assert isinstance(_shown(inter), cfg.ConfigGroupView)

    monkeypatch.setattr("utils.global_sanctions.is_limited", AsyncMock(return_value=False))
    await cfg.ConfigGroupBackButton("utilities").callback(inter)
    assert isinstance(_shown(inter), cfg.ConfigMainView)


async def test_ungrouped_module_goes_back_to_the_main_screen(bot, monkeypatch):
    monkeypatch.setattr("utils.global_sanctions.is_limited", AsyncMock(return_value=False))
    inter = _interaction(bot)
    await _common.open_parent_config(inter, "starboard")
    assert isinstance(_shown(inter), cfg.ConfigMainView)


@pytest.mark.parametrize("item", [cfg.ConfigGroupSelect, cfg.ConfigGroupBackButton])
async def test_group_items_refuse_without_manage_server(bot, monkeypatch, item):
    monkeypatch.setattr("utils.staff_config_views.is_staff_config_session",
                        AsyncMock(return_value=False))
    inter = _interaction(bot, ["music_links"], manage_guild=False)
    await item("utilities").callback(inter)
    inter.edit_original_response.assert_not_awaited()


def test_every_grouped_module_goes_back_to_its_group(bot):
    grouped = {m["id"] for m in bot.module_manager.get_available_modules() if m["group"]}
    assert grouped == UTILITIES
    for module_id in grouped:
        source = open(f"modules/configs/{module_id}_config.py", encoding="utf-8").read()
        assert "open_parent_config(interaction, _MODULE_ID)" in source
        assert not re.search(r"\bopen_main_config\b", source)


def test_breadcrumb_names_the_group(bot):
    assert _common.crumb("fr", "ai_detector").content.endswith("› Utilitaires › Détecteur IA")
    assert "Utilitaires" not in _common.crumb("fr", "starboard").content


@pytest.mark.parametrize("locale", LOCALES)
def test_group_texts_exist(locale):
    data = json.load(open(f"locales/{locale}.json", encoding="utf-8"))
    texts = data["modules"]["config"]["groups"]["utilities"]
    assert all(texts[k] for k in ("title", "short_description", "description"))
    assert len(texts["short_description"]) <= 100
