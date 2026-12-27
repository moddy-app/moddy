"""/user: staff badges, the team page button, the account flags and the bot panel."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from cogs.user import UserInfoView
from utils import emojis
from utils import staff_badges
from utils.emojis import DISCORD_BADGES

LOCALES = ["fr", "en-US", "es-ES", "pt-BR", "de"]


def _view(*, locale="en-US", bot_data=None, moddy_attributes=None, **kwargs):
    user = {"id": "175928847299117063", "username": "me", "bot": bot_data is not None}
    user.update(kwargs.pop("user", {}))
    return UserInfoView(user_data=user, bot_data=bot_data,
                        moddy_attributes=moddy_attributes or {}, locale=locale,
                        author_id=7, bot=None, **kwargs)


def _text(view) -> str:
    return "\n".join(item.content for item in view.walk_children()
                     if isinstance(item, discord.ui.TextDisplay))


def _links(view) -> list:
    return [item.url for item in view.walk_children()
            if isinstance(item, discord.ui.Button) and item.url]


def test_every_staff_role_has_its_badge(monkeypatch):
    monkeypatch.setattr(staff_badges, "_loaded",
                        {name: f"<{name}>" for name in staff_badges.ROLE_BADGE_NAMES.values()})
    view = _view(moddy_attributes={"TEAM": True, "DEVELOPER": True},
                 staff_role_names=["Admin", "Dev", "Team", "Manager", "Tester"])
    assert view._get_moddy_badges()[:5] == [
        "<Admin>", "<Manager>", "<Developer>", "<Tester>", "<Team>"]
    assert "**Badges**\n> **Moddy:** <Admin>" in _text(view)


def test_team_page_button():
    assert _links(_view(team_page_url="https://moddy.app/team/me")) == ["https://moddy.app/team/me"]
    assert _links(_view()) == []
    # Discord refuses a local address on a button.
    assert _links(_view(team_page_url="http://127.0.0.1:3000/team/me")) == []


def test_flags_show_only_when_true():
    plain = _text(_view())
    assert "**Bot:**" not in plain and "Spammer" not in plain and "Provisional" not in plain
    flagged = _text(_view(user={"flags": (1 << 20) | (1 << 23)}))
    assert "**Spammer:**" in flagged and "**Provisional Account:**" in flagged
    assert "**Bot:**" in _text(_view(bot_data={"name": "x"}))


def test_creation_date_is_exact_and_relative():
    assert "<t:1462015105:D> (<t:1462015105:R>)" in _text(_view())


@pytest.mark.parametrize("locale", LOCALES)
async def test_bot_panel_is_translated(locale):
    view = _view(locale=locale, bot_data={
        "name": "Helper", "approximate_guild_count": 1200, "bot_public": True,
        "flags": (1 << 12) | (1 << 14) | (1 << 18), "terms_of_service_url": "https://a.example/t",
        "privacy_policy_url": "https://a.example/p", "tags": ["fun"]})
    interaction = SimpleNamespace(user=SimpleNamespace(id=7),
                                  response=SimpleNamespace(send_message=AsyncMock()))
    await view.on_bot_info_click(interaction)
    text = _text(interaction.response.send_message.await_args.kwargs["view"])

    with open(f"locales/{locale}.json", encoding="utf-8") as fh:
        strings = json.load(fh)["commands"]["user"]["bot_info"]
    for key in ("id", "server_count", "public", "verified", "http_interactions",
                "global_commands", "intents", "terms", "privacy", "tags"):
        assert f"**{strings['fields'][key]}:**" in text
    assert ", ".join(strings["intents"].values()) in text
    assert "Helper" in text and "commands.user" not in text


def test_profile_lines_are_kept():
    text = _text(_view(locale="fr", user={
        "banner_color": "#191919", "clan": {"tag": "DRFT"},
        "avatar_decoration_data": {"sku_id": "1314020996516286485"},
        "collectibles": {"nameplate": {"sku_id": "1417311919454425269"}}}))
    for expected in ("**Créé:**", "`#191919`", "`DRFT`", "[`1314020996516286485`]",
                     "[`1417311919454425269`]"):
        assert expected in text


def test_only_the_account_sits_beside_the_avatar():
    view = _view(user={"banner_color": "#191919"})
    section, = [i for i in view.walk_children() if isinstance(i, discord.ui.Section)]
    text, = section.children
    assert "**Account**\n> " in text.content and "**Profile**" not in text.content
    assert "**Profile**\n> " in _text(view)


def _discord_badges(**kwargs) -> list:
    return _view(**kwargs)._get_discord_badges()


def test_discord_flag_badges():
    assert _discord_badges(user={"public_flags": (1 << 18) | (1 << 0)}) == [
        DISCORD_BADGES["staff"], DISCORD_BADGES["discord_mod"]]
    assert _discord_badges() == []


@pytest.mark.parametrize("user", [{"banner": "abc"}, {"avatar": "a_abc"}])
def test_nitro_is_read_from_the_profile(user):
    assert _discord_badges(user=user) == [DISCORD_BADGES["nitro"]]
    # An app has a banner or an animated avatar without any subscription.
    assert _discord_badges(user=user, bot_data={"name": "x"}) == []


def test_static_avatar_and_bought_decoration_are_not_nitro():
    assert _discord_badges(user={"avatar": "abc", "avatar_decoration_data": {"sku_id": "1"}}) == []


def test_app_with_commands_has_its_badge():
    view = _view(bot_data={"name": "x", "flags": 1 << 23})
    assert view._get_discord_badges() == [DISCORD_BADGES["supports_commands"]]
    assert "> **Discord:** [" in _text(view)


def test_user_and_max_badges_are_automatic():
    """A hand-set attribute counts for nothing; being in the database / having Max does."""
    by_hand = _view(moddy_attributes={"USER": True, "PREMIUM": True})
    assert by_hand._get_moddy_badges() == []
    view = _view()
    view.automatic_badges = {"USER", "PREMIUM"}
    assert view._get_moddy_badges() == [emojis.USER_BADGE, emojis.MAX_BADGE]
