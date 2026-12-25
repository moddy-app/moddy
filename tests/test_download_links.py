"""The "Download" links under avatars, banners and emojis: translated, one size each."""

import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from cogs.user import UserInfoView
from utils.i18n import i18n

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("cog", ["user", "avatar", "banner", "emoji"])
def test_the_download_label_is_never_hardcoded(cog):
    assert "**Download:**" not in (ROOT / "cogs" / f"{cog}.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("button, folder", [("on_avatar_click", "avatars"), ("on_banner_click", "banners")])
async def test_each_link_on_the_user_card_asks_for_one_size(button, folder):
    view = SimpleNamespace(
        author_id=1, locale="fr", user_data={"id": "2", "username": "x", "avatar": "a_hash", "banner": "hash"},
        moddy_attributes={}, user_verification_data=None,
    )
    interaction = SimpleNamespace(user=SimpleNamespace(id=1), response=AsyncMock())

    await getattr(UserInfoView, button)(view, interaction)

    card = interaction.response.send_message.call_args.kwargs["view"]
    links = [item.content for item in card.walk_children()
             if isinstance(item, discord.ui.TextDisplay) and f"/{folder}/" in item.content]
    assert len(links) == 1
    assert links[0].startswith(f"**{i18n.get('commands.banner.view.download', locale='fr')}** ")
    urls = re.findall(r"\((https://[^)]+)\)", links[0])
    assert [url.split("?size=")[1] for url in urls] == ["256", "512", "1024", "2048"]
    assert all(url.count("?") == 1 for url in urls)
