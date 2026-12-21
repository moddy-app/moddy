"""Discord markdown -> HTML.

Follows the rules of Discord's own parser: headings (1-3), ``-#`` subtext,
block quotes, lists, code blocks, inline styles, spoilers, masked links,
mentions, timestamps, custom and Unicode emojis.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from .context import RenderContext
from .icons import CHANNEL_ICONS, icon

esc = html.escape

# -- block rules (tried at the start of a line) -----------------------------
_FENCE = re.compile(r"```(?:([a-zA-Z0-9_+\-.#]+)\n)?\n*(.+?)\n*```\n?", re.S)
_QUOTE_ALL = re.compile(r">>> ?(.+)", re.S)
_QUOTE = re.compile(r"(?:> [^\n]*(?:\n|$))+")
_HEADING = re.compile(r"(#{1,3}) +([^\n]+?)(?:\n|$)")
_SUBTEXT = re.compile(r"-# +([^\n]+?)(?:\n|$)")
_LIST_LINE = re.compile(r"( *)([-*]|\d{1,9}\.) +([^\n]+)")

# -- inline rules -----------------------------------------------------------
_ESCAPE = re.compile(r"\\([^0-9A-Za-z\s])")
_CODE = re.compile(r"(`+)(.*?[^`])\1(?!`)", re.S)
_CUSTOM_EMOJI = re.compile(r"<(a?):(\w{2,32}):(\d{15,21})>")
_USER = re.compile(r"<@!?(\d+)>")
_ROLE = re.compile(r"<@&(\d+)>")
_CHANNEL = re.compile(r"<#(\d+)>")
_COMMAND = re.compile(r"</([^:>]+):(\d+)>")
_NAVIGATION = re.compile(r"<id:(\w+)(?::\d+)?>")
_TIMESTAMP = re.compile(r"<t:(-?\d{1,14})(?::([tTdDfFRsS]))?>")
_AUTOLINK = re.compile(r"<(https?://[^\s>]+)>")
_URL = re.compile(r"https?://[^\s<]+[^<.,:;\"'\])\s]")
_LINK = re.compile(r"\[((?:\\.|[^\[\]\\]|\[[^\]]*\])+)\]\(\s*<?(https?://[^\s>]*?)>?"
                   r"(?:\s+[\"'](.*?)[\"'])?\s*\)", re.S)
_STRONG = re.compile(r"\*\*((?:\\.|[^\\])+?)\*\*(?!\*)", re.S)
_UNDERLINE = re.compile(r"__((?:\\.|[^\\])+?)__(?!_)", re.S)
_EM_UNDERSCORE = re.compile(r"_((?:__|\\.|[^\\_])+?)_(?!\w)", re.S)
_EM_STAR = re.compile(r"\*(?=\S)((?:\*\*|\s+(?:[^*\s]|\*\*)|[^\s*])+?)\*(?!\*)", re.S)
_STRIKE = re.compile(r"~~(.+?)~~(?!_)", re.S)
_SPOILER = re.compile(r"\|\|(.+?)\|\|", re.S)

#: Pictographs drawn as emojis on their own, symbols that need VS16, flags and
#: key caps, with skin tones and ZWJ sequences.
_PICTO = "[\U0001F000-\U0001F1E5\U0001F200-\U0001FAFF\u231A-\u23FF\u2600-\u27BF\u2B05-\u2B55]"
_UNICODE_EMOJI = re.compile(
    "(?:[\U0001F1E6-\U0001F1FF]{2}|[0-9#*]\ufe0f?\u20e3"
    f"|(?:{_PICTO}|[\u00a9\u00ae\u203c-\u3299](?=\ufe0f))\ufe0f?[\U0001F3FB-\U0001F3FF]?"
    f"(?:\u200d{_PICTO}\ufe0f?[\U0001F3FB-\U0001F3FF]?)*"
    "(?:[\U000E0020-\U000E007F]+)?)")
_ONLY_EMOJIS = re.compile(rf"(?:\s*(?:{_CUSTOM_EMOJI.pattern}|{_UNICODE_EMOJI.pattern})\s*){{1,30}}")


def remote_emojis(text: str) -> List[str]:
    """URLs of the emoji pictures ``text`` needs (to download them at once)."""
    from .assets import Assets
    urls = [Assets.emoji_url(m.group(3)) for m in _CUSTOM_EMOJI.finditer(text)]
    return urls + [Assets.twemoji_url(m.group(0)) for m in _UNICODE_EMOJI.finditer(text)]


def emoji_html(ctx: RenderContext, name: str, emoji_id: Optional[str] = None, cls: str = "") -> str:
    """One emoji, custom (``emoji_id``) or Unicode (``name`` is the character)."""
    if emoji_id:
        source = ctx.assets.custom_emoji(name, str(emoji_id))
        if source is None:
            return f'<span class="emoji missing {cls}" title="{esc(name)}">?</span>'
    else:
        source = ctx.assets.unicode_emoji(name)
        if source is None:
            return f'<span class="emoji text {cls}">{esc(name)}</span>'
    return f'<img class="emoji {cls}" alt="{esc(name)}" src="{source}">'


class Markdown:
    def __init__(self, ctx: RenderContext) -> None:
        self.ctx = ctx

    def render(self, text: str, *, jumbo: bool = False) -> str:
        """Full markdown. ``jumbo``: a message made only of emojis draws them big."""
        text = text.strip("\n") if not jumbo else text.strip()
        if jumbo and _ONLY_EMOJIS.fullmatch(text):
            return self.inline(text, emoji_class="jumbo")
        return self._blocks(text)

    # -- blocks --------------------------------------------------------------

    def _blocks(self, text: str, *, quoted: bool = False) -> str:
        out: List[str] = []
        paragraph: List[str] = []

        def flush() -> None:
            if paragraph:
                out.append(f"<span>{self.inline(''.join(paragraph))}</span>")
                paragraph.clear()

        pos = 0
        while pos < len(text):
            if pos == 0 or text[pos - 1] == "\n":
                block, end = self._line_block(text, pos, quoted)
                if block is not None:
                    flush()
                    out.append(block)
                    pos = end
                    continue
            fence = _FENCE.match(text, pos)
            if fence:
                flush()
                out.append(self._code_block(fence.group(1), fence.group(2)))
                pos = fence.end()
                continue
            newline = text.find("\n", pos)
            end = len(text) if newline == -1 else newline + 1
            opening = text.find("```", pos + 1, end)
            if opening != -1 and _FENCE.match(text, opening):
                end = opening
            paragraph.append(text[pos:end])
            pos = end
        flush()
        return "".join(out)

    def _line_block(self, text: str, pos: int, quoted: bool):
        if not quoted:
            m = _QUOTE_ALL.match(text, pos)
            if m:
                return self._quote(m.group(1)), m.end()
            m = _QUOTE.match(text, pos)
            if m:
                body = "\n".join(line[2:] for line in m.group(0).rstrip("\n").split("\n"))
                return self._quote(body), m.end()
        m = _HEADING.match(text, pos)
        if m:
            level = len(m.group(1))
            return f"<h{level}><span>{self.inline(m.group(2).strip())}</span></h{level}>", m.end()
        m = _SUBTEXT.match(text, pos)
        if m:
            return f"<small><span>{self.inline(m.group(1).strip())}</span></small>", m.end()
        if _LIST_LINE.match(text, pos):
            return self._list(text, pos)
        return None, pos

    def _quote(self, body: str) -> str:
        return ('<div class="quote"><div class="quote-bar"></div>'
                f"<blockquote>{self._blocks(body, quoted=True)}</blockquote></div>")

    def _list(self, text: str, pos: int):
        lines = []  # [indent, marker, content]
        while pos < len(text):
            newline = text.find("\n", pos)
            end = len(text) if newline == -1 else newline
            line = text[pos:end]
            m = _LIST_LINE.fullmatch(line)
            if m:
                lines.append([len(m.group(1)), m.group(2), m.group(3)])
            elif line.startswith("  ") and line.strip():
                lines[-1][2] += "\n" + line.strip()
            else:
                break
            pos = min(end + 1, len(text))
        return self._list_level(lines, 0)[0], pos

    def _list_level(self, lines, start: int):
        indent, marker, _ = lines[start]
        ordered = marker[0].isdigit()
        items: List[str] = []
        i = start
        while i < len(lines) and lines[i][0] >= indent:
            if lines[i][0] > indent and items:
                nested, i = self._list_level(lines, i)
                items[-1] += nested
                continue
            items.append(f"<span>{self.inline(lines[i][2])}</span>")
            i += 1
        body = "".join(f"<li>{item}</li>" for item in items)
        if not ordered:
            return f"<ul>{body}</ul>", i
        first = int(marker[:-1])
        width = len(str(first + len(items) - 1)) + 1
        return f'<ol start="{first}" style="--chars:{width}">{body}</ol>', i

    def _code_block(self, language: Optional[str], code: str) -> str:
        from .highlight import highlight
        return f"<pre><code>{highlight(code, language)}</code></pre>"

    # -- inline ----------------------------------------------------------------

    def inline(self, text: str, *, emoji_class: str = "") -> str:
        out: List[str] = []
        pos = 0
        while pos < len(text):
            piece = self._inline_at(text, pos, emoji_class)
            if piece is None:
                out.append(esc(text[pos]))
                pos += 1
            else:
                out.append(piece[0])
                pos = piece[1]
        return "".join(out)

    def _inline_at(self, text: str, pos: int, emoji_class: str):
        char = text[pos]
        if char == "\\":
            m = _ESCAPE.match(text, pos)
            return (esc(m.group(1)), m.end()) if m else None
        if char == "`":
            m = _CODE.match(text, pos)
            if m:
                code = m.group(2)
                if code.startswith(" `") or code.endswith("` "):
                    code = code.strip(" ")
                return f'<code class="inline">{esc(code)}</code>', m.end()
            return None
        if char == "<":
            return self._angle(text, pos, emoji_class)
        if char == "[":
            m = _LINK.match(text, pos)
            if m:
                return f'<a>{self.inline(m.group(1))}</a>', m.end()
            return None
        if char == "h":
            m = _URL.match(text, pos)
            return (f"<a>{esc(m.group(0))}</a>", m.end()) if m else None
        if char == "@":
            for word in ("@everyone", "@here"):
                if text.startswith(word, pos):
                    return self._mention(word), pos + len(word)
            return None
        rules = {
            "*": ((_STRONG, "strong"), (_EM_STAR, "em")),
            "_": ((_UNDERLINE, "u"), (_EM_UNDERSCORE, "em")),
            "~": ((_STRIKE, "s"),),
        }.get(char, ())
        for pattern, tag in rules:
            m = pattern.match(text, pos)
            if m:
                return f"<{tag}>{self.inline(m.group(1))}</{tag}>", m.end()
        if char == "|":
            m = _SPOILER.match(text, pos)
            if m:
                state = "" if self.ctx.reveal_spoilers else " hidden"
                return f'<span class="spoiler{state}"><span>{self.inline(m.group(1))}</span></span>', m.end()
            return None
        if ord(char) > 0xA8 or (char in "0123456789#*" and "\u20e3" in text[pos + 1:pos + 3]):
            m = _UNICODE_EMOJI.match(text, pos)
            if m:
                return emoji_html(self.ctx, m.group(0), cls=emoji_class), m.end()
        return None

    def _angle(self, text: str, pos: int, emoji_class: str):
        ctx = self.ctx
        m = _CUSTOM_EMOJI.match(text, pos)
        if m:
            return emoji_html(ctx, m.group(2), m.group(3), cls=emoji_class), m.end()
        m = _USER.match(text, pos)
        if m:
            return self._mention("@" + ctx.names.user(m.group(1), ctx.locale)), m.end()
        m = _ROLE.match(text, pos)
        if m:
            name, colour = ctx.names.role(m.group(1), ctx.locale)
            return self._mention("@" + name, colour), m.end()
        m = _CHANNEL.match(text, pos)
        if m:
            name, kind = ctx.names.channel(m.group(1), ctx.locale)
            return self._mention(name, prefix=icon(CHANNEL_ICONS.get(kind, "text"), "mention-icon")), m.end()
        m = _COMMAND.match(text, pos)
        if m:
            return self._mention("/" + m.group(1)), m.end()
        m = _NAVIGATION.match(text, pos)
        if m:
            return self._mention(m.group(1).capitalize(), prefix=icon("text", "mention-icon")), m.end()
        m = _TIMESTAMP.match(text, pos)
        if m:
            shown = format_timestamp(int(m.group(1)), m.group(2) or "f", ctx.locale, ctx.now)
            return f'<span class="time">{esc(shown)}</span>', m.end()
        m = _AUTOLINK.match(text, pos)
        if m:
            return f"<a>{esc(m.group(1))}</a>", m.end()
        return None

    @staticmethod
    def _mention(label: str, colour: Optional[int] = None, prefix: str = "") -> str:
        style = ""
        if colour:
            r, g, b = colour >> 16 & 255, colour >> 8 & 255, colour & 255
            style = f' style="color:rgb({r},{g},{b});background:rgba({r},{g},{b},.1)"'
        return f'<span class="mention"{style}>{prefix}{esc(label)}</span>'


# -- timestamps ---------------------------------------------------------------

_MONTHS = {
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
    "en": "January February March April May June July August September October November December",
}
_DAYS = {
    "fr": "lundi mardi mercredi jeudi vendredi samedi dimanche",
    "en": "Monday Tuesday Wednesday Thursday Friday Saturday Sunday",
}
_UNITS = {
    "fr": ("an", "mois", "jour", "heure", "minute", "seconde"),
    "en": ("year", "month", "day", "hour", "minute", "second"),
}


def format_timestamp(value: int, style: str, locale: str, now: datetime) -> str:
    """A ``<t:…>`` as the client writes it (UTC; French, or English for the rest)."""
    lang = "fr" if locale.startswith("fr") else "en"
    try:
        when = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=value)
    except OverflowError:
        return "Invalid Date"
    if style == "R":
        return _relative(when, now, lang)
    month = _MONTHS[lang].split()[when.month - 1]
    day = _DAYS[lang].split()[when.weekday()]
    if lang == "fr":
        clock, short = f"{when:%H:%M}", f"{when:%d/%m/%Y}"
        long = f"{when.day} {month} {when.year}"
        full, week = f"{long} à {clock}", f"{day} {long} à {clock}"
    else:
        hour = when.hour % 12 or 12
        half = "AM" if when.hour < 12 else "PM"
        clock, short = f"{hour}:{when:%M} {half}", f"{when.month}/{when.day}/{when.year}"
        long = f"{month} {when.day}, {when.year}"
        full, week = f"{long} at {clock}", f"{day}, {long} at {clock}"
    seconds = f"{when:%H:%M:%S}" if lang == "fr" else clock.replace(" ", f":{when:%S} ")
    return {"t": clock, "T": seconds, "d": short, "D": long, "f": full, "F": week,
            "s": f"{short} {clock}", "S": f"{short} {seconds}"}[style]


def _relative(when: datetime, now: datetime, lang: str) -> str:
    delta = (when - now).total_seconds()
    size = abs(delta)
    for index, seconds in enumerate((31557600, 2629800, 86400, 3600, 60, 1)):
        if size >= seconds or seconds == 1:
            count = round(size / seconds)
            break
    unit = _UNITS[lang][index]
    if lang == "fr":
        plural = "s" if count > 1 and not unit.endswith("s") else ""
        return f"{'dans' if delta >= 0 else 'il y a'} {count} {unit}{plural}"
    plural = "" if count == 1 else "s"
    return f"in {count} {unit}{plural}" if delta >= 0 else f"{count} {unit}{plural} ago"
