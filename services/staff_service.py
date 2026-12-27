"""Staff team — ranks and absences (the ``staff`` module).

Who holds a post is read from Discord roles; :mod:`core.staff.rules` decides
what an action changes and this service applies it: rights, roles (the new one
given before the old one is removed), history, announcement, log and DM.

The recruitment module uses :meth:`StaffService.grade`,
:meth:`StaffService.can_manage_grade` and :meth:`StaffService.hire`.

See docs/features/STAFF_TEAM.md.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import discord

from config import COLORS
from core.staff import rules
from modules.module_manager import STATE_PAUSED, normalize_state
from notifications.models import NotificationContent, NotificationSource
from utils.emojis import EVENT_BUSY
from utils.guild_language import guild_locale
from utils.i18n import t
from utils.members import fetch_all_members, get_or_fetch_member

logger = logging.getLogger("moddy.staff_team")

MODULE_ID = "staff"
_P = "modules.staff"
AUDIT_REASON = "[Moddy] staff team"
#: Ranks announced in public. A demotion or a removal only goes to the log.
ANNOUNCED = ("hired", "post_added", "promoted")

Outcome = Tuple[Optional[str], Optional[Dict[str, Any]]]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _role_ids(member) -> List[int]:
    return [r.id for r in getattr(member, "roles", [])]


def role_above_actor(guild, actor, role_ids) -> bool:
    """``True`` when ``actor`` may not hand out one of these roles: only the
    owner, or Manage Roles with a top role strictly above it (the same rule as
    the backend's ``staff_role_above_you``)."""
    if not role_ids or actor.id == guild.owner_id:
        return False
    perms = actor.guild_permissions
    if not (perms.manage_roles or perms.administrator):
        return True
    roles = [guild.get_role(r) for r in role_ids]
    return any(r is not None and not actor.top_role > r for r in roles)


def absence_json(row: Dict[str, Any]) -> Dict[str, Any]:
    """A ``staff_absences`` row as the backend serves it (ids as strings)."""
    result = {}
    for key, value in row.items():
        if isinstance(value, datetime):
            value = value.isoformat()
        elif key in ("id", "guild_id", "user_id", "decided_by", "channel_id", "message_id"):
            value = str(value) if value is not None else None
        result[key] = value
    return result


def _avatar(guild, row) -> Optional[str]:
    """The absent person's picture; none when they left or are not in cache."""
    member = guild.get_member(row["user_id"])
    return member.display_avatar.url if member else None


class StaffService:
    def __init__(self, bot):
        self.bot = bot
        self._locks: Dict[Tuple[int, int], asyncio.Lock] = {}
        #: Last known common roles of each ladder, to notice a new one.
        self._common: Dict[int, Dict[str, set]] = {}

    @property
    def db(self):
        return self.bot.db

    def _lock(self, guild_id: int, user_id: int) -> asyncio.Lock:
        return self._locks.setdefault((guild_id, user_id), asyncio.Lock())

    # ------------------------------------------------------------ reading

    async def config(self, guild_id: int) -> Tuple[Dict[str, Any], bool]:
        """``(normalized config, paused)``."""
        stored = await self.bot.module_manager.get_module_config(
            guild_id, MODULE_ID, raise_errors=True) or {}
        return (rules.normalize_config(stored),
                normalize_state(stored.get("state")) == STATE_PAUSED)

    async def grade(self, guild_id: int, grade_id: str) -> Optional[Dict[str, Any]]:
        config, _ = await self.config(guild_id)
        found = rules.find_grade(config, grade_id)
        if found is None:
            return None
        ladder, grade, _ = found
        return {"grade": grade, "ladder": ladder,
                "pole": rules.pole_by_id(config, ladder["pole_id"]), "role_id": grade["role_id"]}

    # ------------------------------------------------------------- rights

    def is_full_manager(self, guild, member, role_ids: Sequence[int] = ()) -> bool:
        """Owner, Administrator, or Manage Server + Manage Roles above the roles at stake."""
        if member.id == guild.owner_id:
            return True
        perms = member.guild_permissions
        if perms.administrator:
            return True
        if not (perms.manage_guild and perms.manage_roles):
            return False
        roles = [guild.get_role(r) for r in role_ids]
        return all(r is None or member.top_role > r for r in roles)

    def can_manage_ladder(self, guild, member, config, ladder, role_ids: Sequence[int] = ()) -> bool:
        return (self.is_full_manager(guild, member, role_ids)
                or rules.manages_ladder(config, _role_ids(member), ladder))

    async def can_manage_grade(self, guild, member, grade_id: str) -> bool:
        config, _ = await self.config(guild.id)
        found = rules.find_grade(config, grade_id)
        if found is None:
            return False
        return self.can_manage_ladder(guild, member, config, found[0], [found[1]["role_id"]])

    def manageable_grade_ids(self, guild, member, config) -> List[str]:
        mine = set(rules.manageable_grade_ids(config, _role_ids(member)))
        return [g["id"] for l in config["ladders"] for g in l["grades"]
                if g["id"] in mine or self.is_full_manager(guild, member, [g["role_id"]])]

    def manages_person(self, guild, actor, config, target_role_ids) -> bool:
        """For absences: Manage Server, or managing one of the person's posts."""
        if actor.id == guild.owner_id or actor.guild_permissions.manage_guild:
            return True
        return any(rules.manages_ladder(config, _role_ids(actor), p.ladder)
                   for p in rules.posts_of(config, target_role_ids))

    # ------------------------------------------------------------- ranks

    def check_change(self, guild, config, actor, target, kind: str, *,
                     ladder_id: Optional[str], grade_id: Optional[str]) -> rules.Plan:
        """The plan of an action, with every right checked. ``actor`` None = no
        right to check (recruitment checks its own)."""
        if target is None:
            return rules.Plan(code="not_member")
        if actor is not None and target.id == actor.id:
            return rules.Plan(code="self")
        if target.id == guild.owner_id:
            return rules.Plan(code="target_owner")
        if target.bot:
            return rules.Plan(code="target_bot")
        plan = rules.plan(config, _role_ids(target), kind, ladder_id=ladder_id, grade_id=grade_id)
        if plan.code:
            return plan
        stake = [*plan.add, *plan.remove]
        if actor is not None and not all(
                self.can_manage_ladder(guild, actor, config, ladder, stake)
                for ladder in plan.ladders):
            return rules.Plan(code="not_manager")
        me = guild.me
        if me is None or not me.guild_permissions.manage_roles:
            return rules.Plan(code="missing_manage_roles")
        for role_id in stake:
            role = guild.get_role(role_id)
            if role is None:
                if role_id in plan.add and role_id not in plan.common:
                    return rules.Plan(code="role_missing")
                continue
            if not role.is_assignable():
                return rules.Plan(code="role_too_high")
        return plan

    async def change(self, guild, actor, user_id: int, kind: str, *,
                     ladder_id: Optional[str] = None, grade_id: Optional[str] = None,
                     reason: Optional[str] = None, source: str = "command") -> Outcome:
        """Apply one rank action. ``(code, None)`` or ``(None, event row)``."""
        config, paused = await self.config(guild.id)
        if paused or not config["ladders"] or (
                source != "recruitment" and not config["ranks"]["enabled"]):
            return "inactive", None
        reason = (reason or "").strip()[:rules.MAX_REASON] or None
        checker = None if source == "recruitment" else actor
        async with self._lock(guild.id, user_id):
            try:  # fresh roles: the cache lags behind our own last change
                target = await guild.fetch_member(user_id)
            except discord.NotFound:
                return "not_member", None
            except discord.HTTPException:
                return "unavailable", None
            plan = self.check_change(guild, config, checker, target, kind,
                                     ladder_id=ladder_id, grade_id=grade_id)
            if plan.code:
                return plan.code, None
            if config["ranks"]["reason_required"] and not reason and source != "recruitment":
                return "reason_required", None
            code = await self._apply_roles(guild, target, plan)
            if code:
                return code, None

        def name(grade):
            role = guild.get_role(grade["role_id"]) if grade else None
            return role.name if role else None

        pole = rules.pole_by_id(config, plan.ladder["pole_id"]) if plan.ladder else None
        data = {}
        if plan.kind == "dismissed":
            data["roles"] = [getattr(guild.get_role(r), "name", str(r)) for r in plan.remove]
        event = await self.db.add_staff_event(
            guild_id=guild.id, user_id=user_id, actor_id=actor.id if actor else None,
            kind=plan.kind, ladder_id=plan.ladder["id"] if plan.ladder else None,
            pole_name=pole["name"] if pole else None,
            from_grade_id=plan.from_grade["id"] if plan.from_grade else None,
            to_grade_id=plan.to_grade["id"] if plan.to_grade else None,
            from_name=name(plan.from_grade), to_name=name(plan.to_grade),
            reason=reason, source=source, data=data)
        await self._publish(guild, config, target, event)
        return None, event

    async def _apply_roles(self, guild, target, plan: rules.Plan) -> Optional[str]:
        """New roles first, then the old ones. A refused removal is rolled back."""
        add = [r for r in (guild.get_role(r) for r in plan.add) if r is not None]
        remove = [r for r in (guild.get_role(r) for r in plan.remove) if r is not None]
        try:
            if add:
                await target.add_roles(*add, reason=AUDIT_REASON)
        except discord.HTTPException:
            return "role_refused"
        try:
            if remove:
                await target.remove_roles(*remove, reason=AUDIT_REASON)
        except discord.HTTPException:
            try:
                if add:
                    await target.remove_roles(*add, reason=AUDIT_REASON)
            except discord.HTTPException:
                logger.warning("Could not roll back roles of %s in %s", target.id, guild.id)
            return "role_refused"
        return None

    async def _publish(self, guild, config, target, event: Dict[str, Any]) -> None:
        """Announcement, log and DM. Best effort: the roles already changed."""
        from utils.staff_views import announcement_card, log_card

        # The cards show the ranks as roles; the row only keeps their names.
        event = dict(event)
        for side in ("from", "to"):
            found = rules.find_grade(config, event.get(f"{side}_grade_id"))
            if found and guild.get_role(found[1]["role_id"]):
                event[f"{side}_role_id"] = found[1]["role_id"]
        ranks = config["ranks"]
        locale = await guild_locale(self.bot, guild)
        sends = []
        if ranks["announce_channel_id"] and event["kind"] in ANNOUNCED:
            sends.append((ranks["announce_channel_id"], announcement_card(
                event, locale, avatar_url=target.display_avatar.url),
                          discord.AllowedMentions(users=[target], roles=False, everyone=False)))
        if ranks["log_channel_id"]:
            sends.append((ranks["log_channel_id"], log_card(
                event, locale, avatar_url=target.display_avatar.url),
                          discord.AllowedMentions.none()))
        for channel_id, view, mentions in sends:
            channel = guild.get_channel(channel_id)
            if channel is None:
                continue
            try:
                await channel.send(view=view, allowed_mentions=mentions)
            except discord.HTTPException as exc:
                logger.info("Staff message not sent in %s: %s", channel_id, exc)
        if ranks["notify_member"] and event["source"] != "recruitment":
            await self._dm_rank(guild, target, event, locale)

    async def _dm(self, guild, user, *, title: str, lines: List[Tuple[str, str]], icon: str,
                  colour: int, variables: Dict[str, Any], actor_id: Optional[int],
                  template: str, locale: str) -> None:
        """One labelled line per fact. The server is named once, by the attribution
        line the notification system adds."""
        from utils.staff_views import field

        body = "\n".join(field(key, value, locale) for key, value in lines)
        source = (NotificationSource.guild(guild.id, actor_id=actor_id)
                  if "reason" in variables else NotificationSource.service_guild("staff", guild.id))
        try:
            await self.bot.notifications.send_dm(
                user,
                content=NotificationContent(title=title, body=body, icon=icon,
                                            accent_color=colour, template_id=template),
                source=source, variables=variables, locale=locale)
        except Exception as exc:  # a notification never undoes anything
            logger.info("Staff DM to %s not sent: %s", user.id, exc)

    async def _dm_rank(self, guild, target, event, locale: str) -> None:
        from utils.staff_icons import icon
        from utils.staff_views import EVENT_COLOURS

        kind = event["kind"]
        values = {"old": event.get("from_name"), "new": event.get("to_name"),
                  "pole": event.get("pole_name"), "reason": event.get("reason")}
        labels = {"old": "old_rank" if event.get("to_name") else "rank",
                  "new": "new_rank" if event.get("from_name") else "rank",
                  "pole": "pole", "reason": "reason"}
        order = ("new", "old", "pole", "reason")
        await self._dm(guild, target, title=t(f"{_P}.dm.{kind}", locale=locale),
                       lines=[(labels[key], f"{{{key}}}") for key in order if values[key]],
                       variables={key: value for key, value in values.items() if value},
                       icon=icon(kind), colour=EVENT_COLOURS[kind],
                       actor_id=event.get("actor_id"), template=f"staff.{kind}", locale=locale)

    async def hire(self, guild, member, grade_id: str, *, actor_id: int,
                   reason: Optional[str] = None) -> Optional[str]:
        """Give a grade to an accepted candidate. ``None``, or the refusal code.

        Rights are the recruitment module's to check. A lower grade of the same
        ladder is promoted; a higher one is refused (``already_has_post``).
        """
        config, _ = await self.config(guild.id)
        found = rules.find_grade(config, grade_id)
        if found is None:
            return "grade_not_found"
        ladder, _, index = found
        kind = rules.ADD_POST
        post = next((p for p in rules.posts_of(config, _role_ids(member))
                     if p.ladder["id"] == ladder["id"]), None)
        if post is not None:
            if post.index == index:
                return None
            if post.index < index:
                return "already_has_post"
            kind = rules.PROMOTE
        actor = guild.get_member(actor_id) or discord.Object(id=actor_id)
        code, _event = await self.change(guild, actor, member.id, kind, ladder_id=ladder["id"],
                                         grade_id=grade_id, reason=reason, source="recruitment")
        return code

    # ------------------------------------------------------- common roles

    def config_loaded(self, guild_id: int, config) -> None:
        """Called on every load of the config. A common role added since the last
        one is given to the people already in the team."""
        now = {l["id"]: set(rules.common_role_ids(config, [l])) for l in config["ladders"]}
        before = self._common.get(guild_id)
        self._common[guild_id] = now
        if before is not None and any(roles - before.get(ident, roles)
                                      for ident, roles in now.items()):
            self.bot.spawn(self.give_common_roles(guild_id), name="staff-common-roles")

    async def give_common_roles(self, guild_id: int) -> int:
        """Give everyone in the team the common roles they lack. Never removes one:
        a role taken out of the config may have been given for something else."""
        guild = self.bot.get_guild(guild_id)
        async with self._lock(guild_id, 0):
            config, paused = await self.config(guild_id)
            if paused or guild is None or not guild.me.guild_permissions.manage_roles:
                return 0
            given = 0
            for member, posts in await self.team_members(guild, config) or []:
                held = set(_role_ids(member))
                roles = [guild.get_role(r)
                         for r in rules.common_role_ids(config, [p.ladder for p in posts])
                         if r not in held]
                roles = [r for r in roles if r is not None and r.is_assignable()]
                if not roles:
                    continue
                try:
                    await member.add_roles(*roles, reason=AUDIT_REASON)
                    given += 1
                except discord.HTTPException as exc:
                    logger.info("Common staff roles not given to %s in %s: %s",
                                member.id, guild_id, exc)
            return given

    # ----------------------------------------------------------- absences

    async def declare_absence(self, guild, member, *, start: str, end: str,
                              reason: Optional[str]) -> Outcome:
        config, paused = await self.config(guild.id)
        absences = config["absences"]
        if paused or not absences["enabled"] or (
                absences["approval_required"] and not absences["channel_id"]):
            return "inactive", None
        roles = _role_ids(member)
        if not rules.posts_of(config, roles) and not set(config["staff_role_ids"]) & set(roles):
            return "not_in_team", None
        code, starts, ends = rules.absence_period(start, end, max_days=absences["max_days"],
                                                  now=_now())
        if code:
            return code, None
        row = await self.db.create_staff_absence(
            guild_id=guild.id, user_id=member.id, starts_at=starts, ends_at=ends,
            reason=(reason or "").strip()[:rules.MAX_REASON] or None,
            status="pending" if absences["approval_required"] else "approved")
        if row is None:
            return "absence_overlap", None
        channel = guild.get_channel(absences["channel_id"]) if absences["channel_id"] else None
        if channel is None and absences["approval_required"]:
            await self.db.set_staff_absence(row["id"], status="cancelled")
            return "unavailable", None
        if channel is not None:
            from utils.staff_views import absence_card

            managers = self._manager_role_ids(config, roles) if absences["notify_managers"] else []
            try:
                message = await channel.send(
                    view=absence_card(row, await guild_locale(self.bot, guild), managers,
                                      _avatar(guild, row)),
                    allowed_mentions=discord.AllowedMentions(
                        roles=[discord.Object(id=r) for r in managers], users=False,
                        everyone=False))
                await self.db.set_staff_absence(row["id"], channel_id=channel.id,
                                                message_id=message.id)
            except discord.HTTPException:
                if absences["approval_required"]:  # nobody would ever see it
                    await self.db.set_staff_absence(row["id"], status="cancelled")
                    return "unavailable", None
        if row["status"] == "approved" and row["starts_at"] <= _now():
            await self._start_absence(guild, config, row)
        return None, row

    def _manager_role_ids(self, config, role_ids) -> List[int]:
        """The roles of the grades that manage this person's ladders."""
        result = []
        for post in rules.posts_of(config, role_ids):
            found = rules.find_grade(config, post.ladder.get("manager_grade_id"))
            if found and found[1]["role_id"] not in result:
                result.append(found[1]["role_id"])
        return result

    async def decide_absence(self, guild, absence_id, actor, *, accept: bool,
                             reason: Optional[str] = None) -> Outcome:
        row = await self.db.get_staff_absence(guild.id, absence_id)
        if row is None:
            return "absence_not_found", None
        if row["status"] != "pending":
            return "already_decided", None
        if row["user_id"] == actor.id:
            return "self", None
        config, paused = await self.config(guild.id)
        if paused:
            return "inactive", None
        target = await get_or_fetch_member(guild, row["user_id"])
        if not self.manages_person(guild, actor, config, _role_ids(target)):
            return "not_manager", None
        reason = (reason or "").strip()[:rules.MAX_REASON] or None
        row = await self.db.decide_staff_absence(
            row["id"], status="approved" if accept else "refused", decided_by=actor.id,
            reason=reason)
        if row is None:
            return "already_decided", None
        if accept and row["starts_at"] <= _now() < row["ends_at"]:
            await self._start_absence(guild, config, row)
        await self._redraw_absence(guild, row)
        if target is not None:
            locale = await guild_locale(self.bot, guild)
            lines = [("period", t(f"{_P}.absence.period", locale=locale,
                                  start="{from}", end="{to}"))]
            variables = {"from": f"<t:{int(row['starts_at'].timestamp())}:D>",
                         "to": f"<t:{int(row['ends_at'].timestamp()) - 1}:D>"}
            if reason:
                lines.append(("reason", "{reason}"))
                variables["reason"] = reason
            await self._dm(guild, target, lines=lines, variables=variables, actor_id=actor.id,
                           title=t(f"{_P}.dm.absence_{row['status']}", locale=locale),
                           icon=EVENT_BUSY, colour=COLORS["success" if accept else "error"],
                           template=f"staff.absence_{row['status']}", locale=locale)
        return None, row

    async def cancel_absence(self, guild, absence_id, actor) -> Outcome:
        row = await self.db.get_staff_absence(guild.id, absence_id)
        if row is None:
            return "absence_not_found", None
        config, _ = await self.config(guild.id)
        if row["user_id"] != actor.id:
            target = await get_or_fetch_member(guild, row["user_id"])
            if not self.manages_person(guild, actor, config, _role_ids(target)):
                return "not_manager", None
        row = await self.db.decide_staff_absence(
            row["id"], status="cancelled", decided_by=actor.id,
            expected=("pending", "approved"))
        if row is None:
            return "already_decided", None
        if row["role_given"]:
            await self._finish_absence(guild, config, row)
        await self._redraw_absence(guild, row)
        return None, row

    async def _start_absence(self, guild, config, row) -> None:
        role_id = config["absences"]["absent_role_id"]
        role = guild.get_role(role_id) if role_id else None
        if role is not None:
            member = await get_or_fetch_member(guild, row["user_id"])
            if member is not None:
                try:
                    await member.add_roles(role, reason=AUDIT_REASON)
                except discord.HTTPException as exc:
                    logger.info("Absent role not given in %s: %s", guild.id, exc)
        # Marked even when it failed: retrying every minute would not fix a
        # missing permission, and removing a role never given is harmless.
        await self.db.set_staff_absence(row["id"], role_given=True)

    async def _finish_absence(self, guild, config, row) -> None:
        role_id = config["absences"]["absent_role_id"]
        role = guild.get_role(role_id) if role_id else None
        if row["role_given"] and role is not None and not await self.db.has_current_staff_absence(
                guild.id, row["user_id"], row["id"]):
            member = await get_or_fetch_member(guild, row["user_id"])
            if member is not None:
                try:
                    await member.remove_roles(role, reason=AUDIT_REASON)
                except discord.HTTPException as exc:
                    logger.info("Absent role not removed in %s: %s", guild.id, exc)
        await self.db.set_staff_absence(row["id"], role_given=False)

    async def _redraw_absence(self, guild, row) -> None:
        from utils.staff_views import absence_card

        channel = guild.get_channel(row["channel_id"]) if row.get("channel_id") else None
        if channel is None or not row.get("message_id"):
            return
        try:
            await channel.get_partial_message(row["message_id"]).edit(
                view=absence_card(row, await guild_locale(self.bot, guild),
                                  avatar_url=_avatar(guild, row)),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.info("Absence card not redrawn in %s: %s", guild.id, exc)

    async def sweep(self) -> None:
        """Start and end absences. Everything is read from the database, so a
        restart only delays it by a minute."""
        for row in await self.db.due_staff_absences():
            try:
                guild = self.bot.get_guild(row["guild_id"])
                if guild is None or guild.unavailable:
                    continue
                config, _ = await self.config(guild.id)
                if row["status"] == "approved" and row["ends_at"] > _now():
                    await self._start_absence(guild, config, row)
                    continue
                if row["role_given"]:
                    await self._finish_absence(guild, config, row)
                if row["status"] != "cancelled":
                    status = "ended" if row["status"] == "approved" else "cancelled"
                    await self.db.set_staff_absence(row["id"], status=status)
                    await self._redraw_absence(guild, {**row, "status": status})
            except Exception as exc:  # one absence never stops the others
                logger.warning("Absence %s not processed: %s", row["id"], exc, exc_info=True)

    # ---------------------------------------------------------- dashboard

    async def team_members(self, guild, config) -> Optional[List[Tuple[Any, List[rules.Post]]]]:
        """Everyone holding a grade, with their posts. None = member list unavailable."""
        members = await fetch_all_members(guild)
        if members is None:
            return None
        found = [(m, rules.posts_of(config, _role_ids(m))) for m in members if not m.bot]
        return sorted([(m, p) for m, p in found if p],
                      key=lambda item: (min(p.index for p in item[1]), item[0].display_name.lower()))

    async def handle_web_task(self, task_type: str, guild_id: int,
                              payload: Dict[str, Any]) -> Dict[str, Any]:
        """A request of the dashboard, relayed by the backend (HMAC signed)."""
        guild = self.bot.get_guild(guild_id)
        if guild is None or not self.db:
            return {"ok": False, "error": "unavailable"}
        actor = await get_or_fetch_member(guild, int(payload["user_id"]))
        if actor is None:
            return {"ok": False, "error": "team_access_denied"}
        config, _ = await self.config(guild_id)
        manage = actor.id == guild.owner_id or actor.guild_permissions.manage_guild
        manageable = self.manageable_grade_ids(guild, actor, config)
        if not manage and not rules.manageable_grade_ids(config, _role_ids(actor)):
            return {"ok": False, "error": "team_access_denied"}

        if task_type == "team_access":
            recruitment = await self.bot.module_manager.get_module_config(
                guild_id, "recruitment") or {}
            return {"ok": True, "manage_guild": manage, "manageable_grade_ids": manageable,
                    "guild": {"id": str(guild.id), "name": guild.name,
                              "icon_url": guild.icon.url if guild.icon else None},
                    "functions": {
                        "ranks": bool(config["ladders"]) and config["ranks"]["enabled"],
                        "absences": config["absences"]["enabled"],
                        "recruitment": bool(recruitment.get("positions"))}}
        if task_type == "team_members":
            return await self._web_members(guild, actor, config, set(manageable))
        if task_type == "team_rank":
            result = await self._run_web("staff.rank", guild, actor, {
                "user_id": str(payload.get("target_id") or ""),
                "kind": str(payload.get("kind") or ""),
                "ladder_id": payload.get("ladder_id") or None,
                "grade_id": payload.get("grade_id") or None,
                "reason": str(payload.get("reason") or "").strip() or None})
            return result
        if task_type == "team_absence_decide":
            return await self._run_web("staff.absence_decide", guild, actor, {
                "absence_id": str(payload.get("absence_id") or ""),
                "accept": payload.get("accept") is True,
                "reason": str(payload.get("reason") or "").strip() or None})
        if task_type == "team_absence_cancel":
            return await self._run_web("staff.absence_cancel", guild, actor, {
                "absence_id": str(payload.get("absence_id") or "")})
        return {"ok": False, "error": "unknown_task"}

    async def _web_members(self, guild, actor, config, manageable) -> Dict[str, Any]:
        team = await self.team_members(guild, config)
        if team is None:
            return {"ok": False, "error": "unavailable"}
        now = _now()
        away = {r["user_id"]: r for r in await self.db.list_staff_absences(guild.id, limit=500)
                if r["status"] == "approved" and r["starts_at"] <= now}
        rows = []
        for member, posts in team:
            absence = away.get(member.id)
            rows.append({
                "user_id": str(member.id), "name": member.display_name, "username": member.name,
                "avatar_url": member.display_avatar.url,
                "joined_at": member.joined_at.isoformat() if member.joined_at else None,
                "posts": [{"ladder_id": p.ladder["id"], "grade_id": p.grade["id"],
                           "manageable": p.grade["id"] in manageable} for p in posts],
                "absence": {"id": str(absence["id"]), "ends_at": absence["ends_at"].isoformat()}
                if absence else None,
                "can_dismiss": member.id not in (actor.id, guild.owner_id)
                and all(p.grade["id"] in manageable for p in posts)})
        return {"ok": True, "members": rows, "total": len(rows)}

    async def _run_web(self, action_id: str, guild, member,
                       params: Dict[str, Any]) -> Dict[str, Any]:
        from actions import runner
        from actions.spec import ActionContext, Actor

        ctx = ActionContext(bot=self.bot, guild=guild, channel=None,
                            actor=Actor(surface="dashboard", member=member, user_id=member.id))
        ctx.extras["service"] = self
        result = await runner.run(
            action_id, ctx, {k: v for k, v in params.items() if v is not None})
        if result.status == "ok":
            return {"ok": True, **(result.data or {})}
        if result.status == "failed":
            return {"ok": False, "error": "role_refused"}
        return {"ok": False, "error": (result.reason or "internal").rsplit(".", 1)[-1]}


def get_service(bot) -> StaffService:
    service = getattr(bot, "staff_team", None)
    if not isinstance(service, StaffService):
        service = bot.staff_team = StaffService(bot)
    return service
