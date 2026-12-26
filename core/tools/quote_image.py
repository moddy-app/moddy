"""The "Quote as image" card (pure: Pillow only, no Discord, no I/O).

The author's avatar in black and white fading into the dark, the quote on the
right; the GIF is the same card with film grain moving over the picture.
CPU-bound: call through ``asyncio.to_thread``. See docs/features/QUOTE_IMAGE.md.
"""

from __future__ import annotations

import io
import random
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .image_ops import open_image
from .quote_text import Emoji, Piece, pieces
from .welcome_image import TEXT_FONT_PATH, _covered, _load_font, clean_text, writable_name

WIDTH, HEIGHT = 1200, 630
PANEL = 520                 # width of the avatar side
GIF_FRAMES = 20
GIF_FRAME_MS = 100
_GRAIN_DOTS = 3600

_CENTER = PANEL + (WIDTH - PANEL) // 2
_TEXT_WIDTH = WIDTH - PANEL - 100
_TEXT_HEIGHT = 360
_MAX_SIZE, _MIN_SIZE = 52, 24
_LINE = 1.3


class UnsupportedText(ValueError):
    """The font cannot write some of the letters: dropping them would misquote."""


@dataclass(frozen=True)
class Quote:
    content: str                  # already cleaned (quote_text.clean_content)
    display_name: str
    username: str
    date: str
    guild_name: str = ""
    avatar: Optional[bytes] = None
    #: url -> picture, for the emojis of :func:`emoji_urls`.
    emojis: Dict[str, bytes] = field(default_factory=dict)


#: A word is what a line never cuts: letters and emojis touching each other.
Word = List[Piece]


def emoji_urls(content: str) -> List[str]:
    """The pictures to download before :func:`render`."""
    found = [p.url for p in pieces(content, drawable=_covered) if isinstance(p, Emoji)]
    return list(dict.fromkeys(found))


def _checked(value: str) -> str:
    """Refuses a letter the font lacks, drops an unknown symbol."""
    out = []
    for char in unicodedata.normalize("NFKC", value):
        if char.isspace() or _covered(char):
            out.append(char)
        elif unicodedata.category(char)[0] in "LNM":
            raise UnsupportedText(char)
    return "".join(out)


def _paragraphs(quote: Quote, decoded: Dict[str, object]) -> List[List[Word]]:
    paragraphs: List[List[Word]] = [[]]
    word: Word = []

    def end() -> None:
        nonlocal word
        if word:
            paragraphs[-1].append(word)
            word = []

    for piece in pieces(quote.content, drawable=_covered):
        if isinstance(piece, Emoji):
            if piece.url in decoded:
                word.append(piece)
                continue
            piece = piece.fallback
        for index, line in enumerate(_checked(piece).split("\n")):
            if index:
                end()
                paragraphs.append([])
            for position, part in enumerate(line.split(" ")):
                if position:
                    end()
                if part:
                    word.append(part)
    end()
    if not any(paragraphs):
        raise UnsupportedText("")
    # The quotation marks stick to the first and last words.
    words = [p for p in paragraphs if p]
    words[0][0] = ["“", *words[0][0]]
    words[-1][-1] = [*words[-1][-1], "”"]
    return paragraphs


class _Measure:
    def __init__(self, draw, size: int):
        self.draw, self.size = draw, size
        self.font = _load_font(size, TEXT_FONT_PATH)
        self.emoji = round(size * 1.15)
        self.space = draw.textlength(" ", font=self.font)

    def piece(self, piece: Piece) -> float:
        if isinstance(piece, Emoji):
            return self.emoji
        return self.draw.textlength(piece, font=self.font)

    def word(self, word: Word) -> float:
        return sum(self.piece(p) for p in word)

    def split(self, word: Word) -> List[Word]:
        """A word wider than a whole line (a link, a long laugh), in slices."""
        slices: List[Word] = [[]]
        width = 0.0
        for piece in word:
            units = [piece] if isinstance(piece, Emoji) else list(piece)
            for unit in units:
                size = self.piece(unit)
                if slices[-1] and width + size > _TEXT_WIDTH:
                    slices.append([])
                    width = 0.0
                slices[-1].append(unit)
                width += size
        return [_joined(part) for part in slices]

    def lines(self, paragraphs: List[List[Word]]) -> List[List[Word]]:
        lines: List[List[Word]] = []
        for paragraph in paragraphs:
            line: List[Word] = []
            width = 0.0
            for word in paragraph:
                for part in self.split(word) if self.word(word) > _TEXT_WIDTH else [word]:
                    size = self.word(part)
                    if line and width + self.space + size > _TEXT_WIDTH:
                        lines.append(line)
                        line, width = [], 0.0
                    width += size + (self.space if line else 0)
                    line.append(part)
            lines.append(line)        # empty for a blank line of the message
        return lines


def _joined(word: Word) -> Word:
    """Single letters glued back into strings, so kerning applies."""
    out: Word = []
    for piece in word:
        if isinstance(piece, str) and out and isinstance(out[-1], str):
            out[-1] += piece
        else:
            out.append(piece)
    return out


def _fit(draw, paragraphs) -> Tuple[_Measure, List[List[Word]]]:
    """The largest size at which the quote fits; at the smallest one it is cut."""
    for size in range(_MAX_SIZE, _MIN_SIZE - 1, -2):
        measure = _Measure(draw, size)
        lines = measure.lines(paragraphs)
        if len(lines) * size * _LINE <= _TEXT_HEIGHT:
            return measure, lines
    keep = int(_TEXT_HEIGHT // (measure.size * _LINE))
    lines = lines[:keep]
    last = lines[-1]
    end: Word = ["…”"]
    while last and (sum(measure.word(w) for w in last) + measure.space * len(last)
                    + measure.word(end) > _TEXT_WIDTH):
        last.pop()
    lines[-1] = [*last[:-1], [*last[-1], *end]] if last else [end]
    return measure, lines


def _decode(raw: Optional[bytes]):
    if not raw:
        return None
    try:
        image = open_image(raw)
        try:
            image.load()
            return image.convert("RGBA")
        finally:
            image.close()
    except Exception:  # noqa: BLE001 - a bad picture must not cost the quote
        return None


def _panel(avatar):
    """The avatar side: black and white, a light at the top left, then the night."""
    from PIL import Image, ImageEnhance, ImageOps

    black = Image.new("RGBA", (PANEL, HEIGHT), (0, 0, 0, 255))
    if avatar is None:
        picture = Image.new("RGB", (PANEL, HEIGHT), (42, 42, 42))
    else:
        flat = Image.alpha_composite(Image.new("RGBA", avatar.size, (42, 42, 42, 255)), avatar)
        picture = ImageOps.fit(flat.convert("RGB"), (PANEL, HEIGHT), Image.LANCZOS)
        picture = ImageEnhance.Contrast(picture.convert("L")).enhance(1.35).convert("RGB")
    panel = picture.convert("RGBA")

    reach = int(PANEL * 1.1)
    light = Image.radial_gradient("L").resize((reach * 2, reach * 2), Image.BICUBIC)
    # 0 at the centre of Pillow's gradient, 180 on the sides of its square.
    light = light.point(lambda v: max(0, int(89 * (1 - v / 180))))
    mask = Image.new("L", panel.size, 0)
    mask.paste(light, (-reach, -reach))
    panel.paste((255, 255, 255, 255), (0, 0), mask)

    start = int(PANEL * 0.35)
    fade = Image.new("L", (PANEL, 1), 0)
    for x in range(start, PANEL):
        fade.putpixel((x, 0), min(255, round(255 * (x - start) / (PANEL - 1 - start))))
    panel.paste(black, (0, 0), fade.resize(panel.size))
    return panel


def _one_line(draw, text: str, size: int):
    font = _load_font(size, TEXT_FONT_PATH)
    if draw.textlength(text, font=font) <= _TEXT_WIDTH:
        return font, text
    while text and draw.textlength(text + "…", font=font) > _TEXT_WIDTH:
        text = text[:-1]
    return font, text.rstrip() + "…"


def render(quote: Quote) -> bytes:
    """The card as a PNG. Raises :class:`UnsupportedText`."""
    from PIL import Image, ImageDraw

    decoded = {url: picture for url, raw in quote.emojis.items()
               if (picture := _decode(raw)) is not None}
    card = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 255))
    card.paste(_panel(_decode(quote.avatar)), (0, 0))
    draw = ImageDraw.Draw(card)

    measure, lines = _fit(draw, _paragraphs(quote, decoded))
    step = measure.size * _LINE
    # A little above the middle, to leave the signature its room.
    y = max(20.0, (HEIGHT - len(lines) * step) / 2 - 40)
    ascent, descent = measure.font.getmetrics()
    for line in lines:
        x = _CENTER - (sum(measure.word(w) for w in line)
                       + measure.space * max(0, len(line) - 1)) / 2
        for word in line:
            for piece in word:
                if isinstance(piece, Emoji):
                    picture = decoded[piece.url].resize((measure.emoji,) * 2, Image.LANCZOS)
                    top = round(y + (ascent + descent - measure.emoji) / 2)
                    card.alpha_composite(picture, (round(x), top))
                else:
                    draw.text((x, y), piece, font=measure.font, fill=(255, 255, 255, 255))
                x += measure.piece(piece)
            x += measure.space
        y += step

    name = writable_name(quote.display_name, quote.username)
    guild = clean_text(quote.guild_name, limit=60)
    signature = f"- {name}{f' | {guild}' if guild else ''} , {quote.date}"
    for text, size, colour, gap in ((signature, 22, (255, 255, 255, 255), 74),
                                    (f"@{clean_text(quote.username, limit=40)}", 20,
                                     (128, 128, 128, 255), 34)):
        font, text = _one_line(draw, text, size)
        draw.text((_CENTER, y + gap), text, font=font, fill=colour, anchor="mm")
        y += gap

    out = io.BytesIO()
    card.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def animate(png: bytes, *, seed: int = 0, frames: int = GIF_FRAMES) -> bytes:
    """The card of :func:`render` with film grain over the picture, looping."""
    from PIL import Image, ImageDraw

    source = open_image(png)
    try:
        base = source.convert("RGB")
    finally:
        source.close()
    if base.size != (WIDTH, HEIGHT):
        raise ValueError("not a quote card")

    rng = random.Random(seed)
    images = []
    palette = None
    for _ in range(frames):
        frame = base.copy()
        draw = ImageDraw.Draw(frame, "RGBA")
        for _ in range(_GRAIN_DOTS):
            shade = rng.choice((0, 255))
            draw.point((rng.randrange(PANEL), rng.randrange(HEIGHT)),
                       fill=(shade, shade, shade, rng.randrange(31)))
        # One palette, and the first frame mapped to it like the others:
        # what the grain does not touch stays still.
        palette = palette or frame.quantize(colors=256, dither=Image.Dither.NONE)
        images.append(frame.quantize(palette=palette, dither=Image.Dither.NONE))

    out = io.BytesIO()
    images[0].save(out, format="GIF", save_all=True, append_images=images[1:],
                   duration=GIF_FRAME_MS, loop=0)
    return out.getvalue()
