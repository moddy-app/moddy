"""Welcome image — the picture attached to a welcome message. Pure.

One banner (:data:`WIDTH` x :data:`HEIGHT`) in the Material Design 3 style: a
rounded, elevated card on a tinted surface, the member's round avatar on the
left, then a small label chip, their name and a short line of text. The card is
either tonal (colours derived from a preset or custom colour, see
:func:`palette`) or an uploaded picture under a dark veil. Nothing here knows
Discord or the database: callers hand over bytes and get bytes back, and run
the CPU-bound functions through ``asyncio.to_thread``.

Two entry points:

* :func:`prepare_background` — what happens to an upload **once**, when the
  admin saves it: safe decode (decompression-bomb guard, first frame only,
  EXIF applied and dropped), cover-crop to the banner size, flatten to RGB,
  re-encode as a small JPEG. The result is what gets stored, so a render never
  has to trust an original file again.
* :func:`render_welcome_image` — the banner itself, as PNG bytes.

Pillow is imported lazily to keep start-up lean. The font is the Inter Bold
already shipped for the ``/color`` preview (``assets/fonts``); without it the
renderer falls back to Pillow's built-in font.

Known limitation: Inter covers Latin, Greek and Cyrillic. Characters it cannot
draw (emoji, CJK, Arabic…) are dropped from the name and the text instead of
being drawn as empty boxes, see :func:`clean_text`.
"""

from __future__ import annotations

import colorsys
import hashlib
import io
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional, Tuple, Union

from .media_errors import MediaError

RGB = Tuple[int, int, int]

# --------------------------------------------------------------------------- #
# Geometry and limits
# --------------------------------------------------------------------------- #

WIDTH = 1000
HEIGHT = 360

#: Largest upload we agree to download from Discord (the safe decoder itself
#: tolerates more; this keeps a config click from pulling tens of megabytes).
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
#: Quality of the stored background JPEG: a 1000x360 photo stays well under 200 kB.
STORED_QUALITY = 85

AVATAR_SIZE = 204
#: Horizontal centre of the avatar; it is centred vertically.
AVATAR_CX = 190
_RING = 8                   # surface-coloured ring around the avatar
_CARD_MARGIN = 24           # surface visible around the card (room for its shadow)
_CARD_RADIUS = 28
_TEXT_X = 340
_TEXT_RIGHT_MARGIN = 64     # from the banner edge
_NAME_MAX_PX = 64
_TEXT_MAX_PX = 34
_LABEL_PX = 26
_LABEL_PAD = 20
_CHIP_H = 52
_STACK_GAP = 10
_MIN_FONT_PX = 22
#: Everything is drawn at this multiple, then scaled down (smooth shapes).
_SUPERSAMPLE = 2

#: How dark the veil over an uploaded picture is (0-255): keeps white text legible.
_IMAGE_VEIL = 100

# --------------------------------------------------------------------------- #
# Backgrounds
# --------------------------------------------------------------------------- #

BG_PRESET = "preset"
BG_COLOR = "color"
BG_IMAGE = "image"
BACKGROUND_TYPES = (BG_PRESET, BG_COLOR, BG_IMAGE)

#: Preset name -> colour. The names are i18n keys under
#: ``modules.welcome_channel.image.presets.*`` and values stored in the config.
BACKGROUND_PRESETS = {
    "blurple": (0x58, 0x65, 0xF2),
    "dark": (0x1E, 0x1F, 0x22),
    "grey": (0x4E, 0x50, 0x58),
    "green": (0x2D, 0x7D, 0x46),
    "teal": (0x1A, 0x8C, 0x8C),
    "yellow": (0xF0, 0xB2, 0x32),
    "orange": (0xE6, 0x7E, 0x22),
    "red": (0xC0, 0x39, 0x2B),
    "pink": (0xD6, 0x5D, 0xA4),
    "purple": (0x8E, 0x44, 0xAD),
}
DEFAULT_PRESET = "blurple"

_DARK_TEXT: RGB = (0x1A, 0x1A, 0x1E)
_LIGHT_TEXT: RGB = (0xFF, 0xFF, 0xFF)

FONT_PATH = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "Inter-Bold.otf"


def int_to_rgb(value: int) -> RGB:
    """``0xRRGGBB`` -> ``(r, g, b)``."""
    return ((value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF)


def preset_rgb(name: Optional[str]) -> RGB:
    """Colour of a preset; an unknown name falls back to the default one."""
    return BACKGROUND_PRESETS.get(name or "", BACKGROUND_PRESETS[DEFAULT_PRESET])


def _luminance(rgb: RGB) -> float:
    """WCAG relative luminance, 0 (black) .. 1 (white)."""
    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def text_color_for(rgb: RGB) -> RGB:
    """Dark text on a light colour, white text otherwise."""
    return _DARK_TEXT if _luminance(rgb) > 0.4 else _LIGHT_TEXT


# --------------------------------------------------------------------------- #
# Text
# --------------------------------------------------------------------------- #

_CUSTOM_EMOJI_RE = re.compile(r"<a?:\w{1,32}:\d{15,25}>")
_SPACES_RE = re.compile(r"\s+")


def _load_font(size: int):
    """Inter Bold when present, Pillow's built-in font otherwise."""
    from PIL import ImageFont
    try:
        return ImageFont.truetype(str(FONT_PATH), size)
    except OSError:
        try:
            return ImageFont.load_default(size=size)  # scalable since Pillow 10.1
        except TypeError:  # pragma: no cover - very old Pillow: tiny bitmap font
            return ImageFont.load_default()


@lru_cache(maxsize=1)
def _notdef_mask() -> Optional[Tuple[Tuple[int, int], bytes]]:
    """What the font draws for a character it does not have (``.notdef``)."""
    try:
        mask = _load_font(48).getmask("￿")
        return mask.size, bytes(mask)
    except Exception:  # noqa: BLE001 - bitmap fallback font: no coverage test
        return None


@lru_cache(maxsize=4096)
def _covered(char: str) -> bool:
    """True when the font has a real glyph for ``char``."""
    notdef = _notdef_mask()
    if notdef is None:
        return True
    try:
        mask = _load_font(48).getmask(char)
        return not (mask.size == notdef[0] and bytes(mask) == notdef[1])
    except Exception:  # noqa: BLE001
        return False


def clean_text(text: Optional[str], *, limit: int = 80) -> str:
    """One printable line the font can draw.

    Custom-emoji markup and control characters go, whitespace collapses, and so
    does every character the font has no glyph for (emoji, CJK…) — an empty box
    in the middle of a welcome banner looks worse than a missing symbol.
    """
    if not text:
        return ""
    text = _CUSTOM_EMOJI_RE.sub("", text)
    text = "".join(
        ch if (ch.isprintable() or ch.isspace()) else " " for ch in text)
    text = _SPACES_RE.sub(" ", text).strip()
    text = "".join(ch for ch in text if ch == " " or _covered(ch))
    return _SPACES_RE.sub(" ", text).strip()[:limit]


def _fit_font(draw, text: str, max_px: int, max_width: int, min_px: int = _MIN_FONT_PX):
    """Largest font (down to ``min_px``) whose ``text`` fits ``max_width``.

    When even the smallest size is too wide the text is cut with an ellipsis.
    """
    size = max_px
    while size >= min_px:
        font = _load_font(size)
        if draw.textlength(text, font=font) <= max_width:
            return font, text
        size -= 2
    font = _load_font(min_px)
    while text and draw.textlength(text + "…", font=font) > max_width:
        text = text[:-1]
    return font, (text.rstrip() + "…") if text else ""


# --------------------------------------------------------------------------- #
# Stored background
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class StoredBackground:
    """An upload, ready to store."""

    data: bytes        # JPEG, exactly WIDTH x HEIGHT
    sha256: str        # hex digest of ``data``: the id the config refers to
    mime: str = "image/jpeg"
    width: int = WIDTH
    height: int = HEIGHT


def prepare_background(raw: bytes) -> StoredBackground:
    """Turn an uploaded picture into the small JPEG that gets stored.

    Raises :class:`MediaError` (``unreadable``, ``too_large``,
    ``too_many_pixels``…) — never a Pillow exception. CPU-bound: run it with
    ``asyncio.to_thread``.
    """
    from PIL import Image, ImageOps
    from .image_ops import load_frames

    if not raw:
        raise MediaError("unreadable")
    frames, _durations, _loop, _total = load_frames(raw, animated_ok=False)
    if not frames:
        raise MediaError("unreadable")
    try:
        frame = frames[0]
        if frame.mode == "RGBA":
            # Transparency would turn black in a JPEG: flatten it on the dark preset.
            base = Image.new("RGB", frame.size, BACKGROUND_PRESETS["dark"])
            base.paste(frame, mask=frame.getchannel("A"))
            frame = base
        else:
            frame = frame.convert("RGB")
        fitted = ImageOps.fit(frame, (WIDTH, HEIGHT), Image.LANCZOS)
        out = io.BytesIO()
        fitted.save(out, format="JPEG", quality=STORED_QUALITY, optimize=True)
    except MediaError:
        raise
    except Exception as exc:  # noqa: BLE001 - Pillow raises a zoo of types
        raise MediaError("unreadable") from exc
    data = out.getvalue()
    return StoredBackground(data=data, sha256=hashlib.sha256(data).hexdigest())


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

Background = Union[RGB, bytes]


@dataclass(frozen=True)
class Palette:
    """The few colours of one banner, derived from a single seed colour."""

    primary: RGB        # chip, placeholder avatar
    on_primary: RGB
    container: RGB      # the card (tonal style)
    on_container: RGB   # name
    on_variant: RGB     # line of text
    surface: RGB        # around the card, avatar ring


def _tone(seed: RGB, lightness: float, saturation: Optional[float] = None) -> RGB:
    """``seed``'s hue at the given HLS lightness (and saturation)."""
    h, _l, s = colorsys.rgb_to_hls(*(c / 255 for c in seed))
    r, g, b = colorsys.hls_to_rgb(h, lightness, s if saturation is None else saturation)
    return (round(r * 255), round(g * 255), round(b * 255))


def palette(seed: RGB) -> Palette:
    """Material-style tonal palette of ``seed``: light surface, soft container.

    A nearly grey seed (the ``dark`` and ``grey`` presets) stays neutral instead
    of turning into a saturated pastel.
    """
    _h, lightness, saturation = colorsys.rgb_to_hls(*(c / 255 for c in seed))
    neutral = saturation < 0.15
    tonal = 0.08 if neutral else min(max(saturation, 0.45), 0.75)
    primary = _tone(seed, 0.40 if lightness > 0.5 else min(lightness, 0.42),
                    0.08 if neutral else None)
    return Palette(
        primary=primary,
        on_primary=text_color_for(primary),
        container=_tone(seed, 0.90, tonal),
        on_container=_tone(seed, 0.12, tonal),
        on_variant=_tone(seed, 0.30, 0.12 if neutral else 0.25),
        surface=_tone(seed, 0.965, 0.10 if neutral else 0.35),
    )


def _average_color(img) -> RGB:
    from PIL import Image
    return tuple(img.convert("RGB").resize((1, 1), Image.BOX).getpixel((0, 0)))


def _rounded_mask(size, box, radius: int):
    from PIL import Image, ImageDraw
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius, fill=255)
    return mask


def _shadow(canvas, mask, *, blur: int, opacity: int, dy: int, color: RGB):
    """Soft drop shadow of ``mask`` (Material elevation) painted onto ``canvas``."""
    from PIL import Image, ImageChops, ImageFilter
    moved = ImageChops.offset(mask, 0, dy).point(lambda v: v * opacity // 255)
    moved = moved.filter(ImageFilter.GaussianBlur(blur))
    canvas.paste(Image.new("RGB", canvas.size, color), (0, 0), moved)


def _decode_picture(raw: bytes):
    from PIL import Image
    from .image_ops import open_image

    img = open_image(raw)
    try:
        img.load()
        return img.convert("RGB")
    finally:
        img.close()


def _avatar_face(avatar: Optional[bytes], name: str, size: int, fill: RGB, letter: RGB):
    """``size`` x ``size`` RGBA face: the avatar, or a lettered disc."""
    from PIL import Image, ImageDraw

    if avatar:
        try:
            from .image_ops import open_image
            src = open_image(avatar)
            try:
                src.load()
                shown = src.convert("RGBA").resize((size, size), Image.LANCZOS)
            finally:
                src.close()
            face = Image.new("RGBA", (size, size), fill + (255,))
            face.alpha_composite(shown)
            return face
        except Exception:  # noqa: BLE001 - a bad avatar must not cost the banner
            pass
    face = Image.new("RGBA", (size, size), fill + (255,))
    ImageDraw.Draw(face).text(
        (size / 2, size / 2), (name[:1] or "?").upper(),
        font=_load_font(round(size * 0.48)), fill=letter + (255,), anchor="mm")
    return face


def render_welcome_image(*, name: str, text: str = "", label: str = "",
                         avatar: Optional[bytes] = None,
                         background: Background = BACKGROUND_PRESETS[DEFAULT_PRESET]) -> bytes:
    """The welcome banner, as PNG bytes.

    ``background`` is an ``(r, g, b)`` tuple (tonal card) or the bytes of a
    stored picture (:func:`prepare_background`; the surface around the card then
    takes the picture's average colour). ``label`` is the small chip above the
    name (the caller translates it; empty = no chip). A missing or broken
    ``avatar`` is replaced by the first letter of ``name``. CPU-bound: run it
    with ``asyncio.to_thread``. Raises :class:`MediaError` when a picture
    background cannot be read.
    """
    from PIL import Image, ImageDraw

    k = _SUPERSAMPLE
    w, h = WIDTH * k, HEIGHT * k
    picture = None
    try:
        if isinstance(background, (bytes, bytearray)):
            picture = _decode_picture(bytes(background))
            seed = _average_color(picture)
        else:
            seed = tuple(background)
    except MediaError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MediaError("unreadable") from exc

    pal = palette(seed)
    name = clean_text(name, limit=64) or "…"
    text = clean_text(text, limit=120)
    label = clean_text(label, limit=24)

    image = Image.new("RGB", (w, h), pal.surface)
    margin = _CARD_MARGIN * k
    box = (margin, margin, w - margin, h - margin)
    card_mask = _rounded_mask((w, h), box, _CARD_RADIUS * k)
    shadow_ink = _tone(seed, 0.2, 0.3)
    _shadow(image, card_mask, blur=10 * k, opacity=70, dy=6 * k, color=shadow_ink)

    # The card: a veiled picture, or tonal shapes on the container colour.
    if picture is not None:
        from PIL import ImageOps
        fitted = ImageOps.fit(picture, (box[2] - box[0], box[3] - box[1]), Image.LANCZOS)
        card = Image.new("RGB", (w, h), pal.container)
        card.paste(fitted, (box[0], box[1]))
        card = Image.blend(card, Image.new("RGB", (w, h), (0, 0, 0)), _IMAGE_VEIL / 255)
        ink, ink_variant = _LIGHT_TEXT, (235, 235, 240)
        chip_bg, chip_fg = _LIGHT_TEXT, _DARK_TEXT
        avatar_fill, avatar_letter = (255, 255, 255), _DARK_TEXT
    else:
        card = Image.new("RGB", (w, h), pal.container)
        shapes = ImageDraw.Draw(card, "RGBA")
        shapes.ellipse((w - 420 * k, -170 * k, w + 120 * k, 370 * k), fill=pal.primary + (46,))
        shapes.ellipse((w - 250 * k, 190 * k, w - 40 * k, 400 * k), fill=pal.primary + (30,))
        ink, ink_variant = pal.on_container, pal.on_variant
        chip_bg, chip_fg = pal.primary, pal.on_primary
        avatar_fill, avatar_letter = pal.primary, pal.on_primary
    image.paste(card, (0, 0), card_mask)

    # Avatar: surface ring over a soft shadow.
    diameter = AVATAR_SIZE * k
    ring = _RING * k
    cx, cy = AVATAR_CX * k, h // 2
    ring_box = (cx - diameter // 2 - ring, cy - diameter // 2 - ring,
                cx + diameter // 2 + ring, cy + diameter // 2 + ring)
    disc = Image.new("L", (w, h), 0)
    ImageDraw.Draw(disc).ellipse(ring_box, fill=255)
    _shadow(image, disc, blur=7 * k, opacity=90, dy=5 * k, color=(0, 0, 0))
    image.paste(Image.new("RGB", (w, h), pal.surface), (0, 0), disc)
    face = _avatar_face(avatar, name, diameter, avatar_fill, avatar_letter)
    face_mask = Image.new("L", (diameter, diameter), 0)
    ImageDraw.Draw(face_mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    image.paste(face.convert("RGB"), (ring_box[0] + ring, ring_box[1] + ring), face_mask)

    # Text stack, left aligned and vertically centred: chip, name, line of text.
    draw = ImageDraw.Draw(image, "RGBA")
    x = _TEXT_X * k
    max_width = (WIDTH - _TEXT_RIGHT_MARGIN) * k - x
    name_font, shown_name = _fit_font(draw, name, _NAME_MAX_PX * k, max_width, _MIN_FONT_PX * k)
    text_font = shown_text = None
    if text:
        text_font, shown_text = _fit_font(draw, text, _TEXT_MAX_PX * k, max_width, _MIN_FONT_PX * k)
    heights = ([_CHIP_H * k] if label else []) + [72 * k] + ([40 * k] if text else [])
    gap = _STACK_GAP * k
    top = cy - (sum(heights) + gap * (len(heights) - 1)) // 2
    if label:
        chip_font = _load_font(_LABEL_PX * k)
        chip_w = round(draw.textlength(label, font=chip_font)) + 2 * _LABEL_PAD * k
        chip_h = _CHIP_H * k
        draw.rounded_rectangle((x, top, x + chip_w, top + chip_h), chip_h // 2, fill=chip_bg)
        draw.text((x + chip_w / 2, top + chip_h / 2), label, font=chip_font,
                  fill=chip_fg, anchor="mm")
        top += chip_h + gap
    draw.text((x, top + 36 * k), shown_name, font=name_font, fill=ink, anchor="lm")
    top += 72 * k + gap
    if text:
        draw.text((x, top + 20 * k), shown_text, font=text_font, fill=ink_variant, anchor="lm")

    out = io.BytesIO()
    image.resize((WIDTH, HEIGHT), Image.LANCZOS).save(out, format="PNG")
    return out.getvalue()
