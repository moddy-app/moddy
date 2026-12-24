"""Import a list of verification badges, from a ``.json`` file or pasted text.

A list of ``{"user_id", "badge": "verified|org|member", "action": "set|remove",
"orgs": [...], "replace_orgs": bool}``. Opened from a user's card (Badges).
"""

import json
from datetime import datetime, timezone

from staff.commands.manage.badge import BADGE_ALIASES, _apply_remove, _apply_set
from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from utils import emojis
from utils.i18n import t

#: A badge list is text about a few hundred people, never megabytes.
MAX_FILE_SIZE = 1024 * 1024


@staff_command
class BadgeImportCommand(StaffCommand):
    command_type = CommandType.MANAGEMENT
    name = "badge_import"
    permission = "badge_manage"
    description = "Import verification badges."
    options = [
        SlashOption("file", "attachment", "A .json file."),
        SlashOption("json", "string", "Or the list itself."),
    ]

    async def execute(self, ctx):
        locale = ctx.locale
        title = t("staff.manage.badge.import_fail_title", locale=locale)
        file = ctx.opt("file")
        if file is not None and file.size > MAX_FILE_SIZE:
            await ctx.send(view=design.error(title, t("staff.manage.badge.import_too_big", locale=locale)))
            return
        try:
            raw = (await file.read()).decode("utf-8") if file is not None else ctx.opt("json", "")
            entries = json.loads(raw)
        except ValueError:  # not UTF-8, or not JSON
            entries = None
        if not isinstance(entries, list):
            await ctx.send(view=design.error(title, t("staff.manage.badge.import_bad_json", locale=locale)))
            return

        done, failed = [], []
        for number, entry in enumerate(entries, start=1):
            error = await self._apply(ctx, entry, number, done)
            if error:
                failed.append(error)

        lines = [f"**{t('staff.manage.badge.import_summary', locale=locale, ok=len(done), err=len(failed))}**"]
        if done:
            lines.append("\n".join(f"{emojis.DONE} {line}" for line in done[:25]))
        if failed:
            lines.append("\n".join(f"{emojis.ERROR} {line}" for line in failed[:15]))
        view = (design.warning if failed else design.success)(
            t("staff.manage.badge.import_title", locale=locale), "\n".join(lines))
        await ctx.send(view=view)

    async def _apply(self, ctx, entry, number: int, done: list):
        """Apply one entry. Returns what went wrong, if anything."""
        locale, db, by = ctx.locale, ctx.bot.db, ctx.author.id

        def problem(key: str, who: str) -> str:
            return f"{who} : {t(f'staff.manage.badge.import_errors.{key}', locale=locale)}"

        if not isinstance(entry, dict):
            return problem("entry", f"#{number}")
        try:
            uid = int(str(entry.get("user_id", "")).strip())
        except ValueError:
            return problem("user_id", f"#{number}")
        badge = BADGE_ALIASES.get(str(entry.get("badge", "")).lower())
        if not badge:
            return problem("badge", f"`{uid}`")
        try:
            if str(entry.get("action", "set")).lower() == "remove":
                await _apply_remove(db, uid, badge, by)
                done.append(f"`{uid}` − `{badge}`")
                return None
            orgs = entry.get("orgs", [])
            orgs = orgs if isinstance(orgs, list) else ([str(orgs)] if orgs else [])
            if entry.get("replace_orgs") and badge == "VERIFIED_ORG_MEMBER":
                await db.set_attribute("user", uid, badge, True, by, "Badge import")
                await db.update_user_data(uid, "verification.VERIFIED_ORG_MEMBER.orgs", orgs)
                await db.update_user_data(uid, f"verification.{badge}.date",
                                          int(datetime.now(timezone.utc).timestamp()))
            else:
                await _apply_set(db, uid, badge, by, orgs)
            done.append(f"`{uid}` + `{badge}`")
        except Exception as exc:  # noqa: BLE001 - one entry must not stop the list
            return f"`{uid}` : `{exc}`"
        return None
