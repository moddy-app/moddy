"""Give or remove a verification badge (from a user's card, Badges).

Badge dates and org lists live in ``users.data.verification`` (not in
attributes). A whole list at once: ``badge_import.py``.
"""

from datetime import datetime, timezone

from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from utils.i18n import t

BADGE_ALIASES = {
    "v": "VERIFIED", "verified": "VERIFIED",
    "org": "VERIFIED_ORG", "vo": "VERIFIED_ORG", "verified_org": "VERIFIED_ORG",
    "member": "VERIFIED_ORG_MEMBER", "m": "VERIFIED_ORG_MEMBER", "verified_org_member": "VERIFIED_ORG_MEMBER",
}


async def _apply_set(db, uid, attr_key, modifier, orgs):
    now_ts = int(datetime.now(timezone.utc).timestamp())
    await db.set_attribute("user", uid, attr_key, True, modifier, f"Badge {attr_key} set via badge command")
    await db.update_user_data(uid, f"verification.{attr_key}.date", now_ts)
    if attr_key == "VERIFIED_ORG_MEMBER" and orgs:
        user_db = await db.get_user(uid)
        existing = (user_db.get("data") or {}).get("verification", {}).get("VERIFIED_ORG_MEMBER", {})
        existing_orgs = existing.get("orgs") if isinstance(existing, dict) else []
        merged = list(existing_orgs) if isinstance(existing_orgs, list) else []
        for org in orgs:
            if org not in merged:
                merged.append(org)
        await db.update_user_data(uid, "verification.VERIFIED_ORG_MEMBER.orgs", merged)
        return merged
    return None


async def _apply_remove(db, uid, attr_key, modifier):
    await db.set_attribute("user", uid, attr_key, False, modifier, f"Badge {attr_key} removed via badge command")
    await db.update_user_data(uid, f"verification.{attr_key}.date", None)
    if attr_key == "VERIFIED_ORG_MEMBER":
        await db.update_user_data(uid, "verification.VERIFIED_ORG_MEMBER.orgs", None)


@staff_command
class BadgeCommand(StaffCommand):
    command_type = CommandType.MANAGEMENT
    name = "badge"
    permission = "badge_manage"
    description = "Manage a user's verification badges."
    options = [
        SlashOption("user", "user", "Target user.", required=True),
        SlashOption("action", "string", "Add or remove.", required=False, default="add", choices=["add", "remove"]),
        SlashOption("type", "string", "Badge type.", required=False, default="verified",
                    choices=["verified", "org", "member"]),
        SlashOption("orgs", "string", "Org names for the member badge (comma-separated).", required=False),
    ]

    async def execute(self, ctx):
        db = ctx.bot.db
        locale = ctx.locale
        user = ctx.opt("user")
        action = ctx.opt("action") or "add"
        attr_key = BADGE_ALIASES.get((ctx.opt("type") or "verified").lower(), "VERIFIED")
        orgs = [o.strip() for o in (ctx.opt("orgs") or "").split(",") if o.strip()]

        if action == "remove":
            await _apply_remove(db, user.id, attr_key, ctx.author.id)
            await ctx.send(view=design.success(
                t("staff.manage.badge.removed_title", locale=locale),
                t("staff.manage.badge.removed", locale=locale, badge_key=f"`{attr_key}`", user=user.mention),
            ))
            return

        merged = await _apply_set(db, user.id, attr_key, ctx.author.id, orgs)
        desc = t("staff.manage.badge.assigned", locale=locale, badge_key=f"`{attr_key}`", user=user.mention)
        if merged:
            desc += "\n" + t("staff.manage.badge.orgs", locale=locale, orgs=", ".join(f"**{o}**" for o in merged))
        await ctx.send(view=design.success(t("staff.manage.badge.assigned_title", locale=locale), desc))
