"""Recruitment — the announcement, the submission and the decision.

Every rule that needs Discord or the database lives here (the pure ones are in
``core/recruitment/rules.py``); ``utils/recruitment_views.py`` only draws, and
the two writes that matter (apply, decide) are reached through the actions of
``services/recruitment_actions.py``.

Members fill the form on ``dashboard.moddy.app/job/<server>/<position>/<member>`` and
recruiters may decide from the dashboard: the backend asks the bot
(:meth:`handle_web_task`), which re-checks everything. Roles are only known
here, so who may see or decide is never decided by the backend.

**Nothing is confirmed that Discord refused.** An acceptance that gives a role
gives it first; if Discord refuses, the application stays pending.

See docs/features/RECRUITMENT.md.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import discord

from config import DASHBOARD_URL
from core.recruitment import requirements as conditions
from core.recruitment import rules
from db.repositories.recruitment import (
    STATUS_ACCEPTED, STATUS_DRAFT, STATUS_EXPIRED, STATUS_PENDING, STATUS_REFUSED,
    STATUS_WITHDRAWN,
)
from notifications.models import NotificationContent, NotificationSource, Platform
from services import recruitment_requirements as facts_service
from utils.bot_permissions import can_act_in
from utils.emojis import get_user_verification_badge
from utils.guild_language import guild_locale
from utils.i18n import t
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.recruitment")

_P = "modules.recruitment"
MODULE_ID = "recruitment"
AUDIT_REASON = "[Moddy] application accepted"
#: Refusals of the hierarchy that only mean "this grade cannot be given".
GRADE_GONE = ("inactive", "grade_not_found", "unavailable")

#: ``(error code, application row, values of the message)``.
Outcome = Tuple[Optional[str], Optional[Dict[str, Any]], Dict[str, Any]]


def application_url(guild_id: int, slug: str, user_id: int) -> str:
    """The member's application page for one position."""
    return f"{DASHBOARD_URL.rstrip('/')}/job/{int(guild_id)}/{slug}/{int(user_id)}"


def dashboard_url(guild_id: int, application_id: Any) -> str:
    """One application on the dashboard."""
    return f"{DASHBOARD_URL.rstrip('/')}/recruitment/{int(guild_id)}/{application_id}"


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if isinstance(value, datetime) else None


def _manage_guild(member: Any) -> bool:
    perms = getattr(member, "guild_permissions", None)
    return bool(perms and (perms.administrator or perms.manage_guild))


def _role_ids(member: Any) -> List[int]:
    return [role.id for role in getattr(member, "roles", []) or []]


class RecruitmentService:
    def __init__(self, bot):
        self.bot = bot
        self._panel_locks: Dict[int, asyncio.Lock] = {}

    @property
    def db(self):
        return self.bot.db

    # ----------------------------------------------------------- configuration

    async def config(self, guild_id: int) -> Optional[Dict[str, Any]]:
        """The stored configuration, or ``None`` when the server has none."""
        manager = getattr(self.bot, "module_manager", None)
        if manager is None:
            return None
        stored = await manager.get_module_config(int(guild_id), MODULE_ID)
        return rules.normalize_config(stored) if stored else None

    async def is_active(self, guild_id: int) -> bool:
        """Configured and not paused."""
        manager = getattr(self.bot, "module_manager", None)
        if manager is None:
            return False
        module = await manager.get_module_instance(int(guild_id), MODULE_ID)
        return module is not None and module.enabled

    def staff_service(self):
        """The hierarchy's service (module ``staff``), ``None`` without it."""
        try:
            from services.staff_service import get_service as get_staff
        except ImportError:
            return None
        return get_staff(self.bot)

    async def _manages_grade(self, guild, member, grade_id: str) -> bool:
        staff = self.staff_service()
        if staff is None:
            return False
        try:
            return bool(await staff.can_manage_grade(guild, member, grade_id))
        except Exception as exc:
            logger.warning("Could not check grade %s of %s: %s", grade_id, guild.id, exc)
            return False

    async def reviewable(self, config: Dict[str, Any], guild, member) -> List[str]:
        """The positions this member handles: administrators, recruiter roles and
        those who manage the position's grade."""
        ids = rules.reviewable_positions(config, manage_guild=_manage_guild(member),
                                         role_ids=_role_ids(member))
        for position in config["positions"]:
            if (position["id"] not in ids and position["grade_id"]
                    and await self._manages_grade(guild, member, position["grade_id"])):
                ids.append(position["id"])
        return ids

    async def requirement_report(
            self, guild, member, position: Dict[str, Any],
            confirmed: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Where ``member`` stands on each condition of ``position``."""
        wanted = position.get("requirements") or []
        if not wanted:
            return []
        facts = await facts_service.collect(
            self.bot, guild, member, [r["type"] for r in wanted], position_id=position["id"])
        return conditions.report(wanted, facts, confirmed)

    async def _described(self, guild, entries: List[Dict[str, Any]],
                         locale: str) -> List[Dict[str, Any]]:
        """Add the names a reader needs: roles, currency. Ids become strings."""
        currency = None
        if any(e["type"] == "balance" for e in entries):
            currency = await facts_service.currency_info(self.bot, guild.id, locale)
        out = []
        for entry in entries:
            entry = dict(entry)
            if entry["type"] == "custom":
                entry["label"] = entry.get("text", "")
            if "role_ids" in entry:
                roles = [guild.get_role(rid) for rid in entry["role_ids"]]
                entry["role_names"] = [r.name for r in roles if r is not None]
                entry["role_ids"] = [str(rid) for rid in entry["role_ids"]]
            if entry["type"] == "balance" and currency:
                entry["currency"] = currency
            if entry["current"] is None:
                del entry["current"]
            out.append(entry)
        return out

    # ------------------------------------------------------------ announcement

    async def publish_announcement(self, guild_id: int) -> str:
        """Post or redraw the announcement. ``posted`` / ``updated`` /
        ``none`` (nothing to announce) / ``failed``. Never raises."""
        lock = self._panel_locks.setdefault(int(guild_id), asyncio.Lock())
        try:
            async with lock:
                return await self._publish(int(guild_id))
        except Exception as exc:  # the announcement never costs the save
            logger.warning("Recruitment announcement of %s failed: %s", guild_id, exc,
                           exc_info=True)
            return "failed"

    async def _publish(self, guild_id: int) -> str:
        from utils.recruitment_views import build_announcement

        guild = self.bot.get_guild(guild_id)
        if guild is None or not self.db:
            return "failed"
        config = await self.config(guild_id)
        panel = await self.db.get_recruitment_panel(guild_id)
        if config is None or not config["channel_id"]:
            if panel:
                await self._delete_message(guild, panel)
            return "none"

        active = await self.is_active(guild_id)
        view = build_announcement(config, locale=await guild_locale(self.bot, guild),
                                  active=active)
        silent = discord.AllowedMentions.none()
        if panel and panel["channel_id"] == config["channel_id"]:
            channel = guild.get_channel(panel["channel_id"])
            if channel is not None:
                try:
                    await channel.get_partial_message(panel["message_id"]).edit(
                        view=view, allowed_mentions=silent)
                    return "updated"
                except discord.NotFound:
                    pass  # deleted by hand: posted again below
                except discord.HTTPException as exc:
                    logger.info("Could not edit the announcement of %s: %s", guild_id, exc)
                    return "failed"
        # Nothing is posted until a position is open.
        if not active or not any(p["listed"] and rules.takes_applications(p)
                                 for p in config["positions"]):
            if panel and panel["channel_id"] != config["channel_id"]:
                await self._delete_message(guild, panel)
            return "none"
        channel = guild.get_channel(config["channel_id"])
        if channel is None or not can_act_in(channel, guild.me,
                                             ["view_channel", "send_messages"]):
            return "failed"
        try:
            message = await channel.send(view=view, allowed_mentions=silent)
        except discord.HTTPException as exc:
            logger.info("Could not post the announcement of %s: %s", guild_id, exc)
            return "failed"
        if panel:
            await self._delete_message(guild, panel)
        await self.db.set_recruitment_panel(guild_id, channel.id, message.id)
        return "posted"

    async def remove_announcement(self, guild_id: int) -> None:
        try:
            guild = self.bot.get_guild(int(guild_id))
            panel = await self.db.get_recruitment_panel(int(guild_id)) if self.db else None
            if panel:
                if guild is not None:
                    await self._delete_message(guild, panel)
                await self.db.delete_recruitment_panel(int(guild_id))
        except Exception as exc:
            logger.warning("Could not remove the announcement of %s: %s", guild_id, exc)

    async def _delete_message(self, guild, panel: Dict[str, Any]) -> None:
        channel = guild.get_channel(panel["channel_id"])
        if channel is None:
            return
        try:
            await channel.get_partial_message(panel["message_id"]).delete()
        except discord.HTTPException as exc:
            logger.debug("Could not delete an old announcement: %s", exc)

    # ------------------------------------------------------------------ member

    async def prepare_application(
            self, guild, user, position_id: str,
    ) -> Tuple[Optional[str], Optional[Dict[str, Any]], str]:
        """``(error code, position, link)`` for a click on the announcement."""
        if guild is None or not self.db:
            return "unavailable", None, ""
        config = await self.config(guild.id)
        if config is None or not await self.is_active(guild.id):
            return "inactive", None, ""
        position = rules.position_by_id(config, position_id)
        if position is None or not rules.takes_applications(position):
            return "closed", None, ""
        latest = await self.db.get_latest_recruitment_application(
            guild.id, user.id, position_id)
        if latest and latest["status"] == STATUS_PENDING:
            return "already_pending", None, ""
        return None, position, application_url(guild.id, position["slug"], user.id)

    async def handle_web_task(self, task_type: str, guild_id: int,
                              payload: Dict[str, Any]) -> Dict[str, Any]:
        """A request of the application page or of the dashboard, relayed by
        the backend, which only sends the ``user_id`` of the signed-in account
        in an HMAC-signed task."""
        user_id = int(payload["user_id"])
        if task_type == "recruitment_state":
            return await self.page_state(guild_id, user_id, str(payload.get("slug") or ""))
        if task_type == "recruitment_access":
            return await self.access(guild_id, user_id)
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return {"ok": False, "error": "inactive"}
        member = await get_or_fetch_member(guild, user_id)
        if member is None:
            return {"ok": False, "error": "not_member"}
        if task_type == "recruitment_submit":
            return await self._run_web("recruitment.apply", guild, member, {
                "slug": str(payload.get("slug") or ""),
                "version": str(payload.get("version") or ""),
                "answers": payload.get("answers"),
                "confirmed": payload.get("confirmed") or []})
        if task_type == "recruitment_withdraw":
            return await self._run_web("recruitment.withdraw", guild, member, {
                "slug": str(payload.get("slug") or "")})
        if task_type == "recruitment_decide":
            return await self._run_web("recruitment.decide", guild, member, {
                "application_id": str(payload.get("application_id") or ""),
                "accept": payload.get("accept") is True,
                "reason": str(payload.get("reason") or "").strip() or None})
        return {"ok": False, "error": "unknown_task"}

    async def _run_web(self, action_id: str, guild, member,
                       params: Dict[str, Any]) -> Dict[str, Any]:
        from actions import runner
        from actions.spec import ActionContext, Actor

        ctx = ActionContext(bot=self.bot, guild=guild, channel=None,
                            actor=Actor(surface="dashboard", member=member, user_id=member.id))
        ctx.extras["service"] = self
        result = await runner.run(action_id, ctx, params)
        if result.status == "ok":
            return {"ok": True}
        if result.status == "failed":
            return {"ok": False, "error": ("post_failed" if action_id == "recruitment.apply"
                                           else "role_refused")}
        return {"ok": False, "error": (result.reason or "internal").rsplit(".", 1)[-1]}

    async def access(self, guild_id: int, user_id: int) -> Dict[str, Any]:
        """What this account may do with the server's recruitment."""
        nothing = {"ok": True, "admin": False, "manage_guild": False,
                   "positions": [], "guild": None}
        guild = self.bot.get_guild(guild_id)
        if guild is None or not self.db:
            return nothing
        config = await self.config(guild_id)
        member = await get_or_fetch_member(guild, user_id)
        if config is None or member is None:
            return nothing
        manage = _manage_guild(member)
        admin = rules.is_admin(config, manage_guild=manage, role_ids=_role_ids(member))
        positions = await self.reviewable(config, guild, member)
        if not admin and not positions:
            return nothing
        icon = getattr(guild, "icon", None)
        return {"ok": True, "admin": admin, "manage_guild": manage, "positions": positions,
                "guild": {"id": str(guild.id), "name": guild.name,
                          "icon_url": str(icon.replace(size=128)) if icon else None}}

    async def page_state(self, guild_id: int, user_id: int, slug: str) -> Dict[str, Any]:
        """What the application page of ``user_id`` shows for this position."""
        if not self.db:
            return {"ok": False, "error": "unavailable"}
        nothing = {"ok": True, "state": "not_found", "guild": None,
                   "position": None, "form": None}
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return nothing
        config = await self.config(guild_id)
        position = rules.position_by_slug(config, slug) if config else None
        if position is None:
            return nothing
        # Positions and forms are for members: the link holds no secret.
        member = await get_or_fetch_member(guild, user_id)
        if member is None:
            return {**nothing, "state": "not_member"}

        latest = await self.db.get_latest_recruitment_application(
            guild_id, user_id, position["id"])
        status = latest["status"] if latest else None
        opened = await self.is_active(guild_id) and rules.takes_applications(position)
        if status == STATUS_PENDING:
            state = "pending"
        elif opened:
            state = "open"
        elif status in (STATUS_ACCEPTED, STATUS_REFUSED):
            state = status
        else:
            state = "closed"

        icon = getattr(guild, "icon", None)
        data = {
            "ok": True, "state": state,
            "guild": {"id": str(guild.id), "name": guild.name,
                      "icon_url": str(icon.replace(size=128)) if icon else None},
            "position": {key: position[key]
                         for key in ("name", "slug", "description", "places", "closes_at")},
            "requirements": [],
            "can_apply": True,
            "form": None,
            "last": None,
        }
        report = await self.requirement_report(guild, member, position)
        data["requirements"] = await self._described(
            guild, report, await guild_locale(self.bot, guild))
        data["can_apply"] = not any(
            e["strict"] and e["status"] == "unmet" for e in report)
        if status in (STATUS_ACCEPTED, STATUS_REFUSED, STATUS_EXPIRED, STATUS_WITHDRAWN):
            data["last"] = {"status": status,
                            "decided_at": _iso(latest.get("decided_at")),
                            "decision_reason": latest.get("decision_reason")}
        if state == "open":
            sections = rules.form_sections(position)
            data["form"] = {"version": rules.form_version(sections, position["requirements"]),
                            "max_short": rules.MAX_SHORT_ANSWER,
                            "max_long": rules.MAX_LONG_ANSWER,
                            "sections": sections}
        return data

    async def _member_snapshot(self, member) -> Dict[str, Any]:
        attributes: Dict[str, Any] = {}
        verification = None
        try:
            record = await self.db.get_user(member.id)
            attributes = (record or {}).get("attributes", {}) or {}
            verification = ((record or {}).get("data", {}) or {}).get("verification")
        except Exception as exc:
            logger.debug("Could not load attributes of %s: %s", member.id, exc)
        flags = getattr(getattr(member, "public_flags", None), "value", 0)
        badge, _orgs, _tier = get_user_verification_badge(
            {"public_flags": flags}, attributes, verification)
        avatar = getattr(member, "display_avatar", None)
        return {"name": getattr(member, "global_name", None) or member.name,
                "badge": badge or "",
                "avatar_url": str(avatar.replace(size=128)) if avatar else None}

    async def submit(self, guild: discord.Guild, member, *, slug: str, version: str,
                     answers: Any, confirmed: Optional[List[str]] = None) -> Outcome:
        """Check the application and post it in the position's forum."""
        from utils.recruitment_views import answer_views, build_post

        if not self.db:
            return "unavailable", None, {}
        config = await self.config(guild.id)
        if config is None or not await self.is_active(guild.id):
            return "inactive", None, {}
        position = rules.position_by_slug(config, slug)
        if position is None or not rules.takes_applications(position):
            return "closed", None, {}
        latest = await self.db.get_latest_recruitment_application(
            guild.id, member.id, position["id"])
        if latest and latest["status"] == STATUS_PENDING:
            return "already_pending", None, {}
        sections = rules.form_sections(position)
        if version != rules.form_version(sections, position["requirements"]):
            return "form_changed", None, {}
        cleaned = rules.clean_answers(sections, answers)
        if cleaned is None:
            return "invalid_answers", None, {}
        # Checked again now: what was true when the page opened may not be.
        report = await self.requirement_report(guild, member, position, confirmed or [])
        problem = conditions.blocking(report)
        if problem:
            return problem, None, {}
        forum = guild.get_channel(position["forum_channel_id"])
        if not isinstance(forum, discord.ForumChannel):
            return "forum_unavailable", None, {}

        if latest and latest["status"] == STATUS_DRAFT:
            await self.db.delete_recruitment_draft(latest["id"])
        locale = await guild_locale(self.bot, guild)
        form = {
            "position": {"id": position["id"], "slug": position["slug"],
                         "name": position["name"]},
            "requirements": await self._described(guild, report, locale),
            "sections": [{**section, "answers": given}
                         for section, given in zip(sections, cleaned)],
            "member": await self._member_snapshot(member),
        }
        draft = await self.db.create_recruitment_application(
            guild_id=guild.id, user_id=member.id, position_id=position["id"], form=form)
        claimed = draft and await self.db.set_recruitment_status(
            draft["id"], expected=STATUS_DRAFT, status=STATUS_PENDING)
        if not claimed:  # the page was sent twice
            return "already_pending", None, {}
        application_id = str(claimed["id"])

        options: Dict[str, Any] = {}
        if forum.flags.require_tag and forum.available_tags:
            options["applied_tags"] = [forum.available_tags[0]]
        try:
            created = await forum.create_thread(
                name=t(f"{_P}.card.thread_name", locale=locale,
                       name=form["member"]["name"], position=position["name"])[:100],
                view=build_post(claimed, locale=locale,
                                dashboard_url=dashboard_url(guild.id, application_id),
                                mention_role_ids=position["ping_role_ids"]),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=False,
                    roles=[discord.Object(id=r) for r in position["ping_role_ids"]]),
                **options)
        except discord.HTTPException:
            # Nothing was posted: forget it, the page keeps the answers.
            await self.db.set_recruitment_status(
                application_id, expected=STATUS_PENDING, status=STATUS_DRAFT)
            await self.db.delete_recruitment_draft(application_id)
            raise

        await self.db.set_recruitment_post(
            application_id, thread_id=created.thread.id, message_id=created.message.id)
        for view in answer_views(claimed, locale=locale):
            try:
                await created.thread.send(view=view,
                                          allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as exc:
                logger.warning("Could not post the answers of application %s: %s",
                               application_id, exc)
        return None, claimed, {}

    # ------------------------------------------------------------------- staff

    async def decision_problem(self, guild, member, application_id: str) -> Optional[str]:
        """Why this member may not decide this application, or ``None``."""
        if guild is None or not self.db:
            return "unavailable"
        config = await self.config(guild.id)
        if config is None:
            return "inactive"
        application = await self.db.get_recruitment_application(application_id)
        if application is None or application["guild_id"] != guild.id:
            return "application_not_found"
        if application["user_id"] == member.id:
            return "self"
        if not rules.can_review(config, application["position_id"],
                                manage_guild=_manage_guild(member),
                                role_ids=_role_ids(member)):
            position = rules.position_by_id(config, application["position_id"])
            grade = position and position["grade_id"]
            if not grade or not await self._manages_grade(guild, member, grade):
                return "not_reviewer"
        return None if application["status"] == STATUS_PENDING else "already_decided"

    async def run_decide(self, interaction: discord.Interaction, application_id: str, *,
                         accept: bool, reason: Optional[str] = None):
        from actions.adapters.slash import run_interaction

        return await run_interaction(
            interaction, "recruitment.decide", extras={"service": self},
            application_id=application_id, accept=accept, reason=reason)

    async def decide(self, guild: discord.Guild, application_id: str, moderator, *,
                     accept: bool, reason: Optional[str] = None) -> Outcome:
        code = await self.decision_problem(guild, moderator, application_id)
        if code:
            return code, None, {}
        application = await self.db.set_recruitment_status(
            application_id, expected=STATUS_PENDING,
            status=STATUS_ACCEPTED if accept else STATUS_REFUSED,
            decided_by=moderator.id, decision_reason=reason)
        if application is None:  # someone else was faster
            return "already_decided", None, {}

        if accept:
            async def give_back():
                await self.db.set_recruitment_status(
                    application_id, expected=STATUS_ACCEPTED, status=STATUS_PENDING)

            try:
                code = await self._give_post(guild, application, moderator.id, reason)
            except discord.HTTPException:
                await give_back()  # no role given: still to be decided
                raise
            if code:
                await give_back()
                return code, None, {}

        await self._redraw(guild, application)
        delivered = await self._tell_candidate(guild, application, moderator.id)
        if not delivered:
            await self._warn_undelivered(guild, application)
        if accept:
            await self._close_when_full(guild, application["position_id"])
        return None, application, {"delivered": delivered}

    async def withdraw(self, guild: discord.Guild, member, *, slug: str) -> Outcome:
        """The candidate takes their pending application back."""
        if not self.db:
            return "unavailable", None, {}
        found = await self.db.get_pending_recruitment_application(guild.id, member.id, slug)
        application = found and await self.db.set_recruitment_status(
            found["id"], expected=STATUS_PENDING, status=STATUS_WITHDRAWN)
        if not application:
            return "not_pending", None, {}
        await self._redraw(guild, application)
        return None, application, {}

    async def _give_post(self, guild, application: Dict[str, Any], actor_id: int,
                         reason: Optional[str]) -> Optional[str]:
        """What an accepted candidate receives: the position's grade when it has
        one, else its role."""
        config = await self.config(guild.id) or {}
        position = rules.position_by_id(config, application["position_id"])
        if not position:
            return None
        if position["grade_id"]:
            staff = self.staff_service()
            if staff is None or not await staff.grade(guild.id, position["grade_id"]):
                return "grade_unavailable"
            member = await get_or_fetch_member(guild, application["user_id"])
            if member is None:
                return "member_left"
            code = await staff.hire(guild, member, position["grade_id"],
                                    actor_id=actor_id, reason=reason)
            if code == "already_has_post":
                return None
            return "grade_unavailable" if code in GRADE_GONE else code
        return await self._give_role(guild, application, position)

    async def _give_role(self, guild, application: Dict[str, Any],
                         position: Dict[str, Any]) -> Optional[str]:
        role_id = position["accepted_role_id"]
        if not role_id:
            return None
        role = guild.get_role(role_id)
        me = guild.me
        if (role is None or me is None or role.managed or role.is_default()
                or not me.guild_permissions.manage_roles or role >= me.top_role):
            return "role_unavailable"
        member = await get_or_fetch_member(guild, application["user_id"])
        if member is None:
            return "member_left"
        await member.add_roles(role, reason=AUDIT_REASON)
        return None

    async def _thread(self, guild: discord.Guild, application: Dict[str, Any]):
        thread_id = application.get("thread_id")
        if not thread_id:
            return None
        thread = guild.get_thread(thread_id)
        if thread is None:
            thread = await self.bot.fetch_channel(thread_id)
        if getattr(thread, "archived", False):
            await thread.edit(archived=False)  # an archived post cannot be edited
        return thread

    async def _redraw(self, guild: discord.Guild, application: Dict[str, Any]) -> None:
        from utils.recruitment_views import build_post

        try:
            thread = await self._thread(guild, application)
            if thread is None:
                return
            config = await self.config(guild.id) or {}
            position = rules.position_by_id(config, application["position_id"])
            await thread.get_partial_message(application["message_id"]).edit(
                view=build_post(
                    application, locale=await guild_locale(self.bot, guild),
                    dashboard_url=dashboard_url(guild.id, application["id"]),
                    mention_role_ids=position["ping_role_ids"] if position else ()),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.warning("Could not redraw application %s: %s", application["id"], exc)

    async def _tell_candidate(self, guild, application: Dict[str, Any],
                              moderator_id: Optional[int]) -> bool:
        """The DM of a decision or of an expiry. ``True`` when it arrived."""
        from utils.recruitment_views import decision_dm, position_of

        status = application["status"]
        try:
            user = (self.bot.get_user(application["user_id"])
                    or await self.bot.fetch_user(application["user_id"]))
            locale = await guild_locale(self.bot, guild)
            body = [t(f"{_P}.dm.{status}_body", locale=locale,
                      server="{server}", position="{position}")]
            variables = {"server": guild.name,
                         "position": position_of(application).get("name") or "—"}
            reason = application.get("decision_reason")
            if reason:
                label = t(f"{_P}.card.fields.decision_reason", locale=locale)
                body.append(f"**{label}:** {{reason}}")
                variables["reason"] = reason
            # A written reason is the recruiter's own words: attributed to the server.
            page = application_url(guild.id, position_of(application).get("slug", ""),
                                   application["user_id"])
            source = (NotificationSource.guild(guild.id, actor_id=moderator_id) if reason
                      else NotificationSource.service_guild("recruitment", guild.id))
            result = await self.bot.notifications.send_dm(
                user,
                content=NotificationContent(
                    title=t(f"{_P}.dm.{status}_title", locale=locale),
                    body="\n\n".join(body),
                    footer="{server}",
                    links=[{"label": t(f"{_P}.dm.open_page", locale=locale), "url": page}],
                    template_id=f"recruitment.{status}",
                ),
                source=source,
                variables=variables,
                platforms=(Platform.DISCORD, Platform.EMAIL),
                view=decision_dm(application, locale=locale, guild_name=guild.name, url=page),
                locale=locale,
                attribution=False,  # the card ends with its own `sent_by` line
            )
        except Exception as exc:  # a notification never undoes a decision
            logger.info("Application DM to %s not sent: %s", application["user_id"], exc)
            return False
        return bool(result.delivered)

    async def _warn_undelivered(self, guild, application: Dict[str, Any]) -> None:
        from utils.recruitment_views import undelivered_card

        try:
            thread = await self._thread(guild, application)
            if thread is not None:
                await thread.send(
                    view=undelivered_card(locale=await guild_locale(self.bot, guild)),
                    allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.warning("Could not report the undelivered DM of %s: %s",
                           application["id"], exc)

    # ------------------------------------------------------- automatic closing

    async def close_positions(self, guild_id: int, position_ids: List[str]) -> None:
        """Close these positions and redraw the announcement."""
        manager = self.bot.module_manager
        stored = await manager.get_module_config(guild_id, MODULE_ID)
        if not stored:
            return
        config = rules.normalize_config(stored)
        changed = False
        for position in config["positions"]:
            if position["id"] in position_ids and position["open"]:
                position["open"] = False
                changed = True
        if not changed:
            return
        ok, error = await manager.save_module_config(guild_id, MODULE_ID, config)
        if not ok:
            logger.warning("Could not close positions of %s: %s", guild_id, error)
            return
        await self.publish_announcement(guild_id)

    async def _close_when_full(self, guild, position_id: str) -> None:
        try:
            config = await self.config(guild.id) or {}
            position = rules.position_by_id(config, position_id)
            if not position or not (position["auto_close"] and position["places"]
                                    and position["open"]):
                return
            accepted = await self.db.count_recruitment_accepted(
                guild.id, position_id, rules.parse_date(position["opened_at"]))
            if accepted >= position["places"]:
                await self.close_positions(guild.id, [position_id])
        except Exception as exc:  # never undoes the decision
            logger.warning("Auto-close of %s failed: %s", position_id, exc, exc_info=True)

    async def close_due(self) -> None:
        """Close the open positions whose closing date has passed."""
        manager = getattr(self.bot, "module_manager", None)
        if manager is None:
            return
        for guild_id, modules in list(manager.active_modules.items()):
            try:
                module = modules.get(MODULE_ID)
                if module is None or not module.enabled:
                    continue
                due = [p["id"] for p in module.settings.get("positions") or []
                       if p["open"] and rules.expired(p)]
                if due:
                    await self.close_positions(guild_id, due)
            except Exception as exc:
                logger.warning("Closing positions of %s failed: %s", guild_id, exc)

    async def expire_pending(self) -> int:
        """Close the applications nobody decided, and tell their candidates."""
        if not self.db:
            return 0
        closed = 0
        for guild_id in await self.db.list_recruitment_guilds_with_pending():
            try:
                config = await self.config(guild_id)
                days = config["pending_days"] if config else rules.DEFAULT_PENDING_DAYS
                guild = self.bot.get_guild(guild_id)
                if not days or guild is None:
                    continue
                for found in await self.db.list_stale_recruitment_applications(guild_id, days):
                    application = await self.db.set_recruitment_status(
                        found["id"], expected=STATUS_PENDING, status=STATUS_EXPIRED)
                    if application:
                        closed += 1
                        await self._redraw(guild, application)
                        await self._tell_candidate(guild, application, None)
            except Exception as exc:  # one server never stops the others
                logger.warning("Expiry of %s failed: %s", guild_id, exc, exc_info=True)
        return closed

    # --------------------------------------------------------------- retention

    async def purge(self) -> int:
        """Delete the decided applications older than each server's retention."""
        if not self.db:
            return 0
        removed = 0
        for guild_id in await self.db.list_recruitment_guilds_with_decided():
            try:
                config = await self.config(guild_id)
                days = (config["retention_days"] if config
                        else rules.DEFAULT_RETENTION_DAYS)
                removed += await self.db.purge_recruitment_applications(guild_id, days)
            except Exception as exc:  # one server never stops the others
                logger.warning("Recruitment purge of %s failed: %s", guild_id, exc)
        await self.db.purge_recruitment_drafts()
        return removed


def get_service(bot) -> RecruitmentService:
    service = getattr(bot, "recruitment", None)
    if not isinstance(service, RecruitmentService):
        service = bot.recruitment = RecruitmentService(bot)
    return service
