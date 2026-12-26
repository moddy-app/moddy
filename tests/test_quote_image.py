"""'Quote as image': the text read from a message, the picture, the GIF, the menu."""

import asyncio
import io
from types import SimpleNamespace

import discord
import pytest
from PIL import Image

from core.tools import quote_image as qi
from core.tools import quote_text as qt
from utils.errors import InvalidInput

_NAMES = dict(user=lambda i: "Jules", role=lambda i: "Staff", channel=lambda i: None)


def _clean(content):
    return qt.clean_content(content, **_NAMES)


def _quote(content="WOUF WOUF", **extra):
    return qi.Quote(content=content, display_name="Charles", username="imcharlesss",
                    date="26/12/2026", **extra)


def test_mentions_become_names_and_hidden_channels_keep_theirs():
    text = _clean("<@123456789012345678> <@&123456789012345678> <#123456789012345678> "
                  "</ping:123456789012345678> <t:0:R>")
    assert text == "@Jules @Staff #channel /ping 01/01/1970 00:00"


def test_markdown_goes_but_what_is_typed_stays():
    assert _clean("# Titre\n**gras** *ita* __souligné__ ~~barré~~ `code` [lien](https://a.fr)") == \
        "Titre\ngras ita souligné barré code lien"
    typed = "snake_case 2 * 3 = 6 https://a.fr/a_b_c __init__.py"
    # ``__init__`` alone is underline to Discord too.
    assert _clean(typed) == "snake_case 2 * 3 = 6 https://a.fr/a_b_c init.py"


def test_a_spoiler_is_kept_hidden():
    assert qt.has_spoiler("le ||secret||") and not qt.has_spoiler("a || b")
    assert _clean("le ||secret||") == "le secret"


def test_a_long_message_is_cut_without_splitting_an_emoji():
    text = _clean("a" * (qt.MAX_TEXT - 5) + "<:moddy:123456789012345678>")
    assert text.endswith("…") and "<" not in text


def test_emojis_are_pictures_to_download():
    urls = qi.emoji_urls("salut <:moddy:123456789012345678> 👍 ❤️ 🇫🇷 © 2026")
    assert urls == [
        qt.DISCORD_EMOJI_URL.format("123456789012345678"),
        qt.TWEMOJI_URL.format("1f44d"), qt.TWEMOJI_URL.format("2764"),
        qt.TWEMOJI_URL.format("1f1eb-1f1f7"),
    ]


@pytest.mark.parametrize("content", [
    "WOUF", "mot " * 150, "x" * 600, "ligne\n" * 80, "https://example.com/" + "a" * 300,
    "<:moddy:123456789012345678> sans image",
])
def test_every_length_draws_a_card(content):
    picture = Image.open(io.BytesIO(qi.render(_quote(_clean(content)))))
    assert picture.size == (qi.WIDTH, qi.HEIGHT) and picture.format == "PNG"


def test_a_script_the_font_lacks_is_refused_not_dropped():
    with pytest.raises(qi.UnsupportedText):
        qi.render(_quote("こんにちは"))


def test_a_broken_avatar_or_emoji_does_not_cost_the_quote():
    url = qt.DISCORD_EMOJI_URL.format("123456789012345678")
    qi.render(_quote("<:a:123456789012345678> ok", avatar=b"nope", emojis={url: b"nope"}))


def test_the_gif_loops_and_moves_only_the_picture_side():
    gif = Image.open(io.BytesIO(qi.animate(qi.render(_quote()), frames=3)))
    assert gif.format == "GIF" and gif.n_frames == 3 and gif.info["loop"] == 0
    first = gif.convert("RGB")
    gif.seek(1)
    second = gif.convert("RGB")
    right = (qi.PANEL, 0, qi.WIDTH, qi.HEIGHT)
    assert first.crop(right).tobytes() == second.crop(right).tobytes()
    assert first.tobytes() != second.tobytes()


def test_the_menu_takes_the_place_of_the_text_tools_one():
    from cogs.quote import Quote
    from cogs.text_tools import TextTools

    added = []
    bot = SimpleNamespace(tree=SimpleNamespace(add_command=added.append))
    Quote(bot)
    TextTools(bot)
    assert [menu.name for menu in added] == ["Quote as image"]
    assert added[0].type == discord.AppCommandType.message
    assert added[0].allowed_contexts.dm_channel and added[0].allowed_installs.user


def test_a_message_without_text_is_refused():
    from cogs.quote import Quote

    cog = Quote.__new__(Quote)
    interaction = SimpleNamespace(guild=None, user=None)
    message = SimpleNamespace(content="  ", mentions=[])
    with pytest.raises(InvalidInput) as refused:
        asyncio.run(Quote.quote(cog, interaction, message))
    assert refused.value.key == "quote_empty"


def test_the_answer_is_the_gif_alone(monkeypatch):
    from cogs import quote as cog_module

    async def not_private(*_):
        return False

    monkeypatch.setattr(cog_module, "resolve_default_incognito", not_private)
    sent = []

    async def send(*args, **kwargs):
        sent.append((args, kwargs))

    async def defer(**_):
        pass

    async def read():
        raise discord.DiscordException()

    cog = cog_module.Quote.__new__(cog_module.Quote)
    cog.bot = None
    interaction = SimpleNamespace(
        guild=None, user=SimpleNamespace(id=1), locale=discord.Locale.french,
        is_guild_integration=lambda: False,
        response=SimpleNamespace(defer=defer), followup=SimpleNamespace(send=send))
    avatar = SimpleNamespace(replace=lambda **_: SimpleNamespace(read=read))
    message = SimpleNamespace(
        content="||WOUF||", mentions=[], created_at=discord.utils.utcnow(),
        author=SimpleNamespace(display_name="Charles", name="imcharlesss", display_avatar=avatar))

    asyncio.run(cog_module.Quote.quote(cog, interaction, message))
    [(args, kwargs)] = sent
    assert not args and "view" not in kwargs
    assert kwargs["file"].filename == "SPOILER_quote.gif"
    assert Image.open(kwargs["file"].fp).n_frames == qi.GIF_FRAMES
