"""Welcome image — the picture attached to a welcome message. Pure.

One banner (:data:`WIDTH` x :data:`HEIGHT`) with rounded transparent corners: the
newcomer's avatar, their name and one line of text, in one of the :data:`STYLES`:

* ``glow`` (default) — the look of the other Moddy cards (levels, economy): dark,
  lit by the accent colour and the blurred avatar, a glowing ring and its badge;
* ``simple`` — one plain colour, the avatar, the text, nothing else;
* ``centered`` — the avatar above the text, everything in the middle;
* ``portrait`` — the avatar fills the left side, cut by a slanted edge.

The accent is the server's colour, or the liveliest colour of the uploaded
background, which then fills the card, darkened. A style is one ``_draw_*``
function listed in ``_PAINTERS``. Nothing here knows Discord or the database:
callers hand over bytes and get bytes back, and run the CPU-bound functions
through ``asyncio.to_thread``.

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
import math
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional, Tuple, Union

from .media_errors import MediaError

RGB = Tuple[int, int, int]

# --------------------------------------------------------------------------- #
# Geometry and limits
# --------------------------------------------------------------------------- #

WIDTH = 1200
HEIGHT = 420

#: Largest upload we agree to download from Discord (the safe decoder itself
#: tolerates more; this keeps a config click from pulling tens of megabytes).
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
#: Quality of the stored background JPEG: well under 250 kB for a photo.
STORED_QUALITY = 85

# Same geometry as the level card.
_RADIUS = 44
_CENTER = (212, 210)
_RING = 158
_RING_WIDTH = 18
_TEXT_X = 428
_TEXT_RIGHT = WIDTH - 64
_NAME_PX, _NAME_MIN_PX = 76, 40
_TEXT_PX, _TEXT_MIN_PX = 38, 26
_BADGE_PX, _BADGE_MIN_PX = 30, 18
_BADGE_MAX_WIDTH = 230
#: Everything is drawn at this multiple, then scaled down (smooth shapes).
_SCALE = 2
#: How dark an uploaded picture is made: white text stays readable on it.
_IMAGE_SHADE = 0.58

# --------------------------------------------------------------------------- #
# Styles and backgrounds
# --------------------------------------------------------------------------- #

#: Values stored in the config; the first one is the default.
STYLES = ("glow", "simple", "centered", "portrait")
DEFAULT_STYLE = STYLES[0]

BG_PRESET = "preset"
BG_COLOR = "color"
BG_IMAGE = "image"
#: The colour comes from each newcomer's own avatar.
BG_AVATAR = "avatar"
BACKGROUND_TYPES = (BG_PRESET, BG_COLOR, BG_IMAGE, BG_AVATAR)

#: Preset name -> colour. The names are values stored in the config (dashboard);
#: ``/config`` offers a colour picker instead.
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

_BASE: RGB = (20, 21, 27)
_WHITE: RGB = (255, 255, 255)
_MUTED: RGB = (186, 189, 201)

_FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"
FONT_PATH = _FONTS / "Inter-Bold.otf"          # name, badge
TEXT_FONT_PATH = _FONTS / "Inter-Medium.ttf"   # line of text


def int_to_rgb(value: int) -> RGB:
    """``0xRRGGBB`` -> ``(r, g, b)``."""
    return ((value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF)


def preset_rgb(name: Optional[str]) -> RGB:
    """Colour of a preset; an unknown name falls back to the default one."""
    return BACKGROUND_PRESETS.get(name or "", BACKGROUND_PRESETS[DEFAULT_PRESET])


def _luminance(rgb: RGB) -> float:
    """Perceived brightness, 0 .. 255."""
    r, g, b = rgb
    return 0.299 * r + 0.587 * g + 0.114 * b


def _mix(a: RGB, b: RGB, amount: float) -> RGB:
    return tuple(round(x + (y - x) * amount) for x, y in zip(a, b))  # type: ignore[return-value]


def readable(color: RGB) -> RGB:
    """``color`` lightened until it stands out on the dark card."""
    r, g, b = color
    while _luminance((r, g, b)) < 150:
        r, g, b = (min(255, c + (255 - c) // 8 + 1) for c in (r, g, b))
    return r, g, b


def lively_color(picture) -> Optional[RGB]:
    """The most vivid colour that really fills a part of ``picture``
    (``None`` for a grey one)."""
    reduced = picture.convert("RGB").resize((48, 48)).quantize(8)
    colors, best, best_score = reduced.getpalette(), None, 0.0
    for count, index in reduced.getcolors():
        color = tuple(colors[index * 3:index * 3 + 3])
        _, saturation, value = colorsys.rgb_to_hsv(*(c / 255 for c in color))
        if saturation < 0.25 or value < 0.25:
            continue
        score = math.sqrt(count) * saturation * value
        if score > best_score:
            best, best_score = color, score
    return best


def _vivid(color: RGB) -> RGB:
    """The same hue, bright enough to light a card (a dark avatar is common)."""
    hue, saturation, value = colorsys.rgb_to_hsv(*(c / 255 for c in color))
    return tuple(round(c * 255) for c in colorsys.hsv_to_rgb(  # type: ignore[return-value]
        hue, max(saturation, 0.5), max(value, 0.8)))


# --------------------------------------------------------------------------- #
# Text
# --------------------------------------------------------------------------- #

_CUSTOM_EMOJI_RE = re.compile(r"<a?:\w{1,32}:\d{15,25}>")
_SPACES_RE = re.compile(r"\s+")


def _load_font(size: int, path: Optional[Path] = None):
    """Inter (Bold unless told otherwise), Pillow's built-in font without it."""
    from PIL import ImageFont
    try:
        return ImageFont.truetype(str(path or FONT_PATH), size)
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


def writable_name(name: Optional[str], fallback: Optional[str] = None) -> str:
    """``name`` as the font can write it: fancy letters become plain ones and
    emojis are dropped. ``fallback`` (the username, always plain) when a real
    letter is beyond the font, half a name being worse than none."""
    plain = unicodedata.normalize("NFKC", _CUSTOM_EMOJI_RE.sub("", name or ""))
    spare = clean_text(fallback, limit=64)
    if spare and any(ch.isalnum() and not _covered(ch) for ch in plain):
        return spare
    return clean_text(plain, limit=64) or spare or "…"


def _fit_font(draw, text: str, max_px: int, max_width: int, min_px: int,
              path: Optional[Path] = None):
    """Largest font (down to ``min_px``) whose ``text`` fits ``max_width``.

    When even the smallest size is too wide the text is cut with an ellipsis.
    """
    size = max_px
    while size >= min_px:
        font = _load_font(size, path)
        if draw.textlength(text, font=font) <= max_width:
            return font, text
        size -= 2
    font = _load_font(min_px, path)
    while text and draw.textlength(text + "…", font=font) > max_width:
        text = text[:-1]
    return font, (text.rstrip() + "…") if text else ""


def _two_lines(draw, text: str, font, max_width: int) -> Optional[Tuple[str, str]]:
    """``text`` cut at the space that balances two lines best, or ``None``."""
    words, best = text.split(" "), None
    for cut in range(1, len(words)):
        pair = " ".join(words[:cut]), " ".join(words[cut:])
        widest = max(draw.textlength(line, font=font) for line in pair)
        if widest <= max_width and (best is None or widest < best[0]):
            best = widest, pair
    return best[1] if best else None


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
            # Transparency would turn black in a JPEG: flatten it on the card's base.
            base = Image.new("RGB", frame.size, _BASE)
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


def _decode(raw: bytes, mode: str):
    from .image_ops import open_image

    img = open_image(raw)
    try:
        img.load()
        return img.convert(mode)
    finally:
        img.close()


def _decode_avatar(raw: Optional[bytes]):
    if not raw:
        return None
    try:
        return _decode(raw, "RGBA")
    except Exception:  # noqa: BLE001 - a bad avatar must not cost the banner
        return None


def _halo(size, center: Tuple[int, int], radius: int, strength: int):
    """A round light: a mask at ``strength`` in the middle, 0 at ``radius``."""
    from PIL import Image

    # Eased (smoothstep), so that neither its centre nor its edge can be seen.
    def ease(v: int) -> int:
        x = max(0.0, 1 - v / 180)   # 180: the gradient on the sides of its square
        return int(strength * x * x * (3 - 2 * x))

    light = Image.radial_gradient("L").point(ease).resize((radius * 2, radius * 2),
                                                          Image.BICUBIC)
    mask = Image.new("L", size, 0)
    mask.paste(light, (center[0] - radius, center[1] - radius))
    return mask


def _scenery(size, avatar, accent: RGB, center: Tuple[int, int], *, veil: int = 70):
    """Deep and dark: the blurred avatar, tinted by the accent colour, which
    also lights the surroundings of ``center``. ``veil`` darkens the rest, the
    text must stay readable. Built small, then enlarged: all of it is blurred."""
    from PIL import Image, ImageEnhance, ImageFilter

    k = 4
    w, h = WIDTH // k, HEIGHT // k
    base = Image.new("RGB", (w, h), _mix(_BASE, accent, 0.26))
    if avatar is not None:
        flat = Image.new("RGB", avatar.size, accent)
        flat.paste(avatar, mask=avatar.getchannel("A"))
        top = (w - h) // 2
        cover = flat.resize((w, w), Image.LANCZOS).filter(ImageFilter.GaussianBlur(26))
        cover = ImageEnhance.Color(cover.crop((0, top, w, top + h))).enhance(1.4)
        base = Image.blend(base, cover, 0.30)
    base = Image.composite(Image.new("RGB", (w, h), _BASE), base,
                           Image.new("L", (w, h), veil))
    spot = (center[0] // k, center[1] // k)
    base = Image.composite(Image.new("RGB", (w, h), accent), base,
                           _halo((w, h), spot, 560 // k, 150))
    return base.resize(size, Image.BICUBIC)


def _ripples(card, center: Tuple[int, int], first: int, *, step: int = 74,
             count: int = 6) -> None:
    """Thin circles spreading from the avatar, fainter and fainter."""
    from PIL import Image, ImageDraw

    s, layer = _SCALE, Image.new("RGBA", card.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for index in range(count):
        r = (first + index * step) * s
        x, y = center[0] * s, center[1] * s
        draw.ellipse((x - r, y - r, x + r, y + r), width=2 * s,
                     outline=(255, 255, 255, round(30 * (1 - index / count))))
    card.alpha_composite(layer)


def _drop_shadow(card, center: Tuple[int, int], radius: int, strength: int = 110) -> None:
    """A soft shadow under a disc of ``radius``, so that it stands off the card."""
    from PIL import Image, ImageDraw, ImageFilter

    small = Image.new("L", (WIDTH // 4, HEIGHT // 4), 0)
    x, y, r = center[0] / 4, (center[1] + 10) / 4, radius / 4
    ImageDraw.Draw(small).ellipse((x - r, y - r, x + r, y + r), fill=strength)
    mask = small.filter(ImageFilter.GaussianBlur(5)).resize(card.size, Image.BICUBIC)
    card.paste(Image.new("RGB", card.size, (0, 0, 0)), mask=mask)


def _portrait(avatar, side: int, name: str, accent: RGB):
    """The avatar as an opaque square; the first letter of the name without one."""
    from PIL import Image, ImageDraw

    if avatar is None:
        square = Image.new("RGBA", (side, side), _mix(_BASE, accent, 0.55) + (255,))
        initial = next((c for c in name if c.isalnum()), "?").upper()
        ImageDraw.Draw(square).text((side / 2, side / 2), initial,
                                    font=_load_font(round(side * 0.46)), fill=_WHITE, anchor="mm")
    else:
        square = Image.new("RGBA", (side, side), _mix(_BASE, _WHITE, 0.12) + (255,))
        square.alpha_composite(avatar.resize((side, side), Image.LANCZOS))
    return square


def _avatar_disc(avatar, diameter: int, name: str, accent: RGB):
    from PIL import Image, ImageDraw

    disc = _portrait(avatar, diameter, name, accent)
    mask = Image.new("L", disc.size, 0)
    ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    disc.putalpha(mask)
    return disc


@dataclass(frozen=True)
class _Content:
    """What every style draws, already cleaned."""

    name: str
    text: str
    label: str
    face: object                 # RGBA avatar, or None
    seed: RGB                    # the colour that was asked for
    accent: RGB                  # the same, readable on a dark card
    picture: object = None       # the uploaded background, darkened, or None


def _border(card) -> None:
    """A thin line of light along the edge of a dark card."""
    from PIL import Image, ImageDraw

    s, veil = _SCALE, Image.new("RGBA", card.size, (0, 0, 0, 0))
    ImageDraw.Draw(veil).rounded_rectangle(
        (s, s, card.width - s - 1, card.height - s - 1), _RADIUS * s,
        outline=(255, 255, 255, 30), width=2 * s)
    card.alpha_composite(veil)


def _write(draw, content: _Content, x: int, y: int, room: int, *, centered: bool = False,
           name_px: int = _NAME_PX, name_color: RGB = _WHITE, text_color: RGB = _MUTED,
           label_color: Optional[RGB] = None) -> None:
    """The name and, under it, the line of text (two when it is long), as one
    block centred on ``y``. With ``label_color`` the label is written on top."""
    s, wide = _SCALE, room * _SCALE
    lines = []   # (text, font, colour, line height, space above)
    if content.label and label_color:
        font, shown = _fit_font(draw, content.label, _BADGE_PX * s, wide, _BADGE_MIN_PX * s)
        lines.append((shown, font, label_color, font.size, 0))
    font, shown = _fit_font(draw, content.name, name_px * s, wide, _NAME_MIN_PX * s)
    lines.append((shown, font, name_color, font.size, 14 * s))
    if content.text:
        full = _load_font(_TEXT_PX * s, TEXT_FONT_PATH)
        halves = None
        if draw.textlength(content.text, font=full) > wide * 1.12:
            full = _load_font((_TEXT_PX - 4) * s, TEXT_FONT_PATH)
            halves = _two_lines(draw, content.text, full, wide)
        if halves:
            lines += [(line, full, text_color, full.size, gap * s)
                      for line, gap in zip(halves, (18, 8))]
        else:
            font, shown = _fit_font(draw, content.text, _TEXT_PX * s, wide,
                                    _TEXT_MIN_PX * s, TEXT_FONT_PATH)
            lines.append((shown, font, text_color, font.size, 18 * s))
    height = sum(line[3] + line[4] for line in lines) - lines[0][4]
    top = y * s - height / 2 - lines[0][4]
    for shown, font, color, tall, gap in lines:
        top += gap
        draw.text((x * s, top + tall / 2), shown, font=font, fill=color,
                  anchor="mm" if centered else "lm")
        top += tall


def _draw_glow(size, content: _Content):
    from PIL import Image, ImageDraw, ImageFilter

    s, accent = _SCALE, content.accent
    card = (content.picture
            or _scenery(size, content.face, content.seed, _CENTER)).convert("RGBA")
    _ripples(card, _CENTER, _RING + 52)
    scene = card.copy()   # what shows through the gap around the badge

    # The pane under the ring is on its own layer, to stay translucent.
    cx, cy, r, width = _CENTER[0] * s, _CENTER[1] * s, _RING * s, _RING_WIDTH * s
    ring_box = (cx - r, cy - r, cx + r, cy + r)
    veil = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(veil).ellipse(ring_box, fill=(0, 0, 0, 90))
    card.alpha_composite(veil)
    _border(card)

    # The ring: a soft glow, then a gradient, lighter at the top.
    ring = Image.new("L", size, 0)
    ImageDraw.Draw(ring).ellipse(ring_box, outline=255, width=width)
    halo = ring.resize((WIDTH // 4, HEIGHT // 4)).filter(ImageFilter.GaussianBlur(5))
    card.paste(Image.new("RGB", size, accent),
               mask=halo.resize(size).point(lambda v: int(v * 0.55)))
    gradient = Image.linear_gradient("L").resize((r * 2, r * 2))
    colors = Image.new("RGB", size, accent)
    colors.paste(Image.composite(Image.new("RGB", gradient.size, accent),
                                 Image.new("RGB", gradient.size, _mix(accent, _WHITE, 0.45)),
                                 gradient), (cx - r, cy - r))
    card.paste(colors, mask=ring)
    inner = r - width - 10 * s
    card.alpha_composite(_avatar_disc(content.face, inner * 2, content.name, accent),
                         (cx - inner, cy - inner))

    draw = ImageDraw.Draw(card)
    if content.label:   # at the foot of the ring, which is cut around it
        font, shown = _fit_font(draw, content.label, _BADGE_PX * s, _BADGE_MAX_WIDTH * s,
                                _BADGE_MIN_PX * s)
        half = max(46 * s, round(draw.textlength(shown, font=font) / 2) + 22 * s)
        top, gap = (_CENTER[1] + _RING - 34) * s, 6 * s
        cut = Image.new("L", size, 0)
        ImageDraw.Draw(cut).rounded_rectangle(
            (cx - half - gap, top - gap, cx + half + gap, top + 52 * s + gap), 32 * s, fill=255)
        card.paste(scene, mask=cut)
        draw.rounded_rectangle((cx - half, top, cx + half, top + 52 * s), 26 * s, fill=accent)
        draw.text((cx, top + 26 * s), shown, font=font,
                  fill=_BASE if _luminance(accent) > 120 else _WHITE, anchor="mm")
    _write(draw, content, _TEXT_X, _CENTER[1], _TEXT_RIGHT - _TEXT_X)
    return card


def _draw_simple(size, content: _Content):
    from PIL import Image, ImageDraw

    s, seed = _SCALE, content.seed
    if content.picture is not None:
        card, ink, muted = content.picture.convert("RGBA"), _WHITE, _mix(_WHITE, _BASE, 0.18)
    else:
        card = Image.new("RGBA", size, seed + (255,))
        ink = _BASE if _luminance(seed) > 150 else _WHITE
        muted = _mix(ink, seed, 0.22)
    center, r = (216, HEIGHT // 2), 128
    _drop_shadow(card, center, r + 12, 70)
    draw = ImageDraw.Draw(card)
    cx, cy, edge = center[0] * s, center[1] * s, (r + 12) * s
    draw.ellipse((cx - edge, cy - edge, cx + edge, cy + edge), fill=_WHITE)
    card.alpha_composite(_avatar_disc(content.face, r * 2 * s, content.name, seed),
                         (cx - r * s, cy - r * s))
    _write(draw, content, 412, center[1], _TEXT_RIGHT - 412, name_color=ink, text_color=muted)
    return card


def _draw_centered(size, content: _Content):
    from PIL import ImageDraw

    s, center, r = _SCALE, (WIDTH // 2, 140), 88
    card = (content.picture
            or _scenery(size, content.face, content.seed, center)).convert("RGBA")
    _ripples(card, center, r + 44, step=62, count=8)
    _border(card)
    _drop_shadow(card, center, r + 10)
    draw = ImageDraw.Draw(card)
    cx, cy, edge = center[0] * s, center[1] * s, (r + 10) * s
    draw.ellipse((cx - edge, cy - edge, cx + edge, cy + edge), fill=content.accent)
    card.alpha_composite(_avatar_disc(content.face, r * 2 * s, content.name, content.accent),
                         (cx - r * s, cy - r * s))
    _write(draw, content, center[0], 324, WIDTH - 160, centered=True, name_px=64)
    return card


def _draw_portrait(size, content: _Content):
    from PIL import Image, ImageDraw

    s, side = _SCALE, size[1]
    card = (content.picture
            or _scenery(size, content.face, content.seed, (430, 210))).convert("RGBA")
    # The avatar is cut by a slanted edge, underlined by the accent colour.
    top, foot, stripe = 436 * s, 352 * s, 12 * s
    ImageDraw.Draw(card).polygon(
        ((0, 0), (top + stripe, 0), (foot + stripe, side), (0, side)), fill=content.accent)
    square = _portrait(content.face, 436 * s, content.name, content.accent)
    square = square.crop((0, 8 * s, 436 * s, 8 * s + side))
    mask = Image.new("L", square.size, 0)
    ImageDraw.Draw(mask).polygon(((0, 0), (top, 0), (foot, side), (0, side)), fill=255)
    card.paste(square, (0, 0), mask)
    _border(card)
    _write(ImageDraw.Draw(card), content, 492, HEIGHT // 2, _TEXT_RIGHT - 492,
           label_color=content.accent)
    return card


_PAINTERS = {"glow": _draw_glow, "simple": _draw_simple,
             "centered": _draw_centered, "portrait": _draw_portrait}


def render_welcome_image(*, name: str, text: str = "", label: str = "",
                         avatar: Optional[bytes] = None,
                         background: Background = BACKGROUND_PRESETS[DEFAULT_PRESET],
                         username: str = "", style: str = DEFAULT_STYLE,
                         avatar_color: bool = False) -> bytes:
    """The welcome banner, as PNG bytes.

    ``background`` is the ``(r, g, b)`` colour of the card, or the bytes of a
    stored picture (:func:`prepare_background`), which fills it. ``style`` is
    one of :data:`STYLES` (an unknown one is the default). ``label`` is a small
    badge (the caller translates it; empty = none), only drawn by the ``glow``
    and ``portrait`` styles. ``username`` replaces a ``name`` the font cannot
    write. ``avatar_color`` takes the colour from the avatar itself (``background``
    is then the spare one, for a grey or missing avatar). A missing or broken ``avatar`` becomes the first letter of the name.
    CPU-bound: run it with ``asyncio.to_thread``. Raises :class:`MediaError`
    when a picture background cannot be read.
    """
    from PIL import Image, ImageDraw, ImageOps

    size = (WIDTH * _SCALE, HEIGHT * _SCALE)
    face, picture = _decode_avatar(avatar), None
    if isinstance(background, (bytes, bytearray)):
        try:
            picture = _decode(bytes(background), "RGB")
        except MediaError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise MediaError("unreadable") from exc
        found = lively_color(picture)
        seed: RGB = _vivid(found) if found else _WHITE
        picture = Image.blend(ImageOps.fit(picture, size, Image.BICUBIC),
                              Image.new("RGB", size, _BASE), _IMAGE_SHADE)
    else:
        seed = tuple(background)  # type: ignore[assignment]
        if avatar_color and face is not None:
            flat = Image.new("RGBA", face.size, _BASE + (255,))
            flat.alpha_composite(face)
            found = lively_color(flat)
            seed = _vivid(found) if found else seed

    card = _PAINTERS.get(style, _PAINTERS[DEFAULT_STYLE])(size, _Content(
        name=writable_name(name, username), text=clean_text(text, limit=120),
        label=clean_text(label, limit=24), face=face,
        seed=seed, accent=readable(seed), picture=picture))

    # Rounded corners last, so that nothing spills over them.
    corners = Image.new("L", size, 0)
    ImageDraw.Draw(corners).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1),
                                              _RADIUS * _SCALE, fill=255)
    card.putalpha(corners)
    out = io.BytesIO()
    card.resize((WIDTH, HEIGHT), Image.LANCZOS).save(out, format="PNG")
    return out.getvalue()
