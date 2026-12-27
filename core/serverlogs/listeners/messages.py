"""Messages: deletions, bulk deletions, edits, publishes and command uses.

Two things make this category the noisiest one, and both are handled here
rather than in the renderer:

* **Bulk deletions** (a purge, an anti-raid sweep) produce one entry with a
  full ``.txt`` transcript attached instead of one embed per message.
* **Long messages** never get silently cut: anything that does not fit in an
  embed field is moved to a ``.txt`` attachment by
  :meth:`~core.serverlogs.renderer.LogEntry.block`.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import List, Optional, Sequence

import discord
from discord.utils import snowflake_time

from core.serverlogs.renderer import (
    build_transcript, escape, escape_code, fmt_channel, fmt_number, fmt_time,
    fmt_user, truncate,
)

async def on_message_delete(service, message: discord.Message) -> None:
    guild = message.guild
    if guild is None or service.is_muted(message.id):
        return

    entry = await service.open(guild, "message_delete", channel=message.channel,
                               subject=None, actor=message.author)
    if entry is None:
        return

    entry.line("channel", fmt_channel(message.channel))
    entry.line("message_id", f"`{message.id}`")
    entry.line("author", fmt_user(message.author))
    entry.line("message_created", fmt_time(message.created_at))
    entry.thumbnail(message.author.display_avatar.url if message.author else None)

    _add_content(entry, message)

    # Discord only files a MESSAGE_DELETE audit entry when someone deleted
    # *someone else's* message; a self-delete leaves no trace, which is the
    # normal case and simply means no footer.
    who, reason = await service.executor(
        guild, discord.AuditLogAction.message_delete,
        getattr(message.author, "id", None), wait=1.5)
    entry.actor(who, reason)

    await service.submit(guild, entry)


async def on_raw_message_delete(service, guild: discord.Guild,
                                payload: discord.RawMessageDeleteEvent) -> None:
    """A message Discord no longer had in cache.

    Its content comes back from the message vault when the server's history
    holds it (docs/features/MESSAGE_VAULT.md); otherwise the log says the
    content is unknown, as it always did.
    """
    if service.is_muted(payload.message_id):
        return
    channel = guild.get_channel_or_thread(payload.channel_id)
    entry = await service.open(guild, "message_delete", channel=channel)
    if entry is None:
        return
    surveillance = getattr(service, "surveillance", None)
    if surveillance is not None:
        entry.involves(surveillance.author_of(payload.message_id))
    record = await _recover(service, guild, payload.message_id)
    if record is not None:
        entry.involves(record.author_id)
    if record is not None and await _ignored_author(service, guild, record):
        return
    entry.line("channel", fmt_channel(channel) if channel else f"<#{payload.channel_id}>")
    entry.line("message_id", f"`{payload.message_id}`")
    if record is None:
        entry.raw_line(_note(entry, "uncached_message"))
        await service.submit(guild, entry)
        return

    author = guild.get_member(record.author_id)
    entry.line("author", fmt_user(author) if author else _fmt_record_author(record))
    entry.line("message_created", fmt_time(snowflake_time(payload.message_id)))
    if author is not None:
        entry.thumbnail(author.display_avatar.url)
    _add_record_content(entry, record)
    entry.raw_line(_note(entry, "recovered_from_vault"))

    who, reason = await service.executor(
        guild, discord.AuditLogAction.message_delete, record.author_id, wait=1.5)
    entry.actor(who, reason)
    await service.submit(guild, entry)


async def on_bulk_message_delete(service, messages: Sequence[discord.Message]) -> None:
    messages = [m for m in messages if not service.is_muted(m.id)]
    if not messages:
        return
    first = messages[0]
    guild = first.guild
    if guild is None:
        return

    entry = await service.open(guild, "message_bulk_delete", channel=first.channel)
    if entry is None:
        return

    _fill_bulk(entry, guild, first.channel, messages)

    who, reason = await service.executor(
        guild, discord.AuditLogAction.message_bulk_delete,
        getattr(first.channel, "id", None), wait=2.0)
    entry.actor(who, reason)

    await service.submit(guild, entry)


async def open_clear(service, channel, messages: Sequence[discord.Message],
                     moderator: discord.abc.User):
    """Log a ``/clear`` as ONE bulk deletion naming the moderator.

    The gateway would tell it otherwise: one entry per 100-message call, only
    the messages still in cache in the transcript, and Moddy as the author of
    the deletion. The command holds every message it deletes, so it logs them.

    Call it BEFORE deleting. Returns ``None`` when the server does not log bulk
    deletions here (the gateway path then behaves as usual), else a coroutine
    function to await with the messages really deleted.
    """
    guild = channel.guild
    entry = await service.open(guild, "message_bulk_delete", channel=channel)
    if entry is None:
        return None
    ids = {m.id for m in messages}
    service.mute_deletions(ids)

    async def finish(deleted: Sequence[discord.Message]) -> None:
        # What Discord kept can still be deleted (and logged) later.
        service.unmute_deletions(ids - {m.id for m in deleted})
        if not deleted:
            return
        from utils.i18n import t
        _fill_bulk(entry, guild, channel, deleted, header=t(
            "modules.logs.values.transcript_cleared_by", locale=entry.locale,
            name=str(moderator), id=moderator.id))
        entry.line("command", "`/clear`")
        entry.line("moderator", fmt_user(moderator))
        entry.actor(moderator)
        await service.submit(guild, entry)

    return finish


async def on_raw_bulk_message_delete(service, guild: discord.Guild,
                                     payload: discord.RawBulkMessageDeleteEvent) -> None:
    """Bulk deletion where none of the messages were cached."""
    if payload.cached_messages:
        return  # the cached path already logged it
    if all(service.is_muted(i) for i in payload.message_ids):
        return  # /clear logs its own entry
    channel = guild.get_channel_or_thread(payload.channel_id)
    entry = await service.open(guild, "message_bulk_delete", channel=channel)
    if entry is None:
        return
    entry.line("channel", fmt_channel(channel) if channel else f"<#{payload.channel_id}>")
    entry.line("count", fmt_number(len(payload.message_ids)))

    vault = _vault(service)
    records = {}
    if vault is not None:
        records = await vault.recover_many(guild.id, sorted(payload.message_ids),
                                           limit=BULK_RECOVER_LIMIT)
    if not records:
        entry.raw_line(_note(entry, "uncached_messages"))
        await service.submit(guild, entry)
        return

    ordered = sorted(records.items())
    entry.line("authors", fmt_number(len({r.author_id for _, r in ordered})))
    entry.line("oldest_message", fmt_time(snowflake_time(ordered[0][0])))
    entry.line("newest_message", fmt_time(snowflake_time(ordered[-1][0])))
    from utils.i18n import t
    entry.raw_line(t("modules.logs.values.recovered_partial", locale=entry.locale,
                     recovered=f"`{len(records)}`", total=f"`{len(payload.message_ids)}`"))
    entry.attach_file(_record_transcript(
        ordered, guild_name=guild.name,
        channel_name=getattr(channel, "name", None) or str(payload.channel_id),
        header=_note(entry, "transcript_header")))

    who, reason = await service.executor(
        guild, discord.AuditLogAction.message_bulk_delete, payload.channel_id, wait=2.0)
    entry.actor(who, reason)
    await service.submit(guild, entry)


async def on_message_edit(service, before: discord.Message,
                          after: discord.Message) -> None:
    guild = after.guild
    if guild is None or before.content == after.content:
        return

    entry = await service.open(guild, "message_edit", channel=after.channel,
                               actor=after.author)
    if entry is None:
        return

    entry.line("channel", fmt_channel(after.channel))
    entry.line("message_id", f"`{after.id}`")
    entry.line("author", fmt_user(after.author))
    entry.line("message_created", fmt_time(after.created_at))
    entry.thumbnail(after.author.display_avatar.url if after.author else None)
    entry.url(after.jump_url)

    entry.block("before", before.content or _note(entry, "empty_content"),
                filename=f"before-{after.id}.txt")
    entry.block("after", after.content or _note(entry, "empty_content"),
                filename=f"after-{after.id}.txt")

    await service.submit(guild, entry)


async def on_raw_message_edit(service, guild: discord.Guild,
                              payload: discord.RawMessageUpdateEvent) -> None:
    """An edit of a message Discord no longer had in cache.

    Only logged when the message vault knows the "before" text: an edit log
    without it would say nothing the message itself does not.
    """
    data = payload.data or {}
    edited = data.get("edited_timestamp")
    if not edited or "content" not in data:
        return
    vault = _vault(service)
    if vault is None:
        return
    channel = guild.get_channel_or_thread(payload.channel_id)
    entry = await service.open(guild, "message_edit", channel=channel)
    if entry is None:
        return
    try:
        edited_at = datetime.fromisoformat(str(edited).replace("Z", "+00:00"))
    except ValueError:
        return
    before = await vault.recover(guild.id, payload.message_id,
                                 before_ms=int(edited_at.timestamp() * 1000))
    after_text = str(data.get("content") or "")
    if before is None or before.content == after_text:
        return
    if await _ignored_author(service, guild, before):
        return

    entry.involves(before.author_id)
    author = guild.get_member(before.author_id)
    entry.line("channel", fmt_channel(channel) if channel else f"<#{payload.channel_id}>")
    entry.line("message_id", f"`{payload.message_id}`")
    entry.line("author", fmt_user(author) if author else _fmt_record_author(before))
    entry.line("message_created", fmt_time(snowflake_time(payload.message_id)))
    if author is not None:
        entry.thumbnail(author.display_avatar.url)
    entry.url(f"https://discord.com/channels/{guild.id}/{payload.channel_id}/{payload.message_id}")
    entry.block("before", before.content or _note(entry, "empty_content"),
                filename=f"before-{payload.message_id}.txt")
    entry.block("after", after_text or _note(entry, "empty_content"),
                filename=f"after-{payload.message_id}.txt")
    entry.raw_line(_note(entry, "recovered_from_vault"))
    await service.submit(guild, entry)


async def on_message_publish(service, message: discord.Message) -> None:
    """A message crossposted from an announcement channel."""
    guild = message.guild
    if guild is None:
        return
    entry = await service.open(guild, "message_publish", channel=message.channel,
                               actor=message.author)
    if entry is None:
        return
    entry.line("channel", fmt_channel(message.channel))
    entry.line("message_id", f"`{message.id}`")
    entry.line("author", fmt_user(message.author))
    entry.url(message.jump_url)
    _add_content(entry, message)
    entry.actor(message.author)
    await service.submit(guild, entry)


async def on_command_used(service, interaction: discord.Interaction) -> None:
    """An application command invoked in the server."""
    guild = interaction.guild
    if guild is None or interaction.command is None:
        return
    entry = await service.open(guild, "message_command_used",
                               channel=interaction.channel,
                               subject=interaction.user)
    if entry is None:
        return
    entry.line("channel", fmt_channel(interaction.channel))
    entry.line("command", f"`/{interaction.command.qualified_name}`")

    options = _format_options(interaction)
    if options:
        entry.block("options", options)
    entry.actor(interaction.user)
    await service.submit(guild, entry)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _fill_bulk(entry, guild, channel, messages: Sequence[discord.Message],
               header: Optional[str] = None) -> None:
    """The lines and the transcript of a bulk deletion."""
    ordered = sorted(messages, key=lambda m: m.created_at)
    authors = {m.author.id for m in ordered if m.author}
    entry.involves(*authors)

    entry.line("channel", fmt_channel(channel))
    entry.line("count", fmt_number(len(ordered)))
    entry.line("authors", fmt_number(len(authors)))
    entry.line("oldest_message", fmt_time(ordered[0].created_at))
    entry.line("newest_message", fmt_time(ordered[-1].created_at))
    entry.raw_line(_note(entry, "transcript_attached"))

    intro = _note(entry, "transcript_header")
    entry.attach_file(build_transcript(
        ordered,
        guild_name=guild.name,
        channel_name=getattr(channel, "name", str(channel.id)),
        header=f"{intro}\n{header}" if header else intro,
    ))


def _add_content(entry, message: discord.Message) -> None:
    """Message body, attachments, stickers — the parts worth keeping."""
    content = message.content or ""
    if content:
        entry.block("message", content, filename=f"message-{message.id}.txt")
    elif not message.attachments and not message.stickers and not message.embeds:
        entry.raw_line(_note(entry, "empty_content"))

    if message.attachments:
        listing = "\n".join(
            f"• [{escape(a.filename)}]({a.url}) — `{_human_size(a.size)}`"
            for a in message.attachments[:10]
        )
        entry.block("attachments", truncate(listing, 1000))
        image = next((a for a in message.attachments
                      if (a.content_type or "").startswith("image/")), None)
        if image is not None:
            entry.image(image.url)

    if message.stickers:
        entry.line("stickers", ", ".join(f"`{escape(s.name)}`" for s in message.stickers))

    if message.reference and message.reference.message_id:
        entry.line("reply_to", f"`{message.reference.message_id}`")


#: Deleted messages of one purge read back from the vault (each costs a scrypt).
BULK_RECOVER_LIMIT = 100


def _vault(service):
    vault = getattr(getattr(service, "bot", None), "message_vault", None)
    return vault if vault is not None and getattr(vault, "enabled", False) else None


async def _recover(service, guild: discord.Guild, message_id: int):
    vault = _vault(service)
    if vault is None:
        return None
    return await vault.recover(guild.id, message_id)


async def _ignored_author(service, guild: discord.Guild, record) -> bool:
    """The ignore list applies to recovered messages too (it may have changed
    since the message was stored)."""
    module = await service.module(guild)
    if module is None:
        return False
    member = guild.get_member(record.author_id)
    if member is not None:
        return module.is_ignored_actor(member)
    return bool(getattr(module, "ignore_bots", False) and record.author_bot)


def _fmt_record_author(record) -> str:
    if record.author_name:
        return f"{escape('@' + record.author_name)} (<@{record.author_id}>)"
    return f"<@{record.author_id}>"


def _add_record_content(entry, record) -> None:
    """Same parts as :func:`_add_content`, from a vault record. Attachment
    links are gone with the message: only names and sizes remain."""
    if record.content:
        entry.block("message", record.content, filename=f"message-{record.message_id}.txt")
    elif not record.attachments and not record.stickers:
        entry.raw_line(_note(entry, "empty_content"))
    if record.attachments:
        listing = "\n".join(f"• `{escape_code(name)}` — `{_human_size(size)}`"
                            for name, size, _ in record.attachments[:10])
        entry.block("attachments", truncate(listing, 1000))
    if record.stickers:
        entry.line("stickers", ", ".join(f"`{escape(s)}`" for s in record.stickers))
    if record.reply_to:
        entry.line("reply_to", f"`{record.reply_to}`")


def _record_transcript(ordered, *, guild_name: str, channel_name: str,
                       header: str) -> discord.File:
    """``build_transcript`` for vault records (``[(message_id, record)]``)."""
    lines = [
        header,
        f"Server : {guild_name}",
        f"Channel: #{channel_name}",
        f"Exported: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"Messages: {len(ordered)}",
        "=" * 72,
        "",
    ]
    for message_id, record in ordered:
        stamp = snowflake_time(message_id).isoformat(timespec="seconds")
        name = record.author_name or "unknown"
        lines.append(f"[{stamp}] {name} ({record.author_id})")
        lines.append(record.content.rstrip() if record.content else "(no text content)")
        for filename, size, _ in record.attachments:
            lines.append(f"  ↳ attachment: {filename} — {_human_size(size)}")
        for sticker in record.stickers:
            lines.append(f"  ↳ sticker: {sticker}")
        lines.append("")
    data = "\n".join(lines).encode("utf-8")
    return discord.File(io.BytesIO(data), filename=f"transcript-{channel_name}.txt")


def _format_options(interaction: discord.Interaction) -> Optional[str]:
    data = interaction.data or {}
    options = data.get("options") or []
    rendered: List[str] = []

    def walk(items, prefix=""):
        for option in items:
            name = f"{prefix}{option.get('name', '?')}"
            if option.get("options"):
                walk(option["options"], prefix=f"{name} ")
            elif "value" in option:
                rendered.append(f"• `{name}`: {escape(truncate(str(option['value']), 200))}")

    walk(options)
    return "\n".join(rendered) if rendered else None


def _human_size(size: Optional[int]) -> str:
    if not size:
        return "0 B"
    units = ("B", "KB", "MB", "GB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _note(entry, key: str) -> str:
    from utils.i18n import t
    return t(f"modules.logs.values.{key}", locale=entry.locale)
