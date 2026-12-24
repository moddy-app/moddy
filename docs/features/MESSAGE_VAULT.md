# Message Vault: encrypted, erasable message history for the logs

> Keeps the content of the messages of servers that log deletions or edits
> **outside Moddy's memory**: encrypted, in a private Discord server. A deleted
> or edited message that discord.py no longer has in cache is logged **with its
> content** again. Any server's, user's or member's history can be made
> unreadable in one `DELETE`.
>
> Read this before touching `core/messagevault/`, `services/message_vault_service.py`,
> `cogs/message_vault.py`, `db/repositories/message_vault.py` or the uncached
> paths of `core/serverlogs/listeners/messages.py`.

| | |
|---|---|
| Pure core (keys, records, packets, snowflakes) | [core/messagevault/](../../core/messagevault/) |
| Service (`bot.message_vault`) | [services/message_vault_service.py](../../services/message_vault_service.py) |
| Discord wiring (capture, guild remove) | [cogs/message_vault.py](../../cogs/message_vault.py) |
| Key tables (`bot.db.vault`) | [db/repositories/message_vault.py](../../db/repositories/message_vault.py) |
| Log builders that read it | [core/serverlogs/listeners/messages.py](../../core/serverlogs/listeners/messages.py) |
| Staff command | [staff/commands/dev/vault.py](../../staff/commands/dev/vault.py) (`/dev vault`, `@Moddy d.vault`) |
| Tests | [tests/test_message_vault.py](../../tests/test_message_vault.py) |

---

## 1. Why

discord.py keeps **1000 messages for every server together** (`max_messages`
in `bot.py`). On a bot in many servers that covers seconds to minutes, so a
deleted message almost always reaches `on_raw_message_delete` without its
content, and an uncached edit is not logged at all. A bigger in-memory cache
costs RAM, which is what Moddy cannot afford on Railway (about 1.5 to 3 KB per
cached message).

The vault stores that history **out of the process**, readable by nobody
without the keys, and readable by Moddy only for a message whose id it is
given.

## 2. What it does, end to end

```
on_message / on_raw_message_edit (server logs deletions or edits)
        │  MessageRecord, plaintext, in memory a few seconds
        ▼
flush every MESSAGE_VAULT_FLUSH_SECONDS
        │  keys from PostgreSQL (wrapped) ─ scrypt(message id) ─ AES-256-GCM per record
        ▼
ONE webhook message per (day, shard) in the private storage server
        content "mv1 <first_ms> <last_ms>"  +  attachment packet.bin
        ▼
on_raw_message_delete / on_raw_bulk_message_delete / on_raw_message_edit
        │  the message id gives its creation time → day → channel → packet
        ▼
log with the content + "recovered from Moddy's encrypted message history"
```

- **Who is captured.** Only servers whose `logs` module is on **and** logs
  `message_delete`, `message_edit` or `message_bulk_delete`. Ignored channels
  and ignored actors (roles, bots) of the logs module are not captured. Moddy's
  own messages, webhook messages and system messages are not captured.
- **What is captured.** Author id and username, channel, text (4000 chars max),
  attachment names, sizes and types (not the files: their links die with the
  message), sticker names, replied-to id. Edits are stored as new revisions
  chained to the previous one.
- **When it is read.** Only on the uncached paths: a cached message is logged
  from the cache as before. A message deleted before the next flush is found
  in memory.

## 3. The key hierarchy (crypto-shredding)

Every stored revision is encrypted with a key that needs **all** of:

| Key | One per | Delete it to... |
|---|---|---|
| `K_day` | UTC day of the revision | apply retention (the whole day goes) |
| `K_guild` | server | erase a server |
| `K_user` | user, all servers | erase a user everywhere |
| `K_pair` | (user, server) | erase a user on one server |
| the **message id** | message | (never stored, see § 5) |

Derivation (`core/messagevault/crypto.py`):

```
slow_salt = HKDF(K_day ‖ K_guild, info = "slow-salt" ‖ guild_id ‖ day)
k_slow    = scrypt(message_id, slow_salt, n = 2^log_n, r = 8, p = 1)
tag       = HKDF(k_slow, "tag")[:16]          finds the record inside a packet
kid_mask  = HKDF(k_slow, "kid-mask")[:16]     hides which K_pair row it uses
edit_tok  = HKDF(k_slow, "edit-index")[:16]   Redis key of the latest revision
base      = HKDF(k_slow, "base")
k_record  = HKDF(base ‖ K_user ‖ K_pair, "record-key")
record    = AES-256-GCM(k_record, nonce, payload, aad = "mv1" ‖ tag ‖ key_id ‖ day)
```

Deleting **any one** of the four stored keys makes every record that depends
on it unreadable for good. Nothing has to be found or deleted on Discord: the
packets stay where they are, as noise, until retention deletes their channel.

### Where the keys live

- In PostgreSQL (§ 8), each one **wrapped** (AES-GCM) by a key derived from the
  **master key** (`MESSAGE_VAULT_MASTER_KEY`, an env variable, never in the
  database). A stolen database alone gives no usable key. The wrap
  authenticates the row identity, so a wrapped key copied onto another row
  does not unwrap.
- Users never appear in clear in the key tables: they are a **pseudonym**,
  `HMAC(pepper, user_id)` with a pepper derived from the master key.
- A small LRU of unwrapped keys in memory, cleared **whole** on every erasure.

### Finding the author without writing it down

On a raw deletion Discord gives no author, yet the record key needs `K_user`
and `K_pair`. A record therefore carries a **random key id** (the `K_pair`
row's primary key), **XOR-masked** with `kid_mask`. The `K_pair` row points to
the server and to the user's pseudonym, hence to `K_user`. Once the row is
deleted, the key id leads nowhere: not even "who wrote what, when" survives.

## 4. Erasure: fast, by scope

| Scope | Call | Deletes |
|---|---|---|
| A server | `erase(guild_id=G)` | `K_guild[G]` + every `K_pair` of G |
| A user, every server | `erase(user_id=U)` | `K_user[U]` + every `K_pair` of U |
| A user on one server | `erase(guild_id=G, user_id=U)` | `K_pair[U, G]` |
| A day | retention | `K_day[D]` + the channels of D |

An erasure, in order (`MessageVaultService.erase`):

1. **Memory first.** The erasure gets a generation number; buffered records of
   the scope are dropped; a flush already under way re-checks its records
   against every erasure newer than its snapshot before encrypting (so a key
   re-created after the erasure never encrypts an older message); the key,
   scrypt and packet caches are cleared; matching messages are removed from
   discord.py's own message cache.
2. **Keys.** One transaction deletes the rows and files the erasure in
   `message_vault_erasures`.
3. **Broadcast.** `{"type": "invalidate", ...}` on `moddy:vault`, so any other
   process clears its caches too.

Then everything of that scope is unreadable. New messages get **new** keys,
unless the scope is also **blocked** (`block=True`): then nothing more is
collected (`message_vault_blocks`). Erasing and blocking are two different
things: "forget what you have" vs "never collect again".

Who triggers it:

- `/dev vault erase guild|user|member …` and `block|unblock` (developers).
- The backend / dashboard, through Redis (§ 9).
- **Moddy leaving a server** erases that server (`on_guild_remove`).

## 5. Without the message id

Requirement: someone holding **every key** (database + master key) and the
packets must still not be able to read a message without its id.

**What is guaranteed, honestly.** A message id is not a high-entropy secret:
it is a millisecond timestamp plus ~22 low bits (worker, process, counter). The
packet's own time narrows the timestamp to a few seconds, so an attacker has
roughly 10⁵ to 10⁷ candidate ids per window (the real spread of Discord's
worker / process / counter values is not documented, so this range is an
estimate). With a fast KDF, testing them would take seconds. Hence:

- **scrypt** on the id: every guess costs ~1.5 ms and 1 MiB (`log_n = 10`,
  measured on a 2026 cloud core), and the memory cost limits GPU speed-ups.
- **No shortcut**: the tag, the key-id mask and the edit-index token all come
  **out of** the scrypt step. There are no plain or HMAC hashes of message ids
  anywhere (not in packet texts, not in Redis, not in the logs).

Note that one scrypt guess is per *(server, day)* window, not per message: a
guessed id is checked against every record of that server in the packet at
once. So the cost is "candidates × 1.5 ms" **per server per window**: minutes
to hours of one core for one server's few seconds, years for a mass decryption.
**A targeted message is still recoverable by a very determined attacker who
holds every key; a mass decryption is not realistic.** Raising
`MESSAGE_VAULT_SCRYPT_LOG_N` multiplies both the attacker's and Moddy's cost.

Also: the id is not secret from everyone. Members who can see the channel can
copy it, and the deletion log shows it. The protection is against people
**outside** the server.

## 6. Storage on Discord

- A **private server** (`MESSAGE_VAULT_GUILD_ID`) where Moddy alone has
  access. The bot needs **Manage Channels** and **Manage Webhooks** there.
  Nobody else should be able to read it (the data is encrypted anyway, but
  defence in depth).
- **One channel per (day, shard)**, `vault-YYYY-MM-DD-<shard>`, created by the
  bot with a webhook (token wrapped in `message_vault_channels`). One webhook
  message per flush per channel: its limits are the webhook's, not the bot's.
  Retention deletes a whole channel in one call, which also avoids Discord's
  "bulk delete only for messages under 14 days old" limit.
- **Shards** (`MESSAGE_VAULT_SHARDS`, server id modulo N) add channels and
  webhooks if one webhook ever cannot keep up. `retention × shards` is capped
  at 450 (Discord allows 500 channels per server).
- **Packet** (`core/messagevault/packet.py`): text `mv1 <first_ms> <last_ms>`, the
  only plaintext (time, which the message timestamp already shows), plus
  `packet.bin`:

  ```
  "MVP1" | log_n u8 | r u8 | p u8 | day ordinal u32 | count u32
  count × ( tag[16] | masked key id[16] | sealed length u32 | nonce ‖ AES-GCM ciphertext )
  ```

  Records are **shuffled**. A packet over 8 MiB is split. The scrypt
  parameters travel with the packet, so changing the cost never breaks older
  packets (but see § 10 about the edit index).
- **Record payload** (`core/messagevault/records.py`, inside the ciphertext): JSON,
  zlib-compressed from 256 bytes, with channel, author id/name/bot flag, text,
  attachments, stickers, reply, kind (`create` / `edit`), locator time and the
  previous revision's time.

### Lookup without an index

The id's creation time is the **locator** of the original. Edits have their
edit time as locator and are filed by that time (day key and channel of the
edit day). A lookup (`recover`):

1. Buffered or in-flight records (not posted yet): answered from memory.
2. `edit_tok` → Redis `mv:e:<hex>`: the latest revision's time, if any.
3. `GET` up to 25 messages of the day's channel after `locator − 2 s`; keep the
   packets whose range contains the locator; download, find `tag`, unmask the
   key id, fetch `K_pair` → `K_user`, decrypt.
4. For an edit's "before", walk back through `prev_ms` until a revision older
   than the edit.

Downloaded packets stay in a small LRU (6 packets, 24 MiB max): a purge of 100
messages hits the same few packets.

## 7. Configuration

| Variable | Default | Meaning |
|---|---|---|
| `MESSAGE_VAULT_MASTER_KEY` | (unset) | 32 bytes, base64 or hex. **Off when unset.** |
| `MESSAGE_VAULT_GUILD_ID` | (unset) | Private storage server. **Off when unset.** |
| `MESSAGE_VAULT_RETENTION_DAYS` | 30 | Days a message stays recoverable (1 to 400). |
| `MESSAGE_VAULT_SHARDS` | 1 | Storage channels per day (1 to 8). |
| `MESSAGE_VAULT_FLUSH_SECONDS` | 5 | Buffer → packet interval (2 to 60). |
| `MESSAGE_VAULT_SCRYPT_LOG_N` | 10 | scrypt cost, 2^N × 1 KiB of memory per call (8 to 16). |

Generate the master key once:
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.

- **Losing the master key loses the whole history** (nothing unwraps).
- **Rotating it** needs a re-wrap of every row (unwrap with the old one, wrap
  with the new one) and of the webhook tokens. Not automated yet.
- Retention: 30 days by default, chosen as a balance between "a moderator
  wants to see what someone deleted weeks later" and data minimisation (GDPR
  storage limitation). It is global, not per server, for now.

## 8. Database (keys only)

Created by `db/base.py::_init_message_vault_tables`:

| Table | Columns | Notes |
|---|---|---|
| `message_vault_day_keys` | `day` PK, `wrapped`, `created_at` | deleted by retention |
| `message_vault_guild_keys` | `guild_id` PK, `wrapped`, `created_at` | deleted by a server erasure |
| `message_vault_user_keys` | `user_pseudo` PK, `wrapped`, `created_at` | deleted by a user erasure |
| `message_vault_pair_keys` | `key_id` PK, `guild_id`, `user_pseudo`, `wrapped`, `created_at`, UNIQUE (`guild_id`, `user_pseudo`) | index on `user_pseudo` |
| `message_vault_blocks` | (`guild_id`, `user_pseudo`) PK, `created_at` | `guild_id = 0`: every server; empty `user_pseudo`: every user |
| `message_vault_channels` | (`day`, `shard`) PK, `channel_id`, `webhook_id`, `webhook_token` (wrapped) | storage channels |
| `message_vault_erasures` | `id`, `scope`, `guild_id`, `user_pseudo`, `source`, `requested_by`, `created_at` | audit, never read by the bot |

All keys are 32 random bytes; key ids 16 random bytes.

### Backups: the one thing that can defeat crypto-shredding

A **PostgreSQL backup still holds the keys deleted after it was taken.**
Whoever restores it (with the master key) can read the erased history again,
as long as the packets are still on Discord (they are, until retention). So an
erasure is complete only once every backup older than it has expired, or:

- keep the backup retention of these tables short and known, and state
  "erased now, and gone from backups after N days";
- or exclude the `message_vault_*_keys` tables from backups (losing them in a
  disaster only loses the history, which is acceptable for logs).

The Railway backup settings of the database were **not checked** when this was
written: do it before relying on erasure for a GDPR request.

## 9. Redis contract (`moddy:vault`)

Pub/Sub channel, JSON messages, subscribed in `bot._listen_pubsub`:

| `type` | Sent by | Fields | Effect |
|---|---|---|---|
| `erase` | backend / dashboard | `guild_id`, `user_id` (one or both, strings or ints), `block` (bool), `source` (≤ 40 chars), `requested_by` | runs `erase(...)` |
| `invalidate` | the bot after an erasure | `guild_id`, `user_id`, `origin` | other processes drop buffers and caches |
| `blocks` | the bot after an unblock | `origin` | other processes reload the blocks |

A message whose `origin` is the receiving process is ignored. An `erase`
without scope is refused (logged).

Plain keys: `mv:e:<32 hex>` = time (ms) of a message's latest revision,
expiring after the retention period. The key is derived from the slow key: it
reveals nothing and cannot be computed without the message id.

## 10. Failure behaviour (rule 13)

| Failure | Effect |
|---|---|
| Env unset / invalid master key | Vault off, logs as before (logged once at start). |
| PostgreSQL down at flush | The batch is re-queued, dropped after 3 attempts (`dropped` counter). |
| Webhook / Discord down | Same; a deleted channel or webhook is forgotten and re-created. |
| PostgreSQL / Discord down at lookup | `recover` returns `None`: the log says "content unknown" as before. |
| Redis down | No edit index: a lookup returns the **original** text instead of the latest edit; erasure broadcasts are skipped. |
| Buffer over 20 000 records | New captures dropped and counted. |
| Crash | The few seconds of buffer are lost. |
| scrypt cost changed | Old packets still read (params in the header); edit-index entries written with the old cost are no longer found (fallback to the original), until they expire. |

## 11. Costs

Measured in a 4-core cloud container (Railway will differ):

- **CPU**: ~1.5 ms of scrypt per captured revision at `log_n = 10`, spread over
  4 threads (scrypt releases the GIL): 2000 records sealed in 0.77 s.
- **RAM**: the buffer (seconds of messages), the key LRUs (≤ 5000 entries
  each), 6 cached packets (≤ 24 MiB), 1 MiB per running scrypt.
- **Discord**: one webhook message per flush per (day, shard); one `GET`
  history and one attachment download per lookup (fewer with the packet cache).
- **Storage**: ~300 bytes per record (2000 short messages = 600 KiB).

## 12. Known limits and follow-ups

- Attachments: only names and sizes (the files themselves are not kept).
- Retention is global; a per-server setting would need per-server day keys.
- No user-facing "delete my history" command yet: erasures go through
  `/dev vault` or the backend event. A `/preferences` entry is a natural next
  step.
- Master-key rotation is manual (§ 7).
- Single bot process assumed for the buffer; the Redis broadcast is there for
  more.
- Bulk deletions recover at most 100 messages (each costs a scrypt).
- Whether storing encrypted data on Discord this way is fully in line with
  Discord's developer policy was not confirmed; no rule against it was found.
