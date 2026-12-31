"""Modals that ask for a colour use a Color Picker, never a typed hex code."""
import asyncio

import discord
import pytest

from moddy.ui import ColorPicker


def _submit(modal, picker, value, text_values=None):
    """Simulate a Discord submit: fill the picker (and text inputs) then run on_submit."""
    rows = []
    for i, item in enumerate(modal.children):
        comp = getattr(item, "component", None)
        if comp is picker:
            rows.append({"type": 18, "id": 100 + i, "component": {
                "type": 28, "id": 200 + i, "custom_id": picker.custom_id, "value": value}})
        elif comp is not None and hasattr(comp, "custom_id") and getattr(comp, "type", None) == discord.ComponentType.text_input:
            rows.append({"type": 18, "id": 100 + i, "component": {
                "type": 4, "id": 200 + i, "custom_id": comp.custom_id,
                "value": (text_values or {}).get(comp.custom_id, comp.default or "x")}})
    modal._refresh(None, rows, {})
    return asyncio.run(modal.on_submit(None))


def _pickers(modal):
    return [c.component for c in modal.children if isinstance(getattr(c, "component", None), ColorPicker)]


@pytest.mark.parametrize("kind", ["dm", "channel"])
def test_welcome_modals_store_int_and_none(kind, monkeypatch):
    from unittest.mock import AsyncMock
    from modules.configs import welcome_config as cfg
    update = AsyncMock(return_value=(True, None))
    monkeypatch.setattr(cfg, "check_guild_perms", AsyncMock(return_value=True))
    monkeypatch.setattr(cfg, "ack", AsyncMock())
    monkeypatch.setattr(cfg, "_update_entry", update)
    monkeypatch.setattr(cfg, "_after_update", AsyncMock())

    modal = cfg.WelcomeMessageModal(
        "en-US", kind, {"id": "wm_1", "message": "hello", "accent_color": 0xFF0000})
    (picker,) = _pickers(modal)
    assert picker.default == 0xFF0000 and picker.required is False
    _submit(modal, picker, 0x57F287)
    _submit(modal, picker, None)
    assert [c.kwargs["accent_color"] for c in update.await_args_list] == [0x57F287, None]


@pytest.mark.parametrize("kind", ["dm", "channel"])
def test_welcome_modal_prefills_default_accent_when_nothing_stored(kind):
    from modules.configs import welcome_config as cfg

    (picker,) = _pickers(cfg.WelcomeMessageModal("en-US", kind))
    assert picker.default == cfg.KINDS[kind].module.DEFAULT_ACCENT_COLOR


def test_social_modal_stores_int_and_none():
    from modules.configs.social_notifications_config import MessageCustomizationModal
    got = []

    async def cb(interaction, message, color, avatar, media, description_length):
        got.append(color)

    modal = MessageCustomizationModal("en-US", "twitch", None, None, False, False, cb)
    (picker,) = _pickers(modal)
    assert picker.required is False and picker.default is not None
    _submit(modal, picker, 0x123456)
    _submit(modal, picker, None)
    assert got == [0x123456, None]


def test_tickets_panel_modal_stores_int_and_none():
    from modules.configs.tickets_config import PanelAppearanceModal
    got = []

    async def cb(interaction, data):
        got.append(data["accent_color"])

    modal = PanelAppearanceModal("en-US", {"id": "p_a", "name": "n", "accent_color": 0xABCDEF}, cb)
    (picker,) = _pickers(modal)
    assert picker.default == 0xABCDEF
    _submit(modal, picker, 0x010203)
    _submit(modal, picker, None)
    assert got == [0x010203, None]


def test_name_style_modal_colours():
    import modules.configs.bot_customization_config as mod
    got = {}

    async def fake_submit(interaction, *, font_id, effect_id, color1, color2):
        got.update(color1=color1, color2=color2)

    mod._submit_style = fake_submit
    modal = mod.NameStyleModal(None, "en-US", {"colors": [0x5865F2]})
    p1, p2 = _pickers(modal)
    assert p1.default == 0x5865F2 and p2.default is None
    assert not p1.required and not p2.required
    rows = [
        {"type": 18, "id": 1, "component": {"type": 3, "id": 2, "custom_id": modal.font_select.custom_id, "values": ["none"]}},
        {"type": 18, "id": 3, "component": {"type": 3, "id": 4, "custom_id": modal.effect_select.custom_id, "values": ["none"]}},
        {"type": 18, "id": 5, "component": {"type": 28, "id": 6, "custom_id": p1.custom_id, "value": 0x111111}},
        {"type": 18, "id": 7, "component": {"type": 28, "id": 8, "custom_id": p2.custom_id, "value": None}},
    ]
    modal._refresh(None, rows, {})
    asyncio.run(modal.on_submit(None))
    assert got == {"color1": 0x111111, "color2": None}


def test_banner_modal_stores_hex_string_and_prefills_from_it(monkeypatch):
    import staff.commands.manage.banner._modals as mod
    saved = {}

    async def fake_save(bot, banner_id, **kw):
        saved.update(kw)
        return {"id": 1, "message": "m", "type": "custom"}

    class FakeResponse:
        async def send_message(self, **kw):
            pass

    class FakeInteraction:
        response = FakeResponse()

    monkeypatch.setattr(mod, "_save", fake_save)
    modal = mod.CustomBannerModal(None, "en-US", prefill={"color": "#00FF00", "message": "m"})
    (picker,) = _pickers(modal)
    assert picker.default == 0x00FF00 and picker.required is True
    rows = []
    for i, item in enumerate(modal.children):
        comp = getattr(item, "component", None)
        if comp is picker:
            rows.append({"type": 18, "id": i + 1, "component": {"type": 28, "id": 50 + i, "custom_id": picker.custom_id, "value": 0x0A0B0C}})
        elif getattr(comp, "type", None) == discord.ComponentType.text_input:
            rows.append({"type": 18, "id": i + 1, "component": {"type": 4, "id": 50 + i, "custom_id": comp.custom_id, "value": "x"}})
        elif comp is not None:
            rows.append({"type": 18, "id": i + 1, "component": {"type": 22, "id": 50 + i, "custom_id": comp.custom_id, "values": []}})
    modal._refresh(None, rows, {})
    asyncio.run(modal.on_submit(FakeInteraction()))
    assert saved["color"] == "#0A0B0C"
