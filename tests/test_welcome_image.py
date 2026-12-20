"""Welcome image: the pure renderer, the ``image`` config, sending (best effort),
the /config modal flow and the i18n of every new string.

Covers tools/welcome_image.py, modules/welcome_channel.py (image parts),
modules/configs/welcome_channel_config.py (image part) and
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
from modules.configs import welcome_channel_config as cfg
from tools import welcome_image as wimg
from tools.media_errors import MediaError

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
# tools/welcome_image.py — the renderer
# --------------------------------------------------------------------------- #
class TestRenderer:
    def test_banner_has_the_expected_size(self):
        out = decode(wimg.render_welcome_image(name="Alice", text="Welcome"))
        assert out.size == (wimg.WIDTH, wimg.HEIGHT)

    def test_preset_and_custom_colours_tint_the_card(self):
        for rgb in (wimg.preset_rgb("green"), (12, 34, 56)):
            pal = wimg.palette(rgb)
            out = decode(wimg.render_welcome_image(name="Alice", text="Hi", background=rgb))
            assert close(out.getpixel((60, 60)), pal.container, tol=3)

    def test_the_card_fills_the_banner_and_only_its_corners_are_transparent(self):
        # No frame around the card: in Discord a light margin shows as a white border.
        out = decode_rgba(wimg.render_welcome_image(name="Alice", text="Hi"))
        assert out.mode == "RGBA"
        for corner in ((0, 0), (wimg.WIDTH - 1, 0), (0, wimg.HEIGHT - 1),
                       (wimg.WIDTH - 1, wimg.HEIGHT - 1)):
            assert out.getpixel(corner)[3] == 0, corner
        # Opaque right up to the edges, away from the corners.
        for edge in ((wimg.WIDTH // 2, 0), (wimg.WIDTH // 2, wimg.HEIGHT - 1),
                     (0, wimg.HEIGHT // 2), (wimg.WIDTH - 1, wimg.HEIGHT // 2)):
            assert out.getpixel(edge)[3] == 255, edge

    def test_transparent_corners_leave_no_light_fringe(self):
        out = decode_rgba(wimg.render_welcome_image(
            name="Alice", text="Hi", background=wimg.preset_rgb("dark")))
        container = wimg.palette(wimg.preset_rgb("dark")).container
        # Half-transparent edge pixels carry the card colour, not a lighter one.
        for x in range(0, 14):
            for y in range(0, 14):
                r, g, b, a = out.getpixel((x, y))
                if 0 < a < 255:
                    assert close((r, g, b), container, tol=40), (x, y)

    def test_palette_is_light_tonal_and_readable(self):
        for name, rgb in wimg.BACKGROUND_PRESETS.items():
            pal = wimg.palette(rgb)
            assert wimg._luminance(pal.surface) > 0.85, name
            assert wimg._luminance(pal.container) > 0.6, name
            assert wimg._luminance(pal.on_container) < 0.1, name
            assert pal.on_primary == wimg.text_color_for(pal.primary), name

    def test_grey_seeds_stay_neutral(self):
        for name in ("dark", "grey"):
            r, g, b = wimg.palette(wimg.preset_rgb(name)).container
            assert max(r, g, b) - min(r, g, b) < 25, name

    def test_unknown_preset_falls_back_to_the_default(self):
        assert wimg.preset_rgb("nope") == wimg.preset_rgb(wimg.DEFAULT_PRESET)
        assert wimg.preset_rgb(None) == wimg.preset_rgb(wimg.DEFAULT_PRESET)

    def test_avatar_is_drawn_on_the_left_of_the_card(self):
        avatar = image_bytes((64, 64), (255, 0, 0))
        out = decode(wimg.render_welcome_image(name="Alice", text="Hi", avatar=avatar))
        cx, cy = wimg.AVATAR_CX, wimg.HEIGHT // 2
        assert close(out.getpixel((cx, cy)), (255, 0, 0), tol=6)
        # ... and it is round: the corner of its bounding square is the card.
        corner = (cx - wimg.AVATAR_SIZE // 2 + 3, cy - wimg.AVATAR_SIZE // 2 + 3)
        container = wimg.palette(wimg.preset_rgb(wimg.DEFAULT_PRESET)).container
        assert close(out.getpixel(corner), container, tol=6)
        # A surface-coloured ring separates the avatar from the card.
        ring = (cx - wimg.AVATAR_SIZE // 2 - wimg._RING // 2, cy)
        surface = wimg.palette(wimg.preset_rgb(wimg.DEFAULT_PRESET)).surface
        assert close(out.getpixel(ring), surface, tol=8)

    def test_the_placeholder_disc_uses_the_primary_colour(self):
        out = decode(wimg.render_welcome_image(name="Alice", text="Hi"))
        primary = wimg.palette(wimg.preset_rgb(wimg.DEFAULT_PRESET)).primary
        # Inside the disc, away from the letter.
        probe = (wimg.AVATAR_CX - wimg.AVATAR_SIZE // 2 + 14, wimg.HEIGHT // 2)
        assert close(out.getpixel(probe), primary, tol=6)

    @pytest.mark.parametrize("broken", [None, b"", b"not an image", b"\x89PNG\r\n\x1a\nbroken"])
    def test_missing_or_broken_avatar_still_renders(self, broken):
        out = decode(wimg.render_welcome_image(name="Alice", text="Hi", avatar=broken))
        assert out.size == (wimg.WIDTH, wimg.HEIGHT)

    def test_name_and_text_are_drawn(self):
        plain = decode(wimg.render_welcome_image(name="", text=""))
        out = decode(wimg.render_welcome_image(name="Alice", text="Welcome"))

        def changed(box):
            a, b = out.crop(box), plain.crop(box)
            return sum(1 for p, q in zip(a.getdata(), b.getdata()) if not close(p, q, tol=20))
        assert changed((wimg._TEXT_X, 130, 700, 185)) > 0   # name
        assert changed((wimg._TEXT_X, 205, 700, 250)) > 0   # line of text

    def test_the_label_chip_is_drawn_only_when_a_label_is_given(self):
        primary = wimg.palette(wimg.preset_rgb(wimg.DEFAULT_PRESET)).primary
        with_label = decode(wimg.render_welcome_image(name="Alice", text="Hi", label="Welcome"))
        without = decode(wimg.render_welcome_image(name="Alice", text="Hi"))

        def chip_pixels(img):
            box = (wimg._TEXT_X, 60, wimg._TEXT_X + 260, 130)
            return sum(1 for px in img.crop(box).getdata() if close(px, primary, tol=6))
        assert chip_pixels(with_label) > 300
        assert chip_pixels(without) == 0

    def test_without_a_label_the_text_block_stays_centred(self):
        out = decode(wimg.render_welcome_image(name="Alice", text="", label=""))
        ink = wimg.palette(wimg.preset_rgb(wimg.DEFAULT_PRESET)).on_container
        rows = [y for y in range(wimg.HEIGHT)
                if any(close(out.getpixel((x, y)), ink, tol=30)
                       for x in range(wimg._TEXT_X, wimg._TEXT_X + 200, 3))]
        assert rows and abs((rows[0] + rows[-1]) / 2 - wimg.HEIGHT / 2) < 20

    def test_light_backgrounds_get_dark_text_and_dark_ones_light_text(self):
        assert wimg.text_color_for(wimg.preset_rgb("yellow")) == (0x1A, 0x1A, 0x1E)
        assert wimg.text_color_for(wimg.preset_rgb("blurple")) == (0xFF, 0xFF, 0xFF)

    def test_text_on_a_picture_is_white_whatever_the_picture(self):
        stored = wimg.prepare_background(image_bytes((400, 400), (255, 255, 255)))
        out = decode(wimg.render_welcome_image(name="Alice", text="Hi", background=stored.data))
        # Veiled: even a white picture is darker than white under the name.
        assert out.getpixel((wimg._TEXT_X - 20, 60))[0] < 200
        box = (wimg._TEXT_X, 130, 700, 185)
        assert any(close(px, (255, 255, 255), tol=10) for px in out.crop(box).getdata())

    def test_a_very_long_name_is_shrunk_then_cut_not_overflowed(self):
        long_name = "W" * 64
        out = decode(wimg.render_welcome_image(name=long_name, text="x" * 120))
        assert out.size == (wimg.WIDTH, wimg.HEIGHT)
        # The text stops before the right padding: no ink there.
        ink = wimg.palette(wimg.preset_rgb(wimg.DEFAULT_PRESET)).on_container
        band = out.crop((wimg.WIDTH - wimg._TEXT_RIGHT_MARGIN + 6, 0, wimg.WIDTH - 2, wimg.HEIGHT))
        assert not any(close(px, ink, tol=30) for px in band.getdata())

    def test_picture_background_is_veiled_so_text_stays_readable(self):
        stored = wimg.prepare_background(image_bytes((400, 400), (0, 255, 0)))
        out = decode(wimg.render_welcome_image(name="Alice", text="Hi", background=stored.data))
        r, g, b = out.getpixel((60, 60))          # on the card
        assert g > r and g > b and g < 255 - 40   # green, but darkened by the veil

    def test_picture_background_tints_the_avatar_ring_with_its_average_colour(self):
        stored = wimg.prepare_background(image_bytes((400, 400), (0, 0, 255)))
        out = decode(wimg.render_welcome_image(name="Alice", text="Hi", background=stored.data))
        ring = (wimg.AVATAR_CX - wimg.AVATAR_SIZE // 2 - wimg._RING // 2, wimg.HEIGHT // 2)
        r, g, b = out.getpixel(ring)
        assert b > r and b > g and min(r, g, b) > 200   # pale blue, not the picture itself

    def test_picture_background_shows_the_whole_stored_picture(self):
        # The picture is the card: nothing of it is cropped away by a margin.
        raw = image_bytes((400, 400), (0, 255, 0))
        stored = wimg.prepare_background(raw)
        out = decode(wimg.render_welcome_image(name="", text="", background=stored.data))
        assert close(out.getpixel((wimg.WIDTH // 2, 3)), out.getpixel((wimg.WIDTH // 2, 60)), tol=14)

    def test_picture_background_keeps_the_avatar_label_and_text(self):
        stored = wimg.prepare_background(image_bytes((400, 400), (30, 30, 30)))
        avatar = image_bytes((64, 64), (255, 0, 0))
        out = decode(wimg.render_welcome_image(
            name="Alice", text="Hi", label="Welcome", avatar=avatar, background=stored.data))
        assert close(out.getpixel((wimg.AVATAR_CX, wimg.HEIGHT // 2)), (255, 0, 0), tol=6)
        chip = out.crop((wimg._TEXT_X, 60, wimg._TEXT_X + 260, 130))
        assert sum(1 for px in chip.getdata() if close(px, (255, 255, 255), tol=6)) > 300

    def test_a_broken_stored_background_raises_media_error(self):
        with pytest.raises(MediaError):
            wimg.render_welcome_image(name="Alice", text="Hi", background=b"garbage")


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
        assert close(pixel, wimg.BACKGROUND_PRESETS["dark"], tol=6)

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
        image = {"enabled": True, "background_type": "color", "background_preset": "red",
                 "background_color": 0x123456, "background_image": "ab" * 32, "text": " Hello "}
        assert wc.normalize_image(image) == dict(image, text="Hello")

    @pytest.mark.parametrize("raw", [None, "x", 3, [], {"enabled": "yes", "background_type": "zzz",
                                                         "background_preset": "nope",
                                                         "background_color": "red",
                                                         "background_image": 5, "text": 7}])
    def test_malformed_image_is_coerced_not_raised(self, raw):
        image = wc.normalize_image(raw)
        assert image["background_type"] in wimg.BACKGROUND_TYPES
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
        assert seen["label"] == "Welcome"   # the chip follows the server language too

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
def manage_view(bot, image=None):
    entry = entry_with(image)
    bot.get_channel = lambda cid: None
    return cfg.ManageWelcomeMessageView(bot, 1, "en-US", entry), entry


def config_bot(entry, save_result=(True, None), row=None):
    bot = make_bot(row)
    bot.get_channel = lambda cid: None
    bot.module_manager = SimpleNamespace(
        get_module_config=AsyncMock(return_value={"messages": [dict(entry)]}),
        save_module_config=AsyncMock(return_value=save_result),
    )
    return bot


@pytest.fixture
def ui_stubs(monkeypatch):
    monkeypatch.setattr(cfg, "check_guild_perms", AsyncMock(return_value=True))
    monkeypatch.setattr(cfg, "ack", AsyncMock())
    say = AsyncMock()
    monkeypatch.setattr(cfg, "say", say)
    monkeypatch.setattr(cfg, "show", AsyncMock())
    monkeypatch.setattr(cfg.i18n, "get_user_locale", lambda interaction: "en-US")
    return SimpleNamespace(say=say)


def interaction_for(bot):
    return SimpleNamespace(client=bot, guild_id=1, user=SimpleNamespace(id=77))


def attachment(raw, content_type="image/png", size=None):
    return SimpleNamespace(size=len(raw) if size is None else size, content_type=content_type,
                           read=AsyncMock(return_value=raw))


async def submit(view, bot, **fields):
    args = dict(mode="off", preset="blurple", color="", text="", files=[])
    args.update(fields)
    await view._on_image_edited(interaction_for(bot), **args)


class TestPanel:
    def test_manage_screen_has_a_persistent_image_button(self):
        view, _ = manage_view(make_bot())
        ids = []

        def walk(item):
            if getattr(item, "custom_id", None):
                ids.append(item.custom_id)
            for child in getattr(item, "children", []) or []:
                walk(child)
        walk(view)
        assert "moddy:welcomechan:manage:image" in ids
        assert len(ids) == len(set(ids))
        assert all(i.startswith("moddy:") for i in ids)

    def test_state_line_describes_each_setting(self):
        state = lambda image: cfg._image_state(image, "en-US")
        assert state(None) == "Off"
        assert "Blurple" in state({"enabled": True})
        assert "`#123456`" in state({"enabled": True, "background_type": "color",
                                     "background_color": 0x123456})
        assert "custom picture" in state({"enabled": True, "background_type": "image"})
        assert "`Hi there`" in state({"enabled": True, "text": "Hi there"})
        assert "default" in state({"enabled": True})

    def test_state_line_cannot_break_its_own_backticks(self):
        assert "`" not in cfg._image_state({"enabled": True, "text": "a`b"}, "en-US") \
            .split("Text: ")[1].strip("`")

    def test_modal_fits_discord_limits(self):
        for locale in LOCALES:
            modal = cfg.WelcomeImageModal(locale, {"enabled": True, "text": "x"}, AsyncMock())
            labels = modal.children
            assert len(labels) == 5
            for label in labels:
                assert len(label.text) <= 45, (locale, label.text)
                assert len(label.description or "") <= 100, (locale, label.description)
            assert len(modal.title) <= 45
            assert len(modal.text_input.placeholder) <= 100

    def test_modal_preselects_the_current_setting(self):
        modal = cfg.WelcomeImageModal("en-US", {
            "enabled": True, "background_type": "color", "background_preset": "red",
            "background_color": 0xABCDEF}, AsyncMock())
        assert [o.value for o in modal.mode_select.options if o.default] == ["color"]
        assert [o.value for o in modal.preset_select.options if o.default] == ["red"]
        assert modal.color_input.default == "#ABCDEF"
        off = cfg.WelcomeImageModal("en-US", None, AsyncMock())
        assert [o.value for o in off.mode_select.options if o.default] == ["off"]


class TestSaveFlow:
    async def test_turning_the_image_off_keeps_the_settings(self, ui_stubs):
        image = {"enabled": True, "background_type": "color", "background_color": 0x112233,
                 "text": "Hi"}
        view, entry = manage_view(make_bot(), image)
        bot = config_bot(entry)
        await submit(view, bot, mode="off", text="Hi")
        saved = bot.module_manager.save_module_config.await_args.args[2]["messages"][0]["image"]
        assert saved["enabled"] is False and saved["background_color"] == 0x112233

    async def test_preset_mode_saves_the_chosen_preset(self, ui_stubs):
        view, entry = manage_view(make_bot())
        bot = config_bot(entry)
        await submit(view, bot, mode="preset", preset="purple", text="Welcome!")
        saved = bot.module_manager.save_module_config.await_args.args[2]["messages"][0]["image"]
        assert (saved["enabled"], saved["background_type"], saved["background_preset"],
                saved["text"]) == (True, "preset", "purple", "Welcome!")
        bot.db.put_welcome_image.assert_not_awaited()

    async def test_custom_colour_is_parsed_and_invalid_ones_refused(self, ui_stubs):
        view, entry = manage_view(make_bot())
        bot = config_bot(entry)
        await submit(view, bot, mode="color", color="#ff8800")
        saved = bot.module_manager.save_module_config.await_args.args[2]["messages"][0]["image"]
        assert saved["background_color"] == 0xFF8800

        bot2 = config_bot(entry)
        await submit(view, bot2, mode="color", color="orange")
        bot2.module_manager.save_module_config.assert_not_awaited()
        ui_stubs.say.assert_awaited()
        assert "#RRGGBB" in ui_stubs.say.await_args.args[1]

    async def test_upload_is_stored_before_the_config_references_it(self, ui_stubs):
        view, entry = manage_view(make_bot())
        order = []
        bot = config_bot(entry)
        bot.db.put_welcome_image = AsyncMock(side_effect=lambda *a, **k: order.append("put"))
        bot.module_manager.save_module_config = AsyncMock(
            side_effect=lambda *a, **k: order.append("save") or (True, None))
        await submit(view, bot, mode="image", files=[attachment(image_bytes())])
        assert order == ["put", "save"]
        put = bot.db.put_welcome_image.await_args
        assert put.args == (1, entry["id"])
        saved = bot.module_manager.save_module_config.await_args.args[2]["messages"][0]["image"]
        assert saved["background_type"] == "image" and saved["background_image"] == put.kwargs["sha256"]
        assert put.kwargs["created_by"] == 77 and put.kwargs["mime"] == "image/jpeg"

    async def test_refused_save_puts_the_previous_picture_back(self, ui_stubs):
        view, entry = manage_view(make_bot())
        previous = {"data": b"old", "sha256": "old" * 21 + "x", "mime": "image/jpeg",
                    "width": 1000, "height": 360, "created_by": 3}
        bot = config_bot(entry, save_result=(False, "nope"), row=previous)
        await submit(view, bot, mode="image", files=[attachment(image_bytes())])
        assert bot.db.put_welcome_image.await_count == 2
        restore = bot.db.put_welcome_image.await_args
        assert restore.kwargs["data"] == b"old" and restore.kwargs["created_by"] == 3
        bot.db.delete_welcome_image.assert_not_awaited()

    async def test_refused_save_without_previous_picture_deletes_the_new_one(self, ui_stubs):
        view, entry = manage_view(make_bot())
        bot = config_bot(entry, save_result=(False, "nope"), row=None)
        await submit(view, bot, mode="image", files=[attachment(image_bytes())])
        bot.db.delete_welcome_image.assert_awaited_once_with(1, entry["id"])

    async def test_picture_mode_without_upload_or_stored_picture_is_refused(self, ui_stubs):
        view, entry = manage_view(make_bot())
        bot = config_bot(entry)
        await submit(view, bot, mode="image")
        bot.module_manager.save_module_config.assert_not_awaited()
        assert "background picture" in ui_stubs.say.await_args.args[1].lower()

    async def test_picture_mode_reuses_the_stored_picture_when_nothing_is_uploaded(self, ui_stubs):
        digest = "ab" * 32
        view, entry = manage_view(make_bot(), {
            "enabled": True, "background_type": "image", "background_image": digest})
        bot = config_bot(entry)
        await submit(view, bot, mode="image", text="again")
        saved = bot.module_manager.save_module_config.await_args.args[2]["messages"][0]["image"]
        assert saved["background_image"] == digest and saved["text"] == "again"
        bot.db.put_welcome_image.assert_not_awaited()

    @pytest.mark.parametrize("att, needle", [
        (attachment(b"x" * 10, content_type="application/pdf"), "not a picture"),
        (attachment(b"x" * 10, size=wimg.MAX_UPLOAD_BYTES + 1), "too heavy"),
        (attachment(b"definitely not an image"), "cannot be read"),
    ])
    async def test_bad_uploads_are_refused_with_a_clear_message(self, ui_stubs, att, needle):
        view, entry = manage_view(make_bot())
        bot = config_bot(entry)
        await submit(view, bot, mode="image", files=[att])
        bot.db.put_welcome_image.assert_not_awaited()
        bot.module_manager.save_module_config.assert_not_awaited()
        assert needle in ui_stubs.say.await_args.args[1]

    async def test_switching_from_a_picture_to_a_colour_frees_the_storage(self, ui_stubs):
        view, entry = manage_view(make_bot(), {
            "enabled": True, "background_type": "image", "background_image": "ab" * 32})
        bot = config_bot(entry)
        await submit(view, bot, mode="preset", preset="teal")
        bot.db.delete_welcome_image.assert_awaited_once_with(1, entry["id"])
        saved = bot.module_manager.save_module_config.await_args.args[2]["messages"][0]["image"]
        assert saved["background_image"] is None

    async def test_no_cleanup_when_that_save_is_refused(self, ui_stubs):
        view, entry = manage_view(make_bot(), {
            "enabled": True, "background_type": "image", "background_image": "ab" * 32})
        bot = config_bot(entry, save_result=(False, "nope"))
        await submit(view, bot, mode="preset", preset="teal")
        bot.db.delete_welcome_image.assert_not_awaited()

    async def test_every_save_prunes_pictures_of_removed_messages(self):
        bot = config_bot(entry_with())
        await cfg._save_messages(bot, 1, [entry_with()], actor_id=5)
        bot.db.prune_welcome_images.assert_awaited_once_with(1, ["wm_test0001"])

    async def test_a_refused_save_prunes_nothing(self):
        bot = config_bot(entry_with(), save_result=(False, "no"))
        await cfg._save_messages(bot, 1, [entry_with()])
        bot.db.prune_welcome_images.assert_not_awaited()

    async def test_a_failing_prune_never_fails_the_save(self):
        bot = config_bot(entry_with())
        bot.db.prune_welcome_images = AsyncMock(side_effect=RuntimeError("db"))
        assert await cfg._save_messages(bot, 1, [entry_with()]) == (True, None)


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
            1, "wm_a", data=b"abc", sha256="h", width=1000, height=360, created_by=4)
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

    def welcome_keys(self, data):
        wc_block = data["modules"]["welcome_channel"]
        keys = flatten({"image": wc_block["image"]}, "")
        keys.update({f"errors.{k}": v for k, v in wc_block["errors"].items() if k.startswith("image_")})
        return keys

    def test_every_locale_has_exactly_the_same_keys(self, files):
        reference = set(self.welcome_keys(files["en-US"]))
        assert len(reference) > 40
        for loc in LOCALES:
            assert set(self.welcome_keys(files[loc])) == reference, loc

    def test_every_preset_is_translated_everywhere(self, files):
        for loc in LOCALES:
            presets = files[loc]["modules"]["welcome_channel"]["image"]["presets"]
            assert set(presets) == set(wimg.BACKGROUND_PRESETS), loc
            assert all(presets.values())

    def test_format_parameters_are_the_same_in_every_locale(self, files):
        import string
        fmt = string.Formatter()

        def params(text):
            return {f for _, f, _, _ in fmt.parse(text) if f}
        ref = self.welcome_keys(files["en-US"])
        for loc in LOCALES:
            for key, text in self.welcome_keys(files[loc]).items():
                if key in ("image.text_description", "image.default_text"):
                    continue   # literal {placeholders}, fetched without kwargs
                assert params(text) == params(ref[key]), (loc, key)

    def test_literal_placeholders_survive_in_every_locale(self, files):
        for loc in LOCALES:
            image = files[loc]["modules"]["welcome_channel"]["image"]
            assert "{server}" in image["default_text"], loc
            for token in ("{display_name}", "{username}", "{server}", "{member_count}"):
                assert token in image["text_description"], (loc, token)
            assert str(wc.MAX_IMAGE_TEXT_LENGTH) in image["text_description"], loc

    def test_nothing_is_left_untranslated_by_accident(self, files):
        fr = self.welcome_keys(files["fr"])
        for loc in ("es-ES", "pt-BR", "de"):
            same = [k for k, v in self.welcome_keys(files[loc]).items()
                    if v == fr[k] and k not in ("image.button", "image.state_text",
                                                "image.presets.blurple", "image.presets.orange",
                                                "image.presets.rose", "image.presets.pink")
                    and not k.startswith("image.presets.")]
            assert same == [] or loc == "pt-BR" and set(same) <= {"image.state_text_default"}, (loc, same)
