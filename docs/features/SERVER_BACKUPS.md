# Server backups

`/backup` (`/sauvegarde` in French) saves the structure of a server, and applies it
there or on another server. People read "apply", never "restore": the backup often comes
from another server. (`restore` stays in the code, the action ids and the dashboard contract.)

## The path

One command, one private message updated in place. The buttons sit under the container;
each screen has one main action and a way back.

| Screen | Leads to |
|---|---|
| **Home** | a menu of the backups, *New backup* (modal: name, what to save), *Use a code* (modal), *discord.new link* |
| **A backup** | its content and code; *Apply here* (owner), *Delete* (asks first) |
| **What will change** | what is created / changed / deleted; *Apply*, *Options* (what to apply, keep or delete the rest) |
| **Confirmation** (modal) | every action by name, and the server name to type |
| **Checklist** | one line per step while it runs, with *Stop*; then the same lines with the result: *Try again* or *Resume* (same options), *Go back to before* |

A code entered by the owner goes straight to *What will change*. The checklist looks like
Brocoli's (`utils/step_icons.py`): no accent while it runs, a refusal is written under its step.
A button has an icon only when one clearly fits: *Apply here*, *Use a code* and *Stop* have none yet.

## Files

| Piece | File |
|---|---|
| Pure core | `core/serverbackup/` (`elements`, `code`, `snapshot`, `template`, `plan`, `remap`) |
| Service (`bot.backups`) | `services/server_backup_service.py` |
| Actions | `services/backup_actions.py` |
| Command, loop, dashboard tasks | `cogs/server_backups.py` |
| Cards and modals | `utils/backup_views.py` |
| Tables | `guild_backups`, `guild_backup_assets`, `guild_backup_jobs` (`db/repositories/backups.py`) |

## What is saved

Roles, channels, channel permissions, server settings, emojis, stickers, Moddy modules.
Pictures are stored with the backup (25 MB at most). Modules only go with a **full**
backup, and are only restored with everything else: their configuration points at roles
and channels. `social_notifications` and `bot_customization` are never exported, nor is
a module a mini-bot runs.

Not saved: messages, members and their roles, bans, invites, webhooks, integrations,
channels Moddy cannot see (the card says how many).

**Code**: 16 characters, valid on any server. Whoever holds it reads the structure, so it
is never written in the logs. Limits: 3 manual backups per server, 15 with Premium. No expiry.
Backups made by Moddy Manage are not importable.

## Applying

1. Everything is selected and nothing is deleted by default. *Options* changes both:
   `replace` also deletes what the backup does not have.
2. Moddy computes a *plan* and shows it. Nothing has changed yet.
3. A modal lists every action and asks for the server name.
4. The plan is computed again: if the server moved since (different `digest`), nothing
   runs and the new plan is shown.
5. An automatic backup is made. **Without it, nothing is applied.** One is kept per server;
   *Go back to before* applies it with `replace`.
6. `steps_of(plan)`: deletions that make room → roles → emojis → channels (with their
   permissions, so a private channel is never public for a moment) → permissions → settings →
   stickers → modules (ids remapped) → the other deletions.

Rules:

- Exporting needs *Administrator*. Applying is for the **server owner** only; the check
  is in the service, so no surface avoids it.
- Matching is by id, then by name: running the same backup twice changes nothing.
- Never touched: roles above Moddy, managed roles, channels Moddy cannot see, channels
  Community requires. Moddy only grants permissions it holds.
- One refusal costs one step and is reported. Too much rate limiting stops the run.
- *Stop* (owner only, `BackupService.stop`) acts between two actions: the one in progress has
  15 s to finish (`STOP_GRACE`), longer means it waits for a rate limit. What is done stays, the
  status is `stopped`, and *Resume* previews what is left. The button carries the job id, so an
  old message never stops a later run; the click also renews the token that updates the message.
- A restart cuts a restoration short: the sweeper (60 s) marks it `interrupted` and tells
  the owner. Running the same backup again finishes it.

## Discord templates (`discord.new`)

What Discord allows ([Guild Template](https://docs.discord.com/developers/resources/guild-template)):

- With *Manage Server*, a bot can create, synchronise, rename, describe and delete the
  template of a server. **One template per server.**
- The content is **always a copy of the server**, taken by Discord. The API only takes a
  name and a description: neither the content nor the code can be chosen. For a made-to-measure
  template, arrange a server, publish its link, and do not synchronise it afterwards.
- Anyone can read a template from its code.
- An app can no longer create a server, and no endpoint applies a template to an existing
  one. Moddy does the latter itself: `core/serverbackup/template.py` turns the template into a snapshot.
- A template holds no emoji, sticker, picture, module or per-member permission.

A **full** manual backup also creates or synchronises the template and shows the link. A
refusal never costs the backup. The link is public and always shows the last synchronised
state: it is not tied to one backup. The *discord.new link* screen manages it.

## Dashboard contract

Tasks on the signed `moddy:tasks` stream (`type`, `guild_id`, `payload`). The payload always
has `actor_id`, and may have `request_id` and `locale`. The bot applies the same checks as in Discord.

| Type | Payload | `data` |
|---|---|---|
| `backup_create` | `name`, `elements` | `ref`, `code`, `kind`, `name`, `server`, `elements`, `counts`, `left_out`, `template` |
| `backup_preview` | `code`, `elements`, `replace` | `digest`, `elements`, `replace`, `blockers`, `warnings`, `actions`, `reorder`, `skipped` |
| `backup_restore` | as preview + `confirm_name`, `digest` | `job_id`, `status`, `total` |
| `backup_stop` | `job_id` | empty; the end comes with `backup_restore_finished` |
| `backup_delete` | `code` | empty |
| `backup_template`, `backup_template_publish` | none | `template` (`code`, `name`, `description`, `uses`, `updated_at`, `outdated`) or null |
| `backup_template_edit` | `name`, `description` (both replace the current ones) | `template` |
| `backup_template_delete` | none | empty |

`code` accepts a backup code, a `b.<uuid>` reference, or a `discord.new` link. The list is
read from `guild_backups`; never send `snapshot` to the browser.

Answers on `moddy:dashboard`:

- `<type>_result`: `guild_id`, `request_id`, `ok`, then `data` or `error` + `error_info`
  (`error` is a key of `actions.reasons`, or `guild_not_found`, `actor_not_found`,
  `unavailable`, `unknown_task`, `bot_error`).
- `backup_progress`: `guild_id`, `job_id`, `step`, `done`, `total`.
- `backup_restore_finished`: `guild_id`, `status` (`done`, `partial`, `failed`,
  `stopped`, `interrupted`), `report`, `safety_code`.

## Logs

`server.backup_create`, `server.backup_restore`, `server.backup_delete`.
