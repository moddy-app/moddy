# Session: Message vault (encrypted message history for the logs)

**Date:** 2026-12-17
**Agent:** Claude Code

## Summary

Built the **message vault**: the content of messages in servers that log
deletions or edits is kept **outside the bot's RAM**, encrypted, as packets
posted by a webhook in a private Discord server. Uncached deletions, purges and
edits are logged with their content again. Any server's, user's (all servers)
or member's (one server) history can be made unreadable at once by deleting a
key (crypto-shredding), and reading a record requires the message id
(scrypt-stretched). Design discussed with the user beforehand; full write-up in
`docs/features/MESSAGE_VAULT.md`.

## Changes Made

- `messagevault/` (new, pure): `crypto.py` (master key, wrap/unwrap,
  pseudonyms, key hierarchy, scrypt on the message id, AES-256-GCM),
  `records.py` (record payload), `packet.py` (packet format, split, content
  line), `snowflake.py`.
- `services/message_vault_service.py` (new): `MessageVaultService`
  (`bot.message_vault`) — capture buffer, flush (keys → threaded scrypt + seal →
  webhook), lookup by snowflake time with edit chains, erasure by scope with a
  generation guard for in-flight flushes, blocks, retention, Redis
  `moddy:vault` events; `KeyRing`; `DiscordPacketStore`.
- `cogs/message_vault.py` (new): capture on `on_message` /
  `on_raw_message_edit` for servers logging message events (honours ignored
  channels / actors), erasure on `on_guild_remove`.
- `db/repositories/message_vault.py` (new, `bot.db.vault`) and
  `db/base.py::_init_message_vault_tables` (7 tables, keys only).
- `serverlogs/listeners/messages.py`: raw delete / raw bulk delete read the
  vault; new `on_raw_message_edit` builder. `cogs/logs.py`: new
  `on_raw_message_edit` listener (uncached edits only).
- `bot.py`: subscribes to `moddy:vault`.
- `config.py`: `MESSAGE_VAULT_*` variables (vault off unless key + server set).
- `staff/commands/dev/vault.py` (new): `/dev vault` / `d.vault` — status,
  erase / block / unblock (guild, user, member), purge.
- `locales/*.json` (5): `modules.logs.values.recovered_from_vault`,
  `recovered_partial`, `staff.dev.vault.*`.
- `tests/test_message_vault.py` (new, 34 tests).
- Docs: `docs/features/MESSAGE_VAULT.md` (new), `LOGS.md`,
  `docs/infra/DATABASE.md`, `docs/infra/RAILWAY.md`,
  `docs/integration/REDIS_COMMUNICATION.md`, `CLAUDE.md`.

## Decisions & Rationale

- **Lookup by the snowflake's time instead of Discord's search endpoint**: the
  search index lags (202 "not indexed yet"), while most deletions happen
  seconds after sending. The id's timestamp names the day channel and the
  packet directly; no index in RAM or Redis.
- **No hashes of message ids in packet text**: with the keys in hand a cheap
  hash would reveal every id. Every derived locator (tag, key-id mask, edit
  token) comes out of the scrypt step instead.
- **Honest guarantee on "unreadable without the id"**: the id has little
  entropy, so scrypt makes mass decryption unrealistic but does not make one
  targeted message impossible for someone holding every key. Documented.
- **Key id masked**: the author is never in clear; after an erasure even
  "who wrote when" is gone.
- **One channel per day**: retention deletes a channel in one call (no 14-day
  bulk-delete limit); one webhook message per flush keeps the bot's own rate
  limits free.
- **Retention 30 days by default**, global; chosen by Claude after the user
  left it open ("fais comme tu veux").
- **Erase on guild remove**: nothing of a server Moddy left needs to stay
  readable.
- **Threaded sealing**: scrypt releases the GIL; 4 threads took 2000 records
  from 2.9 s to 0.77 s.

## Known Issues / Follow-ups

- [ ] **Check the Railway PostgreSQL backup retention**: a backup older than an
      erasure still holds the deleted keys (MESSAGE_VAULT.md §8).
- [ ] Create the private storage server, invite Moddy with Manage Channels +
      Manage Webhooks, set `MESSAGE_VAULT_MASTER_KEY` / `MESSAGE_VAULT_GUILD_ID`.
- [ ] Not run against real Discord yet (webhook creation, history scan,
      attachment download, throughput at production volume).
- [ ] No user-facing "delete my history" (e.g. in `/preferences`) yet; the
      backend can already send `{"type": "erase"}` on `moddy:vault`.
- [ ] Master-key rotation is manual.
- [ ] Retention is global (not per server).
- [ ] Pre-existing, unrelated failure:
      `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
      (fails on the base commit too).
