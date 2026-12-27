"""The staff hierarchy as a picture: the same chart as the dashboard (Pillow, pure).

``layout`` is the port of ``components/kit/hierarchy-layout.ts`` and the colours
are those of its dark theme: change both sides together.
"""

from __future__ import annotations

import io
import math
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

RGB = Tuple[int, int, int]

_FONTS = Path(__file__).resolve().parents[2] / "assets" / "fonts"
CARD, ROW, COLUMN, GAP, POLE_TOP, PAD = 272, 56, 316, 16, 52, 20
#: Space around the chart, and the width under which a small chart is centred
#: (Discord stretches every picture to the width of the message).
_MARGIN, _MIN_WIDTH = 24, 640
_MAX_PIXELS = 6_000_000

BACKGROUND: RGB = (10, 12, 17)
_CARD: RGB = (21, 25, 32)
_TEXT: RGB = (250, 250, 250)
_MUTED: RGB = (170, 176, 187)
_WARNING: RGB = (245, 190, 90)
_SELECTED: RGB = (91, 140, 255)
#: Poles without a colour of their own, by position (same list as the dashboard).
POLE_COLORS = (0x22A566, 0x2F74E6, 0xD9553B, 0x8A56D8, 0xC98A0E)
_NO_COLOR: RGB = (153, 170, 181)


class GradeInfo(NamedTuple):
    name: str
    color: int = 0
    count: Optional[int] = None
    warning: str = ""


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #

class Layout(NamedTuple):
    cards: List[Tuple[int, float, float]]                    # rows, x, y
    rows: List[Tuple[str, float, float, bool]]               # grade id, x, y, follows
    wires: List[Tuple[float, ...]]                           # Bézier: four points
    poles: List[Tuple[str, float, float, float, float, bool]]  # pole id, x, y, w, h, empty
    x: float
    y: float
    width: float
    height: float


def _curve(x1: float, y1: float, x2: float, y2: float) -> Tuple[float, ...]:
    middle = (x1 + x2) / 2
    return x1, y1, middle, y1, middle, y2, x2, y2


def layout(config: Dict[str, Any]) -> Layout:
    """Automatic, or free as soon as a card was put somewhere by hand."""
    if any("x" in l for l in config["ladders"]):
        return _free_layout(config)
    return _auto_layout(config)


def _auto_layout(config: Dict[str, Any]) -> Layout:
    ladders = config["ladders"]
    known = {g["id"] for l in ladders for g in l["grades"]}
    cards, rows, wires, poles = [], [], [], []
    done = set()
    right = 0.0

    def group(items):
        groups: List[Tuple[Optional[str], list]] = []
        for ladder in items:
            same = next((g for g in groups if g[0] == ladder["pole_id"]), None)
            if same:
                same[1].append(ladder)
            else:
                groups.append((ladder["pole_id"], [ladder]))
        return groups

    def kids(ladder):
        return group([l for g in ladder["grades"] for l in ladders
                      if l["manager_grade_id"] == g["id"]])

    def own(ladder):
        return len(ladder["grades"]) * ROW

    def groups_height(groups, parent):
        total = max(len(groups) - 1, 0) * GAP
        for pole, items in groups:
            total += sum(map(height, items)) + (len(items) - 1) * GAP
            if pole and pole != parent:
                total += POLE_TOP + PAD
        return total

    def height(ladder):
        return max(own(ladder), groups_height(kids(ladder), ladder["pole_id"]))

    def place_groups(groups, x, y, parent, origin):
        for pole, items in groups:
            start, boxed = y, bool(pole) and pole != parent
            if boxed:
                y += POLE_TOP
            for i, ladder in enumerate(items):
                y += GAP if i else 0
                place(ladder, x, y, origin.get(ladder["manager_grade_id"]))
                y += height(ladder)
            if boxed:
                y += PAD
                poles.append((pole, x - PAD, start, y - start, False))
            y += GAP

    def place(ladder, x, top, from_y=None):
        nonlocal right
        if ladder["id"] in done:
            return
        done.add(ladder["id"])
        total = height(ladder)
        y = top + (total - own(ladder)) / 2
        right = max(right, x + CARD)
        cards.append((len(ladder["grades"]), x, y))
        rows.extend((g["id"], x, y + i * ROW, i > 0) for i, g in enumerate(ladder["grades"]))
        if from_y is not None:
            wires.append(_curve(x - COLUMN + CARD, from_y, x, y + own(ladder) / 2))
        groups = kids(ladder)
        place_groups(groups, x + COLUMN,
                     top + (total - groups_height(groups, ladder["pole_id"])) / 2,
                     ladder["pole_id"],
                     {g["id"]: y + i * ROW + ROW / 2 for i, g in enumerate(ladder["grades"])})

    roots = group([l for l in ladders if l["manager_grade_id"] not in known])
    bottom = groups_height(roots, None)
    place_groups(roots, PAD if any(pole for pole, _ in roots) else 0, 0, None, {})
    used = {l["pole_id"] for l in ladders}
    for pole in config["poles"]:
        if pole["id"] not in used:
            y = bottom + GAP if bottom else 0
            poles.append((pole["id"], 0, y, POLE_TOP + ROW, True))
            bottom = y + POLE_TOP + ROW
            right = max(right, CARD + PAD)
    edge = right + PAD
    boxes = [(pole, x, y, edge - x, h, empty) for pole, x, y, h, empty in poles]
    return Layout(cards, rows, wires, boxes, 0, 0, edge if poles else right, bottom)


def _overlap(a, b, gap: float) -> bool:
    return (a[0] < b[0] + b[2] + gap and b[0] < a[0] + a[2] + gap
            and a[1] < b[1] + b[3] + gap and b[1] < a[1] + a[3] + gap)


def _frames(ladders, placed) -> List[Any]:
    """(pole, members, box) of every branch of a pole: its cards, and the poles
    inside it, which come after it (drawn over it)."""
    owner = {g["id"]: l for l in ladders for g in l["grades"]}

    def parent(ladder):
        return owner.get(ladder["manager_grade_id"])

    frames: List[Any] = []
    seen = set()

    def surround(roots, pole):
        inside, members, at = [], [], len(frames)
        frames.append(None)

        def visit(ladder):
            if ladder["id"] in seen:
                return
            seen.add(ladder["id"])
            members.append(ladder["id"])
            inside.append(placed[ladder["id"]])
            under = [l for l in ladders if parent(l) is ladder and l["id"] not in seen]
            for child in under:
                if child["pole_id"] == pole:
                    visit(child)
            for other in dict.fromkeys(l["pole_id"] for l in under):
                if other and other != pole:
                    _, nested, box = surround([l for l in under if l["pole_id"] == other], other)
                    inside.append(box)
                    members.extend(nested)

        for root in roots:
            visit(root)
        x, y = min(b[0] for b in inside) - PAD, min(b[1] for b in inside) - POLE_TOP
        frames[at] = (pole, members, (x, y, max(b[0] + b[2] for b in inside) + PAD - x,
                                      max(b[1] + b[3] for b in inside) + PAD - y))
        return frames[at]

    def depth(ladder):
        level = 0
        while (ladder := parent(ladder)) and level < 50:
            level += 1
        return level

    starts = [l for l in ladders if l["pole_id"]
              and (parent(l) or {}).get("pole_id") != l["pole_id"]]
    for ladder in sorted(starts, key=depth):
        if ladder["id"] not in seen:
            surround([l for l in starts if l["pole_id"] == ladder["pole_id"]
                      and parent(l) is parent(ladder) and l["id"] not in seen], ladder["pole_id"])
    return frames


def _spread(ladders, placed) -> None:
    """Nothing overlaps: the lower of two blocks (a card, or a pole with all it
    holds) goes down. Port of ``spread``; the dashboard saves clean positions, so
    this only acts after a change made from ``/config``."""
    for _ in range(300):
        frames = _frames(ladders, placed)
        units = [(members, box, True) for _, members, box in frames]
        units += [([l["id"]], placed[l["id"]], False) for l in ladders]

        def container(unit):
            own = set(unit[0])
            around = [i for i, f in enumerate(frames) if own <= set(f[1])
                      and (not unit[2] or len(f[1]) > len(own))]
            return min(around, key=lambda i: len(frames[i][1]), default=None)

        units = sorted(((u, container(u)) for u in units), key=lambda pair: pair[0][1][1])
        hit = next(((a, b) for i, (a, inside) in enumerate(units) for b, other in units[i + 1:]
                    if inside == other and _overlap(a[1], b[1], GAP - 1)), None)
        if hit is None:
            return
        upper, lower = hit
        down = upper[1][1] + upper[1][3] + GAP - lower[1][1]
        for ident in lower[0]:
            x, y, w, h = placed[ident]
            placed[ident] = (x, y + down, w, h)


def _free_layout(config: Dict[str, Any]) -> Layout:
    """Every card where it was put; the new ones next to their manager."""
    ladders = config["ladders"]
    owner = {g["id"]: (l, i) for l in ladders for i, g in enumerate(l["grades"])}

    def parent(ladder):
        return owner.get(ladder["manager_grade_id"], (None, 0))[0]

    def rows_height(ladder):
        return len(ladder["grades"]) * ROW

    # ladder id -> x, y, w, h
    placed = {l["id"]: (l["x"], l["y"], CARD, rows_height(l)) for l in ladders if "x" in l}
    waiting = [l for l in ladders if l["id"] not in placed]
    while waiting:
        ladder = next((l for l in waiting if not parent(l) or parent(l)["id"] in placed),
                      waiting[0])
        waiting.remove(ladder)
        around = list(placed.values())
        above = placed.get(parent(ladder)["id"]) if parent(ladder) else None
        x = above[0] + COLUMN if above else min(b[0] for b in around)
        y = above[1] if above else max(b[1] + b[3] for b in around) + PAD * 3
        h = rows_height(ladder)
        while True:
            hit = next((b for b in around if abs(b[0] - x) < CARD + GAP - 1
                        and y < b[1] + b[3] + GAP - 1 and b[1] < y + h + GAP - 1), None)
            if hit is None:
                break
            y = hit[1] + hit[3] + GAP
        placed[ladder["id"]] = (x, y, CARD, h)

    _spread(ladders, placed)
    wires, detour = [], float("inf")
    for ladder in ladders:
        manager = parent(ladder)
        if manager is None or manager is ladder:
            continue
        ax, ay, aw, ah = placed[manager["id"]]
        bx, by, bw, bh = placed[ladder["id"]]
        if bx < ax + aw and ax < bx + bw:            # one under the other
            start, stop = sorted((ax + aw / 2, bx + bw / 2))
            between = any(c[0] < stop and start < c[0] + c[2] and min(ay, by) < c[1] < max(ay, by)
                          for i, c in placed.items() if i not in (manager["id"], ladder["id"]))
            if ax == bx or between:                  # around, by the left
                y1 = ay + owner[ladder["manager_grade_id"]][1] * ROW + ROW / 2
                y2 = by + bh / 2
                detour = min(detour, ax - 36, bx - 36)
                wires.append((ax, y1, ax - 44, y1, bx - 44, y2, bx, y2))
                continue
            top, end = (ay + ah, by) if by > ay else (ay, by + bh)
            middle = (top + end) / 2
            wires.append((ax + aw / 2, top, ax + aw / 2, middle, bx + bw / 2, middle,
                          bx + bw / 2, end))
        else:
            right = bx >= ax + aw
            wires.append(_curve(ax + aw if right else ax,
                                ay + owner[ladder["manager_grade_id"]][1] * ROW + ROW / 2,
                                bx if right else bx + bw, by + bh / 2))

    poles = [(pole, *box, False) for pole, _, box in _frames(ladders, placed)]
    boxes = [*placed.values(), *(p[1:5] for p in poles)]
    left, top = min(detour, *(b[0] for b in boxes)), min(b[1] for b in boxes)
    right, bottom = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    used = {l["pole_id"] for l in ladders}
    for pole in config["poles"]:
        if pole["id"] not in used:
            poles.append((pole["id"], left, bottom + GAP, CARD + 2 * PAD, POLE_TOP + ROW, True))
            bottom += GAP + POLE_TOP + ROW
            right = max(right, left + CARD + 2 * PAD)
    cards = [(len(l["grades"]), *placed[l["id"]][:2]) for l in ladders]
    rows = [(g["id"], placed[l["id"]][0], placed[l["id"]][1] + i * ROW, i > 0)
            for l in ladders for i, g in enumerate(l["grades"])]
    return Layout(cards, rows, wires, poles, left, top, right - left, bottom - top)


# --------------------------------------------------------------------------- #
# Colours and texts
# --------------------------------------------------------------------------- #

def _rgb(value: int) -> RGB:
    return (value >> 16 & 255, value >> 8 & 255, value & 255)


def _oklab(color: RGB) -> Tuple[float, ...]:
    r, g, b = (c / 255 / 12.92 if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in color)
    l = math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m = math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s = math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
    return (0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s)


def mix(color: RGB, other: RGB, share: float) -> RGB:
    """CSS ``color-mix(in oklab, color share, other)``."""
    lab = [a * share + b * (1 - share) for a, b in zip(_oklab(color), _oklab(other))]
    l = (lab[0] + 0.3963377774 * lab[1] + 0.2158037573 * lab[2]) ** 3
    m = (lab[0] - 0.1055613458 * lab[1] - 0.0638541728 * lab[2]) ** 3
    s = (lab[0] - 0.0894841775 * lab[1] - 1.291485548 * lab[2]) ** 3
    linear = (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
              -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
              -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s)
    return tuple(round(255 * min(1, max(0, 12.92 * c if c <= 0.0031308  # type: ignore[return-value]
                                        else 1.055 * c ** (1 / 2.4) - 0.055))) for c in linear)


def _over(color: RGB, back: RGB, alpha: float) -> RGB:
    return tuple(round(c * alpha + b * (1 - alpha))  # type: ignore[return-value]
                 for c, b in zip(color, back))


@lru_cache(maxsize=16)
def _font(name: str, size: int):
    try:
        return ImageFont.truetype(str(_FONTS / f"GoogleSans-{name}.ttf"), size)
    except OSError:
        return ImageFont.load_default(size)


@lru_cache(maxsize=2048)
def _drawable(char: str) -> bool:
    font = _font("Medium", 32)
    missing = font.getmask("\U0010fffe")
    mask = font.getmask(char)
    return bool(mask.getbbox()) and (mask.size, bytes(mask)) != (missing.size, bytes(missing))


def writable(name: str) -> str:
    """``name`` as the font can write it: emojis dropped, fancy letters made plain."""
    plain = unicodedata.normalize("NFKC", name)
    kept = "".join(c for c in plain if c.isspace() or _drawable(c))
    return " ".join(kept.split()).strip("|・-–—•· ") or "—"


def _fit(text: str, font, width: float) -> str:
    if font.getlength(text) <= width:
        return text
    while text and font.getlength(text + "…") > width:
        text = text[:-1]
    return text.rstrip() + "…"


# --------------------------------------------------------------------------- #
# Drawing
# --------------------------------------------------------------------------- #

def render(config: Dict[str, Any], grades: Dict[str, GradeInfo], *,
           selected: Optional[str] = None, empty_pole: str = "") -> bytes:
    """The chart as a PNG. ``config`` is normalized, ``grades`` by grade id."""
    plan = layout(config)
    width = max(plan.width + 2 * _MARGIN, _MIN_WIDTH)
    height = plan.height + 2 * _MARGIN
    scale = min(2.0, math.sqrt(_MAX_PIXELS / (width * height)))
    left, top = (width - plan.width) / 2 - plan.x, _MARGIN - plan.y
    image = Image.new("RGB", (round(width * scale), round(height * scale)), BACKGROUND)
    draw = ImageDraw.Draw(image)

    def sx(x: float) -> float:
        return (x + left) * scale

    def sy(y: float) -> float:
        return (y + top) * scale

    def shape(x, y, w, h, radius, fill, outline=None):
        """A rounded rectangle with smooth corners (drawn four times as big)."""
        size = (max(1, round(w * scale)), max(1, round(h * scale)))
        r = round(radius * scale)
        corner = Image.new("L", (r * 8, r * 8))
        ImageDraw.Draw(corner).ellipse((0, 0, r * 8 - 1, r * 8 - 1), fill=255)
        corner = corner.resize((r * 2, r * 2), Image.LANCZOS)
        mask = Image.new("L", size, 255)
        for cx, cy in ((0, 0), (1, 0), (0, 1), (1, 1)):
            mask.paste(corner.crop((cx * r, cy * r, cx * r + r, cy * r + r)),
                       (cx * (size[0] - r), cy * (size[1] - r)))
        image.paste(outline or fill, (round(sx(x)), round(sy(y))), mask)
        if outline:
            shape(x + 2, y + 2, w - 4, h - 4, radius - 2, fill)

    def text(x, y, value, name, size, fill, anchor="lm"):
        draw.text((sx(x), sy(y)), value, font=_font(name, round(size * scale)), fill=fill,
                  anchor=anchor)

    by_id = {p["id"]: (p, i) for i, p in enumerate(config["poles"])}
    # Outer rectangles first: a pole inside another one is drawn over it.
    for pole_id, x, y, w, h, empty in sorted(plan.poles, key=lambda p: -p[3] * p[4]):
        pole, index = by_id.get(pole_id, ({"name": "", "color": None}, 0))
        color = _rgb(POLE_COLORS[index % len(POLE_COLORS)] if pole["color"] is None
                     else pole["color"])
        shape(x, y, w, h, 26, mix(color, BACKGROUND, 0.14))
        name = _fit(writable(pole["name"]), _font("Medium", round(16 * scale)), (w - 40) * scale)
        text(x + 20, y + 26, name, "Medium", 16, mix(color, _TEXT, 0.5))
        if empty and empty_pole:
            text(x + 20, y + POLE_TOP + 12, empty_pole, "Regular", 15, _MUTED)

    for wire in plan.wires:
        # Drawn four times as big on its own mask, for a smooth curve.
        xs, ys = wire[::2], wire[1::2]
        x0, y0 = round(sx(min(xs))) - 4, round(sy(min(ys))) - 4
        size = (round(sx(max(xs))) + 4 - x0, round(sy(max(ys))) + 4 - y0)
        points = []
        for step in range(65):
            t = step / 64
            weights = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3)
            points.append((4 * (sx(sum(w * v for w, v in zip(weights, xs))) - x0),
                           4 * (sy(sum(w * v for w, v in zip(weights, ys))) - y0)))
        mask = Image.new("L", (size[0] * 4, size[1] * 4))
        ImageDraw.Draw(mask).line(points, fill=255, width=max(4, round(8 * scale)), joint="curve")
        image.paste(_over(_TEXT, BACKGROUND, 0.28), (x0, y0), mask.reduce(4))

    for count, x, y in plan.cards:
        shape(x, y, CARD, count * ROW, 22, _CARD)
    for grade_id, x, y, _ in plan.rows:
        if grade_id == selected:
            shape(x, y, CARD, ROW, 22, _over(_SELECTED, _CARD, 0.16), _SELECTED)
    for grade_id, x, y, follows in plan.rows:
        if follows:
            draw.rectangle((sx(x + 21), sy(y - ROW / 2 + 9), sx(x + 23), sy(y + ROW / 2 - 9)),
                           fill=_over(_TEXT, _CARD, 0.22))
    for grade_id, x, y, _ in plan.rows:
        grade = grades.get(grade_id) or GradeInfo("—")
        centre, room = y + ROW / 2, CARD - 40 - 16
        shape(x + 16, centre - 6, 12, 12, 6, _rgb(grade.color) if grade.color else _NO_COLOR)
        if grade.count is not None:
            text(x + CARD - 16, centre, str(grade.count), "Regular", 16, _MUTED, "rm")
            room -= _font("Regular", 16).getlength(str(grade.count)) + 12
        name = _fit(writable(grade.name), _font("Medium", round(16 * scale)), room * scale)
        text(x + 40, centre - (9 if grade.warning else 0), name, "Medium", 16, _TEXT)
        if grade.warning:
            line = _fit(grade.warning, _font("Regular", round(13 * scale)), room * scale)
            text(x + 40, centre + 11, line, "Regular", 13, mix(_WARNING, _TEXT, 0.7))

    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()
