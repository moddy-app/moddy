"""What a quoted message says, as plain text (pure: no Discord, no I/O).

Mentions become names, markdown goes, emojis are set apart so the picture can
draw them. See docs/features/QUOTE_IMAGE.md.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Callable, List, Optional, Union

import regex

#: Longer messages are cut: past this, nobody can read the card.
MAX_TEXT = 600

TWEMOJI_URL = "https://cdn.jsdelivr.net/gh/jdecked/twemoji@15.1.0/assets/72x72/{}.png"
DISCORD_EMOJI_URL = "https://cdn.discordapp.com/emojis/{}.png?size=96"

#: ``(id) -> name`` or ``None`` when unknown (or hidden from who quotes).
Lookup = Callable[[int], Optional[str]]


@dataclass(frozen=True)
class Emoji:
    """An emoji to draw as a picture, ``fallback`` being written without it."""

    url: str
    fallback: str = ""


Piece = Union[str, Emoji]

_USER = regex.compile(r"<@!?(\d{15,25})>")
_ROLE = regex.compile(r"<@&(\d{15,25})>")
_CHANNEL = regex.compile(r"<#(\d{15,25})>")
_COMMAND = regex.compile(r"</([^:<>]{1,100}):\d{15,25}>")
_TIMESTAMP = regex.compile(r"<t:(-?\d{1,13})(?::[tTdDfFR])?>")
_CUSTOM = regex.compile(r"<a?:(\w{1,32}):(\d{15,25})>")
_SPOILER = regex.compile(r"\|\|(.+?)\|\|", regex.DOTALL)
_MASKED_LINK = regex.compile(r"\[([^\[\]\n]{1,300})\]\(<?https?://[^\s<>()]+>?\)")
_URL = regex.compile(r"<?(https?://[^\s<>]+)>?")
_CODE_BLOCK = regex.compile(r"```(?:[\w+-]*\n)?(.*?)```", regex.DOTALL)
_LINE_MARK = regex.compile(r"^(?:>>> |> |-# |#{1,3} )", regex.MULTILINE)
#: Paired marks only: ``snake_case`` and ``2 * 3`` stay as typed.
_MARKS = tuple(regex.compile(pattern, regex.DOTALL) for pattern in (
    r"\*\*(?=\S)(.+?)(?<=\S)\*\*",
    r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)",
    r"~~(?=\S)(.+?)(?<=\S)~~",
    r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])",
    r"(?<!\w)_(?=[^\s_])(.+?)(?<=[^\s_])_(?!\w)",
    r"`(.+?)`",
))
_REGIONAL = regex.compile(r"\p{Regional_Indicator}")
_PRESENTATION = regex.compile(r"\p{Emoji_Presentation}")
_PICTOGRAPHIC = regex.compile(r"\p{Extended_Pictographic}")


def has_spoiler(content: str) -> bool:
    """A quote of a hidden text is sent hidden too."""
    return bool(_SPOILER.search(content or ""))


def clean_content(content: str, *, user: Lookup, role: Lookup, channel: Lookup) -> str:
    """``content`` as a reader sees it. Custom emojis stay, for :func:`pieces`."""
    text = (content or "").replace("\r", "")
    text = _USER.sub(lambda m: f"@{user(int(m[1])) or 'user'}", text)
    text = _ROLE.sub(lambda m: f"@{role(int(m[1])) or 'role'}", text)
    text = _CHANNEL.sub(lambda m: f"#{channel(int(m[1])) or 'channel'}", text)
    text = _COMMAND.sub(lambda m: f"/{m[1]}", text)
    text = _TIMESTAMP.sub(_date, text)
    text = _CODE_BLOCK.sub(lambda m: m[1], text)
    text = _MASKED_LINK.sub(lambda m: m[1], text)

    # Links and emojis are set aside: their underscores are not markdown.
    kept: List[str] = []

    def keep(value: str) -> str:
        kept.append(value)
        return f"\x00{len(kept) - 1}\x00"

    text = _URL.sub(lambda m: keep(m[1]), text.replace("\x00", ""))
    text = _CUSTOM.sub(lambda m: keep(m[0]), text)
    text = _SPOILER.sub(lambda m: m[1], text)
    text = _LINE_MARK.sub("", text)
    for mark in _MARKS:
        text = mark.sub(lambda m: m[1], text)
    text = regex.sub(r"\\([\\*_~`|>#-])", r"\1", text)
    text = regex.sub(r"\x00(\d+)\x00", lambda m: kept[int(m[1])], text)

    text = regex.sub(r"[^\S\n]+", " ", text)
    text = regex.sub(r" ?\n ?", "\n", text)
    text = regex.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT]
        # Never cut an emoji's markup in half.
        text = regex.sub(r"<a?:?\w*:?\d*$", "", text).rstrip() + "…"
    return text


def _date(match) -> str:
    try:
        return dt.datetime.fromtimestamp(int(match[1]), dt.timezone.utc).strftime("%d/%m/%Y %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def pieces(text: str, *, drawable: Callable[[str], bool]) -> List[Piece]:
    """``text`` cut into strings and emojis. ``drawable(char)``: the font has it."""
    out: List[Piece] = []

    def write(value: str) -> None:
        if out and isinstance(out[-1], str):
            out[-1] += value
        else:
            out.append(value)

    position = 0
    for match in _CUSTOM.finditer(text):
        _unicode(text[position:match.start()], drawable, write, out)
        out.append(Emoji(DISCORD_EMOJI_URL.format(match[2]), f":{match[1]}:"))
        position = match.end()
    _unicode(text[position:], drawable, write, out)
    return out


def _unicode(text: str, drawable, write, out: List[Piece]) -> None:
    for grapheme in regex.findall(r"\X", text):
        if _is_emoji(grapheme, drawable):
            codes = [f"{ord(char):x}" for char in grapheme]
            if "200d" not in codes:
                codes = [code for code in codes if code != "fe0f"]
            out.append(Emoji(TWEMOJI_URL.format("-".join(codes))))
        else:
            write(grapheme)


def _is_emoji(grapheme: str, drawable) -> bool:
    if "️" in grapheme or "⃣" in grapheme:
        return True
    if _PRESENTATION.search(grapheme) or _REGIONAL.search(grapheme):
        return True
    # ©, ®, ™, arrows…: text when the font has them.
    return bool(_PICTOGRAPHIC.search(grapheme)) and not drawable(grapheme[0])
