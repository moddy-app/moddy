"""Subscription lifecycle DMs and the join refusal: both are recorded notifications."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from notifications.models import SourceKind
from services import subscription_notifier as sn
from utils.i18n import t

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


def make_bot(**result):
    outcome = SimpleNamespace(**{"delivered": True, "forbidden": False, "error": None, **result})
    return SimpleNamespace(
        get_user=lambda _id: SimpleNamespace(id=_id),
        notifications=SimpleNamespace(send_dm=AsyncMock(return_value=outcome)))


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("event", sn.EVENTS)
def test_every_event_is_written_in_every_language(event, locale):
    content = sn.build_content(event, locale=locale)
    for text in (content.title, content.body, content.footer, *(l["label"] for l in content.links)):
        assert text and "commands.subscription" not in text
    assert (sn.SELECT_URL in [l["url"] for l in content.links]) == (event in sn.WITH_SERVER_SELECTION)
    assert len(sn.build_view(event, locale=locale).children) == 2


async def test_it_goes_through_notifications_in_the_chosen_language(monkeypatch):
    monkeypatch.setattr(sn, "get_language_override", lambda _id: "fr")
    bot = make_bot()
    assert await sn.send_subscription_dm(bot, 5, "payment_late")
    call = bot.notifications.send_dm.await_args.kwargs
    assert call["source"].service_id == "subscription" and call["locale"] == "fr"
    assert call["content"].title == t(
        "commands.subscription.lifecycle.payment_late.title", locale="fr")


async def test_failures_never_reach_the_listener():
    assert not await sn.send_subscription_dm(make_bot(delivered=False, forbidden=True), 5, "payment_late")
    assert not await sn.send_subscription_dm(make_bot(), 5, "nope")
    bot = make_bot()
    bot.notifications.send_dm.side_effect = RuntimeError("db down")
    assert not await sn.send_subscription_dm(bot, 5, "payment_late")


@pytest.mark.parametrize("suspended", (True, False))
async def test_join_refusal_is_an_official_notice(suspended):
    from utils.global_sanction_views import send_guild_join_refusal
    from utils.global_sanctions import GlobalLevel
    bot = make_bot()
    await send_guild_join_refusal(bot, SimpleNamespace(id=5), level=GlobalLevel.LIMITED,
                                  guild=SimpleNamespace(id=9, name="My {server}"),
                                  guild_suspended=suspended)
    call = bot.notifications.send_dm.await_args.kwargs
    assert call["source"].kind is SourceKind.OFFICIAL
    rendered = call["content"].render(call["variables"])
    assert rendered.sections[0]["body"] == "My {server} (`9`)"
    assert call["view"] is not None
