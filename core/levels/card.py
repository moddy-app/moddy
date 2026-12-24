"""The level card: a picture of where a member stands (Pillow, no Discord).

The card takes its colours from the member: their avatar, blurred, lights the
background, and the accent is their role colour or the liveliest colour of the
avatar. The ring around the avatar *is* the progress towards the next level.
"""

from __future__ import annotations

import colorsys
import io
import math
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import List, NamedTuple, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

RGB = Tuple[int, int, int]

FONT_PATH = Path(__file__).resolve().parents[2] / "assets" / "fonts" / "Inter-Bold.otf"

WIDTH, HEIGHT = 1200, 420
#: Transparent room right of the card in a message. Discord has no size setting:
#: it fits the whole file in 550 px, so the card shows 440 px wide and stays sharp.
MARGIN = 300
_SCALE = 2                       # drawn twice as big, then reduced: smooth curves
_RADIUS = 44
_BASE: RGB = (20, 21, 27)
_WHITE: RGB = (255, 255, 255)
_MUTED: RGB = (186, 189, 201)
DEFAULT_ACCENT: RGB = (88, 101, 242)
#: The first three ranks have their own metal.
MEDALS = {1: (255, 205, 77), 2: (206, 214, 226), 3: (232, 154, 98)}

_CENTER, _RING, _RING_WIDTH = (212, 210), 158, 18
_LEFT, _RIGHT = 428, WIDTH - 64


#: Size of a server's own background, cropped to the shape of the card.
BACKGROUND_SIZE = (WIDTH, HEIGHT)
#: How dark a server's image is made, so that the texts stay readable.
SHADES = {"light": 0.42, "medium": 0.58, "strong": 0.74}


class Stat(NamedTuple):
    label: str
    value: str
    color: RGB = _WHITE


# --------------------------------------------------------------------------- #
# Colours
# --------------------------------------------------------------------------- #

def _luminance(color: RGB) -> float:
    r, g, b = color
    return 0.299 * r + 0.587 * g + 0.114 * b


def readable(color: RGB) -> RGB:
    """``color`` lightened until it stands out on the dark card."""
    r, g, b = color
    while _luminance((r, g, b)) < 150:
        r, g, b = (min(255, c + (255 - c) // 8 + 1) for c in (r, g, b))
    return r, g, b


def _mix(a: RGB, b: RGB, amount: float) -> RGB:
    return tuple(round(x + (y - x) * amount) for x, y in zip(a, b))  # type: ignore[return-value]


def lively_color(picture: Image.Image) -> Optional[RGB]:
    """The most vivid colour that really fills a part of the avatar.
    ``None`` for a grey picture."""
    small = picture.convert("RGBA").resize((48, 48))
    flat = Image.new("RGB", small.size, _BASE)
    flat.paste(small, mask=small.getchannel("A"))
    reduced = flat.quantize(8)
    palette, best, best_score = reduced.getpalette(), None, 0.0
    for count, index in reduced.getcolors():
        color = tuple(palette[index * 3:index * 3 + 3])
        _, saturation, value = colorsys.rgb_to_hsv(*(c / 255 for c in color))
        if saturation < 0.25 or value < 0.25:
            continue
        score = math.sqrt(count) * saturation * value
        if score > best_score:
            best, best_score = color, score
    return best


# --------------------------------------------------------------------------- #
# Text
# --------------------------------------------------------------------------- #

@lru_cache(maxsize=32)
def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_PATH), size * _SCALE)


@lru_cache(maxsize=2048)
def _drawable(char: str) -> bool:
    font = _font(20)
    mask, missing = font.getmask(char), font.getmask("\U0010ffff")
    return (mask.size, bytes(mask)) != (missing.size, bytes(missing))


def writable_name(name: str, fallback: str) -> str:
    """``name`` as the font can write it: fancy letters (``𝓙𝓾𝓵𝓮𝓼``) become plain
    ones, emojis are dropped. ``fallback`` (the username, always plain ASCII)
    when a letter is beyond the font, half a name being worse than none."""
    plain = "".join(c for c in unicodedata.normalize("NFKC", name)
                    if unicodedata.category(c) not in ("Cf", "Mn", "Me", "Cc"))
    kept = []
    for char in plain:
        if char.isspace() or _drawable(char):
            kept.append(char)
        elif char.isalnum():
            return fallback
    return " ".join("".join(kept).split()) or fallback


class _Pen:
    """Text placed in card units, whatever the drawing scale."""

    def __init__(self, image: Image.Image):
        self.draw = ImageDraw.Draw(image)

    @staticmethod
    def width(text: str, size: int) -> float:
        return _font(size).getlength(text) / _SCALE

    def write(self, x: float, y: float, text: str, size: int, fill: RGB,
              anchor: str = "ls") -> float:
        self.draw.text((x * _SCALE, y * _SCALE), text, font=_font(size), fill=fill,
                       anchor=anchor)
        return self.width(text, size)

    def fit(self, text: str, size: int, smallest: int, room: float) -> Tuple[str, int]:
        """Smaller first, cut with an ellipsis only when that is not enough."""
        while size > smallest and self.width(text, size) > room:
            size -= 2
        if self.width(text, size) > room:
            while text and self.width(text.rstrip() + "…", size) > room:
                text = text[:-1]
            text = text.rstrip() + "…"
        return text, size


# --------------------------------------------------------------------------- #
# Layers
# --------------------------------------------------------------------------- #

def _open(avatar: Optional[bytes]) -> Optional[Image.Image]:
    if not avatar:
        return None
    try:
        return Image.open(io.BytesIO(avatar)).convert("RGBA")
    except Exception:  # noqa: BLE001 - an unreadable avatar never costs the card
        return None


def _background(size: Tuple[int, int], picture: Optional[Image.Image], accent: RGB) -> Image.Image:
    """Deep and dark, lit from the avatar's side. Built small, then enlarged:
    everything here is blurred anyway."""
    w, h = WIDTH // 8, HEIGHT // 8
    base = Image.new("RGB", (w, h), _BASE)
    if picture is not None:
        flat = Image.new("RGB", picture.size, accent)
        flat.paste(picture, mask=picture.getchannel("A"))
        cover = flat.resize((w, w), Image.Resampling.LANCZOS)
        top = (w - h) // 2
        cover = cover.crop((0, top, w, top + h)).filter(ImageFilter.GaussianBlur(9))
        base = Image.blend(base, ImageEnhance.Color(cover).enhance(1.3), 0.34)

    glow = Image.new("L", (w, h), 0)
    cx, cy = _CENTER[0] / 8, _CENTER[1] / 8
    ImageDraw.Draw(glow).ellipse((cx - 34, cy - 34, cx + 34, cy + 34), fill=120)
    glow = glow.filter(ImageFilter.GaussianBlur(16))
    base = Image.composite(Image.new("RGB", (w, h), accent), base, glow)

    # Darker towards the texts: white must stay readable over any avatar.
    shade = Image.linear_gradient("L").rotate(90).resize((w, h)).point(
        lambda v: 70 + int(v * 0.42))
    base = Image.composite(Image.new("RGB", (w, h), _BASE), base, shade)
    return base.resize(size, Image.Resampling.BICUBIC).convert("RGBA")


def prepare_background(frame: Image.Image) -> bytes:
    """A decoded picture, cropped and re-encoded for storage (JPEG, ~100 KB)."""
    flat = Image.new("RGB", frame.size, _BASE)
    flat.paste(frame, mask=frame.getchannel("A") if frame.mode == "RGBA" else None)
    out = io.BytesIO()
    ImageOps.fit(flat, BACKGROUND_SIZE, Image.Resampling.LANCZOS).save(
        out, format="JPEG", quality=88, optimize=True)
    return out.getvalue()


def _image_background(size: Tuple[int, int], picture: Image.Image, shade: float) -> Image.Image:
    cover = ImageOps.fit(picture.convert("RGB"), size, Image.Resampling.BICUBIC)
    return Image.blend(cover, Image.new("RGB", size, _BASE), shade).convert("RGBA")


def _ring(size: Tuple[int, int], ratio: float, accent: RGB) -> Tuple[Image.Image, Image.Image]:
    """``(progress mask, colours)`` of the ring, rounded at both ends."""
    s = _SCALE
    cx, cy, r, width = _CENTER[0] * s, _CENTER[1] * s, _RING * s, _RING_WIDTH * s
    mask = Image.new("L", size, 0)
    if ratio > 0:
        draw = ImageDraw.Draw(mask)
        end = -90 + 360 * ratio
        draw.arc((cx - r, cy - r, cx + r, cy + r), -90, end, fill=255, width=width)
        for angle in (-90, end):
            x = cx + (r - width / 2) * math.cos(math.radians(angle))
            y = cy + (r - width / 2) * math.sin(math.radians(angle))
            draw.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=255)
    # Lighter at the top, the plain accent at the bottom.
    gradient = Image.linear_gradient("L").resize((r * 2, r * 2))
    disc = Image.composite(Image.new("RGB", gradient.size, accent),
                           Image.new("RGB", gradient.size, _mix(accent, _WHITE, 0.45)), gradient)
    colors = Image.new("RGB", size, accent)
    colors.paste(disc, (cx - r, cy - r))
    return mask, colors


def _avatar(picture: Optional[Image.Image], diameter: int, name: str,
            accent: RGB) -> Image.Image:
    """The avatar as a disc; the member's initial when there is none."""
    if picture is None:
        disc = Image.new("RGBA", (diameter, diameter), _mix(_BASE, accent, 0.55) + (255,))
        initial = next((c for c in name if c.isalnum()), "?").upper()
        ImageDraw.Draw(disc).text((diameter / 2, diameter / 2), initial, font=_font(120),
                                  fill=_WHITE, anchor="mm")
    else:
        disc = Image.new("RGBA", (diameter, diameter), _mix(_BASE, _WHITE, 0.12) + (255,))
        disc.alpha_composite(picture.resize((diameter, diameter), Image.Resampling.LANCZOS))
    mask = Image.new("L", disc.size, 0)
    ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    disc.putalpha(mask)
    return disc


# --------------------------------------------------------------------------- #
# The card
# --------------------------------------------------------------------------- #

def render(*, name: str, username: str, stats: List[Stat], ratio: float, badge: str,
           footer: str, accent: Optional[RGB] = None, avatar: Optional[bytes] = None,
           background: Optional[bytes] = None, shade: str = "medium",
           plain: bool = False, show_username: bool = True,
           icon: Optional[bytes] = None, title: str = "", margin: int = 0) -> bytes:
    """The card as PNG. CPU-bound: call it through ``asyncio.to_thread``.

    ``stats`` go from left to right, all the same size, the first one in the accent
    colour; ``badge`` sits on the ring (the percentage; ``icon``, a small
    picture, takes its place when given), ``footer`` under the figures. ``accent`` ``None``: taken from the picture behind the texts.

    ``title`` (the name of the level) goes under the member's name, before the username.

    ``margin``: see :data:`MARGIN`.

    Behind everything: ``background`` (a server's image, darkened by
    ``shade``), else the accent alone (``plain``), else the blurred avatar.
    """
    s = _SCALE
    size = (WIDTH * s, HEIGHT * s)
    ratio = max(0.0, min(1.0, ratio))
    picture = _open(avatar)
    scenery = _open(background)
    if accent is None and (scenery or picture) is not None:
        accent = lively_color(scenery or picture)
    accent = readable(accent or DEFAULT_ACCENT)
    name = writable_name(name, username)

    if scenery is not None:
        image = _image_background(size, scenery, SHADES.get(shade, SHADES["medium"]))
    else:
        image = _background(size, None if plain else picture, accent)
    cx, cy, r, width = _CENTER[0] * s, _CENTER[1] * s, _RING * s, _RING_WIDTH * s

    scene = image.copy()   # what shows through the gap around the badge

    # Panes of light and shade: on their own layer, to stay translucent.
    veil = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(veil)
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(0, 0, 0, 90))
    draw.arc((cx - r, cy - r, cx + r, cy + r), 0, 360, fill=(255, 255, 255, 34), width=width)
    draw.rounded_rectangle((s, s, size[0] - s - 1, size[1] - s - 1), _RADIUS * s,
                           outline=(255, 255, 255, 30), width=2 * s)
    image.alpha_composite(veil)

    progress, colors = _ring(size, ratio, accent)
    small = progress.resize((WIDTH // 4, HEIGHT // 4)).filter(ImageFilter.GaussianBlur(5))
    image.paste(Image.new("RGB", size, accent), mask=small.resize(size).point(
        lambda v: int(v * 0.55)))
    image.paste(colors, mask=progress)

    inner = r - width - 10 * s
    image.alpha_composite(_avatar(picture, inner * 2, name, accent), (cx - inner, cy - inner))

    pen = _Pen(image)
    # The badge, at the foot of the ring, which is cut around it.
    cut = Image.new("L", size, 0)
    symbol = _open(icon)
    if symbol is not None:
        side = 92 * s
        symbol = ImageOps.contain(symbol, (side, side), Image.Resampling.LANCZOS)
        middle = (cx, cy + r - width // 2)
        reach = side // 2 + 8 * s
        ImageDraw.Draw(cut).ellipse((middle[0] - reach, middle[1] - reach, middle[0] + reach,
                                     middle[1] + reach), fill=255)
        image.paste(scene, mask=cut)
        image.alpha_composite(symbol, (middle[0] - symbol.width // 2,
                                       middle[1] - symbol.height // 2))
    elif badge:
        half = max(46.0, pen.width(badge, 30) / 2 + 22)
        top = _CENTER[1] + _RING - 34
        ImageDraw.Draw(cut).rounded_rectangle(
            ((_CENTER[0] - half - 6) * s, (top - 6) * s, (_CENTER[0] + half + 6) * s, (top + 58) * s),
            32 * s, fill=255)
        image.paste(scene, mask=cut)
        pen.draw.rounded_rectangle(
            ((_CENTER[0] - half) * s, top * s, (_CENTER[0] + half) * s, (top + 52) * s),
            26 * s, fill=accent)
        pen.write(_CENTER[0], top + 26, badge, 30,
                  _BASE if _luminance(accent) > 120 else _WHITE, "mm")

    # Who.
    handle = f"@{username}" if show_username and name.casefold() != username.casefold() else ""
    title = writable_name(title, "") if title else ""
    shown, name_size = pen.fit(name, 60, 40, _RIGHT - _LEFT)
    pen.write(_LEFT, 98 if title or handle else 118, shown, name_size, _WHITE)
    start: float = _LEFT
    if title:
        start += pen.write(start, 142, pen.fit(title, 32, 32, _RIGHT - _LEFT)[0], 32, accent)
        handle = f"  ·  {handle}" if handle else ""
    if handle and not (title and start + pen.width(handle, 32) > _RIGHT):   # never "@jul…"
        pen.write(start, 142, pen.fit(handle, 32, 32, _RIGHT - start)[0], 32, _MUTED)

    # The figures: spread over the width, closer together when they are long.
    def widths(value_size: int) -> List[float]:
        return [max(pen.width(stat.value, value_size), pen.width(stat.label, 30))
                for stat in stats]

    room, spaces = _RIGHT - _LEFT, max(1, len(stats) - 1)
    value_size = 76
    while value_size > 24 and sum(widths(value_size)) + 52 * spaces > room:
        value_size -= 2
    gap = max(52.0, min(116.0, (room - sum(widths(value_size))) / spaces))
    x: float = _LEFT
    for index, (stat, width) in enumerate(zip(stats, widths(value_size))):
        if index:
            pen.draw.rounded_rectangle(((x - gap / 2 - 1.5) * s, 190 * s,
                                        (x - gap / 2 + 1.5) * s, 302 * s), s,
                                       fill=_mix(_BASE, _WHITE, 0.28))
        pen.write(x, 210, stat.label, 30, _MUTED)
        pen.write(x, 296, stat.value, value_size, accent if index == 0 else stat.color)
        x += width + gap

    text, text_size = pen.fit(footer, 34, 26, _RIGHT - _LEFT)
    pen.write(_LEFT, 366, text, text_size, _WHITE)

    # Rounded corners last, so that nothing spills over them.
    corners = Image.new("L", size, 0)
    ImageDraw.Draw(corners).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), _RADIUS * s,
                                              fill=255)
    image.putalpha(ImageChops.multiply(image.getchannel("A"), corners))
    image = image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
    if margin:
        wide = Image.new("RGBA", (WIDTH + margin, HEIGHT), (0, 0, 0, 0))
        wide.paste(image)
        image = wide
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()
