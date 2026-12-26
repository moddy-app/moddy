"""Server backups as actions: ``/backup``, its buttons and the dashboard.

People only: a shade never exports nor restores a server. Exporting is for
administrators, applying for the owner alone (checked in
``BackupService.start``, whatever the surface). See docs/guides/ACTIONS.md and
docs/features/SERVER_BACKUPS.md.
"""

from __future__ import annotations

import functools
from typing import List, Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from core.serverbackup import code as codes
from core.serverbackup.elements import ELEMENTS, clean_order
from services.server_backup_service import BackupError, Source, source_of

PEOPLE = frozenset({"human", "dashboard"})
ADMIN = ("administrator",)
KEYWORDS = ("backup", "sauvegarde", "sauvegarder", "copia", "respaldo", "cópia", "sicherung",
            "restaurer", "restore", "template", "modèle")
#: Reading a whole server, pictures included.
SLOW = 110.0


def _refusals(handler):
    """A :class:`BackupError` is a refusal, with its own words."""
    @functools.wraps(handler)
    async def run(ctx, params):
        if getattr(ctx.bot, "backups", None) is None:
            return ActionResult.refused("backup_unavailable")
        try:
            return await handler(ctx, params)
        except BackupError as error:
            return ActionResult.refused(error.code, **error.info)
    return run


def _data(source: Source) -> dict:
    return {"ref": source.ref, "code": codes.pretty(source.code) if source.code else None,
            "kind": source.kind, "name": source.name, "server": source.guild_name,
            "elements": source.elements, "counts": source.counts}


class CreateParams(BaseModel):
    model_config = {"extra": "forbid"}

    name: Optional[str] = Field(None, max_length=60, description="Name of the backup.")
    elements: List[str] = Field(default_factory=lambda: list(ELEMENTS), min_length=1, max_length=7,
                                description=f"What to save: {', '.join(ELEMENTS)}.")


@action("backups.create", module=None, params=CreateParams, risk=Risk.MEDIUM, member_perms=ADMIN,
        surfaces=PEOPLE, keywords=KEYWORDS, timeout_s=SLOW, delegable=False)
@_refusals
async def create(ctx: ActionContext, p: CreateParams) -> ActionResult:
    service = ctx.bot.backups
    row, left_out = await service.create(ctx.guild, ctx.actor.id, p.name or "", p.elements)
    source = source_of({**row, "snapshot": {}})
    await service.log(ctx.guild, "backup_create", ctx.actor.member,
                      {"backup": row["name"], "elements": row["elements"]})
    # A full backup also refreshes the server's discord.new link.
    link = await service.share_template(ctx.guild) if row["elements"] == list(ELEMENTS) else None
    result = ActionResult("ok", done={"backup_id": row["id"], "elements": row["elements"],
                                      "template": (link or {}).get("code")},
                          data={**_data(source), "left_out": left_out, "template": link})
    result.native = {"source": source, "left_out": left_out, "template": link}
    return result


class CodeParams(BaseModel):
    model_config = {"extra": "forbid"}

    code: str = Field(..., min_length=2, max_length=200, description=(
        "Backup code, or the link of a Discord server template."))


@action("backups.show", module=None, params=CodeParams, risk=Risk.READ, member_perms=ADMIN,
        surfaces=PEOPLE, keywords=KEYWORDS, timeout_s=30, private_content=True)
@_refusals
async def show(ctx: ActionContext, p: CodeParams) -> ActionResult:
    source = await ctx.bot.backups.find(p.code)
    result = ActionResult("ok", data=_data(source))
    result.native = source
    return result


@action("backups.list", module=None, params=NoParams, risk=Risk.READ, member_perms=ADMIN,
        surfaces=PEOPLE, keywords=KEYWORDS)
@_refusals
async def list_backups(ctx: ActionContext, p: NoParams) -> ActionResult:
    service = ctx.bot.backups
    rows, limit = await service.db.list(ctx.guild.id), await service.limit(ctx.guild.id)
    result = ActionResult("ok", data={"limit": limit, "backups": [
        {"id": r["id"], "name": r["name"], "kind": r["kind"], "elements": r["elements"],
         "created_at": r["created_at"].isoformat()} for r in rows]})
    result.native = {"rows": rows, "limit": limit}
    return result


@action("backups.delete", module=None, params=CodeParams, risk=Risk.HIGH, member_perms=ADMIN,
        surfaces=PEOPLE, keywords=KEYWORDS, private_content=True, delegable=False)
@_refusals
async def delete(ctx: ActionContext, p: CodeParams) -> ActionResult:
    row = await ctx.bot.backups.delete(ctx.guild.id, p.code)
    await ctx.bot.backups.log(ctx.guild, "backup_delete", ctx.actor.member,
                              {"backup": row["name"], "elements": row["elements"]})
    result = ActionResult("ok", done={"backup_id": row["id"]})
    result.native = row
    return result


class PreviewParams(CodeParams):
    elements: List[str] = Field(..., min_length=1, max_length=7,
                                description="What to restore, among what the backup holds.")
    replace: bool = Field(False, description=(
        "Also delete what the backup does not have. False: only create and update."))


@action("backups.preview", module=None, params=PreviewParams, risk=Risk.READ, member_perms=ADMIN,
        surfaces=PEOPLE, keywords=KEYWORDS, timeout_s=60, private_content=True)
@_refusals
async def preview(ctx: ActionContext, p: PreviewParams) -> ActionResult:
    service = ctx.bot.backups
    prepared = await service.prepare(ctx.guild, await service.find(p.code), p.elements, p.replace)
    plan = prepared.plan
    result = ActionResult("ok", data={
        "digest": plan.digest, "elements": prepared.elements, "replace": plan.replace,
        "blockers": plan.blockers, "warnings": plan.warnings,
        "actions": [{"kind": op.kind, "element": op.element, "name": op.name} for op in plan.ops],
        "reorder": {"roles": plan.order_roles, "channels": plan.order_channels},
        "skipped": [{"reason": r, "element": e, "name": n} for r, e, n in plan.skipped]})
    result.native = prepared
    return result


class RestoreParams(PreviewParams):
    confirm_name: str = Field(..., max_length=100, description="Exact server name, typed by the owner.")
    digest: str = Field(..., max_length=32, description="Digest of the plan the owner has read.")


@action("backups.restore", module=None, params=RestoreParams, risk=Risk.CRITICAL, member_perms=ADMIN,
        surfaces=PEOPLE, keywords=KEYWORDS, timeout_s=60, private_content=True, delegable=False)
@_refusals
async def restore(ctx: ActionContext, p: RestoreParams) -> ActionResult:
    """Starts it; the work itself runs in the background and reports on its own."""
    service = ctx.bot.backups
    job = await service.start(
        ctx.guild, ctx.actor, await service.find(p.code), clean_order(p.elements), p.replace,
        confirm_name=p.confirm_name, digest=p.digest, locale=await _locale(ctx),
        progress=ctx.extras.get("progress"))
    return ActionResult("ok", done={"job_id": job["id"], "actions": job["total"]},
                        data={"job_id": job["id"], "status": "running", "total": job["total"]})


class StopParams(BaseModel):
    model_config = {"extra": "forbid"}

    job_id: str = Field(..., max_length=36, description="The restoration to stop, from backups.restore.")


@action("backups.stop", module=None, params=StopParams, risk=Risk.MEDIUM, member_perms=ADMIN,
        surfaces=PEOPLE, keywords=KEYWORDS, delegable=False)
@_refusals
async def stop(ctx: ActionContext, p: StopParams) -> ActionResult:
    """What is already done stays; the run reports how it ended on its own."""
    await ctx.bot.backups.stop(ctx.guild, ctx.actor, p.job_id, progress=ctx.extras.get("progress"))
    return ActionResult("ok", done={"job_id": p.job_id})


async def _locale(ctx: ActionContext) -> str:
    """The owner's language: their /preferences, else Discord's, else the server's."""
    from utils.guild_language import guild_locale, match_supported_locale
    from utils.user_preferences import get_language_override
    return (get_language_override(ctx.actor.id) or match_supported_locale(ctx.locale)
            or await guild_locale(ctx.bot, ctx.guild))


# -- the Discord template of the server ------------------------------------- #

BOT = ("manage_guild",)


@action("backups.template", module=None, params=NoParams, risk=Risk.READ, member_perms=ADMIN,
        bot_perms=BOT, surfaces=PEOPLE, keywords=KEYWORDS)
@_refusals
async def template(ctx: ActionContext, p: NoParams) -> ActionResult:
    current = await ctx.bot.backups.template(ctx.guild)
    result = ActionResult("ok", data={"template": _template(current)})
    result.native = current
    return result


@action("backups.template_publish", module=None, params=NoParams, risk=Risk.MEDIUM,
        member_perms=ADMIN, bot_perms=BOT, surfaces=PEOPLE, keywords=KEYWORDS, delegable=False)
@_refusals
async def template_publish(ctx: ActionContext, p: NoParams) -> ActionResult:
    current, created = await ctx.bot.backups.publish_template(ctx.guild)
    result = ActionResult("ok", done={"template": current["code"], "created": created},
                          data={"template": _template(current)})
    result.native = current
    return result


class TemplateParams(BaseModel):
    model_config = {"extra": "forbid"}

    name: str = Field("", max_length=100, description="Name shown on the link (server name if empty).")
    description: str = Field("", max_length=120, description="Description shown on the link.")


@action("backups.template_edit", module=None, params=TemplateParams, risk=Risk.LOW,
        member_perms=ADMIN, bot_perms=BOT, surfaces=PEOPLE, keywords=KEYWORDS, delegable=False)
@_refusals
async def template_edit(ctx: ActionContext, p: TemplateParams) -> ActionResult:
    current = await ctx.bot.backups.edit_template(ctx.guild, p.name, p.description)
    result = ActionResult("ok", done={"template": current["code"]},
                          data={"template": _template(current)})
    result.native = current
    return result


@action("backups.template_delete", module=None, params=NoParams, risk=Risk.HIGH,
        member_perms=ADMIN, bot_perms=BOT, surfaces=PEOPLE, keywords=KEYWORDS, delegable=False)
@_refusals
async def template_delete(ctx: ActionContext, p: NoParams) -> ActionResult:
    if not await ctx.bot.backups.delete_template(ctx.guild):
        return ActionResult.refused("template_none")
    return ActionResult("ok", done={"deleted": True})


def _template(raw) -> Optional[dict]:
    if not raw:
        return None
    return {"code": raw["code"], "name": raw["name"], "description": raw.get("description"),
            "uses": raw.get("usage_count"),
            "updated_at": raw.get("updated_at"), "outdated": bool(raw.get("is_dirty"))}
