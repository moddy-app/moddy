"""`/dev vault` — the message vault: status, erasures, blocks, retention.

    d.vault status
    d.vault erase  guild <guild_id>
    d.vault erase  user <user_id>
    d.vault erase  member <guild_id> <user_id>
    d.vault block | unblock  guild|user|member ...
    d.vault purge

An erasure deletes keys: the stored history of that scope becomes unreadable
at once and for good. See docs/features/MESSAGE_VAULT.md.
"""

import logging

from staff.framework import CommandType, SlashOption, StaffCommand, design, staff_command
from utils import emojis
from utils.i18n import t

logger = logging.getLogger("moddy.staff.dev.vault")

ACTIONS = ("status", "erase", "block", "unblock", "purge")
SCOPES = ("guild", "user", "member")


def parse_vault_args(raw: str) -> dict:
    parts = (raw or "").split()
    opts = {"action": parts[0].lower() if parts else "status",
            "scope": parts[1].lower() if len(parts) > 1 else None,
            "guild": None, "user": None}
    ids = parts[2:]
    if opts["scope"] == "guild" and ids:
        opts["guild"] = ids[0]
    elif opts["scope"] == "user" and ids:
        opts["user"] = ids[0]
    elif opts["scope"] == "member" and len(ids) >= 2:
        opts["guild"], opts["user"] = ids[0], ids[1]
    return opts


def scope_ids(scope, guild, user):
    """``(guild_id, user_id)`` for a scope, or ``None`` when ids are missing."""
    def as_id(value):
        text = str(value or "").strip().strip("<@!#>")
        return int(text) if text.isdigit() else None

    guild_id, user_id = as_id(guild), as_id(user)
    if scope == "guild" and guild_id:
        return guild_id, None
    if scope == "user" and user_id:
        return None, user_id
    if scope == "member" and guild_id and user_id:
        return guild_id, user_id
    return None


@staff_command
class VaultCommand(StaffCommand):
    command_type = CommandType.DEV
    name = "vault"
    description = "Message vault: status, erase or block a scope, run retention."
    options = [
        SlashOption("action", "string", "What to do.", required=True, choices=list(ACTIONS)),
        SlashOption("scope", "string", "Whose history (erase / block / unblock).",
                    required=False, choices=list(SCOPES)),
        SlashOption("guild", "string", "Server id (guild / member scope).", required=False),
        SlashOption("user", "string", "User id (user / member scope).", required=False),
    ]

    def parse_message(self, raw: str) -> dict:
        return parse_vault_args(raw)

    async def execute(self, ctx):
        locale = ctx.locale
        vault = getattr(ctx.bot, "message_vault", None)
        if vault is None or not vault.enabled:
            await ctx.send(view=design.error(
                t("staff.dev.vault.disabled.title", locale=locale),
                t("staff.dev.vault.disabled.description", locale=locale)))
            return

        action = (ctx.opt("action") or "status").lower()
        if action == "status":
            await self._status(ctx, vault)
            return
        if action == "purge":
            result = await vault.purge_expired()
            await ctx.send(view=design.success(
                t("staff.dev.vault.purged.title", locale=locale),
                t("staff.dev.vault.purged.description", locale=locale,
                  days=f"`{result['days']}`", channels=f"`{result['channels']}`")))
            return

        scope = (ctx.opt("scope") or "").lower()
        ids = scope_ids(scope, ctx.opt("guild"), ctx.opt("user")) if action in ACTIONS else None
        if ids is None:
            await ctx.send(view=design.error(
                t("staff.common.invalid_usage.title", locale=locale),
                t("staff.dev.vault.usage", locale=locale)))
            return
        guild_id, user_id = ids
        target = _target(locale, scope, guild_id, user_id)

        if action == "erase":
            counts = await vault.erase(guild_id=guild_id, user_id=user_id,
                                       source="staff", requested_by=ctx.author.id)
            logger.info("Vault erasure (%s) by %s", scope, ctx.author.id)
            await ctx.send(view=design.success(
                t("staff.dev.vault.erased.title", locale=locale),
                t("staff.dev.vault.erased.description", locale=locale, target=target,
                  pairs=f"`{counts.get('pairs', 0)}`",
                  buffered=f"`{counts.get('buffered', 0)}`"),
                emoji=emojis.DELETE))
        elif action == "block":
            await vault.erase(guild_id=guild_id, user_id=user_id, source="staff",
                              requested_by=ctx.author.id, block=True)
            await ctx.send(view=design.success(
                t("staff.dev.vault.blocked.title", locale=locale),
                t("staff.dev.vault.blocked.description", locale=locale, target=target)))
        else:
            removed = await vault.unblock(guild_id=guild_id, user_id=user_id)
            key = "unblocked" if removed else "not_blocked"
            await ctx.send(view=design.info(
                t(f"staff.dev.vault.{key}.title", locale=locale),
                t(f"staff.dev.vault.{key}.description", locale=locale, target=target)))

    async def _status(self, ctx, vault):
        locale = ctx.locale
        status = vault.status()
        try:
            counts = await vault.repo.vault_counts()
        except Exception:  # noqa: BLE001 - the panel still shows the live numbers
            counts = {}

        def field(key, value):
            return {"name": t(f"staff.dev.vault.status.{key}", locale=locale),
                    "value": f"`{value}`"}

        fields = [
            field("retention", f"{status['retention_days']} d"),
            field("pending", status["pending"]),
            field("captured", status["captured"]),
            field("flushed", f"{status['flushed']} / {status['packets']}"),
            field("recovered", f"{status['recovered']} / {status['missed']}"),
            field("dropped", f"{status['dropped']} / {status['flush_errors']}"),
            field("keys", " / ".join(str(counts.get(k, "?"))
                                     for k in ("days", "guilds", "users", "pairs"))),
            field("blocks", counts.get("blocks", status["blocks"])),
            field("erasures", counts.get("erasures", status["erasures"])),
        ]
        await ctx.send(view=design.info(
            t("staff.dev.vault.status.title", locale=locale),
            t("staff.dev.vault.status.description", locale=locale,
              shards=f"`{status['shards']}`", flush=f"`{status['flush_seconds']}`",
              log_n=f"`{status['scrypt_log_n']}`"),
            emoji=emojis.LOCK, fields=fields))


def _target(locale: str, scope: str, guild_id, user_id) -> str:
    return t(f"staff.dev.vault.scope.{scope}", locale=locale,
             guild=f"`{guild_id}`", user=f"`{user_id}`")
