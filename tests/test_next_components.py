"""Collapsible, Overflow Menu and Color Picker on discord.py 2.7.1.

``moddy/next_components.py`` teaches discord.py four component types it does
not ship yet. These tests pin the payloads (Discord's documented shape), the
parsing of incoming messages, the dispatch of clicks (static items AND
``DynamicItem``s, which rebuild the message through ``LayoutView.from_message``),
the modal submit of a Color Picker, the 40-component count, and the patch
points — so a discord.py upgrade that moves one fails here, loudly.
"""

import re
from types import SimpleNamespace

import discord
import pytest
from discord import ui
from discord.ui import action_row as _action_row
from discord.ui import container as _container
from discord.ui import section as _section
from discord.ui import view as _view

from moddy import next_components as nc
from moddy.ui import (
    Collapsible,
    CollapsibleItem,
    ColorPicker,
    OverflowMenu,
    OverflowMenuActionItem,
    OverflowMenuActionItemStyle,
    OverflowMenuGroup,
)


# ---------------------------------------------------------------------------
# Patch points (fail loudly on a discord.py upgrade)
# ---------------------------------------------------------------------------

def test_patch_points_are_installed():
    import discord.components as dcomponents
    import discord.message as dmessage

    for module in (dcomponents, dmessage, _view):
        assert module._component_factory is nc._component_factory
    for module in (_view, _container):
        assert module._component_to_item is nc._component_to_item
    assert _view._walk_all_components is nc._walk_all_components
    assert _action_row.ActionRow.walk_children is nc._action_row_walk
    assert _section.Section.walk_children is nc._section_walk


def test_install_is_idempotent():
    nc.install()
    nc.install()
    assert _view._component_to_item is nc._component_to_item


def test_discord_py_still_lacks_the_types():
    """When this fails, discord.py ships the components: migrate (see the guide)."""
    values = {member.value for member in discord.ComponentType}
    assert not values & {24, 25, 26, 28}


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------

def _menu(prefix="t"):
    return OverflowMenu(
        OverflowMenuGroup(
            OverflowMenuActionItem(label="Edit", custom_id=f"moddy:test:{prefix}:edit",
                                   description="Edit it", emoji="<:edit:1519795936568676383>"),
            OverflowMenuActionItem(label="Delete", custom_id=f"moddy:test:{prefix}:delete",
                                   style=OverflowMenuActionItemStyle.danger),
            OverflowMenuActionItem(label="Locked", custom_id=f"moddy:test:{prefix}:off", disabled=True),
            label="Actions",
        ),
        OverflowMenuGroup(OverflowMenuActionItem(label="Docs", url="https://docs.moddy.app")),
    )


def test_overflow_menu_payload():
    payload = _menu().to_component_dict()
    assert payload["type"] == 25
    first, second = payload["groups"]
    assert first["label"] == "Actions"
    assert "label" not in second
    edit, delete, off = first["components"]
    assert edit == {"type": 26, "label": "Edit", "style": 1, "custom_id": "moddy:test:t:edit",
                    "description": "Edit it",
                    "emoji": {"name": "edit", "id": 1519795936568676383}}
    assert delete["style"] == 2
    assert off["disabled"] is True
    link = second["components"][0]
    assert link == {"type": 26, "label": "Docs", "style": 3, "url": "https://docs.moddy.app"}


def test_action_item_rules():
    with pytest.raises(TypeError):
        OverflowMenuActionItem(label="x", custom_id="a", url="https://x.y")
    with pytest.raises(TypeError):
        OverflowMenuActionItem(label="x", style=OverflowMenuActionItemStyle.link)
    with pytest.raises(ValueError):
        OverflowMenuActionItem(label="x" * 81, custom_id="a")
    with pytest.raises(ValueError):
        OverflowMenuActionItem(label="x", custom_id="a", description="d" * 101)
    link = OverflowMenuActionItem(label="x", url="https://x.y")
    assert link.style is OverflowMenuActionItemStyle.link
    assert not link.is_dispatchable() and link.is_persistent()
    generated = OverflowMenuActionItem(label="x")
    assert generated.custom_id and not generated.is_persistent()


def test_overflow_menu_limits():
    with pytest.raises(ValueError):
        OverflowMenu(*[OverflowMenuGroup(OverflowMenuActionItem(label=str(i), custom_id=str(i)))
                       for i in range(9)])
    with pytest.raises(ValueError):
        OverflowMenu(OverflowMenuGroup(*[OverflowMenuActionItem(label=str(i), custom_id=str(i))
                                         for i in range(9)]))
    with pytest.raises(ValueError):
        OverflowMenuGroup(label="g" * 81)
    with pytest.raises(TypeError):
        OverflowMenuGroup(ui.Button(label="no"))


def test_overflow_menu_add_item_groups_by_label():
    menu = OverflowMenu()
    menu.add_item(OverflowMenuActionItem(label="a", custom_id="a"), label="One")
    menu.add_item(OverflowMenuActionItem(label="b", custom_id="b"))
    menu.add_item(OverflowMenuActionItem(label="c", custom_id="c"), label="Two")
    assert [g.label for g in menu.groups] == ["One", "Two"]
    assert [len(g.children) for g in menu.groups] == [2, 1]


def test_collapsible_payload_and_rules():
    collapsible = Collapsible(
        CollapsibleItem(ui.TextDisplay("hello"), label="Open", description="desc", expanded=True),
        CollapsibleItem(ui.ActionRow(ui.Button(label="b", custom_id="moddy:test:c:b")), label="Closed"),
    )
    payload = collapsible.to_component_dict()
    assert payload["type"] == 24
    first, second = payload["items"]
    assert first == {"label": "Open", "description": "desc", "expanded": True,
                     "components": [{"type": 10, "content": "hello"}]}
    assert "expanded" not in second and second["components"][0]["type"] == 1

    with pytest.raises(TypeError):
        CollapsibleItem(Collapsible(), label="nested")
    with pytest.raises(TypeError):
        CollapsibleItem(ui.Container(), label="no container")
    with pytest.raises(ValueError):
        CollapsibleItem(label="x" * 101)
    with pytest.raises(ValueError):
        Collapsible(*[CollapsibleItem(ui.TextDisplay("t"), label=str(i)) for i in range(11)])
    with pytest.raises(ValueError):
        Collapsible(CollapsibleItem(label="empty")).to_component_dict()


def test_color_picker_payload_and_submit():
    picker = ColorPicker(custom_id="moddy:test:color", required=False, default=discord.Colour(0x5865F2))
    assert picker.to_component_dict() == {"type": 28, "custom_id": "moddy:test:color",
                                          "required": False, "default": 0x5865F2}
    with pytest.raises(ValueError):
        ColorPicker(default=0x1000000)

    class TestModal(ui.Modal, title="t"):
        pass

    modal = TestModal()
    modal.add_item(ui.Label(text="Colour", component=picker))
    modal._refresh(None, [{"type": 18, "id": 1, "component": {
        "type": 28, "id": 2, "custom_id": "moddy:test:color", "value": 0x57F287}}], {})
    assert picker.value == discord.Colour(0x57F287)
    modal._refresh(None, [{"type": 18, "id": 1, "component": {
        "type": 28, "id": 2, "custom_id": "moddy:test:color", "value": None}}], {})
    assert picker.value is None


# ---------------------------------------------------------------------------
# Views: count, walking, dispatch registration
# ---------------------------------------------------------------------------

def _layout():
    view = ui.LayoutView(timeout=None)
    container = ui.Container()
    container.add_item(ui.Section(ui.TextDisplay("accessory"), accessory=_menu("sec")))
    container.add_item(Collapsible(
        CollapsibleItem(ui.TextDisplay("x"), label="A", expanded=True),
        CollapsibleItem(ui.ActionRow(ui.Button(label="b", custom_id="moddy:test:col:b"), _menu("col")),
                        label="B"),
    ))
    view.add_item(container)
    view.add_item(ui.ActionRow(ui.Button(label="b", custom_id="moddy:test:row:b"), _menu("row")))
    return view


def test_walk_reaches_every_action():
    ids = {getattr(i, "custom_id", None) for i in _layout().walk_children()}
    for prefix in ("sec", "col", "row"):
        assert f"moddy:test:{prefix}:edit" in ids
    assert "moddy:test:col:b" in ids


def test_counts_include_menu_actions():
    row = ui.ActionRow(ui.Button(label="b", custom_id="x"), _menu())
    assert row._total_count == 1 + 1 + 1 + 4  # row, button, menu, 4 actions
    section = ui.Section(ui.TextDisplay("t"), accessory=_menu())
    assert section._total_count == 2 + 1 + 4
    # Discord's 40 limit is enforced on the view.
    view = ui.LayoutView()
    with pytest.raises(ValueError):
        for _ in range(7):
            view.add_item(ui.ActionRow(_menu()))  # 1 + 5 each


def test_layout_payload_and_persistence():
    view = _layout()
    payload = view.to_components()
    assert payload[0]["components"][1]["type"] == 24
    assert payload[1]["components"][1]["type"] == 25
    assert view.is_persistent() is False or view.timeout is None  # static ids: persistent
    assert all(i.is_persistent() for i in view.walk_children())


def test_view_store_registers_actions():
    store = _view.ViewStore(SimpleNamespace())
    store.add_view(_layout())
    keys = set(store._views[None])
    assert (26, "moddy:test:row:edit") in keys
    assert (26, "moddy:test:col:delete") in keys
    assert (26, "moddy:test:sec:off") in keys
    assert (2, "moddy:test:col:b") in keys


# ---------------------------------------------------------------------------
# Incoming messages: parsing and DynamicItem dispatch
# ---------------------------------------------------------------------------

def _parsed(view):
    return [nc._component_factory(c) for c in view.to_components()]


def test_message_components_round_trip():
    view = _layout()
    components = _parsed(view)
    assert all(c is not None for c in components)
    # Our components serialise back to exactly what was sent.
    assert components[1].to_dict() == view.to_components()[1]
    collapsible = components[0].children[1]
    assert collapsible.to_dict() == view.to_components()[0]["components"][1]
    rebuilt = ui.LayoutView.from_message(SimpleNamespace(components=components), timeout=None)
    assert rebuilt.to_components() == view.to_components()
    walked = {getattr(c, "custom_id", None) for c in nc._walk_all_components(components)}
    assert {"moddy:test:col:b", "moddy:test:col:edit", "moddy:test:sec:delete"} <= walked


class _Clicked(Exception):
    pass


class DynamicAction(ui.DynamicItem[OverflowMenuActionItem],
                    template=r"moddy:test:(?P<where>[a-z]+):(?P<verb>edit|delete)"):
    def __init__(self, where: str, verb: str):
        super().__init__(OverflowMenuActionItem(label=verb, custom_id=f"moddy:test:{where}:{verb}"))
        self.where, self.verb = where, verb

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["where"], match["verb"])

    async def callback(self, interaction):
        interaction.calls.append((self.where, self.verb, type(self._parent).__name__))


class DynamicButton(ui.DynamicItem[ui.Button], template=r"moddy:test:col:b"):
    def __init__(self):
        super().__init__(ui.Button(label="b", custom_id="moddy:test:col:b"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls()

    async def callback(self, interaction):
        interaction.calls.append(("button-in-collapsible",))


def _interaction(view, component_type, custom_id):
    message = SimpleNamespace(components=_parsed(view), flags=SimpleNamespace(components_v2=True), id=1)
    return SimpleNamespace(message=message, data={"component_type": component_type, "custom_id": custom_id},
                           calls=[])


@pytest.mark.parametrize("where", ["sec", "col", "row"])
async def test_dynamic_action_dispatch_everywhere(where):
    store = _view.ViewStore(SimpleNamespace())
    cid = f"moddy:test:{where}:delete"
    interaction = _interaction(_layout(), 26, cid)
    match = DynamicAction.__discord_ui_compiled_template__.fullmatch(cid)
    await store.schedule_dynamic_item_call(26, DynamicAction, interaction, cid, match)
    assert interaction.calls == [(where, "delete", "OverflowMenu")]


async def test_dynamic_button_inside_collapsible_dispatches():
    """Without the patch, from_message drops the Collapsible and this click is lost."""
    store = _view.ViewStore(SimpleNamespace())
    interaction = _interaction(_layout(), 2, "moddy:test:col:b")
    match = DynamicButton.__discord_ui_compiled_template__.fullmatch("moddy:test:col:b")
    await store.schedule_dynamic_item_call(2, DynamicButton, interaction, "moddy:test:col:b", match)
    assert interaction.calls == [("button-in-collapsible",)]


@pytest.mark.parametrize("where", ["row", "container_row", "section"])
async def test_static_action_click_reaches_its_callback(where):
    """The menu is filled before it joins the view, as every screen does it: the
    actions must still learn their view, or discord.py discards the click."""
    clicks = []

    async def clicked(interaction):
        clicks.append(where)

    action = OverflowMenuActionItem(label="Edit", custom_id="moddy:test:static")
    action.callback = clicked
    menu = OverflowMenu(OverflowMenuGroup(action))
    view = ui.LayoutView(timeout=None)
    if where == "row":
        view.add_item(ui.ActionRow(menu))
    elif where == "container_row":
        view.add_item(ui.Container(ui.ActionRow(menu)))
    else:
        view.add_item(ui.Container(ui.Section("text", accessory=menu)))
    assert action.view is view

    store = _view.ViewStore(SimpleNamespace())
    store.add_view(view)
    item = store._views[None][(26, "moddy:test:static")]
    interaction = SimpleNamespace(data={"component_type": 26, "custom_id": "moddy:test:static"},
                                  message=None, extras={})
    await item.view._dispatch_item(item, interaction)
    assert clicks == [where]


def test_every_registered_view_hands_itself_to_its_actions():
    """A click is only dispatched when the item knows its view."""
    from utils.persistent_views import _collect_persistent_view_classes
    store = _view.ViewStore(SimpleNamespace())
    bot = SimpleNamespace(add_view=lambda v, **k: store.add_view(v),
                          add_dynamic_items=lambda *a: None)
    for cls in _collect_persistent_view_classes():
        cls.register_persistent(bot)
    orphans = [key for key, item in store._views[None].items() if item.view is None]
    assert orphans == []


def test_dynamic_action_in_a_menu_is_accepted():
    menu = OverflowMenu(OverflowMenuGroup(DynamicAction("row", "edit")))
    assert menu.to_component_dict()["groups"][0]["components"][0]["custom_id"] == "moddy:test:row:edit"
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.ActionRow(menu))
    store = _view.ViewStore(SimpleNamespace())
    store.add_view(view)
    assert DynamicAction.__discord_ui_compiled_template__ in store._dynamic_items


def test_unknown_types_still_go_to_discord_py():
    assert nc._component_factory({"type": 10, "content": "x"}).content == "x"
    assert nc._component_factory({"type": 99}) is None
    assert re.fullmatch(r"<ComponentType\.\w+: 26>", repr(nc.MENU_ACTION_ITEM))
