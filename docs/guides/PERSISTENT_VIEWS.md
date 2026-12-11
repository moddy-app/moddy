# Persistent Views

> All interactive Discord views in Moddy should survive a bot restart. This
> document explains how the persistence layer works, the conventions every
> view must follow, and a cookbook for adding a new one.

**Persistence is mandatory, not opt-in.** See the rule in
[`CLAUDE.md`](../../CLAUDE.md) ("Persistent Views — MANDATORY"). Any new
interactive component (button, select, `DynamicItem`) must ship persistent
from the start; a review that finds a non-persistent view with no
documented exception (see "Deliberate exclusions" below) should block the PR.

---

## Why

Without persistence:
- A view's buttons stop working after `timeout` seconds (default 180 s in
  raw discord.py).
- **Every** view in the bot dies on restart (Railway deploys, crashes,
  manual `d.restart`). Users see "This interaction failed" on every click.

With persistence:
- `BaseView` defaults to `timeout=None` — views never expire in memory.
- Registered views survive restarts: discord.py dispatches clicks back to a
  registered "shell" instance that rebuilds fresh state from `interaction`.

---

## How discord.py persistence works (short version)

A view is *persistent* when:
1. `timeout=None`, AND
2. every child item has a `custom_id` (URL buttons and non-interactive
   components count as persistent automatically).

You register persistent views **once** at startup with `bot.add_view(view)`
(regular views) or `bot.add_dynamic_items(ItemClass)` (`DynamicItem`-based
views — see below). Discord dispatches incoming button clicks by looking up
`(component_type, custom_id)`:
- **Regular views**: the live in-memory view that was sent with the message
  receives the click if discord.py still has it cached; otherwise it falls
  back to the registered shell instance (`self` has no per-message state).
- **`DynamicItem`s**: discord.py registers the **class** and its
  `template=` regex, not any instance. `dispatch_dynamic_items()` runs
  first on every click and always reconstructs a fresh instance via
  `from_custom_id()` — **live session or restart makes no difference.** A
  `DynamicItem` callback can never rely on state from a *previous* click; it
  only ever has what the current click's custom_id encodes, plus a fresh DB
  read. Design the item around that from the start — see "Two gotchas" below
  for what goes wrong when a view is written as if the shared shell were the
  only thing to worry about.

> **Rule**: callbacks must never rely on `self.locale`, `self.user_id`, etc.
> They must re-derive everything from `interaction`.

---

## The Moddy contract

Every persistent view in Moddy follows the same shape:

```python
from cogs.error_handler import BaseView
from utils.i18n import i18n, t
import discord
from discord import ui


_CID_DO_THING = "moddy:<cog>:<view>:do_thing"  # custom_id constant


class MyView(BaseView):
    """One-line description. Persistent: yes. Auth: <who can click>."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", <other state>=None):
        super().__init__()  # timeout=None by default
        self.bot = bot
        self.locale = locale
        # ...
        self.build_view()

    def build_view(self):
        self.clear_items()
        container = ui.Container()
        # Any TextDisplay that needs live bot state goes inside
        #   `if self.bot is not None:` so the shell can build without crashing.
        if self.bot is not None:
            container.add_item(ui.TextDisplay(f"Servers: {len(self.bot.guilds)}"))
        self.add_item(container)

        # Interactive children — ALWAYS present, with stable custom_ids.
        row = ui.ActionRow()
        btn = ui.Button(
            label=t("...", locale=self.locale),
            style=discord.ButtonStyle.primary,
            custom_id=_CID_DO_THING,
        )
        btn.callback = self.on_do_thing
        row.add_item(btn)
        self.add_item(row)

    async def on_do_thing(self, interaction: discord.Interaction):
        # Re-derive EVERYTHING from interaction — self state may be empty.
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        # ... fetch data, rebuild view, edit message ...

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: <describe>."""
        bot.add_view(cls())  # shell instance: bot=None, defaults everywhere
```

Then add the class to
[`utils/persistent_views.py`](../../utils/persistent_views.py) in
`_collect_persistent_view_classes()`. That's it.

---

## Custom ID convention

Format: `moddy:<cog>:<view>:<action>[:<param>...]`

Define them as **module-level constants** (e.g. `_CID_MAIN_BACK`) so they
show up in a single grep and typos can't silently break dispatch.

| Scope | Example | Comment |
|---|---|---|
| Stateless | `moddy:moddy:main:attribution` | No state encoded — callback derives from interaction |
| User-scoped | `moddy:reminder:manage:add:<user_id>` | Only the owner can click |
| Guild-scoped | `moddy:config:welcome:<guild_id>` | Re-check permission on click |
| Entity-scoped | `moddy:cases:view:<case_id>` | ID identifies a DB row |
| Paginated | `moddy:saved:page:<user_id>:<page>` | Page is small int |

**Namespace collisions are a real, silent failure mode**, not a style nit:
discord.py dispatches on `(component_type, custom_id)` globally, so two
unrelated *registered* views sharing a bare id like `"back_btn"` will have
one silently shadow the other. `tests/test_persistent_views.py` has a
dedicated test for this
(`test_no_duplicate_custom_ids_across_registered_views`) — it must pass
before a new view is added to the registry.

**`DynamicItem` templates must not overlap either.** discord.py keeps
dynamic items in a dict keyed by the **compiled** pattern and dispatches to
the first template that `fullmatch`es the clicked `custom_id`. Because
`re.compile` caches, two `DynamicItem` classes declared with the *same*
pattern string collapse into a **single** registry entry — the one
registered last wins, and every click on the others dies with "This
interaction failed". Give each class its own non-overlapping template
(one action per template, or a disjoint `(?P<action>a|b)` alternation),
never a shared "all actions" regex.
`test_dynamic_item_templates_do_not_overlap` in
`tests/test_persistent_views.py` enforces this — add new `DynamicItem`
classes to `_dynamic_item_cases()` so they are covered.

### Never put in a `custom_id`
- `locale` → fetch from interaction via `i18n.get_user_locale(interaction)`
- Secrets, tokens, webhook URLs
- Anything the user should not be able to see (custom_ids are exposed to the
  Discord client)

---

## Authorization

**No single rule fits every view.** Pick the simplest model that preserves
today's UX, and document it in a comment above `register_persistent`.

| View type | Auth model | How |
|---|---|---|
| Public informational (`/moddy`, `/roll`) | **Public** | No check. Anyone who can see the message can click. |
| Personal data (reminders, preferences, saved messages, user cases) | **Owner only** | Encode `user_id` in the custom_id (via a `DynamicItem`), compare to `interaction.user.id` on click. Reject mismatches with an ephemeral error. |
| Guild config panels (`/config`, `modules/configs/*`) | **Guild permission** | `interaction.guild_id` is already on the interaction — a static namespaced custom_id plus a re-checked `manage_guild` permission is enough. No `DynamicItem` needed for this class of view. Use the shared `modules/configs/_common.py::check_guild_perms(interaction)` helper rather than re-implementing the check per panel — it also carries the one staff key (`t.config`: a staffer, on an **ephemeral** panel only), which a hand-rolled check would miss. |
| Staff tools (`staff/*`) | **Staff rank** | On click, re-run `utils/staff_permissions.py` check — no user_id in custom_id, unless the view is also owner-scoped (e.g. "only the staffer who opened this may use it"), in which case encode `owner_id` too. |

When the auth check fails, respond with an ephemeral
`utils/components_v2.create_error_message(...)` — never silently swallow.
Owner-only rejections share one i18n key pair,
`errors.not_your_message` (title + description, in
[`locales/fr.json`](../../locales/fr.json) and
[`locales/en-US.json`](../../locales/en-US.json)) — reuse it instead of adding
a per-view key.

---

## State reconstruction

Persistent views cannot remember anything between clicks. That is actually
*the* feature — it forces a clean flow:

1. **Click arrives** → `on_foo(interaction)` runs on either the live view or
   the registered shell (or, for a `DynamicItem`, on a freshly reconstructed
   instance — see "How discord.py persistence works" above).
2. **Re-derive context** from `interaction`:
   ```python
   bot = interaction.client
   locale = i18n.get_user_locale(interaction)
   user_id = interaction.user.id
   guild_id = interaction.guild_id
   ```
3. **Fetch fresh data** from the database / Discord API — don't trust any
   cached list stored on `self`.
4. **Build a new view** with the fresh state and `edit_message(view=...)`.

### Working-copy / pending edits
Several guild config panels (e.g. `AutoRoleConfigView`,
`StarboardConfigView`) hold a `working_config` with unsaved changes in
memory. After a restart — or when a click falls back to the shared
registered shell (see the mutate-and-resend gotcha below) — those are lost.
**Accepted UX**: the view rebuilds from the DB-saved config on the next
click; the user re-applies their unsaved edits. No drafts table.

### Short-lived input state (utility tools)
Some tool cards act on input that fits neither a `custom_id` nor the message
itself — `/regex`'s pattern + test text, `/username`'s list of found profiles.
They store it with `utils.tool_card.save_state()` (Redis, 24 h TTL, in-process
LRU when Redis is down) and put only the 10-char token in the `custom_id` of a
`DynamicItem`. The item is persistent — it survives restarts — but the data
behind it has a lifetime: once the token is gone the click answers
`expired_card()` ("run the command again"). **Accepted UX**, same reasoning as
the working copies above: the input is the user's own, retyping it is cheap,
and keeping it forever would store user text for no reason. Prefer, in order:
state in the `custom_id` → state re-derived from `interaction.message` → a
state token. See docs/features/TOOLS.md §6.

---

## Two gotchas found migrating the guild config panels

These are not obvious from the contract above and bit every `working_config`
panel during the migration. Apply both as a matter of course to any new view
that keeps unsaved edits on `self`.

1. **Mutate-and-resend-`self` is unsafe for a registered persistent view.**
   `self.working_config[...] = x; self._build_view(); await
   interaction.response.edit_message(view=self)` is fine for a live,
   per-message view instance — but `register_persistent` registers exactly
   **one** shared instance via `bot.add_view(cls())`, and discord.py falls
   back to dispatching clicks on *any* message whose specific view isn't in
   its in-memory cache to that **same** shared object. If the callback
   mutates `self` in place, two different guilds whose panels both fall back
   to the shell in the same window would be editing the same Python object's
   `working_config` — one guild's in-progress edit becoming visible on
   another guild's message. **Fix**: never resend `view=self`. Every
   callback derives a **new** `FooConfigView(...)` instance from
   `interaction` (fresh `bot`, `guild_id`, `user_id`, `locale`) and edits
   with that. Decide whether `self`'s in-memory state is trustworthy (it is,
   if e.g. `self.guild_id` still matches `interaction.guild_id` — this
   really is the live per-message instance) or must be reloaded from the DB
   (it's the shared shell, or a stale instance for a different guild).
   `DynamicItem`-based views (reminders, saved messages, preferences) don't
   have this problem at all — `bot.add_dynamic_items()` registers the item
   *class*, not a shared instance, so there is no single shared object to
   leak state through.

2. **A conditionally-rendered button/select's `custom_id` is only known to
   discord.py if the registered shell instance happens to include it.** If
   `back`/`save`/`cancel`/`delete` only appear depending on
   `has_changes`/`has_existing_config`, a bare shell built with the class's
   defaults would never register those custom_ids — a live message showing
   "Save" + "Cancel" would dispatch nowhere after a restart, exactly the
   failure persistence exists to prevent. **Fix**: give the shell an
   `is_shell = self.bot is None` escape hatch and, on that branch only,
   render **every** variant of every conditional item (all buttons
   together, every mode's selects together) purely so their custom_ids get
   registered — this instance is never actually sent to a user.

---

## Registration flow

1. `bot.setup_hook()` runs once on startup
2. Cogs are loaded via `await self.load_extensions()`
3. Immediately after, `register_all_persistent_views(self)` is called
4. That function walks `_collect_persistent_view_classes()` and calls
   `cls.register_persistent(bot)` on each class
5. Each class typically calls `bot.add_view(cls())` (regular view) or
   `bot.add_dynamic_items(ItemClass, ...)` (`DynamicItem`-based view)

If a single view fails to register, the error is logged and the bot
continues — persistence is best-effort, it should never prevent startup.

---

## Cookbook: adding or migrating a view

Given a `BaseView` subclass like `OldView(bot, guild_id, user_id, locale)`:

1. **Pick an auth model** (see table above) and write it in a 1-line
   docstring/comment.
2. **Make every constructor arg optional** with safe defaults so
   `OldView()` works, including any `parent_view` — a live view object
   cannot be reconstructed from a custom_id. Drop the reference; have
   "Back" build a fresh parent from the DB instead.
3. **Guard any `self.bot.something` access** inside `_build_view` with
   `if self.bot is not None:` so the shell can build without a live bot.
4. **Add `custom_id` to every button / select** using module-level
   constants. Namespaced: `moddy:<cog>:<view>:<action>`.
5. **Rewrite callbacks** to re-derive `bot`, `locale`, `user_id`,
   `guild_id` from `interaction` instead of `self`. Never resend
   `view=self` on a registered view — see gotcha 1 above.
6. **For user-scoped or entity-scoped views**: use a `DynamicItem`
   subclass with a `template=` regex encoding the id (`user_id`,
   `case_id`, a page number, …) — see the reference implementations below.
   Guild config panels don't need this (`interaction.guild_id` is already
   available); most owner-scoped and entity-scoped views do.
7. **If any button/select only renders conditionally**, add the
   `is_shell` escape hatch (gotcha 2 above) so every variant's custom_id
   still gets registered.
8. **Set `__persistent__ = True`**.
9. **Implement `register_persistent`**: `bot.add_view(cls())` for a regular
   view, or `bot.add_dynamic_items(ItemClass)` for a `DynamicItem`-based one.
10. **Add the class** to
    `utils/persistent_views.py::_collect_persistent_view_classes()`.
11. **Verify**: `python3 -m pytest tests/test_persistent_views.py -k <name> -q`
    (see "Verifying a view is persistent" below for what it checks).

### Reference implementations to copy from

- **Regular persistent view, public auth**: `ModdyMainView`
  ([cogs/moddy.py](../../cogs/moddy.py)) — the canonical `if self.bot is not
  None:` guard.
- **Regular persistent view, guild permission auth**:
  `SocialNotificationsConfigView`
  ([modules/configs/social_notifications_config.py](../../modules/configs/social_notifications_config.py)).
- **`DynamicItem`, owner-scoped**: `ReminderManageButton`
  ([cogs/reminder.py](../../cogs/reminder.py)) — encodes `owner_id` in the
  custom_id, rejects mismatches ephemerally.
- **`DynamicItem`, entity-scoped, no live view at all** (marker-view
  pattern — use when several unrelated cards share one button type):
  `ShadowAnnotateButton` ([utils/automod_shadow_views.py](../../utils/automod_shadow_views.py),
  simplest), `ApprovalButton` ([utils/automod_approval_views.py](../../utils/automod_approval_views.py),
  automod moderator approval, `moddy:automod:approval:<ok|no>:<id>`, state in
  `automod_pending_approvals`) and the five buttons in
  [`utils/appeal_views.py`](../../utils/appeal_views.py). Both wrap every
  callback in a local `_guarded` decorator — **copy that too**: a
  `DynamicItem` dispatched via `bot.add_dynamic_items` has no live
  `BaseView`, so `BaseView.on_error` never fires, and an unwrapped
  exception simply vanishes instead of reaching the user or the error
  handler.

---

## Verifying a view is persistent

```bash
# once per environment — requirements-dev.txt alone does not pull in discord.py
python3 -m pip install -r requirements.txt -r requirements-dev.txt

# after changing one view/module:
python3 -m pytest tests/test_persistent_views.py -k <name> -q

# the whole persistence contract suite:
python3 -m pytest tests/test_persistent_views.py -q

# full test suite before opening a PR:
python3 -m pytest -q
```

`tests/test_persistent_views.py` parametrizes over every class in
`_collect_persistent_view_classes()` (plus the known `DynamicItem`
subclasses) and asserts, per class: it constructs as a bare shell with no
arguments; `__persistent__` is `True`; `timeout is None`; `is_persistent()`
is `True`; every non-URL custom_id matches the
`moddy:<cog>:<view>:<action>[:<param>]` shape; and no two registered views
share a custom_id. Add a new view to the file's parametrization (or to
`_collect_persistent_view_classes()`, which it reads from automatically) as
part of the same commit that migrates it — a view is not done until this
suite covers it.

`bot.add_view(v)` will silently accept a non-persistent view; clicks will
just never dispatch. The test suite is what actually catches that, not a
manual assertion.

---

## Deliberate exclusions

Views that are intentionally **not** persistent, and why. Adding a new
exclusion requires the same kind of concrete justification as these — "it
was easier not to" is not one.

- **Modals (`BaseModal`)** — Discord treats modal submission as a one-shot
  interaction tied to the owning message's in-memory component store.
  `discord.ui.Modal` already defaults to `timeout=None`, so modals will
  not expire mid-edit as long as the bot stays up. On restart, any open
  modal is effectively lost — the user re-opens it.
- **`ErrorView`, `FallbackErrorView`, `PermissionErrorView`,
  `CooldownErrorView`, `NotFoundView`** ([cogs/error_handler.py](../../cogs/error_handler.py),
  [bot.py](../../bot.py)) — error-recovery UI, URL-only buttons or none at all.
  Nothing to register, and `FallbackErrorView` in particular must not depend
  on the registry it may be reporting a failure in.
- **`cogs/webhook.py::WebhookView`** — displays webhook tokens / URLs which
  are secret and should not be re-rendered after a restart. Keep as-is;
  users re-run the command.
- **`staff/framework/views.py::ConfirmView`,
  `staff/framework/context.py::_ModalButtonView`** — generic confirm/cancel
  and "click to open a modal" shims whose behaviour is an in-memory Python
  callable with no stable identity. Not serialisable into a custom_id. Their
  short timeouts (60s/300s) are a deliberate safety property, not an
  oversight.
- **`staff/commands/dev/sql.py::SqlConfirmView`** — confirming an arbitrary
  SQL statement after a restart would execute a query typed in a different
  process lifetime, with no visible context. `timeout=60` is intentional.
- **`utils/case_management_views.py::CaseCreationView`, `AddSanctionView`,
  `RevokeSanctionView`** — each is constructed with an `on_done`/`on_created`
  Python callable supplied by the staff command that opened it; same
  no-stable-identity shape as `ConfirmView` above. A partially-built
  moderation case must not be silently resurrected on restart, either.
- **`staff/commands/dev/emoji_preview.py::EmojiPreviewView`** — "Temporary
  by design" per its own docstring: every control is a no-op preview
  handler with nothing to reconstruct.
- **`cogs/translate.py::TranslateView`, `cogs/invite.py::InviteView` /
  `ServerInfoView`, `cogs/user.py::UserInfoView` (except its staff Flex button, a persistent `DynamicItem` — `utils/staff_flex.py`),
  `cogs/emoji.py::EmojiNavigationView`** — each renders from a payload
  fetched once from an external API (DeepL, Discord's invite/user APIs) and
  held only in memory; persisting them means re-fetching from that API on
  every click after a restart, which is a real cost/behaviour tradeoff that
  hasn't been made yet. `NEEDS DECISION` if picked up again.
- **`utils/staff_help_view.py::StaffHelpView`** — overlaps with
  `staff/commands/team/help.py::HelpView`, which is already persistent and
  covers the same catalogue. Confirm `StaffHelpView` is still reachable
  before deciding whether it needs migrating or removing.
- **Every view with zero interactive children** (`AvatarView`, `BannerView`,
  `RollView`, `TextResultView`, static info/log cards, …) or whose only
  children are `ButtonStyle.link` buttons (e.g. `SubscriptionView`, and
  `utils/expiration_views.py::build_expiration_dm_view`, whose only control is
  the *Rejoin the server* invite link) — `bot.add_view()` on these is a no-op. Do not add `__persistent__`; there
  is nothing to register.
- **`utils/transcription_views.py::TranscribePromptView`** — the one-button
  message posted under a voice message. It is a `BaseView` with
  `timeout=None` whose only child is `TranscribeButton`, a persistent
  `DynamicItem` (`template=r"moddy:vtr:go:<channel_id>:<message_id>"`)
  registered separately through `TranscriptionPersistence`
  (`bot.add_dynamic_items(...)`, same marker-view pattern as
  `AppealPersistence`). Registering the wrapper as a shell would be
  meaningless — it carries no state and cannot be built without a message id,
  while the button reconstructs itself from its custom_id on every click.
  The result cards (`render_transcription_card`, `render_loading_card`,
  `render_error_card`) have zero interactive children, so the "nothing to
  register" case above applies to them.
- **`utils/shades_views.py::undo_carrier`** (P2-04) — the plain `ui.View`
  under a Shades server log that carries the **Undo** button. Server logs
  are classic embeds sent by Moddy's own webhook (`serverlogs/`), and Discord
  rejects the `IS_COMPONENTS_V2` flag next to an embed, so the carrier cannot
  be a `BaseView` / `LayoutView`. Its only child is `UndoButton`, a persistent
  `DynamicItem` (`template=r"moddy:shades:undo:(?P<run>\d{1,20})"`) registered
  with the other Shades buttons (`utils/shades_views.DYNAMIC_ITEMS`,
  `bot.add_dynamic_items(...)`). The run is re-read from `action_runs` on
  every click, so the carrier has nothing to rebuild.
- **`utils/shades_debug_views.py::carrier`** (temporary) — the plain
  `ui.View` holding the team **Debug** button under a shade's message. A
  shade speaks in plain text (CLAUDE.md rule 1 exception) and a plain
  message cannot carry the `IS_COMPONENTS_V2` flag, so the carrier cannot be
  a `BaseView`. Its only child is `DebugButton`, a persistent `DynamicItem`
  (`template=r"moddy:shades:debug:(?P<id>[0-9a-zA-Z]{6,40})"`) registered by
  `ShadesDebugPersistence`; the turn is re-read from Redis and the team
  re-checked on every click, so the carrier has nothing to rebuild.
- **`modules/starboard.py::_StarboardCardView`** — the view itself is a
  plain, non-`BaseView` container for two children: a `ButtonStyle.link`
  jump button (nothing to register — "zero interactive children" case
  above applies to link buttons) and `_StarboardReactorsButton`, a
  persistent `DynamicItem` (`template=r"moddy:starboard:reactors:..."`)
  registered separately via `StarboardCardPersistence.register_persistent`
  (`bot.add_dynamic_items(...)`, same pattern as
  `utils/appeal_views.py::AppealPersistence`). Neither child needs
  `_StarboardCardView` itself to be persistent or a `BaseView`: the
  starboard card is sent with a real `discord.Embed` (documented CLAUDE.md
  exception, see the module's docstring), and Discord rejects combining the
  `IS_COMPONENTS_V2` flag (which `BaseView`/`ui.LayoutView` always sets)
  with a classic embed. `_StarboardReactorsButton`'s callback is guarded
  with `report_component_error` instead of a live view's `on_error`, same
  as the appeal buttons.
- **`modules/configs/logs_config.py::LogsCategoryView`** — the `/config` →
  Logs *category* screen (its destinations and its paginated event
  checklist). Every one of its children is a persistent `DynamicItem`
  carrying the category — and, for the checklist, the page — in its
  `custom_id` (`moddy:logs:catchan:<category>`,
  `moddy:logs:catev:<category>:<page>`,
  `moddy:logs:catbtn:<action>:<category>:<page>`), registered through
  `LogsPersistence.register_persistent` (`bot.add_dynamic_items(...)`, same
  marker-view pattern as `AppealPersistence` and `TranscriptionPersistence`).
  Registering the wrapper as a shell would be meaningless: it cannot be
  built without a category id, and there is nothing left for it to carry
  once its three items reconstruct themselves from their custom_id on every
  click. That is also why this screen applies every change immediately
  instead of staging edits behind a Save button — same reasoning as
  `StaffManagerPanel` below. The root and options screens
  (`LogsConfigView`, `LogsOptionsView`) *are* registered normally: their
  custom_ids are static and `interaction.guild_id` plus a Manage Server
  check is the whole auth context they need.

- **`modules/configs/tickets_panel_config.py::TicketPanelConfigView`,
  `modules/configs/tickets_category_config.py::TicketCategoryConfigView` /
  `TicketPermissionsConfigView`** — the `/config` → Tickets screens below the
  module root. Every one of their children is a persistent `DynamicItem`
  carrying the panel id, and where relevant the category and role ids, in its
  `custom_id` (`moddy:tickets:pnlbtn:<action>:<panel>`,
  `moddy:tickets:catdest:<panel>:<category>`,
  `moddy:tickets:permset:<panel>:<category>:<role>`, …), registered through
  `TicketsConfigPersistence.register_persistent` (`bot.add_dynamic_items(...)`,
  same marker-view pattern as `LogsPersistence`). Registering the wrappers as
  shells would be meaningless: none of them can be built without the entity
  they configure, and there is nothing left for them to carry once their
  children reconstruct themselves from their custom_id on every click. That is
  also why these screens apply every change immediately instead of staging
  edits behind a Save button — same reasoning as `LogsCategoryView` and
  `StaffManagerPanel`. The root screen (`TicketsConfigView`) *is* registered
  normally: its custom_ids are static and `interaction.guild_id` plus a Manage
  Server check is the whole auth context it needs.
- **`modules/configs/automod_ai_sanctions_config.py::TypeView` and
  `modules/configs/automod_ai_precedents_view.py::AutomodAIPrecedentsView`** —
  the `/config` → Automod *infraction type* screen and the learned-precedents
  browser. Every interactive child is a persistent `DynamicItem` carrying the
  entity in its `custom_id` (`moddy:automod:cfg:tbtn:<action>:<type>`,
  `moddy:automod:cfg:tsel:<type>`, `moddy:automod:cfg:tact:<type>`, `moddy:automod:cfg:prec:<action>:<page>`,
  `moddy:automod:cfg:precdel:<page>`), registered through
  `AutomodConfigPersistence.register_persistent` (`bot.add_dynamic_items(...)`).
  The wrappers cannot be built without a type / page and have nothing to carry
  once their items reconstruct themselves on every click, so they are not
  registered. The other Automod screens (wizard steps, home,
  sanctions list, monitoring, exemptions, advanced) are registered shells with
  static ids. The home saves instantly; the four main sub-views hold a draft and
  show Save / Cancel while it is pending (drafts are in memory, see
  AUTOMOD.md §0), so a restart only loses unsaved edits.
  The destructive confirmations (delete a custom infraction: `delyes`; delete the whole
  configuration: the shared Manage panel's `moddy:config:manage:<module>:confirm`) are
  **not** in-memory dialogs: the first click re-renders the same screen in confirmation
  mode (`confirm_delete`), whose *Yes* control is itself a persistent item, so they
  survive a restart too. The Modals
  of the panel (`SanctionModal`, `InfractionModal`, `IndicationsModal`) follow the
  standing "modals are not persistent" exclusion. The previous panel's ids
  (`moddy:automod:config:*`) were dropped on purpose: a message still showing the
  old panel stops answering until `/config` is reopened.
- **`utils/ticket_views.py::TicketPanelView`** — the public ticket panel
  message. A `BaseView` with `timeout=None` whose only interactive children are
  `TicketOpenButton` / `TicketOpenSelect`, persistent `DynamicItem`s
  (`moddy:tickets:open:<panel>:<category>`,
  `moddy:tickets:opensel:<panel>`) registered separately through
  `TicketsPersistence` — same pattern as `TranscribePromptView`. Registering
  the wrapper would be meaningless: it cannot be built without a panel.
  The *ticket-channel* views (`TicketControlView`, `TicketClosedView`,
  `TicketCloseRequestView`, `TicketEscalationView`, `TicketEscalateConfirmView`)
  are registered normally with **static** custom_ids:
  a ticket action always happens inside its own channel, so
  `interaction.channel_id` is the ticket's identity and an id in the custom_id
  would only add a second source of truth that could disagree with the channel.
  `TicketControlView`'s buttons are per-category configurable, so its
  registered shell declares **every** button id rather than the default set —
  an id the shell never declared would be a dead button after a restart.
  `TicketClosureSuggestionView` and `TicketOwnerLeftView` join them on the same
  terms — the channel is the ticket.

  `build_reopen_dm` and `build_claim_notice` have zero interactive children
  ("nothing to register" case above); `build_close_dm` no longer does, and its
  button is the interesting exception. A DM has **no ticket channel** to derive
  identity from, and by the time it is clicked — possibly days later — the
  channel and its `tickets` row may be gone entirely. So it is a `DynamicItem`,
  `utils/ticket_rating_views.py::TicketRateButton`
  (`moddy:tickets:rate:<transcript_key>`), registered through
  `TicketsPersistence`; every click re-reads the transcript row and checks that
  the clicker is the ticket's opener.

  `TicketRatingModal` and `TicketsSettingsModal` are Modals, which fall under
  the deliberate modal exclusion, as does `TicketParticipantsModal`.
  `utils/ticket_rating_views.py::TicketRatePromptView` is deliberately **not**
  registered: it lives inside a single ephemeral reply, holds the transcript it
  points at in memory for that one click, and the DM button above is the
  durable path to the same modal. Registering it would mean persisting a
  convenience that already has a permanent equivalent.

---

## Current coverage

Registered persistent views live in
[`utils/persistent_views.py`](../../utils/persistent_views.py) —
`_collect_persistent_view_classes()` is the single source of truth for
"what survives a restart today." As of the last migration pass it includes
the `/moddy` views, `/config` and every `modules/configs/*` panel, social
notifications, `/cases` & `/mycases`, automod appeals and shadow-mode
annotations, reminders, preferences, saved messages, and the staff
help/server-list/manager panels, and the notification abuse-report review
buttons (`NotificationsPersistence`, see [NOTIFICATIONS.md](NOTIFICATIONS.md))
— a report opened today must still be decidable after next week's deploy, so
each of its buttons carries the report uuid in its custom_id and rebuilds from
the database on each click. The notification DMs themselves carry no component
at all: their origin is one greyed `sent by` line, which cannot lose its
handler in the first place.

**Support requests** (`SupportPersistence`, see
[SUPPORT_REQUESTS.md](../features/SUPPORT_REQUESTS.md)) follow the same pattern: Claim,
Reply and Close on the staff card, and the requester's own Reply button on the
DM, each carrying the request uuid. The **Configure it for me** entry point
(`moddy:support:confighelp[:<guild_id>]`) is the rare public button with no
owner in its id at all: whoever clicks it *is* the person asking, so there is
nothing to authorize. The beta campaign's **Translate** button
(`BetaPersistence`) is public for the same reason and can show nothing its
reader was not already sent — it re-renders the recipient's own notification
from its stored template.

**Bump prospects** (`BumpProspectPersistence`, see
[BUMP_PROSPECTS.md](../features/BUMP_PROSPECTS.md)): Invite, Claim/Unclaim,
Close and Reopen on the team card, each carrying the prospect server's id
(`moddy:bumpprospect:<action>:<guild_id>`) and re-checking the `bump_prospect`
staff node on every click.

**Tickets** (see [TICKETS.md](../features/TICKETS.md)) cover both models at once. Every
interactive card posted *in a ticket channel* — the control bar, the closing
card, the close request, the escalation notice, the closure suggestion, the
"author left" card — uses a static custom_id, because the channel a click
comes from **is** the ticket (the archiving spinner, posted instead of the
closing card when the channel is about to be auto-deleted, has no
interactive child at all). The closing **DM** cannot use a static
custom_id: it has no ticket channel, and by the time its "leave a review"
button is clicked the channel may have been deleted outright (the default
path) or still be there (`keep_channel_on_close`) — either way the DM must
not assume. So that one is a `DynamicItem` carrying the transcript key
(`TicketRateButton`), and it resolves the guild, the opener and the staff from
`ticket_transcripts` rather than from `tickets` — which is exactly why
transcripts have no foreign key on that table.

**`/team access`** (`utils/team_access_views.py`, see
[LINKED_ROLES.md](../features/LINKED_ROLES.md)) is two surfaces with two different auth
models on the same flow. The staffer's picker is requester-scoped: the
selection is carried in the *next* view's custom_ids (`…:pick:<requester>:<bitfield>`,
`…:send:<requester>:<bitfield>`) rather than staged on `self`, which is what
lets a picker survive a restart mid-choice. The request card an administrator
answers re-derives its authorization from `interaction.user.guild_permissions.administrator`
on every click, so a member who was an admin when the card was posted and is
not one now cannot answer it. The requested bitfield rides in the custom_id and
is **re-filtered through the catalogue** on the way out (`value_to_keys`), so a
hand-edited id cannot smuggle `administrator` past the picker. Accepting edits
a role's permissions: treat that file like the one below.

**`staff/commands/manage/staff.py::StaffManagerPanel`** grants and revokes
staff roles/permissions. Making it persistent required changing its
edit-then-Save flow to apply each change immediately (see the class's own
comments) because `DynamicItem`s reconstruct from scratch on every click —
there is no `self` to stage edits on. Treat any further change to that file
as touching a privilege-escalation surface: get a second reviewer, not just
green tests.
