"""Discord components that discord.py 2.7.1 does not ship yet.

Discord added four message / modal components that the installed discord.py
release (2.7.1) does not know:

==========  ====================  ========  ======================================
type        component             surface   what it is
==========  ====================  ========  ======================================
24          Collapsible           message   groups components into items a user
                                            expands / collapses client-side
25          Overflow Menu         message   a "…" button that opens a menu of
                                            actions, in an Action Row or as a
                                            Section accessory
26          Menu Action Item      message   one action of an Overflow Menu
28          Color Picker          modal     a colour input, inside a Label
==========  ====================  ========  ======================================

Support for them is open upstream (discord.py PRs #10563, #10574, #10582,
targeting 2.8). Until a release ships them, this module provides them as
regular ``discord.ui`` items, with the **same class names and constructor
signatures as those PRs**, so the migration to 2.8 is an import change.

What ``install()`` changes in discord.py (idempotent, applied on import):

* the component factory (``discord.components._component_factory`` and the
  copies imported by ``discord.message`` / ``discord.ui.view``) parses types
  24 / 25 / 26 / 28 instead of dropping them, so ``Message.components`` keeps
  them;
* ``discord.ui.view._component_to_item`` turns them back into the items below,
  so ``LayoutView.from_message`` - which every ``DynamicItem`` click goes
  through - rebuilds a message that contains them (without this, a persistent
  button inside a Collapsible would silently stop working);
* ``_walk_all_components`` looks inside them (view refresh on message edit);
* ``ActionRow`` / ``Section`` walk into an Overflow Menu (so its actions are
  registered for dispatch) and count its actions toward the 40-component limit.

Nothing else is touched. ``tests/test_next_components.py`` fails loudly when a
discord.py upgrade moves a patched attribute. When discord.py 2.8 ships these
classes, delete this module and import them from ``discord.ui`` (see
docs/guides/NEXT_COMPONENTS.md -> "Migrating to discord.py 2.8").
"""

from __future__ import annotations

import enum
import os
from typing import Any, Dict, Generator, Iterable, List, Optional, Union

import discord
import discord.components as _dcomponents
import discord.message as _dmessage
from discord import ui
from discord.ui import action_row as _daction_row
from discord.ui import container as _dcontainer
from discord.ui import section as _dsection
from discord.ui import view as _dview

__all__ = (
    "COLLAPSIBLE",
    "COLOR_PICKER",
    "Collapsible",
    "CollapsibleComponent",
    "CollapsibleItem",
    "ColorPicker",
    "ColorPickerComponent",
    "MENU_ACTION_ITEM",
    "OVERFLOW_MENU",
    "OverflowMenu",
    "OverflowMenuActionItem",
    "OverflowMenuActionItemComponent",
    "OverflowMenuActionItemStyle",
    "OverflowMenuComponent",
    "OverflowMenuGroup",
    "install",
)


# ---------------------------------------------------------------------------
# Component types
# ---------------------------------------------------------------------------

class _NextComponentType:
    """Stand-in for a ``discord.ComponentType`` member discord.py lacks.

    discord.py only ever reads ``.value`` (dispatch keys, payloads) and
    ``.name`` (reprs), and compares types with ``==``.
    """

    __slots__ = ("name", "value")

    def __init__(self, name: str, value: int) -> None:
        self.name = name
        self.value = value

    def __int__(self) -> int:
        return self.value

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _NextComponentType):
            return other.value == self.value
        if isinstance(other, int):
            return other == self.value
        return getattr(other, "value", None) == self.value

    def __hash__(self) -> int:
        return hash(self.value)

    def __repr__(self) -> str:
        return f"<ComponentType.{self.name}: {self.value}>"


COLLAPSIBLE = _NextComponentType("collapsible", 24)
OVERFLOW_MENU = _NextComponentType("overflow_menu", 25)
MENU_ACTION_ITEM = _NextComponentType("overflow_menu_action_item", 26)
COLOR_PICKER = _NextComponentType("color_picker", 28)

#: Types a Collapsible item may contain (Discord: Action Row, Section, Text
#: Display, Media Gallery, File, Separator).
_COLLAPSIBLE_CHILD_TYPES = (1, 9, 10, 12, 13, 14)

# Discord limits (developers/components/reference).
COLLAPSIBLE_MAX_ITEMS = 10
COLLAPSIBLE_LABEL_MAX = 100
COLLAPSIBLE_DESCRIPTION_MAX = 100
OVERFLOW_MAX_GROUPS = 8
OVERFLOW_MAX_ACTIONS = 8
OVERFLOW_GROUP_LABEL_MAX = 80
ACTION_LABEL_MAX = 80
ACTION_DESCRIPTION_MAX = 100
ACTION_URL_MAX = 512
CUSTOM_ID_MAX = 100
COLOR_MAX = 0xFFFFFF


class OverflowMenuActionItemStyle(enum.Enum):
    """Style of a Menu Action Item (``discord.OverflowMenuActionItemStyle`` in 2.8)."""

    default = 1
    danger = 2
    link = 3

    def __int__(self) -> int:
        return self.value


def _check_len(name: str, value: Optional[str], maximum: int, *, minimum: int = 1) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str, not {value.__class__.__name__}")
    if not minimum <= len(value) <= maximum:
        raise ValueError(f"{name} must be {minimum}-{maximum} characters, got {len(value)}")


def _emoji_dict(emoji: Union[str, discord.Emoji, discord.PartialEmoji, None]) -> Optional[Dict[str, Any]]:
    if emoji is None:
        return None
    if isinstance(emoji, str):
        emoji = discord.PartialEmoji.from_str(emoji)
    elif isinstance(emoji, discord.Emoji):
        emoji = discord.PartialEmoji(name=emoji.name, id=emoji.id, animated=emoji.animated)
    return emoji.to_dict()


def _colour_int(value: Union[discord.Colour, int, None]) -> Optional[int]:
    if value is None:
        return None
    raw = value.value if isinstance(value, discord.Colour) else int(value)
    if not 0 <= raw <= COLOR_MAX:
        raise ValueError(f"colour must be between 0x000000 and 0xFFFFFF, got {raw:#x}")
    return raw


# ---------------------------------------------------------------------------
# Read-only components (what Message.components holds)
# ---------------------------------------------------------------------------

class OverflowMenuActionItemComponent(_dcomponents.Component):
    """A Menu Action Item as received from Discord."""

    __slots__ = ("id", "custom_id", "label", "style", "description", "url", "emoji", "disabled")
    __repr_info__ = ("id", "custom_id", "label", "style", "url", "disabled")

    def __init__(self, data: Dict[str, Any]) -> None:
        self.id: Optional[int] = data.get("id")
        self.custom_id: Optional[str] = data.get("custom_id")
        self.label: str = data.get("label", "")
        self.style = OverflowMenuActionItemStyle(data.get("style", 1))
        self.description: Optional[str] = data.get("description")
        self.url: Optional[str] = data.get("url")
        raw_emoji = data.get("emoji")
        self.emoji: Optional[discord.PartialEmoji] = (
            discord.PartialEmoji.from_dict(raw_emoji) if raw_emoji else None)
        self.disabled: bool = data.get("disabled", False)

    @property
    def type(self) -> _NextComponentType:
        return MENU_ACTION_ITEM

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"type": 26, "label": self.label, "style": self.style.value}
        for key in ("id", "custom_id", "description", "url"):
            value = getattr(self, key)
            if value is not None:
                payload[key] = value
        if self.emoji is not None:
            payload["emoji"] = self.emoji.to_dict()
        if self.disabled:
            payload["disabled"] = True
        return payload


class _OverflowMenuGroupComponent:
    __slots__ = ("label", "children")

    def __init__(self, data: Dict[str, Any]) -> None:
        self.label: Optional[str] = data.get("label")
        self.children: List[OverflowMenuActionItemComponent] = [
            OverflowMenuActionItemComponent(c) for c in data.get("components", [])
            if c.get("type") == 26
        ]

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"components": [c.to_dict() for c in self.children]}
        if self.label is not None:
            payload["label"] = self.label
        return payload


class OverflowMenuComponent(_dcomponents.Component):
    """An Overflow Menu as received from Discord."""

    __slots__ = ("id", "groups")
    __repr_info__ = ("id", "groups")

    def __init__(self, data: Dict[str, Any]) -> None:
        self.id: Optional[int] = data.get("id")
        self.groups: List[_OverflowMenuGroupComponent] = [
            _OverflowMenuGroupComponent(g) for g in data.get("groups", [])]

    @property
    def type(self) -> _NextComponentType:
        return OVERFLOW_MENU

    @property
    def children(self) -> List[OverflowMenuActionItemComponent]:
        return [action for group in self.groups for action in group.children]

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"type": 25, "groups": [g.to_dict() for g in self.groups]}
        if self.id is not None:
            payload["id"] = self.id
        return payload


class _CollapsibleItemComponent:
    __slots__ = ("label", "description", "expanded", "children")

    def __init__(self, data: Dict[str, Any], state: Any) -> None:
        self.label: str = data.get("label", "")
        self.description: Optional[str] = data.get("description")
        self.expanded: bool = data.get("expanded", False)
        self.children: List[_dcomponents.Component] = []
        for child in data.get("components", []):
            component = _component_factory(child, state)
            if component is not None:
                self.children.append(component)

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"label": self.label,
                                   "components": [c.to_dict() for c in self.children]}
        if self.description is not None:
            payload["description"] = self.description
        if self.expanded:
            payload["expanded"] = True
        return payload


class CollapsibleComponent(_dcomponents.Component):
    """A Collapsible as received from Discord."""

    __slots__ = ("id", "items")
    __repr_info__ = ("id", "items")

    def __init__(self, data: Dict[str, Any], state: Any = None) -> None:
        self.id: Optional[int] = data.get("id")
        self.items: List[_CollapsibleItemComponent] = [
            _CollapsibleItemComponent(i, state) for i in data.get("items", [])]

    @property
    def type(self) -> _NextComponentType:
        return COLLAPSIBLE

    @property
    def children(self) -> List[_dcomponents.Component]:
        return [child for item in self.items for child in item.children]

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"type": 24, "items": [i.to_dict() for i in self.items]}
        if self.id is not None:
            payload["id"] = self.id
        return payload


class ColorPickerComponent(_dcomponents.Component):
    """A Color Picker as received from Discord."""

    __slots__ = ("id", "custom_id", "required", "default")
    __repr_info__ = ("id", "custom_id", "required", "default")

    def __init__(self, data: Dict[str, Any]) -> None:
        self.id: Optional[int] = data.get("id")
        self.custom_id: str = data.get("custom_id", "")
        self.required: bool = data.get("required", True)
        raw = data.get("default")
        self.default: Optional[discord.Colour] = discord.Colour(raw) if raw is not None else None

    @property
    def type(self) -> _NextComponentType:
        return COLOR_PICKER

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"type": 28, "custom_id": self.custom_id, "required": self.required}
        if self.default is not None:
            payload["default"] = self.default.value
        if self.id is not None:
            payload["id"] = self.id
        return payload


# ---------------------------------------------------------------------------
# UI items
# ---------------------------------------------------------------------------

def _is_action(item: Any) -> bool:
    """An OverflowMenuActionItem, or a DynamicItem wrapping one."""
    if isinstance(item, OverflowMenuActionItem):
        return True
    return isinstance(item, ui.DynamicItem) and isinstance(getattr(item, "item", None),
                                                          OverflowMenuActionItem)


class OverflowMenuActionItem(ui.Item):
    """One action of an :class:`OverflowMenu` (Discord type 26).

    Behaves like a :class:`discord.ui.Button`: give it a ``callback`` (subclass
    or assign), or wrap it in a :class:`discord.ui.DynamicItem` for a
    persistent, entity-scoped action. A link action (``url=``) sends no
    interaction. Non-link actions need a ``custom_id``; one is generated when
    omitted (not persistent then).
    """

    __item_repr_attributes__ = ("label", "style", "custom_id", "url", "disabled")

    def __init__(
        self,
        *,
        label: str,
        style: OverflowMenuActionItemStyle = OverflowMenuActionItemStyle.default,
        id: Optional[int] = None,
        custom_id: Optional[str] = None,
        description: Optional[str] = None,
        url: Optional[str] = None,
        emoji: Union[str, discord.Emoji, discord.PartialEmoji, None] = None,
        disabled: bool = False,
    ) -> None:
        super().__init__()
        if custom_id is not None and url is not None:
            raise TypeError("cannot mix both url and custom_id")
        if url is not None:
            style = OverflowMenuActionItemStyle.link
        if style is OverflowMenuActionItemStyle.link and url is None:
            raise TypeError("a link action needs a url")
        _check_len("label", label, ACTION_LABEL_MAX)
        _check_len("description", description, ACTION_DESCRIPTION_MAX)
        _check_len("url", url, ACTION_URL_MAX)
        _check_len("custom_id", custom_id, CUSTOM_ID_MAX)
        self._provided_custom_id = custom_id is not None
        if url is None and custom_id is None:
            custom_id = os.urandom(16).hex()
        self.label: str = label
        self.style: OverflowMenuActionItemStyle = style
        self.custom_id: Optional[str] = custom_id
        self.description: Optional[str] = description
        self.url: Optional[str] = url
        self.emoji = emoji
        self.disabled: bool = disabled
        self.id = id

    @property
    def type(self) -> _NextComponentType:
        return MENU_ACTION_ITEM

    @property
    def menu(self) -> Optional["OverflowMenu"]:
        """The menu holding this action."""
        return self._parent  # type: ignore[return-value]

    def is_dispatchable(self) -> bool:
        return self.url is None

    def is_persistent(self) -> bool:
        if self.url is not None:
            return True
        return self._provided_custom_id

    def _is_v2(self) -> bool:
        return True

    def to_component_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"type": 26, "label": self.label, "style": self.style.value}
        if self.custom_id is not None and self.url is None:
            payload["custom_id"] = self.custom_id
        if self.url is not None:
            payload["url"] = self.url
        if self.description is not None:
            payload["description"] = self.description
        emoji = _emoji_dict(self.emoji)
        if emoji is not None:
            payload["emoji"] = emoji
        if self.disabled:
            payload["disabled"] = True
        if self.id is not None:
            payload["id"] = self.id
        return payload

    def _refresh_component(self, component: OverflowMenuActionItemComponent) -> None:
        self.label = component.label
        self.style = component.style
        self.description = component.description
        self.url = component.url
        self.emoji = component.emoji
        self.disabled = component.disabled

    @classmethod
    def from_component(cls, component: OverflowMenuActionItemComponent) -> "OverflowMenuActionItem":
        return cls(
            label=component.label,
            style=component.style,
            id=component.id,
            custom_id=None if component.url is not None else component.custom_id,
            description=component.description,
            url=component.url,
            emoji=component.emoji,
            disabled=component.disabled,
        )


class OverflowMenuGroup:
    """A group of actions in an :class:`OverflowMenu`, with an optional header."""

    def __init__(self, *children: ui.Item, label: Optional[str] = None) -> None:
        _check_len("group label", label, OVERFLOW_GROUP_LABEL_MAX)
        self.label: Optional[str] = label
        self._children: List[ui.Item] = []
        self._menu: Optional[OverflowMenu] = None
        for child in children:
            self.add_item(child)

    @property
    def children(self) -> List[ui.Item]:
        return self._children.copy()

    def add_item(self, item: ui.Item) -> "OverflowMenuGroup":
        if not _is_action(item):
            raise TypeError(f"expected OverflowMenuActionItem not {item.__class__.__name__}")
        if self._menu is not None:
            self._menu._check_room(1)
            self._menu._adopt(item)
        self._children.append(item)
        return self

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"components": [c.to_component_dict() for c in self._children]}
        if self.label is not None:
            payload["label"] = self.label
        return payload


class OverflowMenu(ui.Item):
    """A "…" button that opens a menu of actions (Discord type 25).

    Place it in a :class:`discord.ui.ActionRow` (counts as one of its 5
    slots, never next to a select) or as a :class:`discord.ui.Section`
    accessory. 1-8 groups, at most 8 actions in total. Discord draws the
    trigger button itself: it has no label, emoji or style.
    """

    __item_repr_attributes__ = ("groups",)

    def __init__(self, *groups: OverflowMenuGroup, id: Optional[int] = None) -> None:
        super().__init__()
        self._groups: List[OverflowMenuGroup] = []
        self.id = id
        for group in groups:
            self.add_group(group)

    # -- structure -----------------------------------------------------------
    @property
    def groups(self) -> List[OverflowMenuGroup]:
        return self._groups.copy()

    @property
    def children(self) -> List[ui.Item]:
        return [action for group in self._groups for action in group._children]

    def _check_room(self, extra_actions: int) -> None:
        if len(self.children) + extra_actions > OVERFLOW_MAX_ACTIONS:
            raise ValueError(f"an overflow menu holds at most {OVERFLOW_MAX_ACTIONS} actions")
        if self._view is not None:
            self._view._add_count(extra_actions)

    def _adopt(self, item: ui.Item) -> None:
        item._parent = self
        item._update_view(self._view)

    def add_group(self, group: OverflowMenuGroup) -> "OverflowMenu":
        if len(self._groups) >= OVERFLOW_MAX_GROUPS:
            raise ValueError(f"an overflow menu holds at most {OVERFLOW_MAX_GROUPS} groups")
        self._check_room(len(group._children))
        group._menu = self
        for child in group._children:
            self._adopt(child)
        self._groups.append(group)
        return self

    def add_item(self, item: ui.Item, *, label: Optional[str] = None) -> "OverflowMenu":
        """Append an action to the last group (a new group when there is none
        or when ``label`` differs from the last group's)."""
        if not self._groups or (label is not None and self._groups[-1].label != label):
            self.add_group(OverflowMenuGroup(label=label))
        self._groups[-1].add_item(item)
        return self

    def walk_children(self) -> Generator[ui.Item, None, None]:
        yield from self.children

    def _has_children(self) -> bool:
        return True

    def _swap_item(self, base: ui.Item, new: ui.Item, custom_id: str) -> None:
        for group in self._groups:
            if base in group._children:
                group._children[group._children.index(base)] = new
                new._parent = self
                return
        raise ValueError("item not in this overflow menu")

    def _update_view(self, view) -> None:
        self._view = view
        for child in self.children:
            child._update_view(view)

    # -- ui.Item contract -----------------------------------------------------
    @property
    def type(self) -> _NextComponentType:
        return OVERFLOW_MENU

    @property
    def width(self) -> int:
        return 1

    @property
    def _total_count(self) -> int:
        # Discord counts the menu AND each of its actions toward the 40 limit.
        return 1 + len(self.children)

    def _is_v2(self) -> bool:
        return True

    def is_dispatchable(self) -> bool:
        return False

    def is_persistent(self) -> bool:
        return all(child.is_persistent() for child in self.children)

    def to_component_dict(self) -> Dict[str, Any]:
        if not self._groups:
            raise ValueError("an overflow menu needs at least one group")
        payload: Dict[str, Any] = {"type": 25, "groups": [g.to_dict() for g in self._groups]}
        if self.id is not None:
            payload["id"] = self.id
        return payload

    @classmethod
    def from_component(cls, component: OverflowMenuComponent) -> "OverflowMenu":
        menu = cls(id=component.id)
        for group_data in component.groups:
            group = OverflowMenuGroup(label=group_data.label)
            for action in group_data.children:
                group._children.append(_component_to_item(action, menu))
            menu._groups.append(group)
            group._menu = menu
        return menu


class CollapsibleItem:
    """One expandable item of a :class:`Collapsible`: a label, an optional
    description, and the components shown when it is expanded.

    ``label`` / ``description`` are plain text (no markdown, 1-100 characters
    each); Discord truncates the label to one line and the description to two.
    """

    def __init__(self, *children: ui.Item, label: str, description: Optional[str] = None,
                 expanded: bool = False) -> None:
        _check_len("label", label, COLLAPSIBLE_LABEL_MAX)
        _check_len("description", description, COLLAPSIBLE_DESCRIPTION_MAX)
        self.label: str = label
        self.description: Optional[str] = description
        self.expanded: bool = expanded
        self._children: List[ui.Item] = []
        self._collapsible: Optional[Collapsible] = None
        for child in children:
            self.add_item(child)

    @property
    def children(self) -> List[ui.Item]:
        return self._children.copy()

    def add_item(self, item: ui.Item) -> "CollapsibleItem":
        if not isinstance(item, ui.Item):
            raise TypeError(f"expected Item not {item.__class__.__name__}")
        if isinstance(item, Collapsible):
            raise TypeError("a Collapsible cannot contain another Collapsible")
        kind = getattr(item.type, "value", None)
        if kind not in _COLLAPSIBLE_CHILD_TYPES:
            raise TypeError(f"a Collapsible item cannot hold a {item.__class__.__name__}")
        if self._collapsible is not None:
            self._collapsible._adopt(item)
        self._children.append(item)
        return self

    def to_dict(self) -> Dict[str, Any]:
        if not self._children:
            raise ValueError(f"collapsible item {self.label!r} needs at least one component")
        payload: Dict[str, Any] = {"label": self.label,
                                   "components": [c.to_component_dict() for c in self._children]}
        if self.description is not None:
            payload["description"] = self.description
        if self.expanded:
            payload["expanded"] = True
        return payload


class Collapsible(ui.Item):
    """Groups components into 1-10 items a user expands / collapses (type 24).

    Top level of a :class:`discord.ui.LayoutView` or inside a
    :class:`discord.ui.Container`; never inside another Collapsible.
    Expanding happens on the user's client only: no interaction reaches the
    bot, so there is no state to keep. The Collapsible and the components
    inside count toward the 40-component limit, the items themselves do not.
    """

    __item_repr_attributes__ = ("items",)

    def __init__(self, *items: CollapsibleItem, id: Optional[int] = None) -> None:
        super().__init__()
        self._items: List[CollapsibleItem] = []
        self.id = id
        for item in items:
            self.add_item(item)

    @property
    def items(self) -> List[CollapsibleItem]:
        return self._items.copy()

    @property
    def children(self) -> List[ui.Item]:
        return [child for item in self._items for child in item._children]

    def _adopt(self, child: ui.Item) -> None:
        if self._view is not None:
            self._view._add_count(child._total_count)
        child._parent = self
        child._update_view(self._view)

    def add_item(self, item: CollapsibleItem) -> "Collapsible":
        if not isinstance(item, CollapsibleItem):
            raise TypeError(f"expected CollapsibleItem not {item.__class__.__name__}")
        if len(self._items) >= COLLAPSIBLE_MAX_ITEMS:
            raise ValueError(f"a Collapsible holds at most {COLLAPSIBLE_MAX_ITEMS} items")
        item._collapsible = self
        for child in item._children:
            self._adopt(child)
        self._items.append(item)
        return self

    def walk_children(self) -> Generator[ui.Item, None, None]:
        for child in self.children:
            yield child
            if child._has_children():
                yield from child.walk_children()  # type: ignore[attr-defined]

    def _has_children(self) -> bool:
        return True

    def _swap_item(self, base: ui.Item, new: ui.Item, custom_id: str) -> None:
        for item in self._items:
            if base in item._children:
                item._children[item._children.index(base)] = new
                new._parent = self
                return
        raise ValueError("item not in this collapsible")

    def _update_view(self, view) -> None:
        self._view = view
        for child in self.children:
            child._update_view(view)

    @property
    def type(self) -> _NextComponentType:
        return COLLAPSIBLE

    @property
    def width(self) -> int:
        return 5

    @property
    def _total_count(self) -> int:
        return 1 + len(tuple(self.walk_children()))

    def _is_v2(self) -> bool:
        return True

    def is_persistent(self) -> bool:
        return all(child.is_persistent() for child in self.children)

    def content_length(self) -> int:
        return sum(len(c.content) for c in self.walk_children() if isinstance(c, ui.TextDisplay))

    def to_component_dict(self) -> Dict[str, Any]:
        if not self._items:
            raise ValueError("a Collapsible needs at least one item")
        payload: Dict[str, Any] = {"type": 24, "items": [i.to_dict() for i in self._items]}
        if self.id is not None:
            payload["id"] = self.id
        return payload

    @classmethod
    def from_component(cls, component: CollapsibleComponent) -> "Collapsible":
        collapsible = cls(id=component.id)
        for item_data in component.items:
            item = CollapsibleItem(label=item_data.label or "-", description=item_data.description,
                                   expanded=item_data.expanded)
            item.label = item_data.label
            for child in item_data.children:
                item._children.append(_component_to_item(child, collapsible))
            item._collapsible = collapsible
            collapsible._items.append(item)
        return collapsible


class ColorPicker(ui.Item):
    """A colour input for modals (type 28). Must be placed in a :class:`discord.ui.Label`.

    ``value`` is a :class:`discord.Colour` after submit, or ``None`` when the
    picker is optional (``required=False``) and nothing was picked.
    Transparency is not supported.
    """

    __item_repr_attributes__ = ("custom_id", "required", "default")

    def __init__(self, *, custom_id: Optional[str] = None, required: bool = True,
                 default: Union[discord.Colour, int, None] = None, id: Optional[int] = None) -> None:
        super().__init__()
        _check_len("custom_id", custom_id, CUSTOM_ID_MAX)
        self._provided_custom_id = custom_id is not None
        self.custom_id: str = custom_id if custom_id is not None else os.urandom(16).hex()
        self.required: bool = required
        self.default: Optional[int] = _colour_int(default)
        self.id = id
        self._value: Optional[discord.Colour] = None

    @property
    def value(self) -> Optional[discord.Colour]:
        """The submitted colour, or ``None``."""
        return self._value

    @property
    def type(self) -> _NextComponentType:
        return COLOR_PICKER

    def to_component_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"type": 28, "custom_id": self.custom_id, "required": self.required}
        if self.default is not None:
            payload["default"] = self.default
        if self.id is not None:
            payload["id"] = self.id
        return payload

    def _refresh_state(self, interaction, data: Dict[str, Any]) -> None:
        raw = data.get("value")
        self._value = discord.Colour(raw) if isinstance(raw, int) else None

    def _refresh_component(self, component: ColorPickerComponent) -> None:
        self.required = component.required
        self.default = component.default.value if component.default is not None else None

    @classmethod
    def from_component(cls, component: ColorPickerComponent) -> "ColorPicker":
        return cls(custom_id=component.custom_id, required=component.required,
                   default=component.default, id=component.id)


# ---------------------------------------------------------------------------
# discord.py integration
# ---------------------------------------------------------------------------

_original_component_factory = _dcomponents._component_factory
_original_component_to_item = _dview._component_to_item
_original_walk_all_components = _dview._walk_all_components
_original_action_row_walk = _daction_row.ActionRow.walk_children
_original_section_walk = _dsection.Section.walk_children
_original_action_row_count = _daction_row.ActionRow._total_count
_original_section_count = _dsection.Section._total_count
_original_section_swap = _dsection.Section._swap_item
_original_action_row_update_view = _daction_row.ActionRow._update_view
_original_section_update_view = _dsection.Section._update_view


def _component_factory(data: Dict[str, Any], state: Any = None):
    kind = data.get("type")
    if kind == 24:
        return CollapsibleComponent(data, state)
    if kind == 25:
        return OverflowMenuComponent(data)
    if kind == 26:
        return OverflowMenuActionItemComponent(data)
    if kind == 28:
        return ColorPickerComponent(data)
    return _original_component_factory(data, state)


def _component_to_item(component: Any, parent: Optional[ui.Item] = None) -> ui.Item:
    if isinstance(component, CollapsibleComponent):
        item: ui.Item = Collapsible.from_component(component)
    elif isinstance(component, OverflowMenuComponent):
        item = OverflowMenu.from_component(component)
    elif isinstance(component, OverflowMenuActionItemComponent):
        item = OverflowMenuActionItem.from_component(component)
    elif isinstance(component, ColorPickerComponent):
        item = ColorPicker.from_component(component)
    else:
        return _original_component_to_item(component, parent)
    item._parent = parent
    return item


def _walk_all_components(components: Iterable[Any]):
    for component in _original_walk_all_components(list(components)):
        if isinstance(component, (CollapsibleComponent, OverflowMenuComponent)):
            yield from _walk_all_components(component.children)
        else:
            yield component


def _action_row_walk(self):
    for child in _original_action_row_walk(self):
        yield child
        if isinstance(child, OverflowMenu):
            yield from child.walk_children()


def _section_walk(self):
    for child in _original_section_walk(self):
        yield child
        if isinstance(child, OverflowMenu):
            yield from child.walk_children()


def _extra_menu_count(children: Iterable[Any]) -> int:
    return sum(len(c.children) for c in children if isinstance(c, OverflowMenu))


def _action_row_count(self) -> int:
    return _original_action_row_count.fget(self) + _extra_menu_count(self._children)


def _section_count(self) -> int:
    return _original_section_count.fget(self) + _extra_menu_count([self.accessory])


def _section_swap(self, base, new, custom_id):
    if isinstance(self.accessory, OverflowMenu) and base in self.accessory.children:
        self.accessory._swap_item(base, new, custom_id)
        return
    _original_section_swap(self, base, new, custom_id)


def _action_row_update_view(self, view) -> None:
    """discord.py sets ``child._view`` directly, which stops at the menu: its
    actions kept no view, and every click on them was discarded."""
    _original_action_row_update_view(self, view)
    for child in self._children:
        if isinstance(child, OverflowMenu):
            child._update_view(view)


def _section_update_view(self, view) -> None:
    """Same for a menu used as a Section accessory."""
    _original_section_update_view(self, view)
    if isinstance(self.accessory, OverflowMenu):
        self.accessory._update_view(view)


_INSTALLED = False


def install() -> None:
    """Teach discord.py the new components (idempotent)."""
    global _INSTALLED
    if _INSTALLED:
        return
    for module in (_dcomponents, _dmessage, _dview):
        module._component_factory = _component_factory
    for module in (_dview, _dcontainer):
        module._component_to_item = _component_to_item
    _dview._walk_all_components = _walk_all_components
    _daction_row.ActionRow.walk_children = _action_row_walk
    _dsection.Section.walk_children = _section_walk
    _daction_row.ActionRow._total_count = property(_action_row_count)
    _dsection.Section._total_count = property(_section_count)
    _dsection.Section._swap_item = _section_swap
    _daction_row.ActionRow._update_view = _action_row_update_view
    _dsection.Section._update_view = _section_update_view
    _INSTALLED = True


install()
