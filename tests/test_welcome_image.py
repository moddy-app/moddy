"""Welcome image: the pure renderer, the ``image`` config, sending (best effort),
the /config modal flow and the i18n of every new string.

Covers core/tools/welcome_image.py, modules/welcome_channel.py (image parts),
modules/configs/welcome_config.py (both kinds of message) and
db/repositories/welcome_images.py. See docs/features/WELCOME_MESSAGES.md.
"""

import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from PIL import Image

from modules import welcome_channel as wc
from modules import welcome_dm as wdm
from modules.configs import _common
from modules.configs import welcome_config as cfg
from core.tools import welcome_image as wimg
from core.tools.media_errors import MediaError

LOCALES = ["fr", "en-US", "es-ES", "pt-BR", "de"]
ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def image_bytes(size=(300, 200), color=(10, 200, 30), mode="RGB", fmt="PNG"):
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, fmt)
    return buf.getvalue()


def decode(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


def decode_rgba(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGBA")


def close(a, b, tol=12):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def make_member(avatar=None):
    reader = AsyncMock(return_value=avatar) if avatar is not None \
        else AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=404, reason="x"), "gone"))
    asset = SimpleNamespace(read=reader)
    return SimpleNamespace(
        id=9, mention="<@9>", display_name="Alice", name="alice", joined_at=None,
        display_avatar=SimpleNamespace(replace=lambda **kw: asset),
    )


def make_guild(gid=1):
    return SimpleNamespace(id=gid, name="Test Server", member_count=42, me=SimpleNamespace())


def make_bot(row=None):
    db = SimpleNamespace(
        get_welcome_image=AsyncMock(return_value=row),
        get_welcome_image_meta=AsyncMock(return_value=row),
        put_welcome_image=AsyncMock(),
        delete_welcome_image=AsyncMock(return_value=True),
        prune_welcome_images=AsyncMock(return_value=0),
    )
    return SimpleNamespace(db=db)


def entry_with(image=None, **extra):
    base = {"id": "wm_test0001", "channel_id": 5, "message": "Welcome {user}!", "enabled": True}
    base.update(extra)
    if image is not None:
        base["image"] = image
    return wc.normalize_config({"messages": [base]})["messages"][0]


@pytest.fixture(autouse=True)
def server_locale(monkeypatch):
    from utils import guild_language
    monkeypatch.setattr(guild_language, "guild_locale", AsyncMock(return_value="en-US"))


# --------------------------------------------------------------------------- #
# core/tools/welcome_image.py — the renderer
# --------------------------------------------------------------------------- #
RED = (255, 0, 0)
#: Where the middle of the avatar is, per style.
FACES = {"glow": (212, 210), "simple": (216, 210), "centered": (600, 140), "portrait": (200, 210)}


def ink(img, box, color=(255, 255, 255), tol=12):
    return sum(1 for px in img.crop(box).getdata() if close(px, color, tol))


@pytest.mark.parametrize("style", wimg.STYLES)
class TestEveryStyle:
    def test_the_card_fills_the_banner_and_only_its_corners_are_transparent(self, style):
        # No frame around the card: in Discord a light margin shows as a white border.
        out = Image.open(io.BytesIO(wimg.render_welcome_image(name="Alice", text="Hi", style=style)))
        assert out.mode == "RGBA" and out.size == (wimg.WIDTH, wimg.HEIGHT)
        right, foot = wimg.WIDTH - 1, wimg.HEIGHT - 1
        for corner in ((0, 0), (right, 0), (0, foot), (right, foot)):
            assert out.getpixel(corner)[3] == 0, corner
        for edge in ((600, 0), (600, foot), (0, 210), (right, 210)):
            assert out.getpixel(edge)[3] == 255, edge

    def test_the_avatar_is_drawn(self, style):
        out = decode(wimg.render_welcome_image(
            name="Alice", text="Hi", style=style, avatar=image_bytes((64, 64), RED)))
        assert close(out.getpixel(FACES[style]), RED, tol=6)

    @pytest.mark.parametrize("broken", [None, b"", b"not an image", b"\x89PNG\r\n\x1a\nbroken"])
    def test_missing_or_broken_avatar_still_renders(self, style, broken):
        out = decode(wimg.render_welcome_image(name="Alice", text="Hi", avatar=broken, style=style))
        assert out.size == (wimg.WIDTH, wimg.HEIGHT)

    def test_name_and_text_are_drawn(self, style):
        def draw(**kwargs):
            return decode(wimg.render_welcome_image(style=style, **kwargs))
        right_side = (230, 0, wimg.WIDTH, wimg.HEIGHT) if style == "centered" \
            else (480, 0, wimg.WIDTH, wimg.HEIGHT)
        long_name = draw(name="Alexandra", text="")
        assert ink(long_name, right_side) > 1000
        with_text = draw(name="Alexandra", text="Welcome to the server")
        assert with_text.tobytes() != long_name.tobytes()

    def test_long_texts_stay_inside_the_card(self, style):
        out = decode(wimg.render_welcome_image(name="W" * 64, text="long words " * 11, style=style))
        # Nothing as bright as text in the right margin.
        assert ink(out, (wimg.WIDTH - 50, 20, wimg.WIDTH - 10, wimg.HEIGHT - 20), tol=60) == 0

    def test_white_text_stays_readable_on_a_white_picture(self, style):
        stored = wimg.prepare_background(image_bytes((400, 400), (255, 255, 255)))
        out = decode(wimg.render_welcome_image(name="Alice", background=stored.data, style=style))
        assert out.getpixel((wimg.WIDTH - 60, 60))[0] < 130

    def test_a_picture_fills_the_card_darkened(self, style):
        stored = wimg.prepare_background(image_bytes((400, 400), (0, 255, 0)))
        out = decode(wimg.render_welcome_image(name="Alice", background=stored.data, style=style))
        r, g, b = out.getpixel((wimg.WIDTH - 60, 60))
        assert g > r + 40 and g > b + 40 and g < 180

    def test_a_broken_stored_background_raises_media_error(self, style):
        with pytest.raises(MediaError):
            wimg.render_welcome_image(name="Alice", text="Hi", background=b"garbage", style=style)


class TestRenderer:
    def test_every_style_has_its_own_look_and_an_unknown_one_is_the_default(self):
        def draw(style):
            return wimg.render_welcome_image(name="Alice", text="Hi", style=style)
        assert set(wimg._PAINTERS) == set(wimg.STYLES)
        assert len({draw(style) for style in wimg.STYLES}) == len(wimg.STYLES)
        assert draw("nope") == draw(wimg.DEFAULT_STYLE)

    def test_simple_is_the_plain_colour_with_readable_text(self):
        for rgb, text in (((88, 101, 242), (255, 255, 255)), ((250, 240, 200), wimg._BASE)):
            out = decode(wimg.render_welcome_image(name="Alice", background=rgb, style="simple"))
            assert close(out.getpixel((1100, 60)), rgb, tol=2)
            assert ink(out, (400, 100, 1100, 320), text) > 500

    def test_the_colour_lights_the_glow_card(self):
        out = decode(wimg.render_welcome_image(name="A", background=(255, 0, 0)))
        r, g, b = out.getpixel((30, 210))
        assert r > g + 40 and r > b + 40

    def test_the_label_is_drawn_only_when_given(self):
        for style in ("glow", "portrait"):
            assert wimg.render_welcome_image(name="A", label="Welcome", style=style) \
                != wimg.render_welcome_image(name="A", style=style)

    def test_the_colour_can_come_from_the_avatar(self):
        def corner(avatar):
            return decode(wimg.render_welcome_image(
                name="A", avatar=avatar, avatar_color=True, style="simple",
                background=(0, 0, 200))).getpixel((1100, 60))
        r, g, b = corner(image_bytes((64, 64), (10, 160, 40)))
        assert g > r and g > b and g > 180            # the avatar's green, brightened
        assert close(corner(image_bytes((64, 64), (90, 90, 90))), (0, 0, 200))   # grey: spare
        assert close(corner(None), (0, 0, 200))

    def test_unknown_preset_falls_back_to_the_default(self):
        assert wimg.preset_rgb("nope") == wimg.preset_rgb(wimg.DEFAULT_PRESET)
        assert wimg.preset_rgb(None) == wimg.preset_rgb(wimg.DEFAULT_PRESET)

    def test_every_accent_is_readable_on_the_dark_card(self):
        for rgb in [*wimg.BACKGROUND_PRESETS.values(), (0, 0, 0)]:
            assert wimg._luminance(wimg.readable(rgb)) >= 150

    def test_long_text_goes_on_two_balanced_lines(self):
        from PIL import ImageDraw
        draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        font = wimg._load_font(40, wimg.TEXT_FONT_PATH)
        one, two = wimg._two_lines(draw, "one two three four", font, 10_000)
        assert (one, two) == ("one two", "three four")
        assert wimg._two_lines(draw, "word", font, 10_000) is None
        assert wimg._two_lines(draw, "one two", font, 5) is None

    def test_both_fonts_are_shipped(self):
        assert wimg.FONT_PATH.is_file() and wimg.TEXT_FONT_PATH.is_file()


class TestWritableName:
    def test_fancy_letters_become_plain_and_emojis_go(self):
        assert wimg.writable_name("\U0001d4d0lice 😀") == "Alice"

    def test_the_username_replaces_a_name_the_font_cannot_write(self):
        assert wimg.writable_name("日本 A", "nihon") == "nihon"

    def test_there_is_always_something(self):
        assert wimg.writable_name("😀", None) == "…"


class TestCleanText:
    def test_custom_emoji_markup_and_control_characters_are_removed(self):
        assert wimg.clean_text("Hi <:wave:123456789012345678> there\n\tfriend\x00") == "Hi there friend"

    def test_characters_the_font_cannot_draw_are_dropped(self):
        assert wimg.clean_text("Alice 😀 日本") == "Alice"
        assert wimg.clean_text("Élodie Ünal Ωmega Привет") == "Élodie Ünal Ωmega Привет"

    def test_empty_and_none(self):
        assert wimg.clean_text(None) == ""
        assert wimg.clean_text("   ") == ""

    def test_limit(self):
        assert len(wimg.clean_text("a" * 500, limit=10)) == 10

    def test_an_emoji_only_name_still_renders(self):
        out = decode(wimg.render_welcome_image(name="😀😀", text="Hi"))
        assert out.size == (wimg.WIDTH, wimg.HEIGHT)


class TestPrepareBackground:
    def test_output_is_a_small_jpeg_of_the_banner_size(self):
        stored = wimg.prepare_background(image_bytes((3000, 1000), (200, 50, 50)))
        picture = Image.open(io.BytesIO(stored.data))
        assert picture.format == "JPEG"
        assert picture.size == (wimg.WIDTH, wimg.HEIGHT)
        assert (stored.width, stored.height) == (wimg.WIDTH, wimg.HEIGHT)
        assert len(stored.data) < 200_000

    def test_sha256_is_the_digest_of_the_stored_bytes(self):
        import hashlib
        stored = wimg.prepare_background(image_bytes())
        assert stored.sha256 == hashlib.sha256(stored.data).hexdigest()

    def test_same_picture_same_id(self):
        raw = image_bytes((120, 80), (1, 2, 3))
        assert wimg.prepare_background(raw).sha256 == wimg.prepare_background(raw).sha256

    def test_transparency_is_flattened_not_turned_black(self):
        stored = wimg.prepare_background(image_bytes((50, 50), (255, 255, 255, 0), mode="RGBA"))
        pixel = Image.open(io.BytesIO(stored.data)).convert("RGB").getpixel((10, 10))
        assert close(pixel, wimg._BASE, tol=6)

    def test_metadata_does_not_survive(self):
        src = Image.new("RGB", (60, 60), (9, 9, 9))
        exif = Image.Exif()
        exif[0x010E] = "secret description"
        buf = io.BytesIO()
        src.save(buf, "JPEG", exif=exif)
        stored = wimg.prepare_background(buf.getvalue())
        assert b"secret description" not in stored.data

    def test_animated_gif_keeps_its_first_frame_only(self):
        frames = [Image.new("RGB", (40, 40), c) for c in ((255, 0, 0), (0, 0, 255))]
        buf = io.BytesIO()
        frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=50)
        stored = wimg.prepare_background(buf.getvalue())
        first = Image.open(io.BytesIO(stored.data)).convert("RGB").getpixel((10, 10))
        assert first[0] > 200 and first[2] < 60   # red: the first frame, not the blue one

    @pytest.mark.parametrize("raw", [b"", b"hello", b"\xff\xd8\xff garbage", b"%PDF-1.4 nope"])
    def test_garbage_is_unreadable(self, raw):
        with pytest.raises(MediaError) as err:
            wimg.prepare_background(raw)
        assert err.value.code == "unreadable"

    def test_decompression_bomb_is_refused_before_decoding(self):
        buf = io.BytesIO()
        Image.new("1", (9000, 9000)).save(buf, "PNG")
        with pytest.raises(MediaError) as err:
            wimg.prepare_background(buf.getvalue())
        assert err.value.code == "too_many_pixels"


# --------------------------------------------------------------------------- #
# Config shape
# --------------------------------------------------------------------------- #
class TestImageConfig:
    def test_an_entry_without_image_is_the_disabled_default(self):
        entry = entry_with()
        assert entry["image"] == wc.default_image_config()
        assert not wc.entry_image_enabled(entry)

    def test_existing_config_keeps_every_field(self):
        raw = {"messages": [{"id": "wm_1", "channel_id": 7, "message": "hi",
                             "accent_color": 123, "enabled": False}]}
        entry = wc.normalize_config(raw)["messages"][0]
        assert (entry["id"], entry["channel_id"], entry["message"],
                entry["accent_color"], entry["enabled"]) == ("wm_1", 7, "hi", 123, False)

    def test_v1_migration_still_works(self):
        entry = wc.normalize_config({"channel_id": 9, "message_template": "yo"})["messages"][0]
        assert entry["channel_id"] == 9 and entry["image"]["enabled"] is False

    def test_valid_image_survives_normalization(self):
        image = {"enabled": True, "style": "portrait", "background_type": "color",
                 "background_preset": "red",
                 "background_color": 0x123456, "background_image": "ab" * 32, "text": " Hello "}
        assert wc.normalize_image(image) == dict(image, text="Hello")

    @pytest.mark.parametrize("raw", [None, "x", 3, [], {"enabled": "yes", "background_type": "zzz",
                                                         "background_preset": "nope",
                                                         "background_color": "red",
                                                         "background_image": 5, "text": 7}])
    def test_malformed_image_is_coerced_not_raised(self, raw):
        image = wc.normalize_image(raw)
        assert image["background_type"] in wimg.BACKGROUND_TYPES
        assert image["style"] == wimg.DEFAULT_STYLE
        assert image["background_preset"] in wimg.BACKGROUND_PRESETS
        assert image["background_color"] is None and image["background_image"] is None
        assert image["text"] == ""

    def test_booleans_are_not_colours(self):
        assert wc.normalize_image({"background_color": True})["background_color"] is None

    def test_channel_needs_attach_files_only_with_an_image(self):
        plain = {"messages": [entry_with()]}
        with_image = {"messages": [entry_with({"enabled": True})]}
        assert wc.WelcomeChannelModule.channel_requirements(plain)[5] == ["view_channel", "send_messages"]
        assert "attach_files" in wc.WelcomeChannelModule.channel_requirements(with_image)[5]


class TestValidation:
    def module(self, row=None, channel_ok=True):
        channel = MagicMock(spec=discord.TextChannel)
        guild = MagicMock()
        guild.id = 1
        guild.get_channel.return_value = channel
        guild.me = None   # no permission computation: this suite is about the image
        bot = make_bot(row)
        bot.get_guild = lambda gid: guild
        return wc.WelcomeChannelModule(bot, 1)

    async def validate(self, module, image):
        return await module.validate_config({"messages": [entry_with(image)]})

    async def test_disabled_image_is_always_valid(self):
        ok, _ = await self.validate(self.module(), {"enabled": False, "background_type": "image"})
        assert ok

    async def test_preset_background_is_valid(self):
        ok, error = await self.validate(self.module(), {"enabled": True, "background_preset": "red"})
        assert ok, error

    @pytest.mark.parametrize("color", [None, -1, 0x1000000])
    async def test_custom_colour_must_be_a_24_bit_int(self, color):
        ok, error = await self.validate(self.module(), {
            "enabled": True, "background_type": "color", "background_color": color})
        assert not ok and error

    async def test_avatar_colour_needs_no_colour_but_refuses_a_wrong_one(self):
        image = {"enabled": True, "background_type": "avatar"}
        assert (await self.validate(self.module(), image))[0]
        assert not (await self.validate(self.module(), dict(image, background_color=-1)))[0]

    async def test_text_length_is_capped(self):
        ok, error = await self.validate(self.module(), {
            "enabled": True, "text": "x" * (wc.MAX_IMAGE_TEXT_LENGTH + 1)})
        assert not ok and str(wc.MAX_IMAGE_TEXT_LENGTH) in error
        ok, _ = await self.validate(self.module(), {
            "enabled": True, "text": "x" * wc.MAX_IMAGE_TEXT_LENGTH})
        assert ok

    async def test_picture_background_needs_a_matching_stored_row(self):
        digest = "ab" * 32
        image = {"enabled": True, "background_type": "image", "background_image": digest}
        good = self.module(row={"sha256": digest})
        assert (await self.validate(good, image))[0]
        stale = self.module(row={"sha256": "cd" * 32})
        assert not (await self.validate(stale, image))[0]
        missing = self.module(row=None)
        assert not (await self.validate(missing, image))[0]
        no_digest = self.module(row={"sha256": digest})
        assert not (await self.validate(no_digest, dict(image, background_image=None)))[0]

    async def test_a_database_error_refuses_the_save_instead_of_raising(self):
        module = self.module()
        module.bot.db.get_welcome_image_meta = AsyncMock(side_effect=RuntimeError("db down"))
        ok, error = await self.validate(module, {
            "enabled": True, "background_type": "image", "background_image": "ab" * 32})
        assert not ok and error


# --------------------------------------------------------------------------- #
# The message: gallery inside the container, attachment, best effort
# --------------------------------------------------------------------------- #
def gallery_urls(view):
    urls = []
    for container in view.children:
        for child in getattr(container, "children", []):
            if isinstance(child, discord.ui.MediaGallery):
                urls.extend(item.media.url for item in child.items)
    return urls


class TestMessage:
    def test_no_image_no_gallery(self):
        view, _ = wc.build_welcome_view(entry_with(), make_member(), make_guild())
        assert gallery_urls(view) == []

    def test_gallery_points_at_the_attachment_inside_the_container(self):
        view, allowed = wc.build_welcome_view(
            entry_with(), make_member(), make_guild(), image_filename="welcome.png",
            image_description="Alice — Welcome")
        assert gallery_urls(view) == ["attachment://welcome.png"]
        assert len(view.children) == 1                      # still one container, no embed
        assert allowed.everyone is False and allowed.roles is False

    def test_image_text_placeholders(self):
        text = wc.format_image_text("{user}/{display_name}/{username}/{server}/{member_count}/{x}",
                                    make_member(), make_guild())
        assert text == "Alice/Alice/alice/Test Server/42/{x}"

    async def test_render_returns_a_png_attachment_and_alt_text(self):
        avatar = image_bytes((64, 64), (0, 0, 255))
        entry = entry_with({"enabled": True, "text": "Hello {server}"})
        file, description = await wc.render_entry_image(
            make_bot(), entry, make_member(avatar), make_guild())
        assert file.filename == wc.IMAGE_FILENAME
        png = Image.open(io.BytesIO(file.fp.read()))
        assert png.format == "PNG" and png.size == (wimg.WIDTH, wimg.HEIGHT)
        assert "Alice" in description and "Test Server" in description

    async def test_default_text_comes_from_the_server_language(self, monkeypatch):
        seen = {}
        real = wimg.render_welcome_image

        def spy(**kwargs):
            seen.update(kwargs)
            return real(**kwargs)
        monkeypatch.setattr(wc.wimg, "render_welcome_image", spy)
        await wc.render_entry_image(make_bot(), entry_with({"enabled": True}),
                                    make_member(), make_guild())
        assert seen["text"] == "Welcome to Test Server"
        assert seen["label"] == "Welcome"   # the badge follows the server language too
        assert seen["style"] == wimg.DEFAULT_STYLE and seen["avatar_color"] is False

        await wc.render_entry_image(
            make_bot(), entry_with({"enabled": True, "style": "simple", "background_type": "avatar",
                                    "background_color": 0x112233}), make_member(), make_guild())
        assert (seen["style"], seen["avatar_color"], seen["background"]) == (
            "simple", True, (0x11, 0x22, 0x33))

    async def test_disabled_image_renders_nothing(self):
        assert await wc.render_entry_image(
            make_bot(), entry_with({"enabled": False}), make_member(), make_guild()) is None

    async def test_broken_avatar_download_does_not_stop_the_image(self):
        out = await wc.render_entry_image(
            make_bot(), entry_with({"enabled": True}), make_member(None), make_guild())
        assert out is not None

    async def test_uploaded_background_is_loaded_through_its_digest(self):
        stored = wimg.prepare_background(image_bytes((500, 300), (0, 0, 255)))
        bot = make_bot({"sha256": stored.sha256, "data": stored.data})
        entry = entry_with({"enabled": True, "background_type": "image",
                            "background_image": stored.sha256})
        out = await wc.render_entry_image(bot, entry, make_member(), make_guild())
        assert out is not None
        bot.db.get_welcome_image.assert_awaited_once_with(1, "wm_test0001")

    @pytest.mark.parametrize("row", [None, {"sha256": "other", "data": b"x"}])
    async def test_missing_or_stale_background_means_no_image(self, row, caplog):
        entry = entry_with({"enabled": True, "background_type": "image",
                            "background_image": "ab" * 32})
        out = await wc.render_entry_image(make_bot(row), entry, make_member(), make_guild())
        assert out is None
        assert any("Welcome image skipped" in r.message for r in caplog.records)

    async def test_a_corrupt_stored_background_means_no_image(self):
        digest = "ab" * 32
        bot = make_bot({"sha256": digest, "data": b"corrupt"})
        entry = entry_with({"enabled": True, "background_type": "image",
                            "background_image": digest})
        assert await wc.render_entry_image(bot, entry, make_member(), make_guild()) is None

    async def test_a_render_timeout_means_no_image(self, monkeypatch):
        monkeypatch.setattr(wc, "IMAGE_RENDER_TIMEOUT", 0.05)

        def slow(**kwargs):
            import time
            time.sleep(0.5)
            return b""
        monkeypatch.setattr(wc.wimg, "render_welcome_image", slow)
        out = await wc.render_entry_image(make_bot(), entry_with({"enabled": True}),
                                          make_member(), make_guild())
        assert out is None


def channel_stub(send=None):
    return SimpleNamespace(id=5, send=send or AsyncMock())


class TestPosting:
    async def test_message_with_image_is_sent_with_the_attachment(self, monkeypatch):
        monkeypatch.setattr(wc, "can_act_in", lambda *a, **k: True)
        channel = channel_stub()
        await wc.post_entry(make_bot(), channel, entry_with({"enabled": True}),
                            make_member(), make_guild())
        kwargs = channel.send.await_args.kwargs
        assert kwargs["file"].filename == wc.IMAGE_FILENAME
        assert gallery_urls(kwargs["view"]) == ["attachment://welcome.png"]

    async def test_message_without_image_has_no_file_argument(self):
        channel = channel_stub()
        await wc.post_entry(make_bot(), channel, entry_with(), make_member(), make_guild())
        assert "file" not in channel.send.await_args.kwargs

    async def test_missing_attach_files_sends_the_text_without_rendering(self, monkeypatch):
        monkeypatch.setattr(wc, "can_act_in", lambda *a, **k: False)
        rendered = AsyncMock()
        monkeypatch.setattr(wc, "render_entry_image", rendered)
        channel = channel_stub()
        await wc.post_entry(make_bot(), channel, entry_with({"enabled": True}),
                            make_member(), make_guild())
        rendered.assert_not_awaited()
        assert "file" not in channel.send.await_args.kwargs
        assert gallery_urls(channel.send.await_args.kwargs["view"]) == []

    async def test_a_failed_render_still_sends_the_message(self, monkeypatch):
        monkeypatch.setattr(wc, "can_act_in", lambda *a, **k: True)
        monkeypatch.setattr(wc.wimg, "render_welcome_image",
                            MagicMock(side_effect=RuntimeError("pillow exploded")))
        channel = channel_stub()
        await wc.post_entry(make_bot(), channel, entry_with({"enabled": True}),
                            make_member(), make_guild())
        channel.send.assert_awaited_once()
        assert "file" not in channel.send.await_args.kwargs

    async def test_discord_refusing_the_attachment_retries_without_it(self, monkeypatch):
        monkeypatch.setattr(wc, "can_act_in", lambda *a, **k: True)
        too_big = discord.HTTPException(SimpleNamespace(status=413, reason="x"), "too large")
        channel = channel_stub(AsyncMock(side_effect=[too_big, None]))
        await wc.post_entry(make_bot(), channel, entry_with({"enabled": True}),
                            make_member(), make_guild())
        assert channel.send.await_count == 2
        retry = channel.send.await_args_list[1].kwargs
        assert "file" not in retry and gallery_urls(retry["view"]) == []

    async def test_forbidden_and_not_found_still_reach_the_caller(self, monkeypatch):
        monkeypatch.setattr(wc, "can_act_in", lambda *a, **k: True)
        for exc in (discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no"),
                    discord.NotFound(SimpleNamespace(status=404, reason="x"), "gone")):
            channel = channel_stub(AsyncMock(side_effect=exc))
            with pytest.raises(type(exc)):
                await wc.post_entry(make_bot(), channel, entry_with({"enabled": True}),
                                    make_member(), make_guild())
            assert channel.send.await_count == 1

    async def test_the_decorator_is_applied_to_the_retried_view_too(self, monkeypatch):
        monkeypatch.setattr(wc, "can_act_in", lambda *a, **k: True)
        too_big = discord.HTTPException(SimpleNamespace(status=413, reason="x"), "too large")
        channel = channel_stub(AsyncMock(side_effect=[too_big, None]))
        marked = []
        await wc.post_entry(make_bot(), channel, entry_with({"enabled": True}),
                            make_member(), make_guild(), decorate=marked.append)
        assert len(marked) == 2 and marked[0] is not marked[1]


# --------------------------------------------------------------------------- #
# /config: modal + save flow
# --------------------------------------------------------------------------- #
def config_bot(entry=None, save_result=(True, None), row=None, dms=()):
    """A bot whose module manager keeps what it is given."""
    bot = make_bot(row)
    stored = {"welcome_channel": {"messages": [dict(entry)] if entry else []},
              "welcome_dm": {"messages": list(dms)}}

    async def save(guild_id, module_id, config, actor_id=None):
        if save_result[0]:
            stored[module_id] = config
        return save_result
    bot.get_guild = lambda gid: None
    bot.module_manager = SimpleNamespace(
        registered_modules={"welcome_channel": wc.WelcomeChannelModule,
                            "welcome_dm": wdm.WelcomeDmModule},
        get_module_config=AsyncMock(side_effect=lambda gid, mid: stored[mid]),
        save_module_config=AsyncMock(side_effect=save))
    return bot


def saved_messages(bot):
    return bot.module_manager.save_module_config.await_args.args[2]["messages"]


@pytest.fixture
def ui_stubs(monkeypatch):
    monkeypatch.setattr(cfg, "check_guild_perms", AsyncMock(return_value=True))
    monkeypatch.setattr(cfg, "ack", AsyncMock())
    say, show = AsyncMock(), AsyncMock()
    monkeypatch.setattr(cfg, "say", say)
    monkeypatch.setattr(cfg, "_show", show)
    monkeypatch.setattr(cfg.i18n, "get_user_locale", lambda interaction: "en-US")
    return SimpleNamespace(say=say, show=show)


def interaction_for(bot, **extra):
    return SimpleNamespace(client=bot, guild_id=1, user=SimpleNamespace(id=77), guild=None,
                           followup=SimpleNamespace(send=AsyncMock()),
                           response=SimpleNamespace(send_modal=AsyncMock()), **extra)


def attachment(raw, content_type="image/png", size=None):
    return SimpleNamespace(size=len(raw) if size is None else size, content_type=content_type,
                           read=AsyncMock(return_value=raw))


async def submit(bot, **fields):
    args = dict(mode="color", color=None, text="", files=[])
    args.update(fields)
    await cfg._save_image(interaction_for(bot), "wm_test0001", **args)


def ids_of(view):
    return [i for i in (getattr(getattr(c, "item", c), "custom_id", None)
                        for c in view.walk_children()) if i]


def texts_of(view):
    return "\n".join(c.content for c in view.walk_children()
                     if isinstance(c, discord.ui.TextDisplay))


def selected(options):
    return [o.value for o in options if o.default]


def dm_with(**extra):
    return wdm.normalize_config({"messages": [dict(
        {"id": "wdm_1", "message": "Hi {user}"}, **extra)]})["messages"][0]


class TestPanel:
    def test_the_home_lists_both_kinds_and_fits_when_full(self):
        channel = [entry_with({"enabled": True}, id=f"wm_{i}") for i in range(5)]
        dms = [dm_with(id="wdm_0")]
        listed = []
        for page in range(2):
            view = cfg.WelcomeConfigView("fr", {"channel": channel, "dm": dms},
                                         {"channel": "active", "dm": "paused"}, page)
            ids = ids_of(view)
            assert len(list(view.walk_children())) <= 40
            assert len(ids) == len(set(ids)) and all(i.startswith("moddy:") for i in ids)
            add = [c.item for c in view.walk_children() if isinstance(c, cfg.WelcomeButton)
                   and c.action == "add"]
            assert add and all(b.disabled for b in add)
            listed += [i.rsplit(":", 1)[1] for i in ids if ":list:edit:" in i]
        assert listed == [m["id"] for m in channel + dms]

    def test_the_first_page_says_where_the_other_kind_is(self):
        view = cfg.WelcomeConfigView("en-US", {
            "channel": [entry_with(id=f"wm_{i}") for i in range(4)], "dm": [dm_with()]})
        texts = " ".join(c.content for c in view.walk_children()
                         if isinstance(c, discord.ui.TextDisplay))
        assert "On page 2." in texts and "moddy:welcome:add:dm:-" in ids_of(view)

    def test_a_short_list_has_no_pages_and_a_menu_per_message(self):
        ids = ids_of(cfg.WelcomeConfigView("en-US", {
            "channel": [entry_with(id="wm_a")], "dm": [dm_with(id="wdm_a", enabled=False)]}))
        assert not any(":page" in i for i in ids)
        for expected in ("edit:channel:wm_a", "test:channel:wm_a", "pause:channel:wm_a",
                         "remove:channel:wm_a", "resume:dm:wdm_a"):
            assert f"moddy:welcome:list:{expected}" in ids

    def test_an_empty_home_offers_both_and_no_manage_menu(self):
        ids = ids_of(cfg.WelcomeConfigView("en-US"))
        assert "moddy:welcome:add:channel:-" in ids and "moddy:welcome:add:dm:-" in ids
        assert not any(":manage" in i for i in ids)

    def test_the_entry_screen_has_a_style_menu_showing_the_choice(self):
        def menu(image):
            view = cfg.WelcomeEntryView("channel", entry_with(image))
            [select] = [c for c in view.walk_children() if isinstance(c, cfg.WelcomeStyleSelect)]
            return view, selected(select.item.options)
        view, value = menu({"enabled": True, "style": "portrait"})
        assert value == ["portrait"] and "moddy:welcome:image:channel:wm_test0001" in ids_of(view)
        view, value = menu(None)
        assert value == ["off"]
        assert "moddy:welcome:image:channel:wm_test0001" not in ids_of(view)

    def test_a_private_message_has_no_channel_and_no_image(self):
        ids = ids_of(cfg.WelcomeEntryView("dm", dm_with()))
        assert not any(":image:" in i or ":style:" in i
                       or i.startswith("moddy:welcome:channel:") for i in ids)

    def test_every_component_is_rebuilt_from_its_custom_id(self):
        import re
        classes = (cfg.WelcomeButton, cfg.WelcomeMenuAction, cfg.WelcomeChannelSelect,
                   cfg.WelcomeStyleSelect)
        views = (cfg.WelcomeEntryView("channel", entry_with({"enabled": True})),
                 cfg.WelcomeEntryView("dm", dm_with(enabled=False)), cfg.WelcomeConfigView(),
                 cfg.WelcomeRemoveView("dm", dm_with()),
                 cfg.WelcomeConfigView("fr", {"channel": [entry_with(id=f"wm_{i}")
                                                          for i in range(5)]}))
        for custom_id in (i for v in views for i in ids_of(v) if i.startswith("moddy:welcome:") and i != "moddy:welcome:pages"):
            hits = [c for c in classes
                    if re.fullmatch(c.__discord_ui_compiled_template__, custom_id)]
            assert len(hits) == 1, (custom_id, hits)

    def test_state_line_describes_each_setting(self):
        state = lambda image: cfg._image_state(image, "en-US")
        assert "`#5865F2`" in state({"enabled": True})   # a preset is shown as its colour
        assert "`#123456`" in state({"enabled": True, "background_type": "color",
                                     "background_color": 0x123456})
        assert "avatar color" in state({"enabled": True, "background_type": "avatar"})
        assert "custom picture" in state({"enabled": True, "background_type": "image"})
        assert "`Hi there`" in state({"enabled": True, "text": "Hi there"})
        assert "default" in state({"enabled": True})
        assert state({"enabled": True, "text": "a`b"}).count("`") == 4

    @pytest.mark.parametrize("locale", LOCALES)
    def test_modals_fit_discord_limits(self, locale):
        for modal in (cfg.WelcomeImageModal(locale, "wm_1", None, default_text="x"),
                      cfg.WelcomeMessageModal(locale, "channel"),
                      cfg.WelcomeMessageModal(locale, "dm"),
                      cfg.WelcomeMessageModal(locale, "channel", entry_with())):
            assert len(modal.title) <= 45 and len(modal.children) <= 5
            for label in modal.children:
                if isinstance(label, discord.ui.Label):
                    assert len(label.text) <= 45, label.text
                    assert len(label.description or "") <= 100, label.description

    def test_creating_a_message_offers_the_image_and_prefills_the_text(self):
        modal = cfg.WelcomeMessageModal("en-US", "channel", default_message="Hello!", channel_id=5)
        assert modal.message_input.default == "Hello!"
        assert [o.value for o in modal.image_input.options] == [*wimg.STYLES, "off"]
        assert selected(modal.image_input.options) == [wimg.DEFAULT_STYLE]
        assert cfg.WelcomeMessageModal("en-US", "channel").message_input.default \
            == wc.get_default_message("en-US")
        assert cfg.WelcomeMessageModal("en-US", "dm").image_input is None
        assert cfg.WelcomeMessageModal("en-US", "channel", entry_with()).image_input is None

    def test_the_image_modal_shows_what_is_stored(self):
        def modal(image):
            return cfg.WelcomeImageModal("en-US", "wm_1", image, default_text="Welcome to {server}")
        stored = modal({"enabled": True, "background_type": "color",
                        "background_color": 0xABCDEF, "text": "Yo"})
        assert selected(stored.mode_input.options) == ["color"]
        assert stored.color_input.default == 0xABCDEF and stored.text_input.default == "Yo"
        preset = modal({"enabled": True, "background_preset": "red"})
        assert selected(preset.mode_input.options) == ["color"]
        assert preset.color_input.default == 0xC0392B
        assert preset.text_input.default == "Welcome to {server}"
        assert selected(modal({"enabled": True, "background_type": "avatar"}).mode_input.options) \
            == ["avatar"]


class TestCreation:
    async def create(self, bot, **kwargs):
        interaction = interaction_for(bot)
        await cfg._create_entry(interaction, kwargs.pop("kind", "channel"), "Hello", 0x112233,
                                **kwargs)
        return interaction

    async def test_the_chosen_style_is_saved_with_the_message_colour(self, ui_stubs):
        bot = config_bot()
        interaction = await self.create(bot, channel_id=5, style="centered")
        [entry] = saved_messages(bot)
        assert entry["channel_id"] == 5 and entry["created_by"] == 77
        assert (entry["image"]["enabled"], entry["image"]["style"],
                entry["image"]["background_color"]) == (True, "centered", 0x112233)
        assert isinstance(ui_stubs.show.await_args.args[1], cfg.WelcomeEntryView)
        interaction.followup.send.assert_awaited_once()   # confirmation + "Send a test"

    async def test_without_image(self, ui_stubs):
        bot = config_bot()
        await self.create(bot, channel_id=5, style="off")
        assert saved_messages(bot)[0]["image"]["enabled"] is False

    async def test_a_private_message_goes_to_its_own_module(self, ui_stubs):
        bot = config_bot()
        await self.create(bot, kind="dm")
        assert bot.module_manager.save_module_config.await_args.args[1] == "welcome_dm"
        assert "image" not in saved_messages(bot)[0]

    async def test_a_refused_creation_gives_the_text_back(self, ui_stubs):
        await self.create(config_bot(save_result=(False, "no permission")), channel_id=5)
        said = ui_stubs.say.await_args.args[1]
        assert "no permission" in said and "Hello" in said


class TestStyleMenu:
    async def pick(self, bot, value):
        interaction = interaction_for(bot, data={"values": [value]})
        await cfg.WelcomeStyleSelect("wm_test0001").callback(interaction)

    async def test_picking_a_style_turns_the_image_on(self, ui_stubs):
        bot = config_bot(entry_with())
        await self.pick(bot, "simple")
        image = saved_messages(bot)[0]["image"]
        assert image["enabled"] is True and image["style"] == "simple"

    async def test_no_image_keeps_every_setting_for_later(self, ui_stubs):
        image = wc.normalize_image({"enabled": True, "style": "portrait", "text": "Hi",
                                    "background_type": "color", "background_color": 0x112233})
        bot = config_bot(entry_with(image))
        await self.pick(bot, "off")
        assert saved_messages(bot)[0]["image"] == dict(image, enabled=False)

    async def test_a_removed_message_leads_back_to_the_home(self, ui_stubs):
        bot = config_bot()
        await self.pick(bot, "simple")
        bot.module_manager.save_module_config.assert_not_awaited()
        assert isinstance(ui_stubs.show.await_args.args[1], cfg.WelcomeConfigView)

    async def test_a_refusal_is_said(self, ui_stubs):
        await self.pick(config_bot(entry_with(), save_result=(False, "Attach Files")), "simple")
        assert "Attach Files" in ui_stubs.say.await_args.args[1]


class TestSinglePrivateMessage:
    """One private message per server; older configs may store up to three."""

    STORED = {"version": 2, "messages": [
        {"id": "wdm_a", "message": "A", "enabled": False}, {"id": "wdm_b", "message": "B"},
        {"id": "wdm_c", "message": "C"}]}

    async def test_only_the_first_enabled_one_is_sent(self):
        module = wdm.WelcomeDmModule(make_bot(), 1)
        assert await module.load_config(self.STORED) and module.enabled
        assert [m["id"] for m in module.messages] == ["wdm_b"]

    def test_the_panel_lists_the_one_that_is_sent(self):
        assert [m["id"] for m in cfg._messages_of("dm", self.STORED)] == ["wdm_b"]
        paused = {"messages": [{"id": "wdm_a", "message": "A", "enabled": False}]}
        assert [m["id"] for m in cfg._messages_of("dm", paused)] == ["wdm_a"]
        assert cfg._messages_of("dm", None) == []

    async def test_saving_a_second_one_is_refused(self, monkeypatch):
        module = wdm.WelcomeDmModule(make_bot(), 1)
        monkeypatch.setattr(module, "_locale", AsyncMock(return_value="en-US"))
        ok, error = await module.validate_config(self.STORED)
        assert not ok and "only have one" in error


class TestListMenu:
    """The "…" of each message in the home."""

    async def click(self, bot, action, *, listed=True):
        await cfg.WelcomeMenuAction(action, "channel", "wm_test0001", listed=listed).callback(
            interaction_for(bot))

    def shown(self, ui_stubs):
        return ui_stubs.show.await_args.args[1]

    async def test_edit_opens_the_message(self, ui_stubs):
        await self.click(config_bot(entry_with()), "edit")
        assert isinstance(self.shown(ui_stubs), cfg.WelcomeEntryView)

    @pytest.mark.parametrize("listed, view", [(True, cfg.WelcomeConfigView),
                                              (False, cfg.WelcomeEntryView)])
    async def test_pausing_stays_on_the_same_screen(self, ui_stubs, listed, view):
        bot = config_bot(entry_with())
        await self.click(bot, "pause", listed=listed)
        assert saved_messages(bot)[0]["enabled"] is False
        assert isinstance(self.shown(ui_stubs), view)

    async def test_the_test_goes_through_the_shared_button(self, ui_stubs, monkeypatch):
        sent = AsyncMock()
        monkeypatch.setattr(cfg.TestSendButton, "callback", sent)
        await self.click(config_bot(entry_with()), "test")
        sent.assert_awaited_once()

    async def test_deleting_asks_first(self, ui_stubs):
        bot = config_bot(entry_with())
        await self.click(bot, "remove")
        bot.module_manager.save_module_config.assert_not_awaited()
        assert isinstance(self.shown(ui_stubs), cfg.WelcomeRemoveView)
        await cfg.WelcomeButton("delete", "channel", "wm_test0001").callback(interaction_for(bot))
        assert saved_messages(bot) == []
        assert isinstance(self.shown(ui_stubs), cfg.WelcomeConfigView)

    async def test_a_refused_deletion_is_said(self, ui_stubs):
        bot = config_bot(entry_with(), save_result=(False, "nope"))
        await cfg.WelcomeButton("delete", "channel", "wm_test0001").callback(interaction_for(bot))
        assert "nope" in ui_stubs.say.await_args.args[1]

    async def test_nothing_happens_without_the_permission(self, ui_stubs, monkeypatch):
        monkeypatch.setattr(cfg, "check_guild_perms", AsyncMock(return_value=False))
        bot = config_bot(entry_with())
        for action in ("edit", "pause", "remove"):
            await self.click(bot, action)
        await cfg.WelcomeButton("delete", "channel", "wm_test0001").callback(interaction_for(bot))
        bot.module_manager.save_module_config.assert_not_awaited()
        ui_stubs.show.assert_not_awaited()


class TestFamily:
    """One /config entry for the two modules, which keep their own config."""

    def test_the_private_messages_open_from_the_channel_entry(self):
        assert _common.config_home("welcome_dm") == "welcome_channel"
        assert _common.config_family(config_bot(), "welcome_dm") == ["welcome_channel", "welcome_dm"]
        assert _common.config_family(config_bot(), "starboard") == ["starboard"]

    def test_the_entry_is_active_as_soon_as_one_side_is(self):
        assert _common.merged_state(["paused", "active"]) == "active"
        assert _common.merged_state(["paused", None]) == "paused"
        assert _common.merged_state([None, None]) is None

    async def test_deleting_the_config_drops_the_stored_pictures(self):
        bot = make_bot()
        await wc.WelcomeChannelModule.before_config_delete(bot, 1)
        bot.db.prune_welcome_images.assert_awaited_once_with(1, [])
        bot.db.prune_welcome_images = AsyncMock(side_effect=RuntimeError("db"))
        await wc.WelcomeChannelModule.before_config_delete(bot, 1)   # never blocks


class TestSaveFlow:
    async def test_colour_and_text_are_saved_and_the_style_is_kept(self, ui_stubs):
        bot = config_bot(entry_with({"enabled": True, "style": "simple"}))
        await submit(bot, color=0xFF8800, text="Yo")
        image = saved_messages(bot)[0]["image"]
        assert (image["enabled"], image["style"], image["background_type"],
                image["background_color"], image["text"]) == (True, "simple", "color", 0xFF8800, "Yo")
        bot.db.put_welcome_image.assert_not_awaited()

    async def test_avatar_mode_keeps_the_colour_as_a_spare(self, ui_stubs):
        bot = config_bot(entry_with({"enabled": True}))
        await submit(bot, mode="avatar", color=0x010203)
        image = saved_messages(bot)[0]["image"]
        assert (image["background_type"], image["background_color"]) == ("avatar", 0x010203)

    async def test_the_untouched_default_text_is_stored_as_default(self, ui_stubs, monkeypatch):
        save = AsyncMock()
        monkeypatch.setattr(cfg, "_save_image", save)
        for typed, stored in (("Welcome to {server}", ""), ("Mine", "Mine")):
            modal = cfg.WelcomeImageModal("en-US", "wm_1", None, default_text="Welcome to {server}")
            monkeypatch.setattr(type(modal.text_input), "value", typed, raising=False)
            await modal.on_submit(interaction_for(make_bot()))
            assert save.await_args.kwargs["text"] == stored

    @pytest.mark.parametrize("mode", ["image", "color", "avatar"])
    async def test_upload_is_stored_before_the_config_references_it(self, ui_stubs, mode):
        # Whatever is ticked: sending a picture means wanting it.
        bot = config_bot(entry_with({"enabled": True}))
        order, save = [], bot.module_manager.save_module_config.side_effect
        bot.db.put_welcome_image = AsyncMock(side_effect=lambda *a, **k: order.append("put"))

        async def spy(*args, **kwargs):
            order.append("save")
            return await save(*args, **kwargs)
        bot.module_manager.save_module_config = AsyncMock(side_effect=spy)
        await submit(bot, mode=mode, files=[attachment(image_bytes())])
        assert order == ["put", "save"]
        put, image = bot.db.put_welcome_image.await_args, saved_messages(bot)[0]["image"]
        assert put.args == (1, "wm_test0001")
        assert image["background_type"] == "image" and image["background_image"] == put.kwargs["sha256"]
        assert put.kwargs["created_by"] == 77 and put.kwargs["mime"] == "image/jpeg"

    async def test_refused_save_puts_the_previous_picture_back(self, ui_stubs):
        previous = {"data": b"old", "sha256": "old" * 21 + "x", "mime": "image/jpeg",
                    "width": 1200, "height": 420, "created_by": 3}
        bot = config_bot(entry_with(), save_result=(False, "nope"), row=previous)
        await submit(bot, mode="image", files=[attachment(image_bytes())])
        assert bot.db.put_welcome_image.await_count == 2
        restore = bot.db.put_welcome_image.await_args
        assert restore.kwargs["data"] == b"old" and restore.kwargs["created_by"] == 3
        bot.db.delete_welcome_image.assert_not_awaited()

    async def test_refused_save_without_previous_picture_deletes_the_new_one(self, ui_stubs):
        bot = config_bot(entry_with(), save_result=(False, "nope"))
        await submit(bot, mode="image", files=[attachment(image_bytes())])
        bot.db.delete_welcome_image.assert_awaited_once_with(1, "wm_test0001")

    async def test_picture_mode_without_upload_or_stored_picture_is_refused(self, ui_stubs):
        bot = config_bot(entry_with())
        await submit(bot, mode="image")
        bot.module_manager.save_module_config.assert_not_awaited()
        assert "background picture" in ui_stubs.say.await_args.args[1].lower()

    async def test_picture_mode_reuses_the_stored_picture_when_nothing_is_uploaded(self, ui_stubs):
        digest = "ab" * 32
        bot = config_bot(entry_with({
            "enabled": True, "background_type": "image", "background_image": digest}))
        await submit(bot, mode="image", text="again")
        image = saved_messages(bot)[0]["image"]
        assert image["background_image"] == digest and image["text"] == "again"
        bot.db.put_welcome_image.assert_not_awaited()

    @pytest.mark.parametrize("att, needle", [
        (attachment(b"x" * 10, content_type="application/pdf"), "not a picture"),
        (attachment(b"x" * 10, size=wimg.MAX_UPLOAD_BYTES + 1), "too heavy"),
        (attachment(b"definitely not an image"), "cannot be read"),
    ])
    async def test_bad_uploads_are_refused_with_a_clear_message(self, ui_stubs, att, needle):
        bot = config_bot(entry_with())
        await submit(bot, mode="image", files=[att])
        bot.db.put_welcome_image.assert_not_awaited()
        bot.module_manager.save_module_config.assert_not_awaited()
        assert needle in ui_stubs.say.await_args.args[1]

    @pytest.mark.parametrize("mode", ["color", "avatar"])
    async def test_leaving_the_picture_frees_the_storage(self, ui_stubs, mode):
        image = {"enabled": True, "background_type": "image", "background_image": "ab" * 32}
        bot = config_bot(entry_with(image))
        await submit(bot, mode=mode)
        bot.db.delete_welcome_image.assert_awaited_once_with(1, "wm_test0001")
        assert saved_messages(bot)[0]["image"]["background_image"] is None

        refused = config_bot(entry_with(image), save_result=(False, "nope"))
        await submit(refused, mode=mode)
        refused.db.delete_welcome_image.assert_not_awaited()

    async def test_every_save_prunes_pictures_of_removed_messages(self):
        bot = config_bot(entry_with())
        await cfg._save_messages(bot, 1, "channel", [entry_with()], actor_id=5)
        bot.db.prune_welcome_images.assert_awaited_once_with(1, ["wm_test0001"])

    async def test_a_refused_save_prunes_nothing(self):
        bot = config_bot(entry_with(), save_result=(False, "no"))
        await cfg._save_messages(bot, 1, "channel", [entry_with()])
        bot.db.prune_welcome_images.assert_not_awaited()

    async def test_a_failing_prune_never_fails_the_save(self):
        bot = config_bot(entry_with())
        bot.db.prune_welcome_images = AsyncMock(side_effect=RuntimeError("db"))
        assert await cfg._save_messages(bot, 1, "channel", [entry_with()]) == (True, None)


# --------------------------------------------------------------------------- #
# Repository (SQL shape)
# --------------------------------------------------------------------------- #
class TestRepository:
    def repo(self, **conn_methods):
        from db.repositories.welcome_images import WelcomeImageRepository

        class Pool:
            def acquire(self_inner):
                conn = SimpleNamespace(**conn_methods)

                class Ctx:
                    async def __aenter__(s):
                        return conn

                    async def __aexit__(s, *a):
                        return False
                return Ctx()
        repo = WelcomeImageRepository()
        repo.pool = Pool()
        return repo

    async def test_put_upserts_by_guild_and_entry(self):
        execute = AsyncMock()
        await self.repo(execute=execute).put_welcome_image(
            1, "wm_a", data=b"abc", sha256="h", width=1200, height=420, created_by=4)
        sql, *args = execute.await_args.args
        assert "ON CONFLICT (guild_id, entry_id) DO UPDATE" in sql
        assert args[:3] == [1, "wm_a", "h"] and 3 in args and b"abc" in args

    async def test_get_returns_bytes_and_none(self):
        row = {"guild_id": 1, "entry_id": "a", "sha256": "h", "mime": "image/jpeg", "width": 1,
               "height": 1, "size_bytes": 3, "created_by": None, "created_at": None,
               "data": memoryview(b"abc")}
        got = await self.repo(fetchrow=AsyncMock(return_value=row)).get_welcome_image(1, "a")
        assert got["data"] == b"abc"
        assert await self.repo(fetchrow=AsyncMock(return_value=None)).get_welcome_image(1, "a") is None

    async def test_meta_does_not_select_the_bytes(self):
        fetchrow = AsyncMock(return_value=None)
        await self.repo(fetchrow=fetchrow).get_welcome_image_meta(1, "a")
        assert "data" not in fetchrow.await_args.args[0].split("FROM")[0].replace("created_by", "")

    async def test_delete_and_prune_report_what_happened(self):
        assert await self.repo(execute=AsyncMock(return_value="DELETE 1")).delete_welcome_image(1, "a")
        assert not await self.repo(execute=AsyncMock(return_value="DELETE 0")).delete_welcome_image(1, "a")
        assert await self.repo(execute=AsyncMock(return_value="DELETE 3")).prune_welcome_images(1, ["a"]) == 3

    def test_table_is_created_and_the_repository_is_mixed_in(self):
        source = (ROOT / "db" / "base.py").read_text(encoding="utf-8")
        assert "CREATE TABLE IF NOT EXISTS welcome_images" in source
        assert "PRIMARY KEY (guild_id, entry_id)" in source
        from db.base import ModdyDatabase
        from db.repositories.welcome_images import WelcomeImageRepository
        assert issubclass(ModdyDatabase, WelcomeImageRepository)


# --------------------------------------------------------------------------- #
# i18n
# --------------------------------------------------------------------------- #
def flatten(data, prefix=""):
    out = {}
    for key, value in data.items():
        if isinstance(value, dict):
            out.update(flatten(value, f"{prefix}{key}."))
        else:
            out[f"{prefix}{key}"] = value
    return out


class TestI18n:
    @pytest.fixture(scope="class")
    def files(self):
        return {loc: json.loads((ROOT / "locales" / f"{loc}.json").read_text(encoding="utf-8"))
                for loc in LOCALES}

    #: Literal {placeholders}, fetched without kwargs.
    LITERAL = {"panel.image.text_description", "channel.image.default_text",
               "channel.default_message", "dm.default_message", "panel.modal.ph_timestamp"}

    def welcome_keys(self, data):
        modules = data["modules"]
        return flatten({"panel": modules["welcome"], "channel": modules["welcome_channel"],
                        "dm": modules["welcome_dm"]})

    def test_every_locale_has_exactly_the_same_keys(self, files):
        reference = set(self.welcome_keys(files["en-US"]))
        assert len(reference) > 80
        for loc in LOCALES:
            keys = self.welcome_keys(files[loc])
            assert set(keys) == reference, loc
            assert all(keys.values()), loc

    def test_every_style_and_background_is_translated(self, files):
        for loc in LOCALES:
            panel = files[loc]["modules"]["welcome"]
            assert set(panel["style"]) == {k for v in (*wimg.STYLES, "off") for k in (v, f"{v}_hint")}
            for mode in ("color", "avatar", "image"):
                assert panel["image"][f"mode_{mode}"] and panel["image"][f"mode_{mode}_hint"], loc

    def test_format_parameters_are_the_same_in_every_locale(self, files):
        import string
        fmt = string.Formatter()

        def params(text):
            return {f for _, f, _, _ in fmt.parse(text) if f}
        ref = self.welcome_keys(files["en-US"])
        for loc in LOCALES:
            for key, text in self.welcome_keys(files[loc]).items():
                if key not in self.LITERAL:
                    assert params(text) == params(ref[key]), (loc, key)

    def test_literal_placeholders_survive_in_every_locale(self, files):
        for loc in LOCALES:
            keys = self.welcome_keys(files[loc])
            assert "{server}" in keys["channel.image.default_text"], loc
            described = keys["panel.image.text_description"]
            for token in ("{display_name}", "{username}", "{server}", "{member_count}"):
                assert token in described, (loc, token)
            assert str(wc.MAX_IMAGE_TEXT_LENGTH) in described, loc
