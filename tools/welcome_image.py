"""Welcome image — the picture attached to a welcome message. Pure.

One banner (:data:`WIDTH` x :data:`HEIGHT`): the member's round avatar, their
name and a short line of text, on a background that is either a preset colour,
a custom colour or an uploaded picture. Nothing here knows Discord or the
database: callers hand over bytes and get bytes back, and run the CPU-bound
functions through ``asyncio.to_thread``.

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

AVATAR_SIZE = 180
_AVATAR_TOP = 28
_RING = 6
_NAME_Y = 252
_TEXT_Y = 312
_NAME_MAX_PX = 56
_TEXT_MAX_PX = 34
_MIN_FONT_PX = 22
_SIDE_MARGIN = 48

#: How dark the veil over an uploaded picture is (0-255): keeps white text legible.
_IMAGE_VEIL = 120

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


def _fit_font(draw, text: str, max_px: int, max_width: int):
    """Largest font (down to ``_MIN_FONT_PX``) whose ``text`` fits ``max_width``.

    When even the smallest size is too wide the text is cut with an ellipsis.
    """
    size = max_px
    while size >= _MIN_FONT_PX:
        font = _load_font(size)
        if draw.textlength(text, font=font) <= max_width:
            return font, text
        size -= 2
    font = _load_font(_MIN_FONT_PX)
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


def _background_canvas(background: Background):
    """``(canvas, text colour, veiled)`` for a colour or a stored picture."""
    from PIL import Image, ImageOps
    from .image_ops import open_image

    if isinstance(background, (bytes, bytearray)):
        img = open_image(bytes(background))
        try:
            img.load()
            canvas = ImageOps.fit(img.convert("RGB"), (WIDTH, HEIGHT), Image.LANCZOS)
        finally:
            img.close()
        veil = Image.new("RGB", canvas.size, (0, 0, 0))
        canvas = Image.blend(canvas, veil, _IMAGE_VEIL / 255)
        return canvas, _LIGHT_TEXT
    rgb = tuple(background)
    return Image.new("RGB", (WIDTH, HEIGHT), rgb), text_color_for(rgb)


def _avatar_layer(avatar: Optional[bytes], name: str, ring: RGB, fill: RGB):
    """The round avatar (or a lettered placeholder), ring included, as RGBA."""
    from PIL import Image, ImageDraw

    diameter = AVATAR_SIZE
    scale = 4  # supersampling: smooth circle edges
    total = diameter + 2 * _RING

    picture = None
    if avatar:
        try:
            from .image_ops import open_image
            src = open_image(avatar)
            try:
                src.load()
                picture = src.convert("RGBA").resize((diameter, diameter), Image.LANCZOS)
            finally:
                src.close()
        except Exception:  # noqa: BLE001 - a bad avatar must not cost the banner
            picture = None

    if picture is None:
        picture = Image.new("RGBA", (diameter, diameter), fill + (255,))
        letter = (name[:1] or "?").upper()
        draw = ImageDraw.Draw(picture)
        draw.text((diameter / 2, diameter / 2), letter, font=_load_font(88),
                  fill=ring + (255,), anchor="mm")

    mask = Image.new("L", (total * scale, total * scale), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.ellipse((0, 0, total * scale - 1, total * scale - 1), fill=255)
    inner = Image.new("L", (total * scale, total * scale), 0)
    ImageDraw.Draw(inner).ellipse(
        (_RING * scale, _RING * scale,
         (total - _RING) * scale - 1, (total - _RING) * scale - 1), fill=255)
    mask = mask.resize((total, total), Image.LANCZOS)
    inner = inner.resize((total, total), Image.LANCZOS)

    layer = Image.new("RGBA", (total, total), ring + (255,))
    layer.putalpha(mask)
    face = Image.new("RGBA", (total, total), (0, 0, 0, 0))
    face.paste(picture, (_RING, _RING))
    face.putalpha(Image.composite(face.getchannel("A"), Image.new("L", face.size, 0), inner))
    layer.alpha_composite(face)
    return layer


def render_welcome_image(*, name: str, text: str = "",
                         avatar: Optional[bytes] = None,
                         background: Background = BACKGROUND_PRESETS[DEFAULT_PRESET]) -> bytes:
    """The welcome banner, as PNG bytes.

    ``background`` is an ``(r, g, b)`` tuple or the bytes of a stored picture
    (:func:`prepare_background`). A missing or broken ``avatar`` is replaced by
    the first letter of ``name``. CPU-bound: run it with ``asyncio.to_thread``.
    Raises :class:`MediaError` when a picture background cannot be read.
    """
    from PIL import Image, ImageDraw

    try:
        canvas, ink = _background_canvas(background)
    except MediaError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MediaError("unreadable") from exc

    name = clean_text(name, limit=64) or "…"
    text = clean_text(text, limit=120)

    image = canvas.convert("RGBA")
    # Placeholder disc: a shade away from the background, readable letter.
    fill = _DARK_TEXT if ink == _LIGHT_TEXT else _LIGHT_TEXT
    fill = tuple(int(0.25 * f + 0.75 * c) for f, c in zip(fill, canvas.getpixel((WIDTH // 2, HEIGHT // 2))))
    avatar_layer = _avatar_layer(avatar, name, ink, fill)  # ring in the text colour
    image.alpha_composite(
        avatar_layer, ((WIDTH - avatar_layer.width) // 2, _AVATAR_TOP - _RING))

    draw = ImageDraw.Draw(image)
    max_width = WIDTH - 2 * _SIDE_MARGIN
    font, shown = _fit_font(draw, name, _NAME_MAX_PX, max_width)
    draw.text((WIDTH / 2, _NAME_Y), shown, font=font, fill=ink + (255,), anchor="mm")
    if text:
        font, shown = _fit_font(draw, text, _TEXT_MAX_PX, max_width)
        draw.text((WIDTH / 2, _TEXT_Y), shown, font=font, fill=ink + (230,), anchor="mm")

    out = io.BytesIO()
    image.convert("RGB").save(out, format="PNG")
    return out.getvalue()
