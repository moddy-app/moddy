"""The stored form of a custom message, and its limits.

One JSON object, written by ``/message``, by the dashboard and in a server's
templates::

    {"accent_color": 5793266 | null, "spoiler": false, "blocks": [
        {"type": "text", "content": "..."},
        {"type": "separator", "line": true, "large": false},
        {"type": "gallery", "images": [{"url": "...", "description": "", "spoiler": false}]},
        {"type": "section", "texts": ["..."], "thumbnail": {...} | "button": {...}},
        {"type": "buttons", "buttons": [
            {"label": "...", "url": "...", "emoji": null},                 a link
            {"label": "...", "style": "primary", "reply": {...}}           shows a reply
        ]},
        {"type": "select", "placeholder": "...", "options": [
            {"label": "...", "description": "", "emoji": null, "reply": {...}}
        ]},
        {"type": "collapsible", "items": [
            {"label": "...", "description": "", "expanded": false, "blocks": [...]}
        ]}
    ]}

It renders as one Components V2 container. A button either leads somewhere
(``url``) or answers with its own container (``reply``), shown only to whoever
clicked; every option of a select menu has its own reply too. A button may also
be a "…" menu (``menu``), whose actions are links or replies. A collapsible
holds blocks in parts the reader opens. A reply holds the same blocks, without
anything that answers in turn. The limits are stricter than
Discord's where the preview needs room around the message.
See docs/features/CUSTOM_MESSAGES.md (the contract with the backend).
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Dict, Iterator, List, Literal, Optional, Tuple, Union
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
MAX_OPTIONS = 25
MAX_OPTION_LABEL = 100
MAX_OPTION_DESCRIPTION = 100
MAX_ACTION_DESCRIPTION = 100
MAX_PLACEHOLDER = 150
#: Buttons with a reply plus select options, over the whole message.
MAX_REPLIES = 25
#: Parts of a collapsible block, and actions of one "…" menu (Discord's limits).
MAX_ITEMS = 10
MAX_ACTIONS = 8
MAX_ITEM_LABEL = 100
MAX_ITEM_DESCRIPTION = 100
BLOCK_TYPES = ("text", "separator", "gallery", "section", "buttons", "select", "collapsible")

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


def _emoji_value(value: Optional[str]) -> Optional[str]:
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


class Action(_Part):
    """One line of a "…" menu: a link (``url``), or an action with a ``reply``."""

    label: str
    description: str = Field("", max_length=MAX_ACTION_DESCRIPTION)
    emoji: Optional[str] = Field(None, max_length=80)
    danger: bool = Field(False, description="Drawn in red; links never are.")
    url: Optional[str] = None
    reply: Optional["Reply"] = None

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("option_empty")
        if len(value) > MAX_LABEL:
            raise ValueError("value_too_long")
        return value

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        return value.strip()

    @field_validator("emoji")
    @classmethod
    def _emoji(cls, value: Optional[str]) -> Optional[str]:
        return _emoji_value(value)

    @field_validator("url")
    @classmethod
    def _url(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _web_url(value, MAX_BUTTON_URL)

    @model_validator(mode="after")
    def _does_one_thing(self) -> "Action":
        if (self.url is None) == (self.reply is None):
            raise ValueError("button_action")
        if self.url is not None:
            self.danger = False
        return self


class Button(_Part):
    """A link (``url``), or a button that answers with ``reply``."""

    label: str = Field("", max_length=MAX_LABEL)
    url: Optional[str] = Field(None, description="Where a link button leads (http or https).")
    emoji: Optional[str] = Field(None, max_length=80,
                                 description="A unicode emoji or <:name:id>.")
    style: Optional[Literal["primary", "secondary", "success", "danger"]] = Field(
        None, description="Colour of a button with a reply; links have none.")
    reply: Optional["Reply"] = Field(None, description="Shown to whoever clicks, to them only.")
    menu: Optional[List[Action]] = Field(
        None, min_length=1, max_length=MAX_ACTIONS,
        description='Makes it the "…" button, which Discord draws itself.')

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        return value.strip()

    @field_validator("url")
    @classmethod
    def _url(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _web_url(value, MAX_BUTTON_URL)

    @field_validator("emoji")
    @classmethod
    def _emoji(cls, value: Optional[str]) -> Optional[str]:
        return _emoji_value(value)

    @model_validator(mode="after")
    def _shows_and_does_something(self) -> "Button":
        if self.menu is not None:
            if self.url is not None or self.reply is not None:
                raise ValueError("button_action")
            # Discord gives the "…" button no label, emoji or colour.
            self.label, self.emoji, self.style = "", None, None
            return self
        if not self.label and not self.emoji:
            raise ValueError("button_empty")
        if (self.url is None) == (self.reply is None):
            raise ValueError("button_action")
        if self.url is not None:
            self.style = None
        elif self.style is None:
            self.style = "secondary"
        return self


class Option(_Part):
    """One choice of a select menu and what it answers."""

    label: str = Field(description="What the menu shows.")
    description: str = Field("", max_length=MAX_OPTION_DESCRIPTION)
    emoji: Optional[str] = Field(None, max_length=80)
    reply: "Reply"

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("option_empty")
        if len(value) > MAX_OPTION_LABEL:
            raise ValueError("value_too_long")
        return value

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        return value.strip()

    @field_validator("emoji")
    @classmethod
    def _emoji(cls, value: Optional[str]) -> Optional[str]:
        return _emoji_value(value)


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
    button: Optional[Button] = None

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
    buttons: List[Button] = Field(min_length=1, max_length=MAX_BUTTONS)


class SelectBlock(_Part):
    type: Literal["select"] = "select"
    placeholder: str = Field("", max_length=MAX_PLACEHOLDER)
    options: List[Option] = Field(min_length=1, max_length=MAX_OPTIONS)

    @field_validator("placeholder")
    @classmethod
    def _placeholder(cls, value: str) -> str:
        return value.strip()


#: What a collapsible part may hold: anything but another collapsible.
LeafBlock = Annotated[
    Union[TextBlock, SeparatorBlock, GalleryBlock, SectionBlock, ButtonsBlock, SelectBlock],
    Field(discriminator="type")]


class CollapsibleItem(_Part):
    """One part a reader opens: its title and what it hides."""

    label: str = Field(description="Plain text: no markdown nor emoji markup.")
    description: str = Field("", max_length=MAX_ITEM_DESCRIPTION)
    expanded: bool = Field(False, description="Open when the message is first shown.")
    blocks: List[LeafBlock] = Field(min_length=1, max_length=MAX_BLOCKS)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("title_empty")
        if len(value) > MAX_ITEM_LABEL:
            raise ValueError("value_too_long")
        return value

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        return value.strip()


class CollapsibleBlock(_Part):
    type: Literal["collapsible"] = "collapsible"
    items: List[CollapsibleItem] = Field(min_length=1, max_length=MAX_ITEMS)


Block = Annotated[
    Union[TextBlock, SeparatorBlock, GalleryBlock, SectionBlock, ButtonsBlock, SelectBlock,
          CollapsibleBlock],
    Field(discriminator="type")]


def _block_buttons(block) -> List[Button]:
    if isinstance(block, ButtonsBlock):
        return block.buttons
    if isinstance(block, SectionBlock) and block.button is not None:
        return [block.button]
    return []


def walk(message) -> Iterator[Tuple[str, Any]]:
    """Every block with its address: ``"2"``, or ``"2.0.1"`` inside a collapsible."""
    for index, block in enumerate(message.blocks):
        yield str(index), block
        if isinstance(block, CollapsibleBlock):
            for part, item in enumerate(block.items):
                for inner, child in enumerate(item.blocks):
                    yield f"{index}.{part}.{inner}", child


def _parts(block) -> List[Tuple[str, Any]]:
    """What can answer in a block, by its address inside it."""
    if isinstance(block, SelectBlock):
        return [(str(n), option) for n, option in enumerate(block.options)]
    out: List[Tuple[str, Any]] = []
    for item, button in enumerate(_block_buttons(block)):
        out.append((str(item), button))
        out.extend((f"{item}:{n}", action) for n, action in enumerate(button.menu or ()))
    return out


class Reply(_Part):
    """The container a button, an option or a menu action answers with."""

    accent_color: Optional[int] = Field(None, ge=0, le=0xFFFFFF)
    spoiler: bool = False
    blocks: List[Block] = Field(min_length=1, max_length=MAX_BLOCKS)

    @model_validator(mode="after")
    def _fits_and_stops_there(self) -> "Reply":
        if any(isinstance(b, SelectBlock) or any(x.reply for _, x in _parts(b))
               for _, b in walk(self)):
            raise ValueError("reply_interactive")
        _check_size(self)
        return self


def _check_size(message) -> None:
    """What one Discord message holds."""
    if component_count(message) > MAX_COMPONENTS:
        raise ValueError("too_many_components")
    if sum(len(text) for text in texts(message)) > MAX_TEXT:
        raise ValueError("text_too_long")


for _model in (Action, Button, Option, SectionBlock, ButtonsBlock, SelectBlock,
               CollapsibleItem, CollapsibleBlock, Reply):
    _model.model_rebuild()


class CustomMessage(_Part):
    accent_color: Optional[int] = Field(
        None, ge=0, le=0xFFFFFF, description="Colour of the bar (0xRRGGBB); null = none.")
    spoiler: bool = False
    blocks: List[Block] = Field(min_length=1, max_length=MAX_BLOCKS)

    @model_validator(mode="after")
    def _fits_in_one_message(self) -> "CustomMessage":
        _check_size(self)
        if len(replies(self)) > MAX_REPLIES:
            raise ValueError("too_many_replies")
        return self

    def stored(self) -> Dict[str, Any]:
        """The JSON kept in the database."""
        return self.model_dump(mode="json")


def component_count(message: CustomMessage) -> int:
    total = 1  # the container
    for _, block in walk(message):
        total += 1
        if isinstance(block, SectionBlock):
            total += len(block.texts)
        elif isinstance(block, SelectBlock):
            total += 1  # the row and its menu
        # A "…" menu counts, and so does each of its actions; collapsible parts do not.
        total += sum(1 + len(b.menu or ()) for b in _block_buttons(block))
    return total


def texts(message: CustomMessage) -> List[str]:
    out: List[str] = []
    for _, block in walk(message):
        if isinstance(block, TextBlock):
            out.append(block.content)
        elif isinstance(block, SectionBlock):
            out.extend(block.texts)
    return out


def replies(message: CustomMessage) -> Dict[str, Reply]:
    """Every reply, by ``"<block>:<item>"`` (``"<block>:<item>:<action>"`` in a menu)."""
    out: Dict[str, Reply] = {}
    for path, block in walk(message):
        for item, part in _parts(block):
            if part.reply is not None:
                out[f"{path}:{item}"] = part.reply
    return out


def all_texts(message: CustomMessage) -> List[str]:
    """The texts of the message and of its replies."""
    out = texts(message)
    for reply in replies(message).values():
        out.extend(texts(reply))
    return out


def role_mentions(message: CustomMessage) -> List[int]:
    return list(dict.fromkeys(int(i) for t in texts(message) for i in _ROLE_MENTION.findall(t)))


def summary(payload: Any, limit: int = 60) -> str:
    """The first line of a stored message, as plain as it can be ("" if none)."""
    blocks = payload.get("blocks") if isinstance(payload, dict) else None
    flat: List[Any] = []
    for block in blocks or ():
        flat.append(block)
        if isinstance(block, dict) and block.get("type") == "collapsible":
            flat.extend(child for item in block.get("items") or () for child in item.get("blocks") or ())
    for block in flat:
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
        parts = [str(p) for p in first["loc"]]
        path = [p for i, p in enumerate(parts)
                if not (i >= 2 and parts[i - 2] == "blocks" and parts[i - 1].isdigit()
                        and p in BLOCK_TYPES)]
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
        return "block_count" if error["loc"][-1] == "blocks" else "item_count"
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
        if len(buttons.buttons) > 1 or button.emoji or not button.label or button.url is None:
            return None
        fields["label"], fields["url"] = button.label, button.url
    return fields


def text_slots(message: CustomMessage) -> List[Dict[str, Any]]:
    """Every text of the message, addressed by ``block`` and ``item``.

    ``block`` is its index, or its ``walk`` address inside a collapsible.
    """
    out: List[Dict[str, Any]] = []
    for path, block in walk(message):
        index = int(path) if path.isdigit() else path
        if isinstance(block, TextBlock):
            out.append({"block": index, "item": 0, "text": block.content})
        elif isinstance(block, SectionBlock):
            out.extend({"block": index, "item": i, "text": text}
                       for i, text in enumerate(block.texts))
    return out


def with_text(message: CustomMessage, block, item: int, content: str) -> CustomMessage:
    """``message`` with one of its texts replaced."""
    payload = message.stored()
    index, *inside = (int(n) for n in str(block).split("."))
    target = payload["blocks"][index]
    if inside:
        target = target["items"][inside[0]]["blocks"][inside[1]]
    if target["type"] == "text":
        target["content"] = content
    else:
        target["texts"][item] = content
    return parse(payload)
