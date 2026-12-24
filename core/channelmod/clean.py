"""``/clear`` — the pure rules: what a request is, which messages it targets.

No Discord, no database, no I/O: messages are read through the attributes a
``discord.Message`` has (``author.id``, ``author.bot``, ``content``,
``attachments``, ``pinned``, ``created_at``), so every rule is testable with
plain objects. The scan / delete loop that uses these rules lives in
``services/channel_clean_service.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

#: How many messages one command may delete (the issue's 1 to 1000).
MIN_AMOUNT = 1
MAX_AMOUNT = 1000

#: Discord refuses to bulk-delete a message older than two weeks.
BULK_MAX_AGE = timedelta(days=14)
#: Safety margin: a message that turns 14 days old while the command runs would
#: make the whole bulk request fail (error 50034), so we stay clear of the edge.
BULK_SAFETY = timedelta(minutes=10)

#: Messages inspected at most for one command. A strict filter (one quiet
#: member, attachments only) must not make the bot walk a whole channel history.
SCAN_LIMIT = 3000

#: Filter choices. The values are what Discord sends back; they are also the keys
#: of ``locales/commands/*.json`` -> ``choices`` (global, so they are prefixed).
KIND_BOTS = "clean_bots"
KIND_LINKS = "clean_links"
KIND_ATTACHMENTS = "clean_attachments"
KINDS = (KIND_BOTS, KIND_LINKS, KIND_ATTACHMENTS)

_LINK_RE = re.compile(
    r"(?:https?://|www\.|discord\.gg/|discord(?:app)?\.com/invite/)\S+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CleanRequest:
    """What the moderator asked for."""

    amount: int
    member_id: Optional[int] = None
    kind: Optional[str] = None

    @property
    def filtered(self) -> bool:
        return self.member_id is not None or self.kind is not None


def clamp_amount(value: Any) -> int:
    """The amount, kept inside 1..1000 (Discord's own slider already does it)."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = MIN_AMOUNT
    return max(MIN_AMOUNT, min(MAX_AMOUNT, number))


def make_request(amount: Any, *, member_id: Optional[int] = None,
                 kind: Optional[str] = None) -> CleanRequest:
    """Build a request, ignoring a filter value this version does not know."""
    return CleanRequest(
        amount=clamp_amount(amount),
        member_id=int(member_id) if member_id else None,
        kind=kind if kind in KINDS else None,
    )


def has_link(content: Optional[str]) -> bool:
    return bool(content and _LINK_RE.search(content))


def matches(message: Any, request: CleanRequest) -> bool:
    """Does ``message`` fall under the filters? (No filter: every message.)

    A member AND a kind narrow each other down: "links posted by X".
    """
    if request.member_id is not None:
        author = getattr(message, "author", None)
        if getattr(author, "id", None) != request.member_id:
            return False
    kind = request.kind
    if kind == KIND_BOTS:
        return bool(getattr(getattr(message, "author", None), "bot", False))
    if kind == KIND_LINKS:
        return has_link(getattr(message, "content", None))
    if kind == KIND_ATTACHMENTS:
        return bool(getattr(message, "attachments", None))
    return True


def bulk_cutoff(now: Optional[datetime] = None) -> datetime:
    """Messages created before this instant can no longer be bulk-deleted."""
    now = now or datetime.now(timezone.utc)
    return now - BULK_MAX_AGE + BULK_SAFETY


def is_bulk_deletable(created_at: datetime, now: Optional[datetime] = None) -> bool:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at >= bulk_cutoff(now)


@dataclass
class CleanResult:
    """What the command did, for the answer card."""

    request: CleanRequest
    deleted: int = 0
    #: Matching messages too old to be bulk-deleted (counted only up to what
    #: was still missing, so the figure is "what we could not reach").
    skipped_old: int = 0
    #: Matching pinned messages, kept on purpose.
    kept_pinned: int = 0
    #: Messages inspected.
    scanned: int = 0
    #: The scan limit ended the search before the amount was reached.
    scan_limit_hit: bool = False
    #: Discord refused part of the deletion (missing permission, 2FA...).
    failed: bool = False
    errors: list = field(default_factory=list)

    @property
    def shortfall(self) -> int:
        return max(0, self.request.amount - self.deleted)

    @property
    def complete(self) -> bool:
        return not self.failed and self.deleted >= self.request.amount
