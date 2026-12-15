"""AltGuard temporarily pulled from Moddy (DISABLED_MODULES_BY_APP).

The AltGuard mini-bot keeps running it. Under Moddy, nothing may reach the
AltGuard service from a panel posted before.
See docs/sessions/2026-12-15_disable-altguard-module.md.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import modules.module_manager as mm
from minibots.ownership import MODDY_APP
from modules.module_manager import is_module_disabled


ALTGUARD_APP = "altguard_bot"


def test_disabled_for_moddy_only():
    assert is_module_disabled("altguard", MODDY_APP)
    assert not is_module_disabled("altguard", ALTGUARD_APP)


def _registered(app):
    manager = mm.ModuleManager.__new__(mm.ModuleManager)
    manager.registered_modules = {}
    manager.app = app
    from modules.altguard import AltGuardModule
    manager.register_module(AltGuardModule)
    return manager.registered_modules


def test_not_registered_under_moddy():
    assert "altguard" not in _registered(MODDY_APP)


def test_still_registered_under_the_minibot():
    assert "altguard" in _registered(ALTGUARD_APP)


def _interaction(app=MODDY_APP):
    sent = {}

    class Resp:
        async def send_message(self, *a, **kw):
            sent["response"] = kw

        async def send_modal(self, modal):
            sent["modal"] = modal

        async def defer(self, **kw):
            pass

    class Follow:
        async def send(self, *a, **kw):
            sent["followup"] = kw

    client = SimpleNamespace(create_verification_token=AsyncMock(), configured=True)
    bot = SimpleNamespace(altguard=client, db=None,
                          module_manager=SimpleNamespace(app=app))
    inter = SimpleNamespace(client=bot, guild_id=1, user=SimpleNamespace(id=2),
                            locale="en-US", response=Resp(), followup=Follow())
    return inter, sent, client


def test_verify_button_refuses_without_modal():
    from utils.altguard_views import AltGuardPanelView
    inter, sent, client = _interaction()
    asyncio.run(AltGuardPanelView().on_verify(inter))
    assert "modal" not in sent and "response" in sent
    client.create_verification_token.assert_not_called()


def test_consent_submit_sends_nothing(monkeypatch):
    from utils.altguard_views import AltGuardConsentModal
    inter, sent, client = _interaction()
    modal = AltGuardConsentModal(locale="en-US")
    monkeypatch.setattr(type(modal.agreement.component), "values",
                        property(lambda self: ["terms", "processing"]), raising=False)
    asyncio.run(modal.on_submit(inter))
    client.create_verification_token.assert_not_called()
    assert "followup" in sent


def test_minibot_panel_still_opens_the_modal(monkeypatch):
    import utils.altguard_views as views
    monkeypatch.setattr(views, "_already_verified", AsyncMock(return_value=False))
    inter, sent, _ = _interaction(app=ALTGUARD_APP)
    asyncio.run(views.AltGuardPanelView().on_verify(inter))
    assert "modal" in sent


def test_suspended_card_in_every_locale():
    import json
    from pathlib import Path
    for name in ("fr", "en-US", "es-ES", "pt-BR", "de"):
        data = json.loads((Path(__file__).parent.parent / "locales" / f"{name}.json")
                          .read_text(encoding="utf-8"))
        card = data["modules"]["altguard"]["errors"]["suspended"]
        assert card["title"] and card["description"]
