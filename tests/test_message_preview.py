"""devtools/preview: payload -> HTML, without network; one real picture when a
Chromium is installed."""

import io
import json
import struct

import discord
import pytest
from discord import ui

from devtools.preview.__main__ import _default_output, main
from devtools.preview.assets import Assets, parse_font_faces
from devtools.preview.context import NOW, Names, RenderContext
from devtools.preview.markdown import Markdown, format_timestamp
from devtools.preview.page import THEMES, _themed, build_html, render
from devtools.preview.payload import icons_used, to_messages
from devtools.preview.targets import load
from moddy.ui import (
    Collapsible, CollapsibleItem, ColorPicker, OverflowMenu, OverflowMenuActionItem, OverflowMenuGroup,
)
from utils.emojis import DELETE, EDIT, SETTINGS

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class StubAssets(Assets):
    """Every remote file exists; nothing touches the network."""

    def fetch(self, url):
        return PNG if "missing" not in url else None

    def font_css(self):
        return ""


@pytest.fixture
def ctx(tmp_path):
    return RenderContext(assets=StubAssets(tmp_path, offline=True), names=Names())


def html_of(value, ctx, theme="dark"):
    return build_html(_themed(to_messages(value), theme, "auto"), theme, ctx, width=760).split('id="stage"')[1]


def layout(*items):
    view = ui.LayoutView(timeout=None)
    for item in items:
        view.add_item(item)
    return view


# -- markdown -------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("**a** *b* __c__ ~~d~~", "<strong>a</strong> <em>b</em> <u>c</u> <s>d</s>"),
    ("***x***", "<strong><em>x</em></strong>"),
    ("snake_case_name", "snake_case_name"),
    ("2 * 3 * 4", "2 * 3 * 4"),
    (r"\*no\*", "*no*"),
    ("`**raw**`", '<code class="inline">**raw**</code>'),
    ("[a](https://x.y)", "<a>a</a>"),
    ("<script>", "&lt;script&gt;"),
])
def test_inline_markdown(ctx, text, expected):
    assert Markdown(ctx).inline(text) == expected


def test_block_markdown(ctx):
    out = Markdown(ctx).render("### T\n-# sub\n> q\n- a\n  - b\n```py\nx = 1\n```\nend")
    for piece in ("<h3><span>T</span></h3>", "<small><span>sub</span></small>", "<blockquote>",
                  "<ul><li><span>a</span><ul><li><span>b</span></li></ul></li></ul>", "<pre><code>",
                  "<span>end</span>"):
        assert piece in out


def test_mentions_use_the_given_names(ctx):
    ctx.names.users["1"] = "Ada"
    ctx.names.roles["2"] = ("Mods", 0xFF0000)
    out = Markdown(ctx).inline("<@1> <@&2> <#3> </config:4>")
    assert "@Ada" in out and "@Mods" in out and "rgb(255,0,0)" in out and "/config" in out
    assert "channel" in out  # unknown id: neutral name, never the raw id


def test_emojis(ctx):
    md = Markdown(ctx)
    assert 'alt="settings"' in md.inline(SETTINGS)
    assert md.inline("\U0001F600").startswith("<img")
    assert "<img" not in md.inline("é ™ 1 #")
    assert "jumbo" in md.render(SETTINGS, jumbo=True) and "jumbo" not in md.render("a " + SETTINGS, jumbo=True)


def test_missing_emoji_is_visible_and_reported(tmp_path):
    ctx = RenderContext(assets=Assets(tmp_path, offline=True))
    assert "missing" in Markdown(ctx).inline("<:nope:123456789012345678>")
    assert any("nope" in w for w in ctx.assets.warnings)


@pytest.mark.parametrize("style, locale, expected", [
    ("t", "en-US", "2:30 PM"), ("t", "fr", "14:30"), ("D", "fr", "15 janvier 2026"),
    ("F", "en-US", "Thursday, January 15, 2026 at 2:30 PM"), ("R", "en-US", "in 0 seconds"),
])
def test_timestamps(style, locale, expected):
    assert format_timestamp(int(NOW.timestamp()), style, locale, NOW) == expected


# -- components -------------------------------------------------------------------

def _everything():
    menu = OverflowMenu(OverflowMenuGroup(OverflowMenuActionItem(label="Remove", custom_id="m", emoji=DELETE)))
    row = ui.ActionRow
    return layout(ui.Container(
        ui.Section(ui.TextDisplay("### Title"), accessory=ui.Thumbnail("https://x.y/a.png")),
        ui.Separator(),
        ui.MediaGallery(discord.MediaGalleryItem("https://x.y/b.png", spoiler=True)),
        row(ui.Button(label="Go", emoji=EDIT, custom_id="b"), menu),
        row(ui.Select(options=[discord.SelectOption(label="One", value="1")], custom_id="s")),
        row(ui.UserSelect(custom_id="u")), row(ui.RoleSelect(custom_id="r")),
        row(ui.MentionableSelect(custom_id="n")), row(ui.ChannelSelect(custom_id="c")),
        Collapsible(CollapsibleItem(ui.TextDisplay("folded"), label="More", description="d")),
        accent_colour=0x5865F2), ui.File("attachment://a.txt"))


def test_every_message_component_is_drawn(ctx):
    out = html_of(_everything(), ctx)
    for piece in ("container accent", "section", "thumbnail", "separator divider", "obscured", "gallery",
                  "button secondary", "more", "select", "fold-label", "a.txt"):
        assert piece in out
    assert out.count('class="select"') == 5
    assert "unsupported" not in out
    assert ">folded<" not in out  # collapsed: its content is not on screen
    assert not [w for w in ctx.assets.warnings if "not supported" in w]


def test_expand_and_open(ctx):
    ctx.expand, ctx.open_index = True, 1
    out = html_of(_everything(), ctx)
    assert ">folded<" in out and "Remove" in out and out.count('class="popout') == 1
    ctx.open_index = 2
    assert ">One<" in html_of([_everything(), "x"], ctx)
    ctx.open_index = 99
    html_of(_everything(), ctx)
    assert any("--open 99" in w for w in ctx.assets.warnings)


def test_every_modal_component_is_drawn(ctx):
    modal = ui.Modal(title="Form", custom_id="f")
    label = lambda text, item: modal.add_item(ui.Label(text=text, component=item))  # noqa: E731
    label("Name", ui.TextInput(placeholder="ph", custom_id="1"))
    label("Colour", ColorPicker(default=0x57F287, custom_id="2"))
    label("Radio", ui.RadioGroup(custom_id="3", options=[discord.RadioGroupOption(label="R", value="1")]))
    label("Agree", ui.Checkbox(custom_id="4"))
    label("File", ui.FileUpload(custom_id="5"))
    out = html_of(modal, ctx)
    for piece in ("Form", "ph", "#57F287", "choice", "Agree", "upload", "Submit"):
        assert piece in out
    assert "unsupported" not in out


def test_unknown_component_is_reported(ctx):
    assert "unsupported" in html_of({"components": [{"type": 99}]}, ctx)
    assert any("99" in w for w in ctx.assets.warnings)


def test_embed(ctx):
    embed = discord.Embed(title="T", description="**d**", colour=0xFF0000, timestamp=NOW)
    embed.set_author(name="A").set_footer(text="F").set_image(url="attachment://i.png")
    for i in range(3):
        embed.add_field(name=f"n{i}", value="v")
    out = html_of({"content": "hi", "embed": embed, "file": discord.File(io.BytesIO(PNG), "i.png")}, ctx)
    for piece in ("#ff0000", "<strong>d</strong>", "grid-column:9/13", "1/15/2026 2:30 PM", "embed-image"):
        assert piece in out
    assert 'class="gallery' not in out  # an attachment used by the embed is not repeated


def test_light_theme_swaps_the_icons_like_the_bot(ctx):
    view = layout(ui.TextDisplay(SETTINGS))
    assert "settings_dark" in html_of(view, ctx, "light")
    assert "settings_dark" not in html_of(view, ctx, "dark")
    messages = _themed(to_messages(view), "light", "white")
    assert "settings_dark" not in json.dumps(messages[0].data)


def test_themes_define_every_variable_of_the_stylesheet():
    import re
    from devtools.preview.page import HERE
    used = set(re.findall(r"var\(--([\w-]+)", (HERE / "style.css").read_text()))
    local = {"width", "accent", "size", "chars"}
    for name, variables in THEMES.items():
        assert used - local <= set(variables), name


# -- targets, CLI -------------------------------------------------------------------

def test_targets():
    names = Names()
    view = load("utils.components_v2:create_error_message('T', 'D')", names, "en-US")
    assert to_messages(view)[0].data["components"]
    assert load("utils.emojis:guild.name + ' ' + user.display_name", names, "fr").endswith("Jules")
    with pytest.raises(SystemExit):
        load("no_expression", names, "fr")


def test_json_and_file_targets(tmp_path):
    (tmp_path / "p.json").write_text('{"content": "hi"}')
    (tmp_path / "v.py").write_text("async def msg():\n    return 'hello'\n")
    assert load(str(tmp_path / "p.json"), Names(), "fr") == {"content": "hi"}
    assert load(f"{tmp_path / 'v.py'}:msg", Names(), "fr") == "hello"


def test_nothing_to_draw_is_an_error():
    for value in ({}, [], 3):
        with pytest.raises((ValueError, TypeError)):
            to_messages(value)


def test_default_output_names():
    assert _default_output("a.b:Klass(None)") == "Klass"
    assert _default_output("x/payload.json") == "payload"


def test_font_faces_are_found_in_the_client_stylesheet():
    css = ('@font-face{font-family:gg sans;font-weight:500;src:url("/assets/a.woff2") format("woff2")}'
           "@font-face{font-family:Other;src:url(/assets/b.woff2)}")
    [face] = parse_font_faces(css)
    assert face == {"family": "gg sans", "weight": "500", "style": "normal",
                    "url": "https://discord.com/assets/a.woff2"}


def _size(path):
    return struct.unpack(">II", path.read_bytes()[16:24])


def test_real_picture(tmp_path):
    pytest.importorskip("playwright")
    try:
        paths = render(_everything(), tmp_path / "all", assets=StubAssets(tmp_path, offline=True))
    except SystemExit as error:
        pytest.skip(str(error))
    assert [p.name for p in paths] == ["all.dark.png", "all.light.png"]
    width, height = _size(paths[0])
    assert width == 1520 and height > 600


def test_the_icons_of_a_message_are_listed_once():
    view = ui.LayoutView()
    view.add_item(ui.TextDisplay(f"### {SETTINGS} Title {SETTINGS}"))
    view.add_item(ui.ActionRow(ui.Button(label="x", emoji=discord.PartialEmoji.from_str(EDIT))))
    names = [discord.PartialEmoji.from_str(e).name for e in (SETTINGS, EDIT)]
    assert icons_used(view) == names
    assert icons_used("no icon, <@123456789012345678>") == []


def test_the_cli_asks_to_check_the_icons(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("devtools.preview.__main__.render", lambda *a, **k: [tmp_path / "x.png"])
    main(["utils.emojis:SETTINGS"])
    shown = capsys.readouterr()
    assert "rule 3" in shown.err and "icons:" not in shown.out


def test_cli_rejects_a_bad_name():
    with pytest.raises(SystemExit):
        main(["utils.emojis:'x'", "--name", "nonsense"])
