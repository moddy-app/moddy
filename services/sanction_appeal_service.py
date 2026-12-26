"""Sanction Appeals — who may appeal, the submission and the decision.

Every rule lives here; ``utils/sanction_appeal_views.py`` only draws, and the
two writes that matter (submit, decide) are reached through the actions of
``services/sanction_appeal_actions.py``.

The member appeals on the website: the sanction DM links to
``moddy.app/appels/<server>/<member>``, the backend asks the bot for what that
page shows and hands it the answers (:meth:`handle_web_task`).

Two things to know:

**A banned member shares no server with Moddy**, so a DM sent after the ban
may be refused by Discord. Nothing relies on it: the appeal page always shows
where the appeal stands (and the invite once accepted), the decision is also
e-mailed to the address of the Discord account, and the forum post says when
the DM did not arrive.

**Nothing is confirmed that Discord refused.** An accepted appeal lifts the
ban or timeout first; if Discord refuses, the appeal stays pending.

See docs/features/SANCTION_APPEALS.md.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import discord

from config import WEBSITE_URL
from db.repositories.sanction_appeals import (
    STATUS_ACCEPTED, STATUS_DRAFT, STATUS_PENDING, STATUS_REFUSED,
)
from modules.sanction_appeals import COOLDOWN, MAX_ANSWER_LENGTH, MODULE_ID
from notifications.models import NotificationContent, NotificationSource, Platform
from utils.emojis import (
    BALANCE, get_user_verification_badge,
)
from utils.guild_language import guild_locale
from utils.i18n import t
from utils.invites import create_guild_invite
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.sanction_appeals")

_P = "modules.sanction_appeals"
INVITE_MAX_AGE = 7 * 86400
AUDIT_REASON = "[Moddy] sanction appeal accepted"

#: ``(error code, appeal row, values of the message)``.
Outcome = Tuple[Optional[str], Optional[Dict[str, Any]], Dict[str, Any]]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    return f"<t:{int(value.timestamp())}:D>"


def appeal_url(guild_id: int, user_id: int) -> str:
    """The member's appeal page for one server."""
    return f"{WEBSITE_URL}/appels/{int(guild_id)}/{int(user_id)}"


def form_version(sections: Sequence[Dict[str, Any]]) -> str:
    """Changes whenever a title or a question does: answers are never matched
    against questions the member did not read."""
    raw = json.dumps([[s["title"], list(s["questions"])] for s in sections],
                     ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def clean_answers(sections: Sequence[Dict[str, Any]], answers: Any) -> Optional[List[List[str]]]:
    """One non-empty answer per question, within the limit, else ``None``."""
    if not isinstance(answers, list) or len(answers) != len(sections):
        return None
    cleaned: List[List[str]] = []
    for section, given in zip(sections, answers):
        if not isinstance(given, list) or len(given) != len(section["questions"]):
            return None
        texts = [str(a or "").replace("\r\n", "\n").strip() for a in given]
        if any(not text or len(text) > MAX_ANSWER_LENGTH for text in texts):
            return None
        cleaned.append(texts)
    return cleaned


def _sanction_view(sanction: Dict[str, Any]) -> Dict[str, Any]:
    """The sanction of a form snapshot, as the appeal page names it."""
    action = sanction.get("action") or "ban"
    if action == "ban" and sanction.get("expires_at"):
        action = "tempban"
    return {"type": action, "reference": sanction.get("reference"),
            "reason": sanction.get("reason"), "created_at": sanction.get("created_at"),
            "expires_at": sanction.get("expires_at")}


def active_sanction(case: Dict[str, Any], types) -> Optional[Dict[str, Any]]:
    """The newest sanction of ``case`` still in force and of an appealable type."""
    now = _now()
    live = [
        s for s in case.get("sanctions") or []
        if s.get("status") == "active" and s.get("action") in types
        and (s.get("expires_at") is None or s["expires_at"] > now)
    ]
    return max(live, key=lambda s: s.get("created_at") or now) if live else None


class SanctionAppealService:
    def __init__(self, bot):
        self.bot = bot

    @property
    def db(self):
        return self.bot.db

    async def module_for(self, guild_id: int):
        """The module of this server, or ``None`` when it takes no appeal."""
        manager = getattr(self.bot, "module_manager", None)
        if manager is None:
            return None
        module = await manager.get_module_instance(int(guild_id), MODULE_ID)
        return module if module is not None and module.enabled else None

    async def offers(self, guild_id: int, action: str) -> bool:
        """Whether the sanction DM of ``action`` carries the Appeal button."""
        try:
            module = await self.module_for(guild_id)
        except Exception as exc:  # a broken module never costs the sanction DM
            logger.warning("Appeal button unavailable in %s: %s", guild_id, exc)
            return False
        return module is not None and action in module.sanction_types

    # ----------------------------------------------------------------- member

    async def handle_web_task(self, task_type: str, guild_id: int,
                              payload: Dict[str, Any]) -> Dict[str, Any]:
        """A request of the appeal page, relayed by the backend.

        The backend only sends the ``user_id`` of the signed-in account, and
        the task is HMAC-signed.
        """
        user_id = int(payload["user_id"])
        if task_type == "sanction_appeal_state":
            return await self.page_state(guild_id, user_id)
        user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
        return await self.run_submit(
            guild_id, user, reference=str(payload.get("reference") or ""),
            version=str(payload.get("version") or ""), answers=payload.get("answers"))

    async def page_state(self, guild_id: int, user_id: int) -> Dict[str, Any]:
        """What the appeal page of ``user_id`` shows for this server."""
        if not self.db:
            return {"ok": False, "error": "unavailable"}
        nothing = {"ok": True, "guild": None, "items": [], "form": None}
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return nothing
        module = await self.module_for(guild_id)
        items: List[Dict[str, Any]] = []
        for row in await self.db.list_subject_cases("discord_user", user_id, limit=100):
            if row.get("type") != "guild" or str(row.get("scope_id")) != str(guild_id):
                continue
            item = await self._page_item(row["id"], module)
            if item:
                items.append(item)
            if len(items) >= 10:
                break
        if not items:
            return nothing  # nothing of theirs here: not even the server's name
        form = None
        if module is not None and any(i["state"] == "open" for i in items):
            form = {"version": form_version(module.sections),
                    "max_length": MAX_ANSWER_LENGTH,
                    "sections": [{"title": s["title"], "questions": list(s["questions"])}
                                 for s in module.sections]}
        icon = getattr(guild, "icon", None)
        return {"ok": True, "items": items, "form": form,
                "guild": {"id": str(guild.id), "name": guild.name,
                          "icon_url": str(icon.replace(size=128)) if icon else None}}

    async def case_link(self, guild_id: int, user_id: int, case_id) -> Optional[Tuple[str, str]]:
        """``(label key, url)`` of the appeal page for a case the member reads,
        or ``None`` when that page has nothing to show about it."""
        if self.bot.get_guild(guild_id) is None:
            return None
        item = await self._page_item(case_id, await self.module_for(guild_id))
        if item is None:
            return None
        label = "open_page"
        if item["state"] == "open":
            latest = await self.db.get_latest_sanction_appeal(case_id)
            refused = latest is not None and latest["status"] == STATUS_REFUSED
            label = "appeal_again" if refused else "button"
        return label, appeal_url(guild_id, user_id)

    async def _page_item(self, case_id, module) -> Optional[Dict[str, Any]]:
        case = await self.db.get_case_by_id(case_id)
        if case is None:
            return None
        row = case["case"]
        latest = await self.db.get_latest_sanction_appeal(case_id)
        if latest and latest["status"] == STATUS_DRAFT:
            latest = None
        sanction = active_sanction(case, module.sanction_types) if module else None
        status = latest["status"] if latest else None
        again = latest.get("next_appeal_at") if latest else None

        if status == STATUS_PENDING:
            state = "pending"
        elif status == STATUS_REFUSED and again and again > _now():
            state = "refused"
        elif sanction is not None:
            state = "open"
        elif status in (STATUS_ACCEPTED, STATUS_REFUSED):
            state, again = status, None
        else:
            return None

        if state == "open":
            shown = {"action": sanction.get("action"), "reference": row.get("reference"),
                     "reason": row.get("reason"),
                     "created_at": _iso(sanction.get("created_at")),
                     "expires_at": _iso(sanction.get("expires_at"))}
            return {"state": state, **_sanction_view(shown)}

        form = latest["form"]
        item = {"state": state, **_sanction_view(form.get("sanction") or {})}
        item["submitted_at"] = _iso(latest.get("submitted_at"))
        item["decided_at"] = _iso(latest.get("decided_at"))
        if state == "refused":
            item["decision_reason"] = latest.get("decision_reason")
            item["next_appeal_at"] = _iso(again)
        if state == "accepted":
            item["invite_url"] = form.get("invite_url")
        return item

    async def _member_snapshot(self, user) -> Dict[str, Any]:
        attributes: Dict[str, Any] = {}
        verification = None
        try:
            record = await self.db.get_user(user.id)
            attributes = (record or {}).get("attributes", {}) or {}
            verification = ((record or {}).get("data", {}) or {}).get("verification")
        except Exception as exc:
            logger.debug("Could not load attributes of %s: %s", user.id, exc)
        flags = getattr(getattr(user, "public_flags", None), "value", 0)
        badge, _orgs, _tier = get_user_verification_badge(
            {"public_flags": flags}, attributes, verification)
        return {"name": getattr(user, "global_name", None) or user.name, "badge": badge or ""}

    async def run_submit(self, guild_id: int, user, *, reference: str, version: str,
                         answers: Any) -> Dict[str, Any]:
        """``sanction_appeals.submit`` for the member filling the web form."""
        from actions import runner
        from actions.spec import ActionContext, Actor

        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return {"ok": False, "error": "inactive"}
        ctx = ActionContext(bot=self.bot, guild=guild, channel=None,
                            actor=Actor(surface="dashboard", member=user, user_id=user.id))
        ctx.extras["service"] = self
        result = await runner.run("sanction_appeals.submit", ctx, {
            "reference": reference, "version": version, "answers": answers})
        if result.status == "ok":
            return {"ok": True}
        if result.status == "failed":
            return {"ok": False, "error": "post_failed"}
        return {"ok": False, "error": (result.reason or "internal").rsplit(".", 1)[-1]}

    async def submit(self, guild: discord.Guild, user, *, reference: str, version: str,
                     answers: Any) -> Outcome:
        """Check the appeal and post it in the forum."""
        from utils.sanction_appeal_views import answer_views, build_post

        if not self.db:
            return "unavailable", None, {}
        module = await self.module_for(guild.id)
        if module is None:
            return "inactive", None, {}
        case = await self.db.get_case_by_reference(reference)
        row = (case or {}).get("case") or {}
        if (row.get("type") != "guild" or str(row.get("scope_id")) != str(guild.id)
                or str(row.get("subject_id")) != str(user.id)):
            return "case_not_found", None, {}

        latest = await self.db.get_latest_sanction_appeal(row["id"])
        if latest and latest["status"] == STATUS_PENDING:
            return "already_pending", None, {}
        if latest and latest["status"] == STATUS_REFUSED:
            again = latest.get("next_appeal_at")
            if again and again > _now():
                return "too_soon", None, {}
        sanction = active_sanction(case, module.sanction_types)
        if sanction is None:
            other = any(s.get("status") == "active" for s in case.get("sanctions") or [])
            return ("not_appealable" if other else "sanction_over"), None, {}
        if version != form_version(module.sections):
            return "form_changed", None, {}
        cleaned = clean_answers(module.sections, answers)
        if cleaned is None:
            return "invalid_answers", None, {}
        forum = guild.get_channel(module.forum_channel_id)
        if not isinstance(forum, discord.ForumChannel):
            return "forum_unavailable", None, {}

        if latest and latest["status"] == STATUS_DRAFT:
            await self.db.delete_sanction_appeal_draft(latest["id"])
        form = {
            "sections": [{"title": s["title"], "questions": list(s["questions"]),
                          "answers": given}
                         for s, given in zip(module.sections, cleaned)],
            "member": await self._member_snapshot(user),
            "sanction": {
                "action": sanction.get("action"),
                "reference": row.get("reference"),
                "reason": row.get("reason"),
                "moderator_id": (sanction.get("issued_by_id")
                                 if sanction.get("issued_by_type") == "discord_user" else None),
                "created_at": _iso(sanction.get("created_at")),
                "expires_at": _iso(sanction.get("expires_at")),
            },
        }
        draft = await self.db.create_sanction_appeal(
            case_id=row["id"], sanction_id=sanction["id"], guild_id=guild.id,
            user_id=user.id, form=form)
        claimed = draft and await self.db.set_sanction_appeal_status(
            draft["id"], expected=STATUS_DRAFT, status=STATUS_PENDING)
        if not claimed:  # the page was sent twice
            return "already_pending", None, {}
        appeal_id = str(claimed["id"])

        locale = await guild_locale(self.bot, guild)
        name = (claimed["form"].get("member") or {}).get("name") or str(user.id)
        options: Dict[str, Any] = {}
        if forum.flags.require_tag and forum.available_tags:
            options["applied_tags"] = [forum.available_tags[0]]
        try:
            created = await forum.create_thread(
                name=t(f"{_P}.card.thread_name", locale=locale, name=name,
                       reference=row.get("reference") or "—")[:100],
                view=build_post(claimed, locale=locale,
                                mention_role_ids=module.ping_role_ids),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=False,
                    roles=[discord.Object(id=r) for r in module.ping_role_ids]),
                **options)
        except discord.HTTPException:
            # Nothing was posted: forget it, the page keeps the answers.
            await self.db.set_sanction_appeal_status(
                appeal_id, expected=STATUS_PENDING, status=STATUS_DRAFT)
            await self.db.delete_sanction_appeal_draft(appeal_id)
            raise

        await self.db.set_sanction_appeal_post(
            appeal_id, thread_id=created.thread.id, message_id=created.message.id)
        for view in answer_views(claimed, locale=locale):
            try:
                await created.thread.send(view=view,
                                          allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as exc:
                logger.warning("Could not post the answers of appeal %s: %s", appeal_id, exc)
        await self._trace(claimed, user.id, "appeal_opened")
        return None, claimed, {}

    # ------------------------------------------------------------------ staff

    async def can_open_refusal(self, guild, member, appeal_id: str) -> Optional[str]:
        """Why this member may not refuse this appeal, or ``None``."""
        if guild is None or not self.db:
            return "unavailable"
        module = await self.module_for(guild.id)
        if module is None:
            return "inactive"
        if not module.can_decide(member):
            return "not_reviewer"
        appeal = await self.db.get_sanction_appeal(appeal_id)
        if appeal is None or appeal["guild_id"] != guild.id:
            return "appeal_not_found"
        return None if appeal["status"] == STATUS_PENDING else "already_decided"

    async def run_decide(self, interaction: discord.Interaction, appeal_id: str, *,
                         accept: bool, reason: Optional[str] = None):
        from actions.adapters.slash import run_interaction

        return await run_interaction(
            interaction, "sanction_appeals.decide", extras={"service": self},
            appeal_id=appeal_id, accept=accept, reason=reason)

    async def decide(self, guild: discord.Guild, appeal_id: str, moderator, *,
                     accept: bool, reason: Optional[str] = None) -> Outcome:
        code = await self.can_open_refusal(guild, moderator, appeal_id)
        if code:
            return code, None, {}
        status = STATUS_ACCEPTED if accept else STATUS_REFUSED
        appeal = await self.db.set_sanction_appeal_status(
            appeal_id, expected=STATUS_PENDING, status=status, decided_by=moderator.id,
            decision_reason=None if accept else reason,
            next_appeal_at=None if accept else _now() + COOLDOWN)
        if appeal is None:  # another moderator was faster
            return "already_decided", None, {}

        invite_url = None
        if accept:
            async def give_back():
                await self.db.set_sanction_appeal_status(
                    appeal_id, expected=STATUS_ACCEPTED, status=STATUS_PENDING)

            try:
                code, values = await self._lift(guild, appeal, moderator)
            except discord.HTTPException:
                await give_back()  # nothing lifted: the appeal is still open
                raise
            if code:
                await give_back()
                return code, None, values
            if (appeal["form"].get("sanction") or {}).get("action") == "ban":
                invite_url = await self._invite(guild)
                if invite_url:  # the appeal page shows it too
                    await self.db.set_sanction_appeal_invite(appeal_id, invite_url)

        await self._trace(appeal, moderator.id,
                          "appeal_accepted" if accept else "appeal_refused", reason)
        await self._redraw(guild, appeal)
        delivered = await self._tell_member(guild, appeal, moderator.id, invite_url)
        if not delivered:
            await self._warn_undelivered(guild, appeal, invite_url)
        return None, appeal, {"delivered": delivered}

    async def _lift(self, guild: discord.Guild, appeal: Dict[str, Any],
                    moderator) -> Tuple[Optional[str], Dict[str, Any]]:
        """Undo the sanction on Discord, then revoke it on the case."""
        from services.sanction_service import mark_initiated

        action = (appeal["form"].get("sanction") or {}).get("action")
        user_id = appeal["user_id"]
        permission = {"ban": "ban_members", "mute": "moderate_members"}.get(action)
        if permission:
            me = guild.me
            if me is None or not getattr(me.guild_permissions, permission):
                return "missing_permission", {
                    "permission": t(f"{_P}.permissions.{permission}",
                                    locale=await guild_locale(self.bot, guild))}
            try:
                if action == "ban":
                    mark_initiated(self.bot, guild.id, user_id, "unban")
                    await guild.unban(discord.Object(id=user_id), reason=AUDIT_REASON)
                else:
                    member = await get_or_fetch_member(guild, user_id)
                    if member is not None:
                        mark_initiated(self.bot, guild.id, user_id, "unmute")
                        await member.timeout(None, reason=AUDIT_REASON)
            except discord.NotFound:
                pass  # already lifted by hand

        if action == "warn":
            # One warning was appealed: the others stay.
            await self.db.revoke_sanction(appeal["sanction_id"], "discord_user", moderator.id)
        else:
            # Lifting a ban / timeout ends every one of them.
            await self.bot.cases.revoke_sanction(
                "guild", subject_id=user_id, action=action, scope_id=guild.id,
                by_type="discord_user", by_id=moderator.id)
        return None, {}

    async def _invite(self, guild) -> Optional[str]:
        return await create_guild_invite(
            guild, reason=AUDIT_REASON, max_age=INVITE_MAX_AGE, max_uses=1)

    async def _trace(self, appeal: Dict[str, Any], author_id: int, kind: str,
                     note: Optional[str] = None) -> None:
        """The case timeline keeps what happened."""
        try:
            await self.db.add_event(
                appeal["case_id"], "comment", author_type="discord_user",
                author_id=author_id, content=note,
                payload={"kind": kind, "appeal_id": str(appeal["id"])})
        except Exception as exc:
            logger.warning("Could not trace appeal %s on its case: %s", appeal["id"], exc)

    async def _thread(self, guild: discord.Guild, appeal: Dict[str, Any]):
        thread_id = appeal.get("thread_id")
        if not thread_id:
            return None
        thread = guild.get_thread(thread_id)
        if thread is None:
            thread = await self.bot.fetch_channel(thread_id)
        if getattr(thread, "archived", False):
            await thread.edit(archived=False)  # an archived post cannot be edited
        return thread

    async def _redraw(self, guild: discord.Guild, appeal: Dict[str, Any]) -> None:
        from utils.sanction_appeal_views import build_post

        try:
            thread = await self._thread(guild, appeal)
            if thread is None:
                return
            module = await self.module_for(guild.id)
            await thread.get_partial_message(appeal["message_id"]).edit(
                view=build_post(appeal, locale=await guild_locale(self.bot, guild),
                                mention_role_ids=module.ping_role_ids if module else ()),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.warning("Could not redraw appeal %s: %s", appeal["id"], exc)

    async def _send_dm(self, guild, appeal, view, *, key: str,
                       source: NotificationSource, locale: str) -> bool:
        """DM, plus an e-mail for a member the DM may not reach.

        ``True`` when the DM arrived; the e-mail is queued for the backend.
        """
        try:
            user = (self.bot.get_user(appeal["user_id"])
                    or await self.bot.fetch_user(appeal["user_id"]))
            body = [t(f"{_P}.dm.{key}_body", locale=locale)]
            variables = {"server": guild.name}
            if key == STATUS_REFUSED:
                label = t(f"{_P}.card.fields.decision_reason", locale=locale)
                if appeal.get("decision_reason"):
                    body.append(f"**{label}:** {{reason}}")
                    variables["reason"] = appeal["decision_reason"]
                again = appeal.get("next_appeal_at")
                if again:
                    label = t(f"{_P}.card.fields.next_appeal", locale=locale)
                    body.append(f"**{label}:** {_stamp(again)}")
            result = await self.bot.notifications.send_dm(
                user,
                content=NotificationContent(
                    title=t(f"{_P}.dm.{key}_title", locale=locale),
                    body="\n\n".join(body),
                    icon=BALANCE,
                    footer="{server}",
                    links=[{"label": t(f"{_P}.dm.open_page", locale=locale),
                            "url": appeal_url(guild.id, appeal["user_id"])}],
                    template_id=f"sanction_appeals.{key}",
                ),
                source=source,
                variables=variables,
                platforms=(Platform.DISCORD, Platform.EMAIL),
                view=view,
                locale=locale,
                attribution=False,  # the card ends with its own `sent_by` line
            )
        except discord.HTTPException as exc:
            logger.info("Appeal DM to %s not sent: %s", appeal["user_id"], exc)
            return False
        except Exception as exc:  # a notification never undoes a decision
            logger.warning("Appeal DM to %s failed: %s", appeal["user_id"], exc)
            return False
        return bool(result.delivered)

    async def _tell_member(self, guild, appeal, moderator_id: int,
                           invite_url: Optional[str]) -> bool:
        from utils.sanction_appeal_views import decision_dm

        locale = await guild_locale(self.bot, guild)
        # A written reason is the moderator's own words: attributed to the server.
        source = (NotificationSource.guild(guild.id, actor_id=moderator_id)
                  if appeal.get("decision_reason")
                  else NotificationSource.service_guild("appeals", guild.id))
        return await self._send_dm(
            guild, appeal,
            decision_dm(appeal, locale=locale, guild_name=guild.name, invite_url=invite_url),
            key=appeal["status"], source=source, locale=locale)

    async def _warn_undelivered(self, guild, appeal, invite_url: Optional[str]) -> None:
        """Tell the staff the member did not get the DM."""
        from utils.sanction_appeal_views import undelivered_card

        try:
            thread = await self._thread(guild, appeal)
            if thread is not None:
                await thread.send(
                    view=undelivered_card(invite_url,
                                          locale=await guild_locale(self.bot, guild)),
                    allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.warning("Could not report the undelivered DM of %s: %s", appeal["id"], exc)

    # -------------------------------------------------------------- reminders

    async def send_due_reminders(self) -> int:
        """"You may appeal again", once, when the waiting time is over."""
        if not self.db:
            return 0
        from utils.sanction_appeal_views import reminder_dm

        sent = 0
        for appeal in await self.db.list_due_appeal_reminders():
            try:
                guild = self.bot.get_guild(appeal["guild_id"])
                if guild is None:
                    continue  # Moddy left: asked again if it comes back
                module = await self.module_for(guild.id)
                case = await self.db.get_case_by_id(appeal["case_id"])
                if module and case and active_sanction(case, module.sanction_types):
                    locale = await guild_locale(self.bot, guild)
                    if await self._send_dm(
                            guild, appeal,
                            reminder_dm(appeal, locale=locale, guild_name=guild.name),
                            key="reminder",
                            source=NotificationSource.service_guild("appeals", guild.id),
                            locale=locale):
                        sent += 1
                await self.db.mark_appeal_reminder_sent(appeal["id"])
            except Exception as exc:  # one appeal never stops the others
                logger.warning("Appeal reminder %s failed: %s", appeal["id"], exc)
        return sent


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if isinstance(value, datetime) else None


def get_service(bot) -> SanctionAppealService:
    service = getattr(bot, "sanction_appeals", None)
    if service is None:
        service = bot.sanction_appeals = SanctionAppealService(bot)
    return service
