"""
Every Discord surface of the Tickets module.

Four kinds of message live here, and they have deliberately different
persistence models:

- **The panel** (posted in a public channel). Its buttons/options carry the
  panel and category ids, so they are :class:`discord.ui.DynamicItem`\\ s
  reconstructed from their ``custom_id`` on every click.
- **The ticket control bar** (pinned in the ticket channel), **the closing
  card**, **the close request** (asked either way round — see
  docs/features/TICKETS.md), **the escalation notice** and **the claim notice**.
  A ticket action always happens *inside* its own channel, so
  ``interaction.channel_id`` is the ticket's identity: these need no id in
  their custom_ids at all and are plain registered persistent views with
  static ones.
- **The escalation confirmation** (ephemeral) — same reasoning, same static ids.
- **The DMs** (closed, reopened), which have no interactive child at all.

Authorization is never carried by a view. Every callback resolves the ticket
from the channel, the category from the guild's config, and the actor's
permissions from their roles — see ``services/ticket_service.py``. A stale
button clicked a month after a restart is therefore exactly as safe as a fresh
one.

**Buttons live outside the container, mentions live in their own message.**
Two rules that shape every card below:

- A Components V2 ``Container`` is the card; the actions belong under it, not
  inside its frame. Every view here adds its container first and its
  ``ActionRow``\\ s to the view itself afterwards.
- Discord rejects a message carrying both the ``IS_COMPONENTS_V2`` flag and a
  ``content`` field, and discord.py sets that flag for any ``LayoutView`` — so
  a ping can never ride along with a card anyway. It goes out as its own
  message, which the service deletes immediately
  (``TicketService.ping``): it rings once and leaves nothing behind.

See docs/features/TICKETS.md and docs/guides/PERSISTENT_VIEWS.md.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Sequence

import discord
from discord import ui

from config import COLORS
from cogs.error_handler import BaseView, BaseModal
from modules.tickets import (
    BTN_CLAIM,
    BTN_CLOSE,
    BTN_CLOSE_REQUEST,
    BTN_ESCALATE,
    BTN_NUDGE,
    BTN_PARTICIPANTS,
    BTN_STAFF_THREAD,
    BUTTON_STYLES,
    DEFAULT_ACCENT_COLOR,
    DEFAULT_TICKET_BUTTONS,
    MAX_TICKET_MESSAGE,
    PERM_ADMIN,
    PERM_CLOSE,
    PERM_PARTICIPANTS,
    PERM_VIEW,
    STYLE_SELECT,
    TICKET_BUTTONS,
    find_category,
    find_panel,
    is_modmail,
    member_permissions,
    parse_emoji,
    split_message_blocks,
    staff_role_ids,
)
from moddy.ui import (
    OverflowMenu, OverflowMenuActionItem, OverflowMenuActionItemStyle,
    OverflowMenuGroup,
)
from utils.components_v2 import create_error_message, create_success_message
from utils.emojis import (
    BACK, DELETE, DONE, GROUPS, INFO, LOADING, MIC_OFF, PENDING, TICKET, TICKET_CLAIM,
    TICKET_CLOSE, TICKET_CLOSE_REQUEST, TICKET_CONTINUE, TICKET_ESCALATE,
    TICKET_MOVE, TICKET_NUDGE, TICKET_PARTICIPANTS,
    TICKET_REOPEN, TICKET_REQUEST, WARNING,
    TICKET_STAFF_THREAD,
)
from utils.i18n import i18n, t
from utils.members import profile_link

logger = logging.getLogger('moddy.tickets.views')

# --------------------------------------------------------------------------- #
# custom_id constants.
#
# The ticket-scoped ones are static on purpose: the channel the click comes
# from *is* the ticket. Adding an id would only create a second source of truth
# that could disagree with the channel.
# --------------------------------------------------------------------------- #
#: The icon of each action under a ticket: on its button, and where /config
#: chooses which buttons are shown.
TICKET_BUTTON_ICONS: Dict[str, str] = {
    BTN_CLOSE: TICKET_CLOSE,
    BTN_CLAIM: TICKET_CLAIM,
    BTN_ESCALATE: TICKET_ESCALATE,
    BTN_STAFF_THREAD: TICKET_STAFF_THREAD,
    BTN_PARTICIPANTS: TICKET_PARTICIPANTS,
    BTN_NUDGE: TICKET_NUDGE,
    BTN_CLOSE_REQUEST: TICKET_CLOSE_REQUEST,
}

_CID_CTRL = {
    BTN_CLOSE: "moddy:tickets:ctrl:close",
    BTN_CLAIM: "moddy:tickets:ctrl:claim",
    BTN_ESCALATE: "moddy:tickets:ctrl:escalate",
    BTN_STAFF_THREAD: "moddy:tickets:ctrl:staff_thread",
    BTN_PARTICIPANTS: "moddy:tickets:ctrl:participants",
    BTN_NUDGE: "moddy:tickets:ctrl:nudge",
    BTN_CLOSE_REQUEST: "moddy:tickets:ctrl:close_request",
}

# The same actions inside the "…" menu. Distinct ids, so a click always says
# which of the two components it came from.
_CID_CTRL_MENU = {key: f"moddy:tickets:ctrlmenu:{key}" for key in _CID_CTRL}

_CID_CLOSED_REOPEN = "moddy:tickets:closed:reopen"
_CID_CLOSED_DELETE = "moddy:tickets:closed:delete"

_CID_REQUEST_ACCEPT = "moddy:tickets:request:accept"
_CID_REQUEST_REFUSE = "moddy:tickets:request:refuse"

_CID_ESCALATED_CANCEL = "moddy:tickets:escalated:cancel"

_CID_LEFT_CLOSE = "moddy:tickets:left:close"
_CID_LEFT_KEEP = "moddy:tickets:left:keep"

_CID_SUGGEST_CLOSE = "moddy:tickets:suggest:close"
_CID_SUGGEST_DISMISS = "moddy:tickets:suggest:dismiss"

_CID_ESC_KEEP = "moddy:tickets:escalate:keep"
_CID_ESC_MUTE = "moddy:tickets:escalate:mute"
_CID_ESC_DROP = "moddy:tickets:escalate:drop"

# Panel ids are `p_xxxxxx` / `c_xxxxxx` (see modules/tickets.py), but a config
# written by Brocoli may use readable ones, with hyphens (`support-panel`).
_ENTRY_ID = r"[a-z0-9_-]+"

# One row per five buttons — Discord's ActionRow limit.
_BUTTONS_PER_ROW = 5

# Discord's limit for a whole Components V2 message, nested components included.
_MAX_COMPONENTS = 40


# =========================================================================== #
# Shared helpers
# =========================================================================== #
def _guarded(callback):
    """Route a dynamic-item callback error to the central handler.

    A ``DynamicItem`` dispatched through ``bot.add_dynamic_items`` has no live
    ``BaseView``, so ``BaseView.on_error`` never fires and an unhandled
    exception would simply vanish. See docs/guides/PERSISTENT_VIEWS.md.
    """
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


async def _ack(interaction: discord.Interaction, *, update: bool = False) -> None:
    """Acknowledge the interaction now (Discord wants an answer within 3 s).

    Idempotent: does nothing when something already answered. ``update=True``
    is the quiet component acknowledgement (``defer()``) for a click that will
    rewrite its own message through ``edit_original_response``; otherwise an
    ephemeral "thinking" message is shown, to be replaced by the follow-up.
    """
    if interaction.response.is_done():
        return
    if update:
        await interaction.response.defer()
    else:
        await interaction.response.defer(ephemeral=True, thinking=True)


async def send_error(interaction: discord.Interaction, description: str,
                     locale: Optional[str] = None) -> None:
    """Ephemeral error card, whatever state the interaction is in."""
    locale = locale or i18n.get_user_locale(interaction)
    view = create_error_message(
        t('modules.tickets.errors.title', locale=locale), description)
    if interaction.response.is_done():
        await interaction.followup.send(view=view, ephemeral=True)
    else:
        await interaction.response.send_message(view=view, ephemeral=True)


async def send_success(interaction: discord.Interaction, title: str,
                       description: str) -> None:
    view = create_success_message(title, description)
    if interaction.response.is_done():
        await interaction.followup.send(view=view, ephemeral=True)
    else:
        await interaction.response.send_message(view=view, ephemeral=True)


def as_ticket_error(result):
    """The :class:`TicketError` behind a refused / failed ticket action (P2-02).

    The service's own error when there is one; otherwise the runner's reason
    (a Discord refusal, a timeout...) wrapped so it renders the same way.
    """
    from services.ticket_service import TicketError

    if isinstance(result.native, TicketError):
        return result.native
    return TicketError(result.reason or 'actions.reasons.internal', **result.reason_vars)


async def handle_ticket_error(interaction: discord.Interaction, error) -> None:
    """Turn a :class:`TicketError` into an ephemeral card in the actor's language."""
    locale = i18n.get_user_locale(interaction)
    await send_error(interaction, error.message(locale), locale)


def _accent(panel: Dict[str, Any]) -> discord.Colour:
    return discord.Colour(panel.get('accent_color') or DEFAULT_ACCENT_COLOR)


def _category_label(category: Dict[str, Any]) -> str:
    return (category.get('name') or '')[:80]


def add_message_body(container: ui.Container, body: Optional[str]) -> None:
    """Render an admin-written ticket message into a container.

    A line holding nothing but ``---`` becomes a real Components V2 separator:
    it is the only piece of layout an admin can ask for from a text box, and
    markdown's own horizontal rule does not exist inside a container.
    """
    for index, block in enumerate(split_message_blocks(body)):
        if index:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(block))


def _add_rows(view: ui.LayoutView, buttons: List[ui.Item]) -> None:
    """Attach buttons to the **view**, five per row — never to the container.

    Buttons inside a container are drawn in its frame, which reads as part of
    the card; the actions on a ticket belong under it.
    """
    for start in range(0, len(buttons), _BUTTONS_PER_ROW):
        row = ui.ActionRow()
        for button in buttons[start:start + _BUTTONS_PER_ROW]:
            row.add_item(button)
        view.add_item(row)


def _transcript_button(transcript_key: Optional[str], locale: str
                       ) -> Optional[ui.Button]:
    """The "view the transcript" link, or ``None`` when there is no archive.

    A link button carries no custom_id, so it costs a persistent view nothing:
    only the interactive children are rebound at startup.
    """
    if not transcript_key:
        return None
    from services.ticket_transcript_service import transcript_url
    return ui.Button(
        style=discord.ButtonStyle.link,
        label=t('modules.tickets.transcript.view', locale=locale),
        emoji=discord.PartialEmoji.from_str(TICKET) if TICKET else None,
        url=transcript_url(transcript_key))


def _button(custom_id: str, label: str, emoji: str,
            style: discord.ButtonStyle, callback) -> ui.Button:
    button = ui.Button(label=label[:80], style=style, custom_id=custom_id,
                       emoji=discord.PartialEmoji.from_str(emoji))
    button.callback = callback
    return button


# =========================================================================== #
# 1. The panel (public message with the open buttons / select)
# =========================================================================== #
class TicketOpenButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:tickets:open:(?P<panel_id>{_ENTRY_ID}):(?P<category_id>{_ENTRY_ID})",
):
    """One category button on a ticket panel. Auth: public (checked on click)."""

    def __init__(self, panel_id: str, category_id: str,
                 category: Optional[Dict[str, Any]] = None):
        category = category or {}
        super().__init__(
            ui.Button(
                label=_category_label(category) or "—",
                style=BUTTON_STYLES.get(category.get('button_style'),
                                        discord.ButtonStyle.primary),
                emoji=parse_emoji(category.get('emoji')),
                custom_id=f"moddy:tickets:open:{panel_id}:{category_id}",
            )
        )
        self.panel_id = panel_id
        self.category_id = category_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['panel_id'], match['category_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await _open_from_panel(interaction, self.panel_id, self.category_id)


class TicketOpenSelect(
    ui.DynamicItem[ui.Select],
    template=rf"moddy:tickets:opensel:(?P<panel_id>{_ENTRY_ID})",
):
    """The category dropdown of a select-style panel. Auth: public."""

    def __init__(self, panel_id: str, panel: Optional[Dict[str, Any]] = None,
                 categories: Optional[List[Dict[str, Any]]] = None):
        panel = panel or {}
        options = [
            discord.SelectOption(
                label=_category_label(category) or "—",
                value=category['id'],
                description=(category.get('description') or None),
                emoji=parse_emoji(category.get('emoji')),
            )
            for category in (categories or [])
        ] or [discord.SelectOption(label="—", value="none")]

        super().__init__(
            ui.Select(
                placeholder=panel.get('placeholder') or None,
                options=options,
                min_values=1, max_values=1,
                custom_id=f"moddy:tickets:opensel:{panel_id}",
            )
        )
        self.panel_id = panel_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['panel_id'])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        values = interaction.data.get('values') or []
        if not values or values[0] == "none":
            await interaction.response.defer()
            return
        await _open_from_panel(interaction, self.panel_id, values[0])


async def _open_from_panel(interaction: discord.Interaction, panel_id: str,
                           category_id: str) -> None:
    """Shared body of both panel controls: open a ticket, or say why not.

    Runs the ``tickets.open`` action (``services/ticket_actions.py``, P2-02):
    the same path as a shade's "open me a ticket". The answers are unchanged:
    an error card with the reason, or the success card with the channel.
    """
    from actions.adapters.slash import reason_text, run_interaction

    locale = i18n.get_user_locale(interaction)
    bot = interaction.client
    await _ack(interaction)  # module lookup + channel creation are slow
    if getattr(bot, 'tickets', None) is None or interaction.guild is None:
        await send_error(interaction,
                         t('modules.tickets.errors.unavailable', locale=locale), locale)
        return

    result = await run_interaction(interaction, "tickets.open",
                                   category=f"{panel_id}:{category_id}")
    if not result.ok:
        await send_error(interaction, reason_text(result, locale), locale)
        return

    await interaction.followup.send(
        view=create_success_message(
            t('modules.tickets.open.success_title', locale=locale),
            t('modules.tickets.open.success_description', locale=locale,
              channel=result.native.mention)),
        ephemeral=True)


class TicketPanelView(BaseView):
    """The panel message. Not registered: it is a shell around dynamic items.

    Persistence lives entirely in :class:`TicketOpenButton` /
    :class:`TicketOpenSelect`, registered through :class:`TicketsPersistence` —
    same pattern as ``TranscribePromptView``. Registering the wrapper would be
    meaningless: it cannot be built without a panel, and its children
    reconstruct themselves from their custom_id on every click.
    """

    def __init__(self, panel: Dict[str, Any], categories: List[Dict[str, Any]]):
        super().__init__()  # timeout=None
        container = ui.Container(accent_colour=_accent(panel))

        title = panel.get('title') or panel.get('name')
        container.add_item(ui.TextDisplay(f"### {TICKET} {title}"))
        if panel.get('description'):
            container.add_item(ui.TextDisplay(panel['description']))

        self.add_item(container)

        if panel.get('style') == STYLE_SELECT:
            row = ui.ActionRow()
            row.add_item(TicketOpenSelect(panel['id'], panel, categories))
            self.add_item(row)
            return

        # Buttons, five per row (Discord's limit).
        for start in range(0, len(categories), 5):
            row = ui.ActionRow()
            for category in categories[start:start + 5]:
                row.add_item(TicketOpenButton(panel['id'], category['id'], category))
            self.add_item(row)


def build_panel_view(panel: Dict[str, Any]) -> TicketPanelView:
    """Render a panel from its stored configuration."""
    categories = [c for c in panel.get('categories', [])
                  if c.get('enabled') and c.get('discord_category_id')]
    return TicketPanelView(panel, categories)


# =========================================================================== #
# 2. The ticket control bar (pinned in the ticket channel)
# =========================================================================== #
async def _close_done_description(service, guild_id: int, locale: str) -> str:
    """The "ticket closed" confirmation text — differs by whether the channel
    was kept around (``SETTING_KEEP_CHANNEL``) or deleted (the default)."""
    from modules.tickets import SETTING_KEEP_CHANNEL

    key = ('modules.tickets.close.done_description_kept'
           if await service.setting(guild_id, SETTING_KEEP_CHANNEL)
           else 'modules.tickets.close.done_description')
    return t(key, locale=locale)


async def close_then_answer(interaction: discord.Interaction, close, answer) -> None:
    """Run a closure and answer the interaction while its channel still exists.

    The deferred "thinking" message of an interaction started inside a ticket
    lives in that very channel. When the server deletes closed channels (the
    default) any follow-up sent *after* the deletion fails with
    ``404 10008 Unknown Message``. ``close`` is a callable taking the
    ``before_delete`` hook to hand to the service; ``answer`` is the coroutine
    function sending the confirmation. It runs from the hook when the channel is
    about to go, otherwise right after the closure -- exactly once.
    """
    from services.ticket_service import TicketError

    answered = False

    async def once() -> None:
        nonlocal answered
        if answered:
            return
        answered = True
        await answer()

    try:
        await close(once)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    await once()


async def close_and_offer_rating(interaction: discord.Interaction, service,
                                 ticket: Dict[str, Any], locale: str, *,
                                 reason: Optional[str] = None,
                                 trigger: Optional[str] = None) -> None:
    """Close the ticket, then answer — with the rating card when it fits.

    This is the shared tail of every way a ticket gets closed from a click, and
    the reason the three rating prompts stay consistent. The card only replaces
    the plain confirmation when the person closing is the ticket's own opener:
    a staffer closing somebody else's ticket has nothing to rate.

    The interaction must already be deferred (or answerable) — the modal itself
    is opened by the card's button, on a later interaction, because Discord
    only accepts ``send_modal`` as the first response to one.
    """
    from db.repositories.ticket_ratings import TRIGGER_SELF_CLOSE
    from services.ticket_service import TicketError
    from utils.ticket_rating_views import offer_rating

    channel = interaction.channel

    async def answer() -> None:
        if interaction.user.id == ticket.get('owner_id'):
            try:
                if await offer_rating(interaction, interaction.client,
                                      service.home_guild(channel, ticket),
                                      channel_id=channel.id,
                                      trigger=trigger or TRIGGER_SELF_CLOSE,
                                      locale=locale):
                    return
            except Exception as e:  # noqa: BLE001 - never fail a closure over this
                import logging
                logging.getLogger('moddy.tickets.rating').warning(
                    f"[Tickets] Could not offer a rating in {channel.id}: {e}")

        await send_success(interaction,
                           t('modules.tickets.close.done_title', locale=locale),
                           await _close_done_description(
                               service, ticket['guild_id'], locale))

    async def close(hook) -> None:
        # The tickets.close action (services/ticket_actions.py, P2-02): the same
        # path as a shade. A refusal is raised back as the TicketError it was,
        # so close_then_answer answers exactly as before.
        from actions.adapters.slash import run_interaction

        result = await run_interaction(interaction, "tickets.close", reason=reason,
                                       extras={"service": service, "before_delete": hook})
        if not result.ok:
            raise as_ticket_error(result)

    await close_then_answer(interaction, close, answer)


async def _resolve(interaction: discord.Interaction, *, ack: bool = True,
                   update: bool = False):
    """``(service, ticket, panel, category)`` for the channel a click came from.

    Answers the user and returns ``None`` when the channel is not (or is no
    longer) a ticket, which is the only thing every caller does about it.

    The lookup hits the database, so the interaction is acknowledged FIRST
    (``ack``; ``update`` for a click that edits its own message). Pass
    ``ack=False`` only when the caller must answer with a modal, which has to
    be the first response.
    """
    from services.ticket_service import TicketError

    if ack:
        await _ack(interaction, update=update)
    service = getattr(interaction.client, 'tickets', None)
    locale = i18n.get_user_locale(interaction)
    if service is None or not isinstance(interaction.channel, discord.TextChannel):
        await send_error(interaction,
                         t('modules.tickets.errors.not_a_ticket', locale=locale), locale)
        return None
    try:
        ticket, panel, category = await service.resolve(interaction.channel)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return None
    return service, ticket, panel, category


class TicketControlView(BaseView):
    """The opening message of a ticket, and the actions under it.

    Its **whole** text is the category's opening message, rendered as written
    (``---`` on its own line becomes a separator): the module adds no title and
    no footer of its own, so an admin controls every word their members read.

    Which buttons appear is the category's decision too (``buttons``). The
    actions it leaves out stay one click away in the "…" menu that follows. The
    persistent shell deliberately carries *all* of them, as buttons and as menu
    actions, so that whatever a
    guild configured keeps working after a restart — a registered view matches
    on custom_id, and an id the shell never declared would be dead.

    Persistent: yes. Auth: derived from the channel — the ticket is resolved
    from ``interaction.channel_id`` and the actor's permissions from their
    roles in the ticket's category, on every single click. The buttons are
    shown to everyone who can see the ticket; each one refuses politely when
    the clicker may not use it.
    """

    __persistent__ = True

    def __init__(self, ticket: Optional[Dict[str, Any]] = None,
                 category: Optional[Dict[str, Any]] = None,
                 body: Optional[str] = None, locale: str = "en-US"):
        super().__init__()  # timeout=None
        self.ticket = ticket or {}
        self.category = category or {}
        self.body = body
        self.locale = locale
        self._build_view()

    # -- layout ------------------------------------------------------------ #
    def _enabled_buttons(self) -> List[str]:
        """Which actions this message offers, in their fixed order."""
        if not self.category:
            # The persistent shell: declare every id so no configuration ends
            # up with buttons nothing answers.
            return list(TICKET_BUTTONS)

        configured = self.category.get('buttons')
        if configured is None:
            configured = list(DEFAULT_TICKET_BUTTONS)
        return [b for b in self._available_actions() if b in configured]

    def _available_actions(self) -> List[str]:
        """Every action this category knows, shown as a button or not."""
        if self.category and not self.category.get('claim_enabled', True):
            return [b for b in TICKET_BUTTONS if b != BTN_CLAIM]
        return list(TICKET_BUTTONS)

    def _menu_actions(self) -> List[str]:
        """The actions the category hides: they go in the "…" menu."""
        if not self.category:
            return list(TICKET_BUTTONS)  # the persistent shell
        shown = self._enabled_buttons()
        return [b for b in self._available_actions() if b not in shown]

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(DEFAULT_ACCENT_COLOR))

        if self.body:
            add_message_body(container, self.body)
        else:
            # Only reachable on the persistent shell, which is never sent.
            container.add_item(ui.TextDisplay(
                f"### {TICKET} "
                f"{t('modules.tickets.channel.title', locale=self.locale, number='—')}"))

        self.add_item(container)

        specs = {
            BTN_CLOSE: (t('modules.tickets.actions.close', locale=self.locale),
                        TICKET_BUTTON_ICONS[BTN_CLOSE], discord.ButtonStyle.danger, self.on_close),
            BTN_CLAIM: (t('modules.tickets.actions.claim', locale=self.locale),
                        TICKET_BUTTON_ICONS[BTN_CLAIM], discord.ButtonStyle.primary, self.on_claim),
            BTN_ESCALATE: (t('modules.tickets.actions.escalate', locale=self.locale),
                           TICKET_BUTTON_ICONS[BTN_ESCALATE], discord.ButtonStyle.secondary,
                           self.on_escalate),
            BTN_STAFF_THREAD: (
                t('modules.tickets.actions.staff_thread', locale=self.locale),
                TICKET_BUTTON_ICONS[BTN_STAFF_THREAD], discord.ButtonStyle.secondary,
                self.on_staff_thread),
            BTN_PARTICIPANTS: (
                t('modules.tickets.actions.participants', locale=self.locale),
                TICKET_BUTTON_ICONS[BTN_PARTICIPANTS], discord.ButtonStyle.secondary,
                self.on_participants),
            BTN_NUDGE: (t('modules.tickets.actions.nudge', locale=self.locale),
                        TICKET_BUTTON_ICONS[BTN_NUDGE], discord.ButtonStyle.secondary,
                        self.on_nudge),
            BTN_CLOSE_REQUEST: (
                t('modules.tickets.actions.close_request', locale=self.locale),
                TICKET_BUTTON_ICONS[BTN_CLOSE_REQUEST], discord.ButtonStyle.secondary,
                self.on_close_request),
        }
        items: List[ui.Item] = [
            _button(_CID_CTRL[key], *specs[key]) for key in self._enabled_buttons()
        ]
        hidden = self._menu_actions()
        # The menu and each of its actions count against Discord's 40 components
        # (+ 2 rows). An opening message cut into many `---` blocks may leave no
        # room: the ticket still opens, those actions stay commands.
        used = sum(1 for _ in self.walk_children()) + len(items) + 2
        if hidden and used + 1 + len(hidden) <= _MAX_COMPONENTS:
            items.append(self._menu(hidden, specs))
            if len(items) == _BUTTONS_PER_ROW + 1:
                # The menu would sit alone on the second row: keep the last
                # button next to it.
                _add_rows(self, items[:-2])
                items = items[-2:]
        _add_rows(self, items)

    @staticmethod
    def _menu(keys: List[str], specs: Dict[str, Any]) -> OverflowMenu:
        actions = []
        for key in keys:
            label, emoji, style, callback = specs[key]
            action = OverflowMenuActionItem(
                label=label[:80], custom_id=_CID_CTRL_MENU[key], emoji=emoji,
                style=(OverflowMenuActionItemStyle.danger
                       if style is discord.ButtonStyle.danger
                       else OverflowMenuActionItemStyle.default))
            action.callback = callback
            actions.append(action)
        return OverflowMenu(OverflowMenuGroup(*actions))

    # -- callbacks (everything re-derived from the interaction) ------------ #
    async def on_close(self, interaction: discord.Interaction):
        # The modal must be the first response, so no database lookup may come
        # before it: the permission check lives in ``_do_close`` (on submit).
        locale = i18n.get_user_locale(interaction)
        await interaction.response.send_modal(
            TicketReasonModal(locale, 'close', self._do_close))

    async def _do_close(self, interaction: discord.Interaction, reason: Optional[str]):
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        locale = i18n.get_user_locale(interaction)
        if PERM_CLOSE not in member_permissions(interaction.user, category, ticket):
            # The one refusal that is really a redirection: tell them about
            # the action that *is* theirs rather than just saying no.
            await send_error(
                interaction,
                t('modules.tickets.errors.use_close_request', locale=locale), locale)
            return
        await close_and_offer_rating(interaction, service, ticket, locale,
                                     reason=reason)

    async def on_claim(self, interaction: discord.Interaction):
        resolved = await _resolve(interaction)
        if not resolved:
            return
        await run_claim(interaction, resolved[0])

    async def on_close_request(self, interaction: discord.Interaction):
        """Propose the closure to the other side — see ``request_close``."""
        locale = i18n.get_user_locale(interaction)
        await interaction.response.send_modal(
            TicketReasonModal(locale, 'close_request', self._do_close_request))

    async def _do_close_request(self, interaction: discord.Interaction,
                                reason: Optional[str]):
        from services.ticket_service import TicketError
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        await _ack(interaction)
        try:
            _, to_staff = await service.request_close(
                interaction.channel, interaction.user, reason)
        except TicketError as e:
            await handle_ticket_error(interaction, e)
            return
        locale = i18n.get_user_locale(interaction)
        side = "to_staff" if to_staff else "to_member"
        await send_success(
            interaction,
            t('modules.tickets.close_request.sent_title', locale=locale),
            t(f'modules.tickets.close_request.sent_description_{side}',
              locale=locale))

    async def on_escalate(self, interaction: discord.Interaction):
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        await start_escalation(interaction, service, ticket, category)

    async def on_staff_thread(self, interaction: discord.Interaction):
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        await run_staff_thread(interaction, service)

    async def on_nudge(self, interaction: discord.Interaction):
        resolved = await _resolve(interaction)
        if not resolved:
            return
        await run_nudge(interaction, resolved[0])

    async def on_participants(self, interaction: discord.Interaction):
        # Unavoidable lookup before the modal: the form is pre-filled with the
        # ticket's current participants, and send_modal cannot follow a defer.
        # One indexed query + cached module config.
        resolved = await _resolve(interaction, ack=False)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        await open_participants_modal(interaction, ticket, category)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: resolved from the ticket channel on every click."""
        bot.add_view(cls())


def build_ticket_message(ticket: Dict[str, Any], category: Dict[str, Any],
                         body: Optional[str], locale: str) -> TicketControlView:
    return TicketControlView(ticket, category, body, locale)


def is_control_message(message: discord.Message) -> bool:
    """Is it the message a ticket opens with? Told by its buttons, which may all
    be in the "…" menu."""
    return any("moddy:tickets:ctrl" in str(component.to_dict())
               for component in message.components)


# =========================================================================== #
# 3. The closing card
#
# Only posted when a guild opted into SETTING_KEEP_CHANNEL: the default path
# (auto-delete) never shows this — see build_archiving_message below instead.
# =========================================================================== #
class TicketClosedView(BaseView):
    """Posted when a ticket closes with the channel kept around: reopen it,
    or delete the channel for good.

    Persistent: yes. Auth: resolved from the ticket channel (``close`` to
    reopen, ``admin`` to delete — deletion destroys the conversation, so it is
    never a permission a plain agent role gets by default).
    """

    __persistent__ = True

    def __init__(self, ticket: Optional[Dict[str, Any]] = None,
                 category: Optional[Dict[str, Any]] = None,
                 actor: Optional[discord.abc.User] = None,
                 reason: Optional[str] = None, body: Optional[str] = None,
                 locale: str = "en-US", transcript_key: Optional[str] = None):
        super().__init__()  # timeout=None
        self.ticket = ticket or {}
        self.category = category or {}
        self.actor = actor
        self.reason = reason
        self.body = body
        self.locale = locale
        self.transcript_key = transcript_key
        self._build_view()

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(0x5865F2))

        container.add_item(ui.TextDisplay(
            f"### {TICKET} {t('modules.tickets.close.card_title', locale=self.locale)}"))
        lines = []
        if self.actor:
            lines.append(
                f"-# {t('modules.tickets.close.by', locale=self.locale)} "
                f"{self.actor.mention}")
        if self.reason:
            lines.append(
                f"**{t('modules.tickets.fields.reason', locale=self.locale)}**\n"
                f"{self.reason}")
        if lines:
            container.add_item(ui.TextDisplay("\n".join(lines)))
        if self.body:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            add_message_body(container, self.body)

        self.add_item(container)

        buttons = [
            _button(_CID_CLOSED_REOPEN,
                    t('modules.tickets.actions.reopen', locale=self.locale),
                    TICKET_REOPEN, discord.ButtonStyle.success, self.on_reopen),
            _button(_CID_CLOSED_DELETE,
                    t('modules.tickets.actions.delete', locale=self.locale),
                    DELETE, discord.ButtonStyle.danger, self.on_delete),
        ]
        transcript = _transcript_button(self.transcript_key, self.locale)
        if transcript is not None:
            buttons.append(transcript)
        _add_rows(self, buttons)

    async def on_reopen(self, interaction: discord.Interaction):
        from services.ticket_service import TicketError
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service = resolved[0]
        await _ack(interaction)
        try:
            await service.reopen_ticket(interaction.channel, interaction.user)
        except TicketError as e:
            await handle_ticket_error(interaction, e)
            return
        locale = i18n.get_user_locale(interaction)
        await send_success(interaction,
                           t('modules.tickets.reopen.done_title', locale=locale),
                           t('modules.tickets.reopen.done_description', locale=locale))

    async def on_delete(self, interaction: discord.Interaction):
        from services.ticket_service import TicketError
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        locale = i18n.get_user_locale(interaction)
        if PERM_ADMIN not in member_permissions(interaction.user, category, ticket):
            await send_error(
                interaction,
                t('modules.tickets.errors.missing_permission', locale=locale), locale)
            return
        await send_success(
            interaction,
            t('modules.tickets.delete.pending_title', locale=locale),
            t('modules.tickets.delete.pending_description', locale=locale))
        try:
            await service.delete_ticket(interaction.channel, interaction.user)
        except TicketError as e:
            await interaction.followup.send(
                view=create_error_message(
                    t('modules.tickets.errors.title', locale=locale), e.message(locale)),
                ephemeral=True)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: resolved from the ticket channel on every click."""
        bot.add_view(cls())


def build_closed_message(ticket: Dict[str, Any], category: Dict[str, Any],
                         actor: discord.abc.User, reason: Optional[str],
                         body: Optional[str], locale: str,
                         transcript_key: Optional[str] = None) -> TicketClosedView:
    return TicketClosedView(ticket, category, actor, reason, body, locale,
                            transcript_key=transcript_key)


# =========================================================================== #
# 3b. The archiving card
#
# Posted instead of the closing card when the channel is being auto-deleted
# (SETTING_KEEP_CHANNEL off, the default) and transcripts are on: the archive
# capture is the one step slow enough that a silent channel would read as
# broken. Not persistent — it outlives nothing, the channel is gone moments
# later.
# =========================================================================== #
def build_archiving_message(locale: str = "en-US") -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(0x5865F2))
    container.add_item(ui.TextDisplay(
        f"### {LOADING} {t('modules.tickets.close.archiving_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(
        t('modules.tickets.close.archiving_description', locale=locale)))
    view.add_item(container)
    return view


# =========================================================================== #
# 3c. The closure suggestion
# =========================================================================== #
class TicketClosureSuggestionView(BaseView):
    """Offered when a conversation reads as finished (see the detector).

    Persistent: yes. Auth: resolved from the ticket channel, like every other
    ticket card.

    The single action button does **not** decide what it does from who was
    detected — it decides from who *clicks*. Somebody holding ``close`` closes
    the ticket; anybody else on the ticket gets the close request they would
    have got from ``/ticket close-request``. Offering a closure therefore never
    hands out a permission: both branches go through the service, which is the
    only place that checks anything.
    """

    __persistent__ = True

    def __init__(self, locale: str = "en-US"):
        super().__init__()  # timeout=None
        self.locale = locale
        self._build_view()

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(0xFEE75C))
        container.add_item(ui.TextDisplay(
            f"### {TICKET_CLOSE_REQUEST} "
            f"{t('modules.tickets.closure_detection.card_title', locale=self.locale)}"))
        container.add_item(ui.TextDisplay(
            t('modules.tickets.closure_detection.card_description', locale=self.locale)))
        self.add_item(container)

        _add_rows(self, [
            _button(_CID_SUGGEST_CLOSE,
                    t('modules.tickets.closure_detection.resolve', locale=self.locale),
                    DONE, discord.ButtonStyle.success, self.on_resolve),
            _button(_CID_SUGGEST_DISMISS,
                    t('modules.tickets.closure_detection.keep_open', locale=self.locale),
                    TICKET_CONTINUE, discord.ButtonStyle.secondary, self.on_dismiss),
        ])

    async def on_resolve(self, interaction: discord.Interaction):
        from services.ticket_service import TicketError
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        locale = i18n.get_user_locale(interaction)
        granted = member_permissions(interaction.user, category, ticket)

        if PERM_VIEW not in granted and PERM_CLOSE not in granted:
            await send_error(
                interaction,
                t('modules.tickets.errors.missing_permission', locale=locale), locale)
            return

        if PERM_CLOSE in granted:
            # The opener closing their own ticket is one of the three moments
            # a rating is asked for; everyone else just closes it.
            await _ack(interaction)
            await close_and_offer_rating(interaction, service, ticket, locale)
            return

        # No `close`: this becomes a request, exactly as if they had run
        # /ticket close-request. Suggesting is not granting.
        await _ack(interaction)
        try:
            await service.request_close(interaction.channel, interaction.user)
        except TicketError as e:
            await handle_ticket_error(interaction, e)
            return
        await send_success(
            interaction,
            t('modules.tickets.close_request.sent_title', locale=locale),
            t('modules.tickets.close_request.sent_description_to_staff', locale=locale))

    async def on_dismiss(self, interaction: discord.Interaction):
        resolved = await _resolve(interaction, update=True)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        locale = i18n.get_user_locale(interaction)
        if PERM_VIEW not in member_permissions(interaction.user, category, ticket):
            await send_error(
                interaction,
                t('modules.tickets.errors.missing_permission', locale=locale), locale)
            return
        detector = getattr(interaction.client, 'ticket_closure', None)
        if detector is not None:
            detector.note_dismissed(interaction.channel.id)
        await interaction.edit_original_response(
            view=_closure_suggestion_dismissed(interaction.user, locale))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: resolved from the ticket channel on every click."""
        bot.add_view(cls())


def _closure_suggestion_dismissed(actor: discord.abc.User,
                                  locale: str) -> ui.LayoutView:
    """The suggestion card once someone has said "not yet" (no buttons left)."""
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(0x99AAB5))
    container.add_item(ui.TextDisplay(
        f"### {TICKET_CLOSE_REQUEST} "
        f"{t('modules.tickets.closure_detection.card_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(
        f"{INFO} {t('modules.tickets.closure_detection.dismissed', locale=locale, user=actor.mention)}"))
    view.add_item(container)
    return view


def build_closure_suggestion(locale: str = "en-US") -> TicketClosureSuggestionView:
    return TicketClosureSuggestionView(locale)


# =========================================================================== #
# 3c. The author left the server
# =========================================================================== #
class TicketOwnerLeftView(BaseView):
    """Posted when the member who opened a ticket leaves the server.

    Persistent: yes. Auth: resolved from the ticket channel, ``close`` to close,
    ``view`` to keep.

    A departure often *is* the end of a ticket, but not always — a report still
    has to be acted on, a refund still has to be recorded — so nothing closes by
    itself, except in a category with the automatic follow-up (``closes_at``),
    where anybody of the staff can keep the ticket. Unlike the closure suggestion this one is
    not a server setting: a ticket whose author is gone is a fact the staff
    need to see, not a feature to opt into.
    """

    __persistent__ = True

    def __init__(self, user: Optional[discord.abc.User] = None,
                 locale: str = "en-US", *, modmail: bool = False, closes_at=None):
        super().__init__()  # timeout=None
        self.user = user
        self.closes_at = closes_at
        self.locale = locale
        self.modmail = modmail
        self._build_view()

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(0xFEE75C),
                                 id=_COUNTDOWN_CARD if self.closes_at else None)
        container.add_item(ui.TextDisplay(
            f"### {WARNING} "
            f"{t('modules.tickets.owner_left.card_title', locale=self.locale)}"))
        container.add_item(ui.TextDisplay(t(
            'modules.tickets.modmail.owner_left' if self.modmail
            else 'modules.tickets.owner_left.card_countdown' if self.closes_at
            else 'modules.tickets.owner_left.card_description', locale=self.locale,
            user=self.user.mention if self.user else "—",
            name=str(self.user) if self.user else "—",
            when=discord.utils.format_dt(self.closes_at, 'R') if self.closes_at else "")))
        self.add_item(container)

        keep = [
            _button(_CID_LEFT_KEEP,
                    t('modules.tickets.actions.keep_open', locale=self.locale),
                    TICKET_CONTINUE, discord.ButtonStyle.secondary, self.on_keep),
        ]
        # Without a user this is the shell registered at boot: it answers for both.
        _add_rows(self, [
            *(keep if self.closes_at or self.user is None else []),
            _button(_CID_LEFT_CLOSE,
                    t('modules.tickets.actions.close', locale=self.locale),
                    TICKET_CLOSE, discord.ButtonStyle.danger, self.on_close),
        ])

    async def on_keep(self, interaction: discord.Interaction):
        resolved = await _resolve(interaction, update=True)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        locale = i18n.get_user_locale(interaction)
        # Without the ticket: the people added by hand are not the staff.
        if PERM_VIEW not in member_permissions(interaction.user, category, None):
            await send_error(
                interaction,
                t('modules.tickets.errors.missing_permission', locale=locale), locale)
            return
        await interaction.client.ticket_follow_up.keep_open(
            interaction.channel, ticket, category)
        await interaction.edit_original_response(view=_owner_left_kept(
            ticket['owner_id'], interaction.user,
            await service.ticket_locale(interaction.guild)))

    async def on_close(self, interaction: discord.Interaction):
        from services.ticket_service import TicketError
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        locale = i18n.get_user_locale(interaction)
        if PERM_CLOSE not in member_permissions(interaction.user, category, ticket):
            await send_error(
                interaction,
                t('modules.tickets.errors.missing_permission', locale=locale), locale)
            return
        await _ack(interaction)

        async def answer() -> None:
            await send_success(interaction,
                               t('modules.tickets.close.done_title', locale=locale),
                               await _close_done_description(
                                   service, ticket['guild_id'], locale))

        await close_then_answer(
            interaction,
            lambda hook: service.close_ticket(
                interaction.channel, interaction.user,
                t('modules.tickets.owner_left.reason', locale=locale),
                before_delete=hook),
            answer)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: resolved from the ticket channel on every click."""
        bot.add_view(cls())


def build_owner_left_card(user: discord.abc.User,
                          locale: str = "en-US", *, modmail: bool = False,
                          closes_at=None) -> TicketOwnerLeftView:
    return TicketOwnerLeftView(user, locale, modmail=modmail, closes_at=closes_at)


def _owner_left_kept(owner_id: int, actor: discord.abc.User, locale: str) -> ui.LayoutView:
    """The departure card once the staff kept the ticket: no countdown, no button."""
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(0x99AAB5))
    container.add_item(ui.TextDisplay(
        f"### {WARNING} {t('modules.tickets.owner_left.card_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(
        'modules.tickets.owner_left.kept', locale=locale,
        user=f"<@{owner_id}>", staff=actor.mention)))
    view.add_item(container)
    return view


def build_owner_back(user: discord.abc.User, locale: str) -> ui.LayoutView:
    """The opener came back before the countdown ended."""
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(COLORS['success']))
    container.add_item(ui.TextDisplay(t(
        'modules.tickets.owner_left.back', locale=locale, user=user.mention)))
    view.add_item(container)
    return view


# =========================================================================== #
# 4. The close request
# =========================================================================== #
class TicketCloseRequestView(BaseView):
    """A pending close request, asked either way round.

    A member asked the staff to close, or the staff offered the closure to the
    opener (``to_staff``); the card is worded for whichever side has to answer,
    and both buttons are theirs.

    Persistent: yes. Auth: resolved from the ticket channel and from the stored
    direction — see ``TicketService._may_answer_close_request``.
    """

    __persistent__ = True

    def __init__(self, ticket: Optional[Dict[str, Any]] = None,
                 requester: Optional[discord.abc.User] = None,
                 reason: Optional[str] = None, locale: str = "en-US",
                 to_staff: bool = True):
        super().__init__()  # timeout=None
        self.ticket = ticket or {}
        self.requester = requester
        self.reason = reason
        self.locale = locale
        self.to_staff = to_staff
        self._build_view()

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(0xFEE75C))

        side = "to_staff" if self.to_staff else "to_member"
        title = t(f'modules.tickets.close_request.card_title_{side}',
                  locale=self.locale)
        container.add_item(ui.TextDisplay(
            f"### {TICKET_CLOSE_REQUEST} {title}"))
        body = t(f'modules.tickets.close_request.card_description_{side}',
                 locale=self.locale,
                 user=self.requester.mention if self.requester else "—")
        if self.reason:
            body += (f"\n\n**{t('modules.tickets.fields.reason', locale=self.locale)}**\n"
                     f"{self.reason}")
        container.add_item(ui.TextDisplay(body))

        self.add_item(container)

        # Red cross = close, like every closing button of a ticket: the other
        # answer must not carry a cross.
        _add_rows(self, [
            _button(_CID_REQUEST_ACCEPT,
                    t('modules.tickets.close_request.accept', locale=self.locale),
                    TICKET_CLOSE, discord.ButtonStyle.danger, self.on_accept),
            _button(_CID_REQUEST_REFUSE,
                    t('modules.tickets.close_request.refuse', locale=self.locale),
                    TICKET_CONTINUE, discord.ButtonStyle.secondary, self.on_refuse),
        ])

    async def on_accept(self, interaction: discord.Interaction):
        from services.ticket_service import TicketError
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        await _ack(interaction)
        locale = i18n.get_user_locale(interaction)
        channel = interaction.channel

        async def answer() -> None:
            # The staff offered the closure and the member took it: that is one
            # of the three moments a rating is asked for.
            if interaction.user.id == ticket.get('owner_id'):
                from db.repositories.ticket_ratings import TRIGGER_CLOSE_REQUEST
                from utils.ticket_rating_views import offer_rating
                try:
                    if await offer_rating(interaction, interaction.client,
                                          service.home_guild(channel, ticket),
                                          channel_id=channel.id,
                                          trigger=TRIGGER_CLOSE_REQUEST,
                                          locale=locale):
                        return
                except Exception:  # noqa: BLE001 - the ticket is already closed
                    pass
            await send_success(interaction,
                               t('modules.tickets.close.done_title', locale=locale),
                               await _close_done_description(
                                   service, ticket['guild_id'], locale))

        await close_then_answer(
            interaction,
            lambda hook: service.accept_close_request(
                channel, interaction.user, before_delete=hook),
            answer)

    async def on_refuse(self, interaction: discord.Interaction):
        from services.ticket_service import TicketError
        resolved = await _resolve(interaction, update=True)
        if not resolved:
            return
        service = resolved[0]
        try:
            await service.cancel_close_request(interaction.channel, interaction.user)
        except TicketError as e:
            await handle_ticket_error(interaction, e)
            return
        locale = i18n.get_user_locale(interaction)
        await interaction.edit_original_response(
            view=_close_request_resolved(interaction.user, locale))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: resolved from the ticket channel on every click."""
        bot.add_view(cls())


def _close_request_resolved(actor: discord.abc.User, locale: str) -> ui.LayoutView:
    """The close-request card once it has been refused (no buttons left)."""
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(0x99AAB5))
    container.add_item(ui.TextDisplay(
        f"### {TICKET_CLOSE_REQUEST} "
        f"{t('modules.tickets.close_request.card_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(
        f"{INFO} {t('modules.tickets.close_request.refused', locale=locale, user=actor.mention)}"))
    view.add_item(container)
    return view


def build_close_request_message(ticket: Dict[str, Any], requester: discord.abc.User,
                                reason: Optional[str], locale: str,
                                to_staff: bool = True) -> TicketCloseRequestView:
    return TicketCloseRequestView(ticket, requester, reason, locale, to_staff)


# =========================================================================== #
# 5. The escalation notice
# =========================================================================== #
class TicketEscalationView(BaseView):
    """Posted when a ticket is escalated. Persistent: yes.

    Auth: resolved from the ticket channel — cancelling needs ``admin``, the
    same permission escalating needed.
    """

    __persistent__ = True

    def __init__(self, ticket: Optional[Dict[str, Any]] = None,
                 actor: Optional[discord.abc.User] = None,
                 reason: Optional[str] = None, locale: str = "en-US"):
        super().__init__()  # timeout=None
        self.ticket = ticket or {}
        self.actor = actor
        self.reason = reason
        self.locale = locale
        self._build_view()

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(0x9B59B6))

        container.add_item(ui.TextDisplay(
            f"### {TICKET_ESCALATE} "
            f"{t('modules.tickets.escalate.card_title', locale=self.locale)}"))
        body = t('modules.tickets.escalate.card_description', locale=self.locale,
                 user=self.actor.mention if self.actor else "—")
        if self.ticket.get('escalation_mute'):
            body += ("\n" + t('modules.tickets.escalate.muted_notice',
                              locale=self.locale))
        if self.reason:
            body += (f"\n\n**{t('modules.tickets.fields.reason', locale=self.locale)}**\n"
                     f"{self.reason}")
        container.add_item(ui.TextDisplay(body))

        self.add_item(container)

        _add_rows(self, [
            _button(_CID_ESCALATED_CANCEL,
                    t('modules.tickets.actions.deescalate', locale=self.locale),
                    BACK, discord.ButtonStyle.secondary, self.on_cancel),
        ])

    async def on_cancel(self, interaction: discord.Interaction):
        from services.ticket_service import TicketError
        resolved = await _resolve(interaction)
        if not resolved:
            return
        service = resolved[0]
        await _ack(interaction)
        try:
            await service.deescalate(interaction.channel, interaction.user)
        except TicketError as e:
            await handle_ticket_error(interaction, e)
            return
        locale = i18n.get_user_locale(interaction)
        await send_success(
            interaction,
            t('modules.tickets.escalate.cancelled_title', locale=locale),
            t('modules.tickets.escalate.cancelled_description', locale=locale))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: resolved from the ticket channel on every click."""
        bot.add_view(cls())


def build_escalation_notice(ticket: Dict[str, Any], actor: discord.abc.User,
                            reason: Optional[str], locale: str
                            ) -> TicketEscalationView:
    return TicketEscalationView(ticket, actor, reason, locale)


# =========================================================================== #
# 6. Escalation confirmation (ephemeral)
# =========================================================================== #
async def start_escalation(interaction: discord.Interaction, service,
                           ticket: Dict[str, Any], category: Dict[str, Any],
                           reason: Optional[str] = None) -> None:
    """Escalate, asking first what to do with the manually added participants.

    Skipping the question when there is nobody to ask about is the whole point
    of asking it: a confirmation that always appears stops being read.
    """
    from services.ticket_service import TicketError

    locale = i18n.get_user_locale(interaction)
    await _ack(interaction)
    if PERM_ADMIN not in member_permissions(interaction.user, category, ticket):
        await send_error(interaction,
                         t('modules.tickets.errors.missing_permission', locale=locale),
                         locale)
        return

    manual = [*ticket.get('participants', []), *ticket.get('participant_roles', []),
              *ticket.get('dm_participants', [])]
    if manual:
        await interaction.followup.send(
            view=TicketEscalateConfirmView(ticket, reason, locale), ephemeral=True)
        return

    await _ack(interaction)
    try:
        await service.escalate(interaction.channel, interaction.user, reason=reason)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    await send_success(interaction,
                       t('modules.tickets.escalate.done_title', locale=locale),
                       t('modules.tickets.escalate.done_description', locale=locale))


class TicketEscalateConfirmView(BaseView):
    """What happens to the manually added participants when escalating.

    Three answers, because two were not enough: keeping someone in the room and
    keeping them *talking* are different decisions, and an escalation usually
    wants the first without the second.

    Persistent: yes (ephemeral messages survive a restart too, and a dead
    button on one is just as broken). Auth: resolved from the ticket channel.

    The escalation reason typed in the slash command is not carried across a
    restart — the shell escalates without one rather than refusing, which is
    the harmless half of the trade.
    """

    __persistent__ = True

    def __init__(self, ticket: Optional[Dict[str, Any]] = None,
                 reason: Optional[str] = None, locale: str = "en-US"):
        super().__init__()  # timeout=None
        self.ticket = ticket or {}
        self.reason = reason
        self.locale = locale
        self._build_view()

    def _build_view(self):
        self.clear_items()
        container = ui.Container(accent_colour=discord.Colour(0x9B59B6))

        container.add_item(ui.TextDisplay(
            f"### {TICKET_ESCALATE} "
            f"{t('modules.tickets.escalate.confirm_title', locale=self.locale)}"))
        container.add_item(ui.TextDisplay(
            t('modules.tickets.escalate.confirm_description', locale=self.locale)))

        listed = [f"<@{uid}>" for uid in [*self.ticket.get('participants', []),
                                          *self.ticket.get('dm_participants', [])]]
        listed += [f"<@&{rid}>" for rid in self.ticket.get('participant_roles', [])]
        if listed:
            container.add_item(ui.TextDisplay(
                f"-# {t('modules.tickets.fields.participants', locale=self.locale)} : "
                f"{', '.join(listed)}"))

        self.add_item(container)

        _add_rows(self, [
            _button(_CID_ESC_KEEP,
                    t('modules.tickets.escalate.keep', locale=self.locale),
                    GROUPS, discord.ButtonStyle.primary, self.on_keep),
            _button(_CID_ESC_MUTE,
                    t('modules.tickets.escalate.mute', locale=self.locale),
                    MIC_OFF, discord.ButtonStyle.secondary, self.on_mute),
            _button(_CID_ESC_DROP,
                    t('modules.tickets.escalate.drop', locale=self.locale),
                    DELETE, discord.ButtonStyle.danger, self.on_drop),
        ])

    async def on_keep(self, interaction: discord.Interaction):
        await self._escalate(interaction, keep=True, mute=False)

    async def on_mute(self, interaction: discord.Interaction):
        await self._escalate(interaction, keep=True, mute=True)

    async def on_drop(self, interaction: discord.Interaction):
        await self._escalate(interaction, keep=False, mute=False)

    async def _escalate(self, interaction: discord.Interaction, *,
                        keep: bool, mute: bool):
        from services.ticket_service import TicketError
        resolved = await _resolve(interaction, update=True)
        if not resolved:
            return
        service = resolved[0]
        locale = i18n.get_user_locale(interaction)
        try:
            await service.escalate(interaction.channel, interaction.user,
                                   reason=self.reason, keep_participants=keep,
                                   mute_participants=mute)
        except TicketError as e:
            await handle_ticket_error(interaction, e)
            return
        await interaction.edit_original_response(view=create_success_message(
            t('modules.tickets.escalate.done_title', locale=locale),
            t('modules.tickets.escalate.done_description', locale=locale)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: resolved from the ticket channel on every click."""
        bot.add_view(cls())


# =========================================================================== #
# 7. The claim notice (no interactive child)
# =========================================================================== #
def build_claim_notice(actor: discord.abc.User, *,
                       claimed: bool, locale: str) -> ui.LayoutView:
    """Say in the channel who took the ticket, or that it is free again.

    Posted by the service (``TicketService._announce_claim``) so the button and
    ``/ticket claim`` cannot end up announcing different things.
    """
    view = ui.LayoutView(timeout=None)
    container = ui.Container(
        accent_colour=discord.Colour(0x57F287 if claimed else 0x99AAB5))
    container.add_item(ui.TextDisplay(
        f"### {TICKET_CLAIM} "
        f"{t('modules.tickets.claim.claimed_title' if claimed else 'modules.tickets.claim.released_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(
        'modules.tickets.claim.claimed_description' if claimed
        else 'modules.tickets.claim.released_description',
        locale=locale, user=actor.mention)))
    view.add_item(container)
    return view


def build_nudge(owner: discord.abc.User, actor: discord.abc.User,
                locale: str) -> ui.LayoutView:
    """The message that rings the opener. Unlike the other pings it stays: it
    says why they were called, and the staff see when."""
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(DEFAULT_ACCENT_COLOR))
    container.add_item(ui.TextDisplay(
        f"### {TICKET_NUDGE} {t('modules.tickets.nudge.card_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(
        'modules.tickets.nudge.card_description', locale=locale,
        user=owner.mention, staff=actor.mention)))
    view.add_item(container)
    return view


#: Component ids of the cards that hold a countdown, to find them again later.
_COUNTDOWN_CARD = 730101
_COUNTDOWN_LINE = "\n-# "


def is_countdown_card(message: discord.Message) -> bool:
    return any(c.id == _COUNTDOWN_CARD for c in message.components)


def move_countdown(message: discord.Message, until: str = "") -> Optional[ui.LayoutView]:
    """The same message with ``until`` (a timestamp) as its date, or without its
    countdown and its buttons. ``None`` when there is nothing to change."""
    view = ui.LayoutView.from_message(message, timeout=None)
    view.stop()  # the buttons left around the card keep their own handlers
    card = view.find_item(_COUNTDOWN_CARD)
    texts = [c for c in card.children if isinstance(c, ui.TextDisplay)]
    line = next((c for c in texts if _COUNTDOWN_LINE in c.content
                 and re.search(r"<t:\d+:R>", c.content)), None)
    if line is None:
        return None
    if until:
        line.content = re.sub(r"<t:\d+:R>", until, line.content)
        return view
    line.content = line.content.split(_COUNTDOWN_LINE, 1)[0]
    card.accent_colour = None
    for item in list(view.walk_children()):
        if getattr(item, 'custom_id', None) == _CID_LEFT_KEEP:  # nothing left to cancel
            item.parent.remove_item(item)
    return view


def build_follow_up(kind: str, when: str, locale: str, *,
                    mention: Optional[str] = None) -> ui.LayoutView:
    """Moddy asks the opener for their request: when the ticket opens (``start``),
    after a ``silence``, after a bare ``greeting``, and one ``last`` time.
    ``mention`` only in the channel. The ``last`` one is the only coloured one."""
    view = ui.LayoutView(timeout=None)
    container = ui.Container(
        accent_colour=discord.Colour(COLORS['warning']) if kind == 'last' else None,
        id=_COUNTDOWN_CARD)
    key = f'modules.tickets.follow_up.{kind}'
    container.add_item(ui.TextDisplay(f"### {PENDING} {t(f'{key}.dm_title', locale=locale)}"))
    # Two lines in the locales: what to do, then when the ticket closes.
    ask, closes = t(f'{key}.dm_description', locale=locale, when=when).split("\n", 1)
    if mention:
        ask = f"{mention}, {ask[0].lower()}{ask[1:]}"
    container.add_item(ui.TextDisplay(f"{ask}\n-# {closes}"))
    view.add_item(container)
    return view


def build_follow_up_answered(member: str, staff: Optional[str], locale: str) -> ui.LayoutView:
    """The opener said what they need: ring the ``staff`` roles."""
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(COLORS['success']))
    key = 'modules.tickets.follow_up.answered'
    container.add_item(ui.TextDisplay(f"### {TICKET_REQUEST} {t(f'{key}.title', locale=locale)}"))
    body = t(f'{key}.description', locale=locale, user=member)
    container.add_item(ui.TextDisplay(f"{body}\n-# {staff}" if staff else body))
    view.add_item(container)
    return view


def build_move_notice(actor: discord.abc.User, category: Dict[str, Any], *,
                      released: bool, locale: str) -> ui.LayoutView:
    """Say in the channel which category the ticket is in now, and that nobody
    holds it any more when the move ``released`` it."""
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(DEFAULT_ACCENT_COLOR))
    container.add_item(ui.TextDisplay(
        f"### {TICKET_MOVE} {t('modules.tickets.move.done_title', locale=locale)}"))
    body = t('modules.tickets.move.card_description', locale=locale,
             user=actor.mention, category=category['name'])
    if released:
        body += "\n" + t('modules.tickets.claim.released_done', locale=locale)
    container.add_item(ui.TextDisplay(body))
    view.add_item(container)
    return view


# =========================================================================== #
# 8. Participants (Modal V2)
# =========================================================================== #
MAX_LISTED = 15


def _named(bot, ticket: Dict[str, Any], user_id: int) -> str:
    """Somebody of the members' server: their name too when the channel is on
    another one, where a mention may show nothing but an id."""
    user = bot.get_user(user_id) if bot and ticket.get('channel_guild_id') else None
    return f"<@{user_id}>" + (f" (`{user.name}`)" if user else "")


def _people(ids: List[int], info: Dict[str, Any], locale: str, *, role: bool = False,
            name=None) -> List[str]:
    """One line per person added by hand: who, by whom, since when. Tickets
    older than ``participant_info`` only have the name."""
    lines = []
    for target_id in ids:
        line = "- " + (name(target_id) if name else f"<@{'&' if role else ''}{target_id}>")
        added = info.get(str(target_id))
        if added:
            line += " · " + t('modules.tickets.participants.added_by', locale=locale,
                              user=f"<@{added['by']}>", date=f"<t:{added['at']}:R>")
        lines.append(line)
    return lines


def participants_summary(ticket: Dict[str, Any], category: Dict[str, Any],
                         locale: str, bot=None) -> str:
    """Who is in this ticket, grouped by why: that is what tells who stays when
    the ticket changes category and who does not."""
    info = ticket.get('participant_info') or {}
    def name(user_id):
        return _named(bot, ticket, user_id)

    groups = [('opener', [f"- {name(ticket['owner_id'])}"])]
    groups.append(('manual', _people(ticket.get('participants') or [], info, locale)
                   + _people(ticket.get('participant_roles') or [], info, locale, role=True)))
    groups.append(('by_dm', _people(ticket.get('dm_participants') or [], info, locale, name=name)))
    staff = staff_role_ids(
        category, permission=PERM_ADMIN if ticket.get('escalated') else PERM_VIEW)
    groups.append(('category', ["- " + " ".join(f"<@&{rid}>" for rid in staff[:MAX_LISTED])]
                   if staff else []))
    blocks = []
    for key, lines in groups:
        if not lines:
            continue
        if len(lines) > MAX_LISTED:
            lines = [*lines[:MAX_LISTED], f"- +{len(lines) - MAX_LISTED}"]
        title = t(f'modules.tickets.participants.why.{key}', locale=locale)
        blocks.append("\n".join([title, *lines]))
    return "\n".join(blocks)


def build_participants_card(change, locale: str, bot=None) -> ui.LayoutView:
    """What an edit did, then who is in the ticket and why."""
    done = bool(change.added or change.removed)
    container = ui.Container(accent_colour=discord.Colour(
        COLORS["success"] if done else COLORS["error"]))
    container.add_item(ui.TextDisplay(
        f"### {TICKET_PARTICIPANTS} {t('modules.tickets.participants.card_title', locale=locale)}"))
    lines = []
    for key, targets in (('added_dm' if change.via == 'dm' else 'added', change.added),
                         ('removed', change.removed)):
        if targets:
            lines.append(t(f'modules.tickets.participants.{key}', locale=locale,
                           who=", ".join(target.mention for target in targets)))
    lines += [f"{WARNING} {problem.message(locale)}" for problem in change.refused[:MAX_LISTED]]
    container.add_item(ui.TextDisplay("\n".join(lines)))
    if change.added and change.via != 'dm' and is_modmail(change.ticket):
        container.add_item(ui.TextDisplay(
            f"-# {t('modules.tickets.modmail.participants_warning', locale=locale)}"))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(
        participants_summary(change.ticket, change.category, locale, bot)))
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    return view


class TicketParticipantsModal(BaseModal):
    """Add or remove people by hand.

    Who is there, and why, is printed as text: Discord does not render the
    pre-selected values of a select inside a modal. In a modmail, where the
    added ones come in is a choice with no default: the channel also shows the
    staff's notes, the DM does not.

    Modals are the one surface that is deliberately not persistent (see
    docs/guides/PERSISTENT_VIEWS.md "Deliberate exclusions"): they are answered in the
    moment, and Discord closes them on a restart anyway.
    """

    MODE_ADD = "add"
    MODE_ADD_DM = "add_dm"
    MODE_REMOVE = "remove"

    def __init__(self, locale: str, ticket: Dict[str, Any], category: Dict[str, Any],
                 callback_func, *, bot=None, home: Optional[discord.Guild] = None):
        super().__init__(
            title=t('modules.tickets.participants.title', locale=locale)[:45],
            timeout=None,
        )
        self.callback_func = callback_func
        self.add_item(ui.TextDisplay(participants_summary(ticket, category, locale, bot)))

        modmail = is_modmail(ticket)
        modes = ([self.MODE_ADD, self.MODE_ADD_DM, self.MODE_REMOVE] if modmail
                 else [self.MODE_ADD, self.MODE_REMOVE])
        self.mode_select = ui.Select(
            options=[discord.SelectOption(
                label=t(f'modules.tickets.participants.mode_{mode}', locale=locale)[:100]
                if not (modmail and mode == self.MODE_ADD)
                else t('modules.tickets.participants.mode_add_channel', locale=locale)[:100],
                description=(t(f'modules.tickets.participants.mode_{mode}_hint',
                               locale=locale)[:100]
                             if modmail and mode != self.MODE_REMOVE else None),
                value=mode, default=mode == self.MODE_ADD and not modmail)
                for mode in modes],
            min_values=1, max_values=1,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.participants.mode_label', locale=locale)[:45],
            component=self.mode_select))

        self.user_select = ui.UserSelect(
            placeholder=t('modules.tickets.participants.members_placeholder',
                          locale=locale)[:150],
            min_values=0, max_values=25, required=False,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.participants.members_title', locale=locale)[:45],
            component=self.user_select))

        self.role_select = ui.RoleSelect(
            placeholder=t('modules.tickets.participants.roles_placeholder',
                          locale=locale)[:150],
            min_values=0, max_values=10, required=False,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.participants.roles_title', locale=locale)[:45],
            description=t('modules.tickets.participants.roles_description',
                          locale=locale)[:100],
            component=self.role_select))

        # Discord's own lists only hold the server this form is opened on. The
        # members of a modmail may be on another one: they are typed.
        self.elsewhere_input = ui.TextInput(
            style=discord.TextStyle.short, required=False, max_length=200)
        if home is not None:
            self.add_item(ui.Label(
                text=t('modules.tickets.participants.elsewhere_title', locale=locale,
                       server=home.name)[:45],
                description=t('modules.tickets.participants.elsewhere_hint',
                              locale=locale)[:100],
                component=self.elsewhere_input))

    async def on_submit(self, interaction: discord.Interaction):
        values = self.mode_select.values
        await self.callback_func(
            interaction, values[0] if values else self.MODE_ADD,
            [*self.user_select.values, *self.role_select.values],
            [name for name in re.split(r'[,;\s]+', self.elsewhere_input.value or '') if name])


async def open_participants_modal(interaction: discord.Interaction,
                                  ticket: Dict[str, Any],
                                  category: Dict[str, Any]) -> None:
    """Check the permission, then hand over the participants form."""
    locale = i18n.get_user_locale(interaction)
    if PERM_PARTICIPANTS not in member_permissions(interaction.user, category, ticket):
        await send_error(interaction,
                         t('modules.tickets.errors.missing_permission', locale=locale),
                         locale)
        return

    bot = interaction.client
    home = bot.get_guild(ticket['guild_id']) if ticket.get('channel_guild_id') else None
    modal = TicketParticipantsModal(locale, ticket, category, _apply_participants,
                                    bot=bot, home=home)
    modal.bot = bot
    await interaction.response.send_modal(modal)


async def _apply_participants(interaction: discord.Interaction, mode: str,
                              targets: List[Any], names: Sequence[str] = ()) -> None:
    """Add or remove the people picked in the form."""
    from services.ticket_service import VIA_CHANNEL, VIA_DM, TicketError

    resolved = await _resolve(interaction)
    if not resolved:
        return
    locale = i18n.get_user_locale(interaction)
    targets, unknown = list(targets), []
    for name in names[:MAX_LISTED]:
        found = await resolved[0].find_member(interaction.channel, resolved[1], name)
        if found is None:
            unknown.append(TicketError('modules.tickets.participants.unknown',
                                       who=discord.utils.escape_markdown(name[:40])))
        elif all(found.id != target.id for target in targets):
            targets.append(found)
    if not targets:
        await send_error(interaction, "\n".join(p.message(locale) for p in unknown)
                         or t('modules.tickets.participants.nothing_selected',
                              locale=locale), locale)
        return
    removing = mode == TicketParticipantsModal.MODE_REMOVE
    try:
        change = await resolved[0].update_participants(
            interaction.channel, interaction.user,
            **{'remove' if removing else 'add': targets},
            via=VIA_DM if mode == TicketParticipantsModal.MODE_ADD_DM else VIA_CHANNEL)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    change.refused.extend(unknown)
    await interaction.followup.send(
        view=build_participants_card(change, locale, interaction.client), ephemeral=True)


class AddParticipantVia(
    ui.DynamicItem[ui.Button],
    template=r"moddy:tickets:addvia:(?P<via>channel|dm):(?P<target>\d+)",
):
    """Where somebody joins a modmail (``/ticket add``). Auth: the action's own
    permission check, on every click."""

    def __init__(self, via: str, target_id: int, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t(f'modules.tickets.participants.via_{via}', locale=locale)[:80],
            style=discord.ButtonStyle.primary,
            custom_id=f"moddy:tickets:addvia:{via}:{target_id}"))
        self.via = via
        self.target_id = target_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match['via'], int(match['target']), i18n.get_user_locale(interaction))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        from actions.adapters.slash import run_interaction

        resolved = await _resolve(interaction, update=True)
        if not resolved:
            return
        result = await run_interaction(
            interaction, "tickets.add_participant", target=self.target_id, via=self.via,
            extras={"service": resolved[0]})
        if not result.ok:
            await handle_ticket_error(interaction, as_ticket_error(result))
            return
        await interaction.edit_original_response(view=build_participants_card(
            result.native, i18n.get_user_locale(interaction), interaction.client))


def build_add_choice(target: discord.Member, locale: str) -> ui.LayoutView:
    """Adding somebody to a modmail: in the channel, or in the conversation?"""
    container = ui.Container(accent_colour=discord.Colour(DEFAULT_ACCENT_COLOR))
    container.add_item(ui.TextDisplay(
        f"### {TICKET_PARTICIPANTS} "
        f"{t('modules.tickets.participants.choice_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(
        'modules.tickets.participants.choice_description', locale=locale, who=target.mention)))
    for via in ('channel', 'dm'):
        container.add_item(ui.TextDisplay(
            f"**{t(f'modules.tickets.participants.via_{via}', locale=locale)}**\n"
            + t(f'modules.tickets.participants.via_{via}_hint', locale=locale)))
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    _add_rows(view, [AddParticipantVia(via, target.id, locale) for via in ('channel', 'dm')])
    return view


# =========================================================================== #
# 9. Modals
# =========================================================================== #
class TicketReasonModal(BaseModal):
    """One optional free-text reason, reused by close / close request / escalate."""

    def __init__(self, locale: str, action: str, callback_func):
        super().__init__(
            title=t(f'modules.tickets.actions.{action}', locale=locale)[:45],
            timeout=None,
        )
        self.callback_func = callback_func
        self.reason_input = ui.TextInput(
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=MAX_TICKET_MESSAGE,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.fields.reason', locale=locale)[:45],
            description=t('modules.tickets.fields.reason_hint', locale=locale)[:100],
            component=self.reason_input,
        ))

    async def on_submit(self, interaction: discord.Interaction):
        value = (self.reason_input.value or "").strip()
        await self.callback_func(interaction, value or None)


class TicketRenameModal(BaseModal):
    """Rename the ticket channel."""

    def __init__(self, locale: str, current: str, callback_func):
        super().__init__(
            title=t('modules.tickets.actions.rename', locale=locale)[:45],
            timeout=None,
        )
        self.callback_func = callback_func
        self.name_input = ui.TextInput(
            style=discord.TextStyle.short,
            default=current,
            max_length=90,
            required=True,
        )
        self.add_item(ui.Label(
            text=t('modules.tickets.fields.channel_name', locale=locale)[:45],
            description=t('modules.tickets.fields.channel_name_hint', locale=locale)[:100],
            component=self.name_input,
        ))

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback_func(interaction, (self.name_input.value or "").strip())


# =========================================================================== #
# 10. Shared action bodies (used by the buttons AND the slash commands)
# =========================================================================== #
async def run_staff_thread(interaction: discord.Interaction, service) -> None:
    """Open/join the staff thread and answer with a link to it."""
    from services.ticket_service import TicketError

    locale = i18n.get_user_locale(interaction)
    await _ack(interaction)
    try:
        thread = await service.open_staff_thread(interaction.channel, interaction.user)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    await send_success(
        interaction,
        t('modules.tickets.staff_thread.done_title', locale=locale),
        t('modules.tickets.staff_thread.done_description', locale=locale,
          thread=thread.mention))


async def run_nudge(interaction: discord.Interaction, service) -> None:
    """Ping the opener (the ``tickets.nudge`` action)."""
    from actions.adapters.slash import run_interaction

    locale = i18n.get_user_locale(interaction)
    await _ack(interaction)
    result = await run_interaction(interaction, "tickets.nudge",
                                   extras={"service": service})
    if not result.ok:
        await handle_ticket_error(interaction, as_ticket_error(result))
        return
    await send_success(interaction,
                       t('modules.tickets.nudge.done_title', locale=locale),
                       t('modules.tickets.nudge.done_description', locale=locale))


async def run_claim(interaction: discord.Interaction, service, *,
                    force: Optional[bool] = None) -> None:
    """Claim, release, or toggle. The notice in the channel is the service's job.

    ``force=None`` is the button: one control that takes an unheld ticket,
    releases the one you hold, and refuses a colleague's unless you may release
    it. ``force=True/False`` is ``/ticket claim`` and ``/ticket unclaim``,
    where the staffer said which one they meant.
    """
    from services.ticket_service import TicketError

    locale = i18n.get_user_locale(interaction)
    await _ack(interaction)
    try:
        if force is None:
            _, claimed = await service.toggle_claim(interaction.channel,
                                                    interaction.user)
        elif force:
            # /ticket claim: the tickets.claim action (P2-02), same as a shade.
            from actions.adapters.slash import run_interaction

            result = await run_interaction(interaction, "tickets.claim",
                                           extras={"service": service})
            if not result.ok:
                raise as_ticket_error(result)
            claimed = True
        else:
            await service.unclaim_ticket(interaction.channel, interaction.user)
            claimed = False
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return

    key = 'claimed' if claimed else 'released'
    await send_success(interaction,
                       t(f'modules.tickets.claim.{key}_title', locale=locale),
                       t(f'modules.tickets.claim.{key}_done', locale=locale))


# =========================================================================== #
# 11. The DMs (no interactive child)
# =========================================================================== #
def build_close_dm(guild: discord.Guild, ticket: Dict[str, Any],
                   category: Dict[str, Any], actor: discord.abc.User,
                   reason: Optional[str], locale: str, *,
                   body: Optional[str] = None,
                   transcript_key: Optional[str] = None,
                   rating: Optional[Dict[str, Any]] = None,
                   rating_available: bool = False) -> ui.LayoutView:
    """Tell the opener their ticket is closed.

    Three shapes, in order of precedence: a rating already left is shown as
    text; otherwise, if the server collects ratings, a button invites them to
    leave one; otherwise the card is purely informational, as it always was.
    The transcript link rides along whenever an archive was produced. ``body``
    is the category's own ``close_message`` (rendered) — the channel it used
    to be posted in is deleted by the time this DM goes out, so this is the
    only place it still reaches the opener.
    """
    from utils.ticket_rating_views import TicketRateButton, format_rating_line

    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(0x5865F2))

    container.add_item(ui.TextDisplay(
        f"### {TICKET} {t('modules.tickets.close.dm_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(
        t('modules.tickets.close.dm_description', locale=locale,
          server=guild.name, number=ticket.get('number', '—'),
          category=category.get('name', '—'))))
    if reason:
        container.add_item(ui.TextDisplay(
            f"**{t('modules.tickets.fields.reason', locale=locale)}**\n{reason}"))
    if body:
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        add_message_body(container, body)
    if rating:
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(format_rating_line(rating, locale)))

    view.add_item(container)

    buttons = []
    if rating is None and rating_available and transcript_key:
        buttons.append(TicketRateButton.build(transcript_key, locale))
    transcript = _transcript_button(transcript_key, locale)
    if transcript is not None:
        buttons.append(transcript)
    if buttons:
        _add_rows(view, buttons)
    return view


def person(bot, guild: Optional[discord.Guild], user_id: int) -> str:
    """A mention, or the name when they are not on ``guild``: the staff of a
    modmail answered from another server would read as a bare id here."""
    if bot is not None and (guild is None or guild.get_member(user_id) is None):
        user = bot.get_user(user_id)
        if user is not None:
            return profile_link(user_id, user.name)
    return f"<@{user_id}>"


def build_ticket_log_card(guild: discord.Guild, ticket: Dict[str, Any],
                          category: Dict[str, Any], actor: Optional[discord.abc.User],
                          reason: Optional[str], *,
                          transcript: Optional[Dict[str, Any]] = None,
                          rating: Optional[Dict[str, Any]] = None,
                          locale: str = "en-US", bot=None) -> ui.LayoutView:
    """The card posted in the ticket log channel when a ticket closes.

    Re-rendered in place when a rating arrives afterwards, so this has to be
    able to draw itself from a transcript row alone — by then the ticket
    channel, and its `tickets` row, may be long gone.
    """
    from utils.ticket_rating_views import format_rating_line

    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(0x5865F2))
    container.add_item(ui.TextDisplay(
        f"### {TICKET} "
        f"{t('modules.tickets.log.closed_title', locale=locale, number=ticket.get('number', '—'))}"))

    lines = [
        f"**{t('modules.tickets.fields.category', locale=locale)}** "
        f"`{category.get('name', '—')}`",
        f"**{t('modules.tickets.fields.opener', locale=locale)}** "
        f"<@{ticket['owner_id']}> (`{ticket['owner_id']}`)",
    ]
    claimed_by = ticket.get('claimed_by')
    if claimed_by:
        lines.append(f"**{t('modules.tickets.fields.claimed_by', locale=locale)}** "
                     f"{person(bot, guild, claimed_by)} (`{claimed_by}`)")
    if actor is not None:
        lines.append(f"**{t('modules.tickets.fields.closed_by', locale=locale)}** "
                     f"{person(bot, guild, actor.id)} (`{actor.id}`)")
    participants = ticket.get('participants') or []
    if participants:
        lines.append(f"**{t('modules.tickets.fields.participants', locale=locale)}** "
                     f"`{len(participants)}`")

    opened_at, closed_at = ticket.get('opened_at'), ticket.get('closed_at')
    if opened_at and closed_at:
        seconds = int((closed_at - opened_at).total_seconds())
        lines.append(f"**{t('modules.tickets.fields.duration', locale=locale)}** "
                     f"`{_format_duration(seconds, locale)}`")
    if transcript:
        lines.append(f"**{t('modules.tickets.fields.messages', locale=locale)}** "
                     f"`{transcript.get('message_count', 0)}`"
                     + (f" {t('modules.tickets.transcript.truncated', locale=locale)}"
                        if transcript.get('truncated') else ""))
    container.add_item(ui.TextDisplay("\n".join(lines)))

    if reason:
        container.add_item(ui.TextDisplay(
            f"**{t('modules.tickets.fields.reason', locale=locale)}**\n{reason}"))
    if rating:
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(format_rating_line(rating, locale)))

    view.add_item(container)

    transcript_button = _transcript_button(
        transcript['key'] if transcript else None, locale)
    if transcript_button is not None:
        _add_rows(view, [transcript_button])
    return view


def _format_duration(seconds: int, locale: str) -> str:
    """A ticket's lifetime as "3d 4h", "4h 12m" or "12m" — never "0m"."""
    days, rest = divmod(max(seconds, 0), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{max(minutes, 1)}m"


def build_reopen_dm(guild: discord.Guild, ticket: Dict[str, Any],
                    category: Dict[str, Any], actor: discord.abc.User,
                    channel: Optional[discord.abc.GuildChannel],
                    locale: str) -> ui.LayoutView:
    """Tell the opener their ticket is open again, with the way back to it.

    Only reachable with ``SETTING_KEEP_CHANNEL`` on — a ticket closed with it
    off has no channel left to reopen. The closure was announced in a DM; its
    cancellation has to be too, or the member never learns that a channel
    which vanished from their list is back.
    """
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(0x5865F2))

    container.add_item(ui.TextDisplay(
        f"### {TICKET_REOPEN} {t('modules.tickets.reopen.dm_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(
        t('modules.tickets.reopen.dm_description', locale=locale,
          server=guild.name, number=ticket.get('number', '—'),
          category=category.get('name', '—'))))
    if channel is not None:
        container.add_item(ui.TextDisplay(
            f"-# {t('modules.tickets.reopen.dm_channel', locale=locale)} "
            f"{channel.mention}"))

    view.add_item(container)
    return view


# =========================================================================== #
# 12. Persistence marker
# =========================================================================== #
class TicketsPersistence(BaseView):
    """Marker view: registers the tickets module's dynamic items at startup.

    Families needing an id a static custom_id cannot carry: who
    ``/ticket add`` is about, the
    panel's open buttons (which panel, which category) and the closing DM's
    "leave a review" button (which transcript — a DM has no ticket channel to
    derive identity from).
    """

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        from utils.ticket_rating_views import TicketRateButton
        bot.add_dynamic_items(TicketOpenButton, TicketOpenSelect, TicketRateButton,
                              AddParticipantVia)
