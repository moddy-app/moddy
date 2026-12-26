"""The stored form of a custom message, and its limits.

One JSON object, written by ``/message``, by the dashboard and in a server's
templates::

    {"accent_color": 5793266 | null, "spoiler": false, "blocks": [
        {"type": "text", "content": "..."},
        {"type": "separator", "line": true, "large": false},
        {"type": "gallery", "images": [{"url": "...", "description": "", "spoiler": false}]},
        {"type": "section", "texts": ["..."], "thumbnail": {...} | "button": {...}},
        {"type": "buttons", "buttons": [{"label": "...", "url": "...", "emoji": null}]}
    ]}

It renders as one Components V2 container. Buttons are link buttons only: a
button that does something needs code behind it. The limits are stricter than
Discord's where the preview needs room around the message.
See docs/features/CUSTOM_MESSAGES.md (the contract with the backend).
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Dict, List, Literal, Optional, Union
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

MAX_BLOCKS = 25
#: Components of the whole message (Discord allows 40; the rest is for the
#: controls under the preview of ``/message``).
MAX_COMPONENTS = 30
#: Characters over all texts (Discord allows 4000 per message).
MAX_TEXT = 3800
MAX_IMAGES = 10
MAX_BUTTONS = 5
MAX_SECTION_TEXTS = 3
MAX_URL = 2048
MAX_BUTTON_URL = 512
MAX_LABEL = 80
MAX_DESCRIPTION = 1024

_CUSTOM_EMOJI = re.compile(r"^<a?:\w{2,32}:\d{17,20}>$")
_ROLE_MENTION = re.compile(r"<@&(\d{17,20})>")
#: Markdown that has no place in a one-line summary.
_MARKUP = re.compile(r"^(?:#{1,3}|-#|>{1,3}|[-*])\s+|[*_~`|]+")


class InvalidMessage(ValueError):
    """A message that cannot be posted.

    ``code`` is a key under ``custom_messages.invalid`` in the locales and the
    value the dashboard receives; ``field`` points at the faulty part
    (``blocks.2.buttons.0.url``).
    """

    def __init__(self, code: str, field: str = ""):
        super().__init__(f"{field}: {code}" if field else code)
        self.code = code
        self.field = field


def _web_url(value: str, limit: int) -> str:
    value = value.strip()
    parts = urlsplit(value)
    if (len(value) > limit or parts.scheme not in ("http", "https") or not parts.netloc
            or any(c.isspace() for c in value)):
        raise ValueError("url")
    return value


class _Part(BaseModel):
    model_config = {"extra": "forbid"}


class Image(_Part):
    url: str = Field(description="Public http(s) address of the picture.")
    description: str = Field("", max_length=MAX_DESCRIPTION, description="Alternative text.")
    spoiler: bool = False

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _web_url(value, MAX_URL)


class LinkButton(_Part):
    label: str = Field("", max_length=MAX_LABEL)
    url: str = Field(description="Where the button leads (http or https).")
    emoji: Optional[str] = Field(None, max_length=80,
                                 description="A unicode emoji or <:name:id>.")

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        return value.strip()

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _web_url(value, MAX_BUTTON_URL)

    @field_validator("emoji")
    @classmethod
    def _emoji(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip()
        if not value:
            return None
        if _CUSTOM_EMOJI.match(value):
            return value
        # A unicode emoji: short, and no plain text passing for one.
        if len(value) > 16 or any(c.isspace() or (c.isascii() and c.isalpha()) for c in value) \
                or value.isascii():
            raise ValueError("emoji")
        return value

    @model_validator(mode="after")
    def _something_to_show(self) -> "LinkButton":
        if not self.label and not self.emoji:
            raise ValueError("button_empty")
        return self


def _text(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("text_empty")
    if len(value) > MAX_TEXT:
        raise ValueError("text_too_long")
    return value


class TextBlock(_Part):
    type: Literal["text"] = "text"
    content: str = Field(description="Discord markdown; mentions and server emojis allowed.")

    @field_validator("content")
    @classmethod
    def _content(cls, value: str) -> str:
        return _text(value)


class SeparatorBlock(_Part):
    type: Literal["separator"] = "separator"
    line: bool = Field(True, description="false leaves a gap without a line.")
    large: bool = False


class GalleryBlock(_Part):
    type: Literal["gallery"] = "gallery"
    images: List[Image] = Field(min_length=1, max_length=MAX_IMAGES)


class SectionBlock(_Part):
    """One to three texts with a thumbnail or a button on their right."""

    type: Literal["section"] = "section"
    texts: List[str] = Field(min_length=1, max_length=MAX_SECTION_TEXTS)
    thumbnail: Optional[Image] = None
    button: Optional[LinkButton] = None

    @field_validator("texts")
    @classmethod
    def _texts(cls, value: List[str]) -> List[str]:
        return [_text(v) for v in value]

    @model_validator(mode="after")
    def _one_accessory(self) -> "SectionBlock":
        if (self.thumbnail is None) == (self.button is None):
            raise ValueError("section_accessory")
        return self


class ButtonsBlock(_Part):
    type: Literal["buttons"] = "buttons"
    buttons: List[LinkButton] = Field(min_length=1, max_length=MAX_BUTTONS)


Block = Annotated[
    Union[TextBlock, SeparatorBlock, GalleryBlock, SectionBlock, ButtonsBlock],
    Field(discriminator="type")]


class CustomMessage(_Part):
    accent_color: Optional[int] = Field(
        None, ge=0, le=0xFFFFFF, description="Colour of the bar (0xRRGGBB); null = none.")
    spoiler: bool = False
    blocks: List[Block] = Field(min_length=1, max_length=MAX_BLOCKS)

    @model_validator(mode="after")
    def _fits_in_one_message(self) -> "CustomMessage":
        if component_count(self) > MAX_COMPONENTS:
            raise ValueError("too_many_components")
        if sum(len(text) for text in texts(self)) > MAX_TEXT:
            raise ValueError("text_too_long")
        return self

    def stored(self) -> Dict[str, Any]:
        """The JSON kept in the database."""
        return self.model_dump(mode="json")


def component_count(message: CustomMessage) -> int:
    total = 1  # the container
    for block in message.blocks:
        total += 1
        if isinstance(block, SectionBlock):
            total += len(block.texts) + 1
        elif isinstance(block, ButtonsBlock):
            total += len(block.buttons)
    return total


def texts(message: CustomMessage) -> List[str]:
    out: List[str] = []
    for block in message.blocks:
        if isinstance(block, TextBlock):
            out.append(block.content)
        elif isinstance(block, SectionBlock):
            out.extend(block.texts)
    return out


def role_mentions(message: CustomMessage) -> List[int]:
    return list(dict.fromkeys(int(i) for t in texts(message) for i in _ROLE_MENTION.findall(t)))


def summary(payload: Any, limit: int = 60) -> str:
    """The first line of a stored message, as plain as it can be ("" if none)."""
    blocks = payload.get("blocks") if isinstance(payload, dict) else None
    for block in blocks or ():
        if not isinstance(block, dict):
            continue
        for text in [block.get("content"), *(block.get("texts") or ())]:
            for line in str(text or "").splitlines():
                line = _MARKUP.sub("", line.strip()).strip()
                if line:
                    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"
    return ""


def parse(payload: Any) -> CustomMessage:
    """``payload`` checked, or :class:`InvalidMessage`."""
    if isinstance(payload, CustomMessage):
        return payload
    try:
        return CustomMessage.model_validate(payload)
    except ValidationError as error:
        first = error.errors()[0]
        # A discriminated union adds its tag to the path: blocks.0.text.content.
        path = [str(p) for p in first["loc"]]
        if len(path) > 2 and path[0] == "blocks":
            del path[2]
        raise InvalidMessage(_code(first), ".".join(path)) from None


def _code(error: Dict[str, Any]) -> str:
    """Our own code from a Pydantic error."""
    message = str(error.get("msg", ""))
    if message.startswith("Value error, "):
        return message[len("Value error, "):]
    kind = error.get("type", "")
    if kind == "string_too_long":
        return "value_too_long"
    if kind in ("too_long", "too_short"):
        return "block_count" if error["loc"] == ("blocks",) else "item_count"
    return "shape"


# -- the simple editor of /message ------------------------------------------ #

#: What one modal can hold: a text, a picture, one link button, the colour.
_SIMPLE_ORDER = ("text", "gallery", "buttons")


def from_simple(*, content: str, image_url: str = "", label: str = "", url: str = "",
                accent_color: Optional[int] = None, spoiler: bool = False) -> CustomMessage:
    blocks: List[Dict[str, Any]] = [{"type": "text", "content": content}]
    if image_url.strip():
        blocks.append({"type": "gallery", "images": [{"url": image_url}]})
    if url.strip() or label.strip():
        blocks.append({"type": "buttons", "buttons": [{"label": label, "url": url}]})
    return parse({"accent_color": accent_color, "spoiler": spoiler, "blocks": blocks})


def simple_fields(message: CustomMessage) -> Optional[Dict[str, Any]]:
    """The modal's fields for ``message``, or None when the modal would lose something."""
    kinds = [block.type for block in message.blocks]
    if not kinds or kinds[0] != "text" or len(set(kinds)) != len(kinds) \
            or kinds != [k for k in _SIMPLE_ORDER if k in kinds]:
        return None
    by_kind = {block.type: block for block in message.blocks}
    fields = {"content": by_kind["text"].content, "image_url": "", "label": "", "url": "",
              "accent_color": message.accent_color}
    gallery = by_kind.get("gallery")
    if gallery is not None:
        image = gallery.images[0]
        if len(gallery.images) > 1 or image.description or image.spoiler:
            return None
        fields["image_url"] = image.url
    buttons = by_kind.get("buttons")
    if buttons is not None:
        button = buttons.buttons[0]
        if len(buttons.buttons) > 1 or button.emoji or not button.label:
            return None
        fields["label"], fields["url"] = button.label, button.url
    return fields


def text_slots(message: CustomMessage) -> List[Dict[str, Any]]:
    """Every text of the message, addressed by ``block`` and ``item``."""
    out: List[Dict[str, Any]] = []
    for index, block in enumerate(message.blocks):
        if isinstance(block, TextBlock):
            out.append({"block": index, "item": 0, "text": block.content})
        elif isinstance(block, SectionBlock):
            out.extend({"block": index, "item": i, "text": text}
                       for i, text in enumerate(block.texts))
    return out


def with_text(message: CustomMessage, block: int, item: int, content: str) -> CustomMessage:
    """``message`` with one of its texts replaced."""
    payload = message.stored()
    target = payload["blocks"][block]
    if target["type"] == "text":
        target["content"] = content
    else:
        target["texts"][item] = content
    return parse(payload)
