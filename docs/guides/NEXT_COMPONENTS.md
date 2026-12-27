# Next components: Collapsible, Overflow Menu, Color Picker

Discord added four components that **discord.py 2.7.1 does not ship yet**.
Moddy provides them in [`moddy/next_components.py`](../../moddy/next_components.py),
exported from `moddy.ui`. Read this before using one.

| Type | Component | Where | What it is |
|---|---|---|---|
| 24 | **Collapsible** | messages | Groups components into 1-10 items a user expands / collapses |
| 25 | **Overflow Menu** | messages | A "…" button opening a menu of actions |
| 26 | **Menu Action Item** | messages | One action of an Overflow Menu |
| 28 | **Color Picker** | modals | A colour input |

Source of truth: Discord's component reference (branch
`anthony/even-more-components` of `discord/discord-api-docs`, not merged into
`main` when this was written) and the open discord.py PRs **#10563** (Overflow
Menu), **#10574** (Collapsible), **#10582** (Color Picker), all targeting 2.8.
Moddy's classes use **the same names and constructor signatures as those
PRs**, so the move to 2.8 is an import change (see the last section).

```python
from moddy.ui import (
    Collapsible, CollapsibleItem,
    OverflowMenu, OverflowMenuGroup, OverflowMenuActionItem, OverflowMenuActionItemStyle,
    ColorPicker,
)
```

---

## 1. Collapsible

```python
container.add_item(Collapsible(
    CollapsibleItem(ui.TextDisplay("…"), label="Overview", expanded=True),
    CollapsibleItem(ui.TextDisplay("…"), ui.ActionRow(button),
                    label="Advanced", description="Rarely needed settings"),
))
```

- **Where**: top level of a `LayoutView`, or inside a `ui.Container`. Never
  inside another Collapsible.
- **No `Separator` next to it**: Discord draws a line of its own around a
  Collapsible. A `ui.Separator` right above or below shows a double line.
- **Items**: 1-10. Each has a `label` (1-100 characters), an optional
  `description` (1-100), `expanded` (default `False`) and at least one
  component.
- **Allowed inside an item**: `ActionRow`, `Section`, `TextDisplay`,
  `MediaGallery`, `File`, `Separator`. Not a `Container`, not a Collapsible
  (`CollapsibleItem.add_item` raises `TypeError`).
- **`label` / `description` are plain text**: no markdown, so no custom
  emoji either. Discord truncates the label to one line and the description
  to two.
- **No interaction**: expanding happens on the user's client; each user has
  their own state and several items can be open at once. There is nothing to
  persist, and buttons / selects *inside* an item keep their own persistence
  (static `custom_id` or `DynamicItem`): `tests/test_next_components.py`
  checks that a `DynamicItem` button inside a Collapsible still dispatches
  after a restart.
- **40-component limit**: the Collapsible and every component inside count;
  the items themselves do not.

**When to use it**: long secondary content the reader needs on demand
(per-category details, advanced options, help text). Keep status, key
information and primary actions always visible: do not hide what the user
came for.

**Where Moddy uses it**: `/moddy` (bot information + links). Labels are plain i18n text, never markdown or emoji. **Not** in the server logs and social notifications `/config` homes: what is configured there stays visible (tried folded, removed on purpose).

## 2. Overflow Menu and Menu Action Item

```python
menu = OverflowMenu(
    OverflowMenuGroup(
        OverflowMenuActionItem(label="Edit", custom_id="moddy:x:y:edit",
                               description="Change the message", emoji=EDIT),
        OverflowMenuActionItem(label="Delete", custom_id="moddy:x:y:delete",
                               style=OverflowMenuActionItemStyle.danger, emoji=DELETE),
        label="Actions",                      # optional group header, <= 80
    ),
    OverflowMenuGroup(OverflowMenuActionItem(label="Docs", url="https://docs.moddy.app")),
)
row.add_item(menu)                            # or ui.Section(..., accessory=menu)
```

- **Where**: in an `ActionRow` (one of its 5 slots, next to buttons or other
  menus, never next to a select) or as a `Section` accessory.
- **Groups**: 1-8, each with an optional label. **At most 8 actions in total.**
- **Trigger**: Discord draws the "…" button itself. It has no label, emoji
  or style: **it cannot be customised**.
- **Action**: `label` (<= 80), `description` (<= 100), `emoji`, `disabled`,
  `style` = `default` / `danger` (irreversible consequence) / `link`
  (`url=`, opens in the client, sends nothing). Non-link actions need a
  `custom_id`; link actions cannot have one.
- **40-component limit**: the menu **and each action** count (a menu with 4
  actions costs 5). `ActionRow` / `Section` counts are patched to include
  them, so `LayoutView` raises when the limit is exceeded.
- **Clicks** arrive as component interactions with `component_type == 26`.

### Persistent actions (mandatory, CLAUDE.md rule 8)

An action is clicked like a button, so the persistence contract is the same:
a `DynamicItem` for entity-scoped actions, or a static `custom_id` on a
persistent view.

```python
class MyAction(ui.DynamicItem[OverflowMenuActionItem],
               template=r"moddy:mycog:card:(?P<entity>\d+):(?P<verb>edit|delete)"):
    def __init__(self, entity_id: int, verb: str, *, locale: str = "en-US"):
        super().__init__(OverflowMenuActionItem(
            label=t(f"…{verb}", locale=locale), custom_id=f"moddy:mycog:card:{entity_id}:{verb}"))
        ...

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["entity"]), match["verb"])

    async def callback(self, interaction):
        ...  # re-check permissions from the interaction, like a button

# register_persistent: bot.add_dynamic_items(MyAction)
```

`OverflowMenuGroup` accepts `OverflowMenuActionItem`s and `DynamicItem`s
wrapping one. After a restart, a click rebuilds the message through
`LayoutView.from_message`, which understands menus thanks to the patch, then
calls the `DynamicItem` (tested for a menu in a row, in a Section accessory
and inside a Collapsible).

**When to use it**: secondary, rare or destructive actions that clutter a
row of buttons; a "Manage"/"More" button that only opened a small sub-panel.
Keep the primary action as a visible button. Destructive actions use the
`danger` style **and** still go through a confirmation when they cannot be
undone.

### The module "…" Manage menu

`modules/configs/_common.py::module_manage_button(module_id, locale, *, state=None)`
returns the Manage menu every module home puts in its button row, outside
the container: the module state (Active / Simulation when the module
supports it / Paused; the current one disabled when `state` is passed) and,
for a module with `CONFIG_DELETABLE`, **Delete configuration** (danger),
which opens the existing confirmation panel. Actions are
`ModuleManageMenuAction` (`moddy:config:managemenu:<module>:<action>`),
registered by `ModuleStatePersistence`. The former Manage panel
(`ModuleManageView`) still serves the delete confirmation, and its "open"
button stays registered so old messages keep working.

### Where Moddy uses the "…" menu

Rule of thumb: everyday actions stay buttons, occasional / destructive ones go
in the menu on the same row. A menu action never re-implements the button it
replaces: it builds the matching button item and calls its `callback`, so the
permission check and the logic stay in one place, and the old button custom_id
keeps working for messages already sent.

| Screen | Menu actions | Ids |
|---|---|---|
| Module homes (19 `modules/configs/*_config.py`) | Active / Simulation / Paused (current one disabled), Delete configuration | `moddy:config:managemenu:<module>:<action>` |
| Tickets panel editor | Edit (modmail), Rename, Repost, Pause / Resume, Delete | `moddy:tickets:pnlmenu:<action>:<panel>` |
| Tickets category editor | Pause / Resume, Delete | `moddy:tickets:catmenu:<action>:<panel>:<category>` |
| `/cases` detail (server mode) | Add a sanction, Add evidence, Edit reason | `moddy:cases:browser:menu_*:<mode>` (static, on the persistent shell) |
| `/library` detail | Export JSON, Delete | `moddy:svm:menu:<action>:<owner>:<id>:<page>[:<search>]` |
| Recruitment position, step and question screens | Move up / down, Hide / Show (position), Delete | `moddy:recruitment:cfg:menu:<action>:<position>:<step>:<question>` |
| Welcome home, one menu per message | Edit, Send a test, Pause / Resume, Delete (asks first) | `moddy:welcome:list:<action>:<kind>:<id>` |
| `/reminders` card | History, Delete | `moddy:rem:menu:<action>:<owner>` |
| Temporary voice panel | Two menus as Section accessories: Channel (Rename, Limit, Lock, Hide, Settings, Waiting room, Delete) and People (Invite, Remove, Block, Access list, Transfer), plus a *Details* Collapsible | `moddy:tempvoice:panel:<action>` (static, on the persistent shell) |

Tests: `tests/test_overflow_menus.py`.

## 3. Color Picker

```python
self.colour = ColorPicker(custom_id="accent", required=False, default=stored_int_or_none)
self.add_item(ui.Label(text=t("…"), description=t("…"), component=self.colour))

async def on_submit(self, interaction):
    colour = self.colour.value          # Optional[discord.Colour]
    stored = colour.value if colour else None
```

- **Modals only**, always inside a `ui.Label` (label <= 45 characters,
  description <= 100).
- `default`: `int` or `discord.Colour` from `0x000000` to `0xFFFFFF`. No
  transparency.
- `required` (default `True`). With `required=False`, `value` is `None` when
  the user picks nothing: use that for "no colour / default".
- `value` is a `discord.Colour` (or `None`) after submit. Convert it to the
  format the feature already stores (int, `"#RRGGBB"`…): the stored schema
  does not change because of the input.
- **Never ask for a hex code in a `TextInput` again**: a Color Picker cannot
  produce an invalid value, so no parsing / error path is needed.

---

## How it works (what `install()` patches)

`moddy/next_components.py` is imported through `moddy.ui`, and patches
discord.py once on import (idempotent):

| Patched | Why |
|---|---|
| `discord.components._component_factory` (+ the copies imported by `discord.message` and `discord.ui.view`) | parses types 24 / 25 / 26 / 28 instead of dropping them, so `Message.components` keeps them |
| `discord.ui.view._component_to_item` (+ the copy in `discord.ui.container`) | turns them back into items, so `LayoutView.from_message` works; **every `DynamicItem` click goes through it** |
| `discord.ui.view._walk_all_components` | view refresh on message edit sees the actions / children |
| `ActionRow.walk_children`, `Section.walk_children` | walk into a menu, so its actions are registered for dispatch |
| `ActionRow._total_count`, `Section._total_count` | count a menu's actions toward the 40 limit |
| `ActionRow._update_view`, `Section._update_view` | hand the view down to a menu's actions; without it a static action has no view and discord.py drops its click |
| `Section._swap_item` | swaps a `DynamicItem` action inside a menu accessory |
| `Section._update_view` | hands the view down to the actions of a menu accessory (discord.py only sets the accessory's own view; without it a persistent click on a static action is discarded as "unknown view") |

Component types missing from `discord.ComponentType` are represented by a
small stand-in exposing `.value` / `.name`, which is all discord.py reads.

`tests/test_next_components.py` pins the payloads, the limits, the parsing,
the dispatch (static and dynamic, in every placement), the modal submit, the
40-component count and **every patch point**: a discord.py upgrade that moves
one fails there. It also has `test_discord_py_still_lacks_the_types`, which
fails the day discord.py ships the types: that is the signal to migrate.

Other patches (icon theme, interaction guard) need nothing: the icon theme
rewrites emoji dicts anywhere in a payload, so action emojis get their
`_dark` twin like any button.

## Known risks

- **API availability**: the components are documented on a Discord branch
  that was not merged when this was written. If the API rejects them
  (`400`, code `50035` "Invalid Form Body"), the message that contains one
  fails to send. Before relying on a new placement, test it in a real
  message.
- **Private discord.py internals**: the patch relies on module-level names
  of discord.py 2.7.1 (listed above). The tests catch a moved name.

## Migrating to discord.py 2.8

When a discord.py release ships these components
(`test_discord_py_still_lacks_the_types` starts failing):

1. Bump `discord.py` in `requirements.txt`.
2. In `moddy/ui.py`, import the classes from `discord.ui` instead of
   `.next_components`; `OverflowMenuActionItemStyle` comes from `discord`.
3. Delete `moddy/next_components.py` and the patch-point tests; keep the
   behaviour tests (payloads, dispatch) against the official classes.
4. Check the PRs' final API against this guide (names, `ColorPicker.value`
   type, `OverflowMenuGroup` signature) and adapt call sites if it changed.
5. Update this guide.
