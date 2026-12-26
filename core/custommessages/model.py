"""The stored form of a custom message, and its limits.

One JSON object, written by the dashboard, the same in a server's templates::

    {"sender": {"name": "...", "avatar_url": "..."} | null,
     "framed": true, "accent_color": 5793266 | null, "spoiler": false, "blocks": [
        {"type": "text", "content": "..."},
        {"type": "separator", "line": true, "large": false},
        {"type": "gallery", "images": [{"url": "...", "description": "", "spoiler": false}]},
        {"type": "section", "texts": ["..."], "thumbnail": {...} | "button": {...}},
        {"type": "buttons", "buttons": [
            {"label": "...", "url": "...", "emoji": null},                 a link
            {"label": "...", "style": "primary", "reply": {...},           shows a reply
             "effects": [...], "disabled": false}                          and / or acts
        ]},
        {"type": "select", "placeholder": "...", "options": [
            {"label": "...", "description": "", "emoji": null, "reply": {...}, "effects": []}
        ]},
        {"type": "collapsible", "items": [
            {"label": "...", "description": "", "expanded": false, "blocks": [...]}
        ]}
    ]}

``sender`` posts it through a webhook, under that name and picture.
``framed`` puts everything in one Components V2 container. Without it, blocks
stand on their own and ``container`` blocks draw as many frames as wanted.

A button either leads somewhere (``url``), or answers with its own ``reply``
(shown only to whoever clicked) and / or does what its ``effects`` say: give
or remove roles, write in a channel, open a ticket. The same goes for every
option of a select menu and every action of a "…" menu (``menu``). A
collapsible holds blocks in parts the reader opens. A reply holds the same
blocks, without anything that answers or acts in turn.
See docs/features/CUSTOM_MESSAGES.md (the contract with the backend).
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Dict, Iterator, List, Literal, Optional, Tuple, Union
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

MAX_BLOCKS = 25
#: Components of one message (Discord's limit).
MAX_COMPONENTS = 40
#: A reply leaves one for the line saying what the click did.
MAX_REPLY_COMPONENTS = MAX_COMPONENTS - 1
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
#: What one click may do on top of (or instead of) showing a reply.
MAX_EFFECTS = 5
MAX_EFFECT_ROLES = 5
MAX_EFFECT_TEXT = 1500
MAX_SENDER_NAME = 80
BLOCK_TYPES = ("text", "separator", "gallery", "section", "buttons", "select", "collapsible",
               "container")
EFFECT_TYPES = ("role", "message", "ticket")

_CUSTOM_EMOJI = re.compile(r"^<a?:\w{2,32}:\d{17,20}>$")
_ROLE_MENTION = re.compile(r"<@&(\d{17,20})>")
_SNOWFLAKE = re.compile(r"^\d{17,20}$")
_CATEGORY = re.compile(r"^[\w-]{1,64}:[\w-]{1,64}$")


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


def _snowflake(value: str) -> str:
    value = value.strip()
    if not _SNOWFLAKE.match(value):
        raise ValueError("effect_incomplete")
    return value


class RoleEffect(_Part):
    """Give, remove or switch roles of whoever clicked."""

    type: Literal["role"] = "role"
    mode: Literal["toggle", "add", "remove"] = "toggle"
    role_ids: List[str] = Field(max_length=MAX_EFFECT_ROLES)

    @field_validator("role_ids")
    @classmethod
    def _roles(cls, value: List[str]) -> List[str]:
        if not value:
            raise ValueError("effect_incomplete")
        return list(dict.fromkeys(_snowflake(v) for v in value))


class MessageEffect(_Part):
    """Post a short text in a channel of the server."""

    type: Literal["message"] = "message"
    channel_id: str
    content: str = Field(description="{user}, {username} and {server} are replaced.")

    @field_validator("channel_id")
    @classmethod
    def _channel(cls, value: str) -> str:
        return _snowflake(value)

    @field_validator("content")
    @classmethod
    def _content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("effect_incomplete")
        if len(value) > MAX_EFFECT_TEXT:
            raise ValueError("value_too_long")
        return value


class TicketEffect(_Part):
    """Open a ticket of the Tickets module."""

    type: Literal["ticket"] = "ticket"
    category: str = Field(description='"panel_id:category_id".')

    @field_validator("category")
    @classmethod
    def _category(cls, value: str) -> str:
        value = value.strip()
        if not _CATEGORY.match(value):
            raise ValueError("effect_incomplete")
        return value


Effect = Annotated[Union[RoleEffect, MessageEffect, TicketEffect], Field(discriminator="type")]


def _effects(value: List[Any]) -> List[Any]:
    kinds = [e.type for e in value]
    if any(kinds.count(kind) > 1 for kind in ("message", "ticket")):
        raise ValueError("effect_twice")
    return value


class Action(_Part):
    """One line of a "…" menu: a link (``url``), or an action that answers or acts."""

    label: str
    description: str = Field("", max_length=MAX_ACTION_DESCRIPTION)
    emoji: Optional[str] = Field(None, max_length=80)
    danger: bool = Field(False, description="Drawn in red; links never are.")
    url: Optional[str] = None
    reply: Optional["Reply"] = None
    effects: List[Effect] = Field(default_factory=list, max_length=MAX_EFFECTS)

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

    @field_validator("effects")
    @classmethod
    def _each_once(cls, value: List[Any]) -> List[Any]:
        return _effects(value)

    @model_validator(mode="after")
    def _does_one_thing(self) -> "Action":
        if (self.url is None) == (self.reply is None and not self.effects):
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
    effects: List[Effect] = Field(default_factory=list, max_length=MAX_EFFECTS)
    disabled: bool = Field(False, description="Shown greyed out: nobody can click it.")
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

    @field_validator("effects")
    @classmethod
    def _each_once(cls, value: List[Any]) -> List[Any]:
        return _effects(value)

    @model_validator(mode="after")
    def _shows_and_does_something(self) -> "Button":
        if self.menu is not None:
            if self.url is not None or self.reply is not None or self.effects:
                raise ValueError("button_action")
            # Discord gives the "…" button no label, emoji or colour.
            self.label, self.emoji, self.style, self.disabled = "", None, None, False
            return self
        if not self.label and not self.emoji:
            raise ValueError("button_empty")
        if (self.url is None) == (self.reply is None and not self.effects):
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
    reply: Optional["Reply"] = None
    effects: List[Effect] = Field(default_factory=list, max_length=MAX_EFFECTS)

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

    @field_validator("effects")
    @classmethod
    def _each_once(cls, value: List[Any]) -> List[Any]:
        return _effects(value)

    @model_validator(mode="after")
    def _does_something(self) -> "Option":
        if self.reply is None and not self.effects:
            raise ValueError("button_action")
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


FramedBlock = Annotated[
    Union[TextBlock, SeparatorBlock, GalleryBlock, SectionBlock, ButtonsBlock, SelectBlock,
          CollapsibleBlock],
    Field(discriminator="type")]


class ContainerBlock(_Part):
    """A frame with its colour bar, in a message that has no frame of its own."""

    type: Literal["container"] = "container"
    accent_color: Optional[int] = Field(None, ge=0, le=0xFFFFFF)
    spoiler: bool = False
    blocks: List[FramedBlock] = Field(min_length=1, max_length=MAX_BLOCKS)


Block = Annotated[
    Union[TextBlock, SeparatorBlock, GalleryBlock, SectionBlock, ButtonsBlock, SelectBlock,
          CollapsibleBlock, ContainerBlock],
    Field(discriminator="type")]


def _block_buttons(block) -> List[Button]:
    if isinstance(block, ButtonsBlock):
        return block.buttons
    if isinstance(block, SectionBlock) and block.button is not None:
        return [block.button]
    return []


def walk(message, prefix: str = "") -> Iterator[Tuple[str, Any]]:
    """Every block with its address: ``"2"``, then ``"2.0.1"`` for the second
    block of the first part of block 2 (a frame has a single part, 0)."""
    for index, block in enumerate(message.blocks):
        path = f"{prefix}{index}"
        yield path, block
        if isinstance(block, ContainerBlock):
            yield from walk(block, f"{path}.0.")
        elif isinstance(block, CollapsibleBlock):
            for part, item in enumerate(block.items):
                yield from walk(item, f"{path}.{part}.")


def _parts(block) -> List[Tuple[str, Any]]:
    """What can answer in a block, by its address inside it."""
    if isinstance(block, SelectBlock):
        return [(str(n), option) for n, option in enumerate(block.options)]
    out: List[Tuple[str, Any]] = []
    for item, button in enumerate(_block_buttons(block)):
        out.append((str(item), button))
        out.extend((f"{item}:{n}", action) for n, action in enumerate(button.menu or ()))
    return out


class _Content(_Part):
    """What a message and a reply have in common: blocks, in one frame or not."""

    framed: bool = Field(True, description="One frame around everything. false: blocks stand on "
                                           "their own, and 'container' blocks draw frames.")
    accent_color: Optional[int] = Field(
        None, ge=0, le=0xFFFFFF, description="Colour of the bar (0xRRGGBB); null = none.")
    spoiler: bool = False
    blocks: List[Block] = Field(min_length=1, max_length=MAX_BLOCKS)

    @model_validator(mode="after")
    def _one_level_of_frames(self):
        if self.framed:
            if any(isinstance(b, ContainerBlock) for b in self.blocks):
                raise ValueError("nested_container")
        else:
            self.accent_color, self.spoiler = None, False
        return self


class Reply(_Content):
    """What a button, an option or a menu action answers with."""

    @model_validator(mode="after")
    def _fits_and_stops_there(self) -> "Reply":
        if any(isinstance(b, SelectBlock) or any(x.reply or x.effects for _, x in _parts(b))
               for _, b in walk(self)):
            raise ValueError("reply_interactive")
        _check_size(self, MAX_REPLY_COMPONENTS)
        return self


def _check_size(message, components: int = MAX_COMPONENTS) -> None:
    """What one Discord message holds."""
    if component_count(message) > components:
        raise ValueError("too_many_components")
    if sum(len(text) for text in texts(message)) > MAX_TEXT:
        raise ValueError("text_too_long")


for _model in (Action, Button, Option, SectionBlock, ButtonsBlock, SelectBlock,
               CollapsibleItem, CollapsibleBlock, ContainerBlock, Reply):
    _model.model_rebuild()


class Sender(_Part):
    """Who the message seems to come from: it is then posted through a webhook."""

    name: str = Field("", description="Empty: Moddy's own name.")
    avatar_url: Optional[str] = Field(None, description="Empty: Moddy's own avatar.")

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = " ".join(value.split())
        # Discord refuses these two in the name of a webhook.
        if len(value) > MAX_SENDER_NAME or any(w in value.lower() for w in ("discord", "clyde")):
            raise ValueError("sender_name")
        return value

    @field_validator("avatar_url")
    @classmethod
    def _avatar(cls, value: Optional[str]) -> Optional[str]:
        return _web_url(value, MAX_URL) if (value or "").strip() else None


class CustomMessage(_Content):
    sender: Optional[Sender] = Field(
        None, description="A name and a picture instead of Moddy's (null = Moddy).")

    @model_validator(mode="after")
    def _fits_in_one_message(self) -> "CustomMessage":
        if self.sender is not None and not self.sender.name and not self.sender.avatar_url:
            self.sender = None
        _check_size(self)
        if len(answers(self)) > MAX_REPLIES:
            raise ValueError("too_many_replies")
        return self

    def stored(self) -> Dict[str, Any]:
        """The JSON kept in the database."""
        return self.model_dump(mode="json")


def component_count(message: CustomMessage) -> int:
    total = 1 if message.framed else 0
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


def answers(message: CustomMessage) -> Dict[str, Any]:
    """Everything that answers or acts on a click, by ``"<block>:<item>"``
    (``"<block>:<item>:<action>"`` in a menu)."""
    return {f"{path}:{item}": part for path, block in walk(message)
            for item, part in _parts(block) if part.reply is not None or part.effects}


def replies(message: CustomMessage) -> Dict[str, Reply]:
    """Every reply, by the same address."""
    return {key: part.reply for key, part in answers(message).items() if part.reply is not None}


def effects(message: CustomMessage) -> List[Tuple[str, Any]]:
    """Every effect with its field path (``blocks.2.buttons.0.effects.1``)."""
    out: List[Tuple[str, Any]] = []
    for path, block in walk(message):
        for item, part in _parts(block):
            out.extend((f"{_field(message, path)}.{_part_field(block, item)}.effects.{n}", effect)
                       for n, effect in enumerate(part.effects))
    return out


def _field(message, path: str) -> str:
    """The JSON path of a block from its ``walk`` address."""
    index, *inside = (int(n) for n in path.split("."))
    block, out = message.blocks[index], f"blocks.{index}"
    for part, child in zip(inside[::2], inside[1::2]):
        if isinstance(block, CollapsibleBlock):
            block, out = block.items[part], f"{out}.items.{part}"
        block, out = block.blocks[child], f"{out}.blocks.{child}"
    return out


def _part_field(block, item: str) -> str:
    if isinstance(block, SelectBlock):
        return f"options.{item}"
    button, _, action = item.partition(":")
    out = "button" if isinstance(block, SectionBlock) else f"buttons.{button}"
    return f"{out}.menu.{action}" if action else out


def all_texts(message: CustomMessage) -> List[str]:
    """The texts of the message and of its replies."""
    out = texts(message)
    for reply in replies(message).values():
        out.extend(texts(reply))
    return out


def role_mentions(message: CustomMessage) -> List[int]:
    return list(dict.fromkeys(int(i) for t in texts(message) for i in _ROLE_MENTION.findall(t)))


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
                        and p in BLOCK_TYPES)
                and not (i >= 2 and parts[i - 2] == "effects" and p in EFFECT_TYPES)]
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
