"""Tickets as actions (P2-02, PLAN §6.2, §6.5).

The panel buttons / menu, ``/ticket close`` (and every closing button that
goes through ``close_and_offer_rating``), ``/ticket add``, ``/ticket claim``
and a shade ("open me a ticket") run these through the runner. Every rule
stays in :class:`~services.ticket_service.TicketService`: who may open a
category, the per-category limits, the module's own role permissions
(close, participants, claim), the notifications and logs.

- **No Discord permission is declared.** Ticket rights are the module's
  per-role permissions, checked by the service, and the bot's permissions
  are checked where Discord checks them (the category's overwrites) by the
  service too. Declaring a guild-wide ``manage_channels`` here would be
  stricter than Discord (rule 12) and change what humans see.
- ``tickets.open`` needs the module; the others work in any ticket
  channel, Moddy staff tickets included, which exist without the module
  (``module=None``, exactly like ``/ticket``'s callbacks today).
- ``tickets.add_participant`` names a member or a role, but declares no Guard
  ``targets``: adding someone to a ticket is not acting *against* them, and
  the Guard's hierarchy rule would refuse what ``/ticket add`` allows. The
  origin of the target is still checked for a shade (§8.4 e), in the handler.
- ``TicketError`` becomes a refusal carrying the service's own key
  (``modules.tickets.errors.*``); ``ActionResult.native`` holds the error,
  or the ticket channel on success.
"""

from __future__ import annotations

from typing import Literal, Optional

import discord
from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk

KEYWORDS = ("ticket",)
CATEGORIES_LISTED = 25


def ticket_refusal(exc) -> ActionResult:
    """A :class:`TicketError` as a refusal (its key, its values, the error itself)."""
    result = ActionResult("refused", reason=exc.key, reason_vars=dict(exc.params))
    result.native = exc
    return result


def _refused(key: str, **reason_vars) -> ActionResult:
    from services.ticket_service import TicketError

    return ticket_refusal(TicketError(f"modules.tickets.errors.{key}", **reason_vars))


def _service(ctx: ActionContext):
    """The service the surface already holds (``extras["service"]``), else the bot's."""
    return ctx.extras.get("service") or getattr(ctx.bot, "tickets", None)


def _member(ctx: ActionContext):
    """The requester (a server member: the service reads their roles), or None."""
    return ctx.actor.member


# --------------------------------------------------------------------------- #
# Open
# --------------------------------------------------------------------------- #

class OpenTicketParams(BaseModel):
    model_config = {"extra": "forbid"}

    category: Optional[str] = Field(
        None, max_length=200,
        description="The ticket category: its id 'panel_id:category_id' or its exact name. "
                    "Omit it when the requester did not say: with one category it is used, "
                    "with several the result lists them so you can ask which one.")


def _openable(module, member) -> list:
    from modules.tickets import can_open

    out = []
    for panel in module.panels:
        for category in panel.get("categories", []):
            if category.get("enabled") and category.get("discord_category_id") \
                    and can_open(member, category):
                out.append((panel, category))
    return out


def _pick(module, member, wanted: Optional[str]):
    """``(panel, category, refusal)`` for ``wanted`` (an id pair or an exact name)."""
    from modules.tickets import find_category, find_panel

    if wanted and ":" in wanted:
        panel_id, _, category_id = wanted.partition(":")
        panel = find_panel({"panels": module.panels}, panel_id)
        category = find_category(panel, category_id)
        if not panel or not category:
            return None, None, _refused("category_gone")
        return panel, category, None
    choices = _openable(module, member)
    if wanted:
        needle = wanted.strip().casefold()
        choices = [(p, c) for p, c in choices if (c.get("name") or "").casefold() == needle]
        if not choices:
            return None, None, _refused("unknown_category")
    if not choices:
        return None, None, _refused("cannot_open")
    if len(choices) > 1:
        refusal = ActionResult("refused", reason="actions.reasons.ticket_category_needed")
        refusal.data = {"categories": [
            {"category": f"{p['id']}:{c['id']}", "name": c.get("name"), "panel": p.get("name")}
            for p, c in choices[:CATEGORIES_LISTED]]}
        return None, None, refusal
    panel, category = choices[0]
    return panel, category, None


@action("tickets.open", module="tickets", params=OpenTicketParams, risk=Risk.MEDIUM,
        keywords=KEYWORDS, timeout_s=60.0)
async def open_ticket(ctx: ActionContext, p: OpenTicketParams) -> ActionResult:
    from services.ticket_service import TicketError

    service = _service(ctx)
    member = _member(ctx)
    if service is None or ctx.guild is None or member is None:
        return _refused("unavailable")
    module = await service.get_module(ctx.guild.id)
    if not module or not module.enabled:
        return _refused("module_disabled")
    panel, category, refusal = _pick(module, member, p.category)
    if refusal is not None:
        return refusal
    try:
        channel = await service.open_ticket(member, panel, category)
    except TicketError as exc:
        return ticket_refusal(exc)
    result = ActionResult(
        "ok", done={"channel_id": channel.id, "category": f"{panel['id']}:{category['id']}"},
        data={"channel": f"<#{channel.id}>", "category": category.get("name")},
        human_key="modules.tickets.open.success_description",
        human_vars={"channel": channel.mention})
    result.native = channel
    return result


class OpenModmailParams(BaseModel):
    model_config = {"extra": "forbid"}

    category: str = Field(..., max_length=100,
                          description="Id of the modmail category to contact.")


@action("tickets.open_modmail", module="tickets", params=OpenModmailParams,
        risk=Risk.MEDIUM, surfaces=("human",), keywords=KEYWORDS + ("modmail",),
        timeout_s=60.0)
async def open_modmail(ctx: ActionContext, p: OpenModmailParams) -> ActionResult:
    """Opens the requester's modmail in ``ctx.guild``. Human only: it starts a
    conversation in their DMs, and the choice of the server is theirs."""
    from modules.tickets import find_category
    from services.ticket_service import TicketError

    service, member = _service(ctx), _member(ctx)
    relay = getattr(ctx.bot, "modmail", None)
    if service is None or relay is None or ctx.guild is None or member is None:
        return _refused("unavailable")
    module = await service.get_module(ctx.guild.id)
    if not module or not module.modmail_active:
        return ticket_refusal(TicketError("modules.tickets.modmail.errors.inactive"))
    category = find_category(module.modmail, p.category)
    if category is None:
        return _refused("unknown_category")
    try:
        channel = await relay.open(member, module.modmail, category)
    except TicketError as exc:
        return ticket_refusal(exc)
    result = ActionResult(
        "ok", done={"channel_id": channel.id, "category": category["id"]},
        data={"category": category.get("name")},
        human_key="modules.tickets.open.success_title")
    result.native = channel
    return result


# --------------------------------------------------------------------------- #
# In a ticket: close, add a participant, claim, nudge
# --------------------------------------------------------------------------- #

def _ticket_channel(ctx: ActionContext):
    """The current channel; the service itself refuses one that is not a ticket."""
    return ctx.channel


class CloseTicketParams(BaseModel):
    model_config = {"extra": "forbid"}

    reason: Optional[str] = Field(None, max_length=1000,
                                  description="Why the ticket is closed, if the requester "
                                              "said (kept in the log, sent to the opener).")


@action("tickets.close", module=None, params=CloseTicketParams, risk=Risk.HIGH,
        always_confirm=True, keywords=KEYWORDS + ("close", "ferme"), timeout_s=180.0)
async def close_ticket(ctx: ActionContext, p: CloseTicketParams) -> ActionResult:
    """Closes the ticket of the current channel. The channel is usually
    deleted at the end (the server's setting): irreversible, hence HIGH and
    always confirmed for a shade (P2-01). ``extras["before_delete"]`` is the
    surface's hook to answer while the channel still exists."""
    from services.ticket_service import TicketError

    service, channel, member = _service(ctx), _ticket_channel(ctx), _member(ctx)
    if service is None or member is None:
        return _refused("unavailable")
    if channel is None:
        return _refused("not_a_ticket")
    try:
        ticket = await service.close_ticket(channel, member, p.reason,
                                            before_delete=ctx.extras.get("before_delete"))
    except TicketError as exc:
        return ticket_refusal(exc)
    number = (ticket or {}).get("number")
    return ActionResult("ok", done={"channel_id": channel.id, "ticket": number},
                        data={"closed": True, "ticket": number},
                        human_key="modules.tickets.close.done_title")


class AddParticipantParams(BaseModel):
    model_config = {"extra": "forbid"}

    target: int = Field(..., ge=1, description="Id of the member or role to add to this "
                                               "ticket (from a mention in the request).")
    via: Literal["channel", "dm"] = Field(
        "channel", description="Tickets by DM only: \"channel\" gives access to the staff "
                               "channel, internal notes included; \"dm\" adds a member to the "
                               "conversation from their own DMs.")


async def _resolve_target(ctx: ActionContext, target_id: int):
    given = ctx.extras.get("target")
    if given is not None and getattr(given, "id", None) == target_id:
        return given
    guild = ctx.guild
    found = guild.get_member(target_id) or guild.get_role(target_id)
    if found is None:
        from utils.members import get_or_fetch_member

        found = await get_or_fetch_member(guild, target_id)
    return found


@action("tickets.add_participant", module=None, params=AddParticipantParams, risk=Risk.HIGH,
        keywords=KEYWORDS + ("add", "ajoute"), timeout_s=30.0)
async def add_participant(ctx: ActionContext, p: AddParticipantParams) -> ActionResult:
    """Gives a member or a role access to the ticket (they read all of it):
    HIGH, so a shade's request goes through the judge."""
    from services.ticket_service import TicketError

    if ctx.origin is not None:
        try:
            foreign = ctx.origin(p.target) == "other"
        except Exception:  # noqa: BLE001 - unknown origin is not proof
            foreign = False
        if foreign:
            refusal = ActionResult.refused("foreign_param", param="target")
            refusal.manipulation = True
            return refusal
    service, channel, member = _service(ctx), _ticket_channel(ctx), _member(ctx)
    if service is None or member is None:
        return _refused("unavailable")
    if channel is None:
        return _refused("not_a_ticket")
    target = await _resolve_target(ctx, p.target)
    if target is None and p.via == "dm":
        # A modmail answered from another server: they are on the members' one.
        ticket = await service.get_ticket(channel.id)
        target = await service.find_member(channel, ticket, str(p.target)) if ticket else None
    if target is None:
        return ActionResult.refused("target_unknown", param="target")
    try:
        change = await service.add_participant(channel, member, target, via=p.via)
    except TicketError as exc:
        return ticket_refusal(exc)
    kind = "role" if isinstance(target, discord.Role) else "member"
    result = ActionResult(
        "ok", done={"channel_id": channel.id, "added": target.id, "kind": kind, "via": p.via},
        data={"added": target.mention, "kind": kind, "via": p.via},
        human_key="modules.tickets.participants.added_dm" if p.via == "dm"
        else "modules.tickets.participants.added",
        human_vars={"who": target.mention})
    result.native = change
    return result


@action("tickets.claim", module=None, params=NoParams, risk=Risk.MEDIUM,
        keywords=KEYWORDS + ("claim", "prends", "charge"), timeout_s=30.0)
async def claim_ticket(ctx: ActionContext, p: NoParams) -> ActionResult:
    """Takes the ticket of the current channel in charge (the requester)."""
    from services.ticket_service import TicketError

    service, channel, member = _service(ctx), _ticket_channel(ctx), _member(ctx)
    if service is None or member is None:
        return _refused("unavailable")
    if channel is None:
        return _refused("not_a_ticket")
    try:
        await service.claim_ticket(channel, member)
    except TicketError as exc:
        return ticket_refusal(exc)
    return ActionResult("ok", done={"channel_id": channel.id, "claimed_by": member.id},
                        data={"claimed": True},
                        human_key="modules.tickets.claim.claimed_done")


@action("tickets.nudge", module=None, params=NoParams, risk=Risk.MEDIUM,
        keywords=KEYWORDS + ("nudge", "relance", "revive"), timeout_s=30.0)
async def nudge_owner(ctx: ActionContext, p: NoParams) -> ActionResult:
    """Pings the opener of the current ticket, who stopped answering."""
    from services.ticket_service import TicketError

    service, channel, member = _service(ctx), _ticket_channel(ctx), _member(ctx)
    if service is None or member is None:
        return _refused("unavailable")
    if channel is None:
        return _refused("not_a_ticket")
    try:
        ticket = await service.nudge_owner(channel, member)
    except TicketError as exc:
        return ticket_refusal(exc)
    return ActionResult("ok", done={"channel_id": channel.id, "nudged": ticket["owner_id"]},
                        data={"nudged": True},
                        human_key="modules.tickets.nudge.done_description")
