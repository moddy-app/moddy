"""Personal data rights as actions (``/privacy``, docs/features/PRIVACY.md).

``privacy.export`` (access, portability) and ``privacy.erase``, on every service
holding data about a person: this database, the message vault, AltGuard and the
backend. Any other right goes through the support. Each action only ever concerns
**the requester's** data: no parameter names a user. Humans only: a shade never
erases someone's data.

``export_for`` and ``erase_for`` do the same for someone else. They are not
actions, so nothing but the staff panel (``/manage privacy``,
``utils/privacy_staff_views.py``) can reach them.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import time
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

import discord
from pydantic import BaseModel, ConfigDict, Field, field_validator

import config
from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from core.privacy import registry
from core.privacy.export import build_archive, jsonable, removed
from core.privacy.report import build_page, list_names, readable_date
from services import backend_privacy_client

logger = logging.getLogger("moddy.privacy")

HUMAN = frozenset({"human"})
#: An export reads about fifty tables: one every few minutes per person, two at once.
EXPORT_COOLDOWN_S = 300
#: Erasing a balance also forgets that the daily gift was collected today: without
#: this, it could be collected again and again.
ACTIVITY_COOLDOWN_H = 24
#: Longest one call to a service may take: past it, the erasure is retried later.
SERVICE_TIMEOUT_S = 40
#: What Discord accepts from a bot in a private message, all files together.
DM_FILE_LIMIT = 10 * 1024 * 1024
RETRY_BATCH = 20
#: How long a finished erasure waits for the person to reopen their private messages.
UNDELIVERED_DAYS = 7

_last_export: Dict[int, float] = {}
_export_slots = asyncio.Semaphore(2)
_erasing: set = set()


def refused(code: str, **reason_vars) -> ActionResult:
    return ActionResult("refused", reason=f"privacy.errors.{code}", reason_vars=reason_vars)


def _locale(ctx: ActionContext) -> str:
    # The language the user reads Moddy in (/preferences included), given by the panel.
    return ctx.extras.get("locale") or ctx.locale or "en-US"


def _date(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# --------------------------------------------------------------------------- #
# Access and portability (articles 15 and 20)
# --------------------------------------------------------------------------- #

READERS: Dict[str, Callable[..., Awaitable[Any]]] = {
    "moddy": lambda bot, user_id: bot.db.privacy.collect(user_id),
    "altguard": lambda bot, user_id: bot.altguard.export_person(user_id),
    "dashboard": lambda bot, user_id: backend_privacy_client.export_person(user_id),
}


async def _read(bot, user_id: int, services: Sequence[str]
                ) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """``({service: its data}, [lists that were cut], [services that did not answer])``."""
    services = [service for service in services if service in READERS]
    results = await asyncio.gather(
        *(asyncio.wait_for(READERS[service](bot, user_id), SERVICE_TIMEOUT_S)
          for service in services), return_exceptions=True)
    data, truncated, missing = {}, [], []
    for service, result in zip(services, results):
        if isinstance(result, Exception):
            logger.warning("Personal data not read: %s: %r", service, result,
                           extra={"service": service})
            missing.append(service)
        elif isinstance(result, BaseException):
            raise result
        elif service == "moddy":
            data[service], truncated = result
        else:
            data[service] = result
    return data, truncated, missing


def _server_names(bot) -> Dict[str, str]:
    """The servers Moddy is in; the others keep their id on the page."""
    return {str(guild.id): guild.name for guild in getattr(bot, "guilds", ())}


def _archive(data: Dict[str, Any], user_id: int, locale: str, now: datetime,
             servers: Dict[str, str], *, truncated: Sequence[str] = (),
             missing: Sequence[str] = (), reference: Optional[str] = None) -> bytes:
    """The ZIP of an export, or of what was erased (``reference``). Blocking."""
    from utils.i18n import t
    from utils.privacy_views import SERVICE_NAMES

    words = t("privacy.report", locale=locale)
    kind = "copy" if reference else "export"
    intro = [words["account"].format(user_id=user_id),
             words[f"{kind}_date"].format(date=readable_date(now, words))]
    if reference:
        intro.append(t("privacy.receipt.reference", locale=locale, reference=reference))
    if missing:
        intro.append(t("privacy.export.missing", locale=locale,
                       services=", ".join(SERVICE_NAMES[s] for s in missing)))
    notes = [*words["notes"], *words[f"{kind}_notes"],
             words["support"].format(support=config.SUPPORT_URL)]
    page = build_page(data, words=words, servers=servers, title=words[f"{kind}_title"],
                      intro=intro, notes=notes, truncated=truncated)
    return build_archive(data, user_id=user_id, page=page, generated_at=now,
                         truncated=list(truncated), missing=list(missing))


@action("privacy.export", module=None, params=NoParams, risk=Risk.READ, guild_only=False,
        surfaces=HUMAN, timeout_s=120.0)
async def export_data(ctx: ActionContext, p: NoParams) -> ActionResult:
    user_id = ctx.actor.id
    now = time.monotonic()
    for uid in [u for u, at in _last_export.items() if now - at >= EXPORT_COOLDOWN_S]:
        del _last_export[uid]
    if user_id in _last_export:
        return refused("export_cooldown", minutes=EXPORT_COOLDOWN_S // 60)
    _last_export[user_id] = now  # taken now: a double click must not run it twice
    try:
        return await _export(ctx.bot, user_id, _locale(ctx),
                             ctx.extras.get("file_limit", DM_FILE_LIMIT))
    except BaseException:
        _last_export.pop(user_id, None)  # nothing was delivered: they may try again
        raise


async def _export(bot, user_id: int, locale: str, file_limit: int) -> ActionResult:
    """The archive in ``native``, the services that did not answer in ``data``."""
    async with _export_slots:
        data, truncated, missing = await _read(bot, user_id, list(READERS))
        if "moddy" in missing:
            raise RuntimeError("the database could not be read")
        generated_at = datetime.now(timezone.utc)
        archive = await asyncio.to_thread(
            _archive, data, user_id, locale, generated_at, _server_names(bot),
            truncated=truncated, missing=missing)
    if len(archive) > file_limit:
        logger.warning("Personal data export too large to deliver: %s bytes", len(archive))
        return refused("export_too_large")
    result = ActionResult("ok", done={"bytes": len(archive)}, data={"missing": missing})
    result.native = archive
    return result


# --------------------------------------------------------------------------- #
# Erasure (article 17)
# --------------------------------------------------------------------------- #

async def _erase_database(bot, user_id: int, categories: List[str]) -> None:
    from utils import user_preferences
    from utils.incognito import invalidate_incognito_cache

    cards = await bot.db.privacy.support_cards(user_id) if "support" in categories else []
    await bot.db.privacy.erase(user_id, categories)
    user_preferences.forget(user_id)
    invalidate_incognito_cache(user_id)
    for channel_id, message_id in cards:
        await _delete_card(bot, channel_id, message_id)


def _vault_on(bot) -> bool:
    vault = getattr(bot, "message_vault", None)
    return vault is not None and vault.enabled


async def _erase_vault(bot, user_id: int, _categories: List[str]) -> None:
    if _vault_on(bot):
        await bot.message_vault.erase(user_id=user_id, source="privacy", requested_by=user_id)


async def _erase_altguard(bot, user_id: int, _categories: List[str]) -> None:
    await bot.altguard.erase_person(user_id)


async def _close_gates(bot, user_id: int, _categories: List[str]) -> None:
    from services.altguard_reset import reset_everywhere
    await reset_everywhere(bot, user_id)


async def _erase_backend(_bot, user_id: int, categories: List[str]) -> None:
    await backend_privacy_client.erase_person(
        user_id, [part for c in categories for part in registry.BACKEND_PARTS[c]])


#: Who holds the data (``registry.CATEGORIES``) -> how to erase categories there.
#: Safe to repeat; raises unless it is really done.
ERASERS: Dict[str, Callable[..., Awaitable[None]]] = {
    "moddy": _erase_database,
    "vault": _erase_vault,
    "gates": _close_gates,
    "altguard": _erase_altguard,
    "dashboard": _erase_backend,
}


@dataclass
class Receipt:
    """What the person gets once their data is erased."""

    reference: str
    requested: str
    locale: str
    done: List[str]                 # categories erased
    left: List[str]                 # categories to retry later
    certificate: bytes = b""
    copy: Optional[bytes] = None    # the erased data, None when there was none
    delivered: bool = False         # by private message
    #: Not finished: nothing is sent yet, one message will follow with everything.
    waiting: bool = False

    def files(self) -> List[discord.File]:
        from utils.privacy_views import CERTIFICATE_NAME, COPY_NAME

        files = [discord.File(io.BytesIO(self.certificate), filename=CERTIFICATE_NAME)]
        if self.copy:
            files.append(discord.File(io.BytesIO(self.copy), filename=COPY_NAME))
        return files


async def _erase_categories(bot, request: Dict[str, Any], before: Dict[str, Any],
                            truncated: List[str]) -> Receipt:
    """Erase the categories of ``request["parts"]`` and remember what is left.

    What an earlier attempt erased is added, so that the person gets a single
    message, once everything is gone. ``before`` is what each service held. A service that could not be read is
    not erased yet: the person would never get the copy of its data.
    """
    user_id = request["user_id"]
    wanted = [c for c in registry.CATEGORIES if c in request["parts"]]
    services = {s: [c for c in wanted if s in registry.CATEGORIES[c]] for s in ERASERS}
    services = {s: categories for s, categories in services.items() if categories}

    async def _one(service: str, categories: List[str]) -> Tuple[bool, Dict[str, Any]]:
        if service in READERS and service not in before:
            return False, {}
        done = True
        try:
            await asyncio.wait_for(ERASERS[service](bot, user_id, categories),
                                   SERVICE_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - the others must still be erased
            logger.warning("Erasure of %s failed, it will be retried: %r", service, exc,
                           exc_info=True, extra={"service": service})
            done = False
        if service not in READERS:
            return done, {}
        # Even after a failure: part of it may be gone, and this is its only copy.
        after, _, _ = await _read(bot, user_id, [service])
        return done, removed(before[service], after.get(service, {}))

    results = dict(zip(services, await asyncio.gather(
        *(_one(service, categories) for service, categories in services.items()))))
    left = [c for c in wanted if not all(results[s][0] for s in registry.CATEGORIES[c])]
    earlier = _unpack(request["copy"])
    done = [c for c in registry.CATEGORIES
            if c not in left and (c in wanted or c in request["done"])]
    deleted = _merge(earlier["deleted"], {s: copy for s, (_, copy) in results.items() if copy})
    truncated = sorted({*earlier["truncated"], *truncated})
    try:
        await bot.db.privacy.save_erasure(user_id, left, done, await asyncio.to_thread(
            _pack, deleted, truncated))
    except Exception as exc:  # noqa: BLE001 - this is the only copy: it goes out now
        logger.error("Progress of an erasure not saved: %s", exc, exc_info=True)
    else:
        if left:
            return Receipt(str(request["reference"]), _date(request["requested_at"]),
                           request["locale"] or "en-US", done, left, waiting=True)
    return await _build_receipt(bot, request, done, left, deleted, truncated)


def _pack(deleted: Dict[str, Any], truncated: List[str]) -> bytes:
    return zlib.compress(json.dumps(
        jsonable({"deleted": deleted, "truncated": truncated})).encode("utf-8"))


def _unpack(stored: Optional[bytes]) -> Dict[str, Any]:
    return json.loads(zlib.decompress(stored)) if stored else {"deleted": {}, "truncated": []}


def _merge(earlier: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    out = {service: dict(lists) for service, lists in earlier.items()}
    for service, lists in new.items():
        mine = out.setdefault(service, {})
        for name, value in lists.items():
            old = mine.get(name)
            mine[name] = old + value if isinstance(old, list) and isinstance(value, list) \
                else value
    return out


async def _finish(bot, user_id: int, receipt: Receipt, *, keep: bool = False) -> None:
    """Send the only message, then forget the request and its copy. ``keep``: not
    delivered and nobody is there to take the files, so it is tried again later."""
    if receipt.waiting:
        return
    await _send_receipt(bot, user_id, receipt)
    if receipt.left or (keep and not receipt.delivered):
        return
    try:
        await bot.db.privacy.close_erasure(user_id)
    except Exception as exc:  # noqa: BLE001 - at worst the message is sent twice
        logger.error("Finished erasure not closed: %s", exc, exc_info=True)


async def _build_receipt(bot, request: Dict[str, Any], done: List[str], left: List[str],
                         deleted: Dict[str, Any], truncated: List[str]) -> Receipt:
    from utils.i18n import t
    from utils.privacy_views import COPY_NAME, SERVICE_NAMES, category_names

    locale = request["locale"] or "en-US"
    now, requested = datetime.now(timezone.utc), _date(request["requested_at"])
    base = {"reference": str(request["reference"]), "user_id": request["user_id"],
            "requested": requested, "date": _date(now), "support": config.SUPPORT_URL}

    def _t(key: str, **variables) -> str:
        return t(f"privacy.certificate.{key}", locale=locale, **variables)

    copy = None
    if deleted:
        copy = await asyncio.to_thread(
            _archive, deleted, request["user_id"], locale, now, _server_names(bot),
            truncated=truncated, reference=base["reference"])
        if len(copy) > DM_FILE_LIMIT - 100_000:  # checked before erasing: only a retry gets here
            logger.error("Copy of erased data too large to deliver: %s bytes", len(copy))
            copy = None
    lines = [f"- {name}" for name in category_names(done, locale)]
    for service, lists in deleted.items():
        names = list_names(lists, t("privacy.report", locale=locale))
        counts = ", ".join(f"{name} ({len(rows)})" if isinstance(rows, list) else name
                           for name, rows in zip(names, lists.values()))
        lines.append("  " + _t("lists", service=SERVICE_NAMES[service], lists=counts))
    if "messages" in done and _vault_on(bot):
        lines.append("  " + _t("vault"))
    pending = _t("pending", categories=", ".join(category_names(left, locale))) + "\n\n" \
        if left else ""
    channel = _t("by_staff" if request.get("staff_id") else "by_command")
    certificate = _t(
        "text", **base, channel=channel, erased="\n".join(lines) or "-", pending=pending,
        copy=_t("copy", file=COPY_NAME, digest=hashlib.sha256(copy).hexdigest())
        if copy else _t("no_copy"))
    # The BOM lets every text editor read the accents.
    return Receipt(base["reference"], requested, locale, done, left,
                   certificate.encode("utf-8-sig"), copy)


async def _send_receipt(bot, user_id: int, receipt: Receipt) -> None:
    """Private message with the certificate and the copy. The notification row,
    which an erasure never deletes, is Moddy's own proof (article 5.2)."""
    from notifications import NotificationContent, NotificationSource
    from utils.i18n import t
    from utils.privacy_views import ReceiptView, category_names

    try:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        state = "pending" if receipt.left else "done"
        result = await bot.notifications.send_dm(
            user, source=NotificationSource.official("privacy"), locale=receipt.locale,
            content=NotificationContent(
                title=t(f"privacy.receipt.{state}_title", locale=receipt.locale),
                body=t(f"privacy.receipt.{state}", locale=receipt.locale)
                + "\n" + t("privacy.receipt.reference", locale=receipt.locale)),
            variables={"date": receipt.requested, "reference": receipt.reference,
                       "categories": ", ".join(category_names(receipt.left, receipt.locale))},
            view=ReceiptView(receipt.locale, receipt), files=receipt.files())
        receipt.delivered = result.delivered
    except Exception as exc:  # noqa: BLE001 - the erasure itself is done
        logger.warning("Erasure receipt not sent: %s", exc, exc_info=True)


class EraseParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    categories: List[str] = Field(min_length=1, description="What to erase (registry.CATEGORIES)")

    @field_validator("categories")
    @classmethod
    def _known(cls, value: List[str]) -> List[str]:
        if unknown := set(value) - set(registry.CATEGORIES):
            raise ValueError(f"unknown categories: {sorted(unknown)}")
        return [c for c in registry.CATEGORIES if c in value]


@action("privacy.erase", module=None, params=EraseParams, risk=Risk.LOW, guild_only=False,
        surfaces=HUMAN, timeout_s=240.0)
async def erase_data(ctx: ActionContext, p: EraseParams) -> ActionResult:
    if "activity" in p.categories and await ctx.bot.db.privacy.erased_since(
            ctx.actor.id, "activity", ACTIVITY_COOLDOWN_H):
        return refused("activity_cooldown", hours=ACTIVITY_COOLDOWN_H)
    return await _erase(ctx.bot, ctx.actor.id, p.categories, _locale(ctx))


async def _erase(bot, user_id: int, categories: List[str], locale: str,
                 staff_id: Optional[int] = None) -> ActionResult:
    """Copy, erase, prove, tell the person. The :class:`Receipt` is in ``native``."""
    if user_id in _erasing:  # double click
        return refused("already_erasing")
    _erasing.add(user_id)
    try:
        async with _export_slots:
            services = {s for c in categories for s in registry.CATEGORIES[c]}
            before, truncated, missing = await _read(bot, user_id, sorted(services))
            if "moddy" in missing:
                raise RuntimeError("the database could not be read")
            size = len(await asyncio.to_thread(
                _archive, before, user_id, locale, datetime.now(timezone.utc),
                _server_names(bot)))
        if size > DM_FILE_LIMIT - 200_000:  # room for the certificate and the note
            return refused("export_too_large")
        # Written down first: from here on, it will be finished whatever happens.
        request = await bot.db.privacy.open_erasure(user_id, categories, locale, staff_id)
        receipt = await _erase_categories(bot, request, before, truncated)
        await _finish(bot, user_id, receipt)
    finally:
        _erasing.discard(user_id)
    result = ActionResult("ok", done={"erased": receipt.done, "reference": receipt.reference},
                          data={"pending": receipt.left})
    result.native = receipt
    return result


# --------------------------------------------------------------------------- #
# For someone else: the staff panel only (``/manage privacy``)
# --------------------------------------------------------------------------- #

def language_of(user_id: int) -> str:
    """The language to write to someone who is not there, as every other message the
    team triggers: the one they chose in ``/preferences``, else English."""
    from utils.user_preferences import get_language_override
    return get_language_override(user_id) or "en-US"


async def export_for(bot, user_id: int, locale: str) -> ActionResult:
    """Send someone their data by private message. ``done["delivered"]`` says whether
    they got it: if not, the archive in ``native`` is for the staff to hand over."""
    result = await _export(bot, user_id, locale, DM_FILE_LIMIT)
    if result.ok:
        result.done["delivered"] = await _send_export(bot, user_id, locale, result)
    return result


async def _send_export(bot, user_id: int, locale: str, result: ActionResult) -> bool:
    from notifications import NotificationContent, NotificationSource
    from utils.i18n import t
    from utils.privacy_views import FILE_NAME, export_card

    try:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        sent = await bot.notifications.send_dm(
            user, source=NotificationSource.official("privacy"), locale=locale,
            content=NotificationContent(title=t("privacy.export.title", locale=locale),
                                        body=t("privacy.export.on_request", locale=locale)),
            view=export_card(locale, missing=result.data["missing"], private=True),
            files=[discord.File(io.BytesIO(result.native), filename=FILE_NAME)])
        return bool(sent.delivered)
    except Exception as exc:  # noqa: BLE001 - the staff gets the file instead
        logger.warning("Personal data not sent: %s", exc, exc_info=True)
        return False


async def erase_for(bot, user_id: int, categories: List[str], locale: str,
                    staff_id: int) -> ActionResult:
    """Same erasure, receipt and retries as ``/privacy``. No daily limit on the
    levels and money: it only stops a person from farming the daily gift."""
    return await _erase(bot, user_id, EraseParams(categories=categories).categories,
                        locale, staff_id)


async def retry_erasures(bot) -> None:
    """Finish the erasures a service or a restart interrupted (``cogs/privacy.py``)."""
    for row in await bot.db.privacy.unfinished_erasures(idle_minutes=5, limit=RETRY_BATCH):
        if row["user_id"] in _erasing:
            continue
        try:
            services = {s for c in row["parts"] for s in registry.CATEGORIES.get(c, ())}
            before, truncated, _ = await _read(bot, row["user_id"], sorted(services))
            receipt = await _erase_categories(bot, row, before, truncated)
            age = datetime.now(timezone.utc) - row["requested_at"]
            await _finish(bot, row["user_id"], receipt,
                          keep=age < timedelta(days=UNDELIVERED_DAYS))
            if receipt.left and row["attempts"] and row["attempts"] % 144 == 0:  # once a day
                logger.error("An erasure asked on %s is still not finished: %s",
                             row["requested_at"], receipt.left, extra={"categories": receipt.left})
        except Exception as exc:  # noqa: BLE001 - one person must not stop the others
            logger.error("Retry of an erasure failed: %s", exc, exc_info=True)


async def _delete_card(bot, channel_id: int, message_id: int) -> None:
    """The team's card of an erased request repeats its text: it goes too."""
    channel = bot.get_channel(channel_id)
    if channel is None:
        logger.warning("Support card %s not deleted: channel %s not found",
                       message_id, channel_id)
        return
    try:
        await channel.get_partial_message(message_id).delete()
    except discord.NotFound:
        pass
    except discord.HTTPException as exc:
        logger.warning("Support card %s not deleted: %s", message_id, exc)
