# Custom messages

Moddy posts a message written by a server's staff, and can edit it afterwards
(MDY-231 bot, MDY-232 backend, MDY-233 dashboard). Messages are written on the
dashboard's Messages page only: `/message` (`cogs/custom_messages.py`) answers
with a link to it. The dashboard asks through `moddy:tasks`.

| What | Action (`services/custom_message_actions.py`) |
|---|---|
| Post | `custom_messages.send` |
| Edit | `custom_messages.edit` |
| A click that acts | `custom_messages.press` |

Then `bot.custom_messages` (`services/custom_message_service.py`), the effects
(`services/custom_message_effects.py`) and the rendering
(`utils/custom_message_views.py::layout`).

It is not a module: there is nothing to enable or configure.

## Who may do what

| | Needs |
|---|---|
| The author | **Manage Server**, plus View Channel and Send Messages in the target channel |
| The author, under another name | also **Manage Webhooks** in the channel |
| Moddy, under another name | **Manage Webhooks** in the channel, to post and to edit |
| Moddy, to send | View Channel, Send Messages (Send Messages in Threads in a thread) |
| Moddy, to edit | View Channel, Read Message History |

Channels: text, announcement, voice, stage and threads. Not forums.

**Pings.** A message only pings what its author could ping by writing it:
`@everyone` / `@here` and non-mentionable roles need *Mention Everyone* in the
channel. Mentionable roles and members are pinged.

**What can be edited.** Only a message recorded in `custom_messages`, in the
channel it was posted in. Ticket panels, welcome messages and every other
message of Moddy cannot be rewritten this way. A message found deleted during an
edit gets `deleted_at` and is no longer offered.

## Message format

One JSON document, the same in the database, in a template and in a task
(`core/custommessages/model.py`, unknown keys are refused):

```json
{
  "sender": null,
  "framed": true,
  "accent_color": 5793266,
  "spoiler": false,
  "blocks": [
    {"type": "text", "content": "# Title\nMarkdown and mentions"},
    {"type": "separator", "line": true, "large": false},
    {"type": "gallery", "images": [{"url": "https://…", "description": null, "spoiler": false}]},
    {"type": "section", "texts": ["One to three texts"], "thumbnail": {"url": "https://…"}},
    {"type": "section", "texts": ["…"], "button": {"label": "Open", "url": "https://…", "emoji": null}},
    {"type": "buttons", "buttons": [
      {"label": "Site", "url": "https://…", "emoji": "<:name:id>"},
      {"label": "Rules", "style": "primary", "reply": {"accent_color": null, "blocks": [{"type": "text", "content": "…"}]}}
    ]},
    {"type": "select", "placeholder": "A topic", "options": [
      {"label": "Roles", "description": "", "emoji": null, "reply": {"blocks": [{"type": "text", "content": "…"}]}}
    ]}
  ]
}
```

It is posted as **one Components V2 container**. With `"framed": false`, blocks
stand on their own (as on Discord, outside any frame) and
`{"type": "container", "accent_color", "spoiler", "blocks"}` draws a frame around
some of them, as many times as wanted. A frame never holds another frame, and
the root `accent_color` / `spoiler` are then ignored.

## Another name and picture

`"sender": {"name": "The Baker", "avatar_url": "https://…"}` posts the message
through a webhook. Either half may be empty: Moddy's own is used. Discord refuses
"discord" and "clyde" in a name (`sender_name`).

The webhook (`Moddy Messages`) belongs to Moddy: that is what lets its buttons
work. One per channel, created on first use; a thread uses its parent's.
`custom_messages.webhook_id` remembers it, because only that webhook can edit the
message: once deleted, the message can no longer be edited (`webhook_gone`).
Discord never changes the name or picture of a posted message, so an edit keeps
the stored `sender` whatever it carries.

## Collapsible blocks and "…" menus

The components of [NEXT_COMPONENTS](../guides/NEXT_COMPONENTS.md):

```json
{"type": "collapsible", "items": [
  {"label": "Rules", "description": "", "expanded": false, "blocks": [{"type": "text", "content": "…"}]}
]}
{"menu": [
  {"label": "Docs", "description": "", "emoji": null, "url": "https://…"},
  {"label": "Leave", "danger": true, "reply": {"blocks": [{"type": "text", "content": "…"}]}}
]}
```

A part holds any block but another collapsible; its title and description are
plain text. A **menu is a button** (in a `buttons` row or as a section's
`button`): Discord draws its "…" trigger, so it has no label, emoji or colour.
Each action is a link or a reply; `danger` draws it in red. A visible separator
next to a collapsible is posted without its line (Discord draws one there).
The menu and each of its actions count in the components; the parts do not.

## Buttons and menus that answer and act

A button has **either** a `url` (a link), **or** a `reply` and / or `effects`. The
same goes for every option of a `select` block and every action of a "…" menu.
`disabled: true` greys a button out. `style` (`primary`, `secondary` by default,
`success`, `danger`) colours a button that is not a link.

**`reply`** has the shape of a message (without `sender`), sent **ephemeral** to
whoever clicked, with no ping. It holds any block except a `select`, and only
link buttons: one level, no chain.

**`effects`** are done in order: roles, then the message, then the ticket.

| Effect | Does |
|---|---|
| `{"type": "role", "mode": "toggle", "role_ids": ["…"]}` | gives, removes (`add`, `remove`) or switches 1 to 5 roles |
| `{"type": "message", "channel_id": "…", "content": "…"}` | writes in a channel, with who clicked and on what under it; `{user}`, `{username}`, `{server}` are replaced |
| `{"type": "ticket", "category": "panel_id:category_id"}` | opens a ticket (the `tickets.open` action: every rule of the module applies) |

At most one message and one ticket per click.

What keeps this from being a way around permissions:

- **When posting or editing**, the author must hold Manage Roles and be above the
  role (or own the server), and be able to write in the target channel; Moddy
  too. Only what the edit **adds** is checked, so fixing a text needs nothing more.
- A role with a management or moderation permission is always refused
  (`role_sensitive`), checked **again at every click**: a role may gain
  permissions later.
- The written message never pings everyone, only the members it names, and only
  the roles its author could ping. Names cannot bring markdown or mentions.
  One per minute, per person and per control.
- One click at a time per person and message. A refusal before anything is done
  changes nothing; halfway, the answer says what was done and what was not.

The clicker sees the `reply` with a small line saying what happened, or a card.

The components are `DynamicItem`s (`moddy:msg:btn:<block>:<item>`,
`moddy:msg:sel:<block>`, `moddy:msg:act:<block>:<item>:<action>`). `<block>` is
its index, followed by `.<part>.<inner>` for each level it is nested in: a frame
has a single part, 0 (`1.0.2` is the third block of the frame at index 1).
Nothing is kept in memory: each click reads `custom_messages` by the clicked
message's id, so it survives a restart and always follows the **edited** content.
A message that has lost its row, or that place, answers "no longer a reply here".

| Limit | Value |
|---|---|
| Blocks | 1 to 25 |
| Components in total (containers, buttons and accessories included) | 40, 39 in a reply |
| Characters, all texts together | 3800 |
| Texts in a section | 1 to 3 |
| Section accessory | a thumbnail **or** a button, exactly one |
| Pictures in a gallery | 1 to 10 |
| Buttons in a row | 1 to 5 |
| Options of a menu | 1 to 25, label 100, description 100, placeholder 150 |
| Buttons, options and menu actions that answer or act, per message | 25 |
| Effects of one click | 5, roles per effect 5, text 1500 |
| Sender name | 80 |
| Parts of a collapsible | 1 to 10, title 100, description 100 |
| Actions of a "…" menu | 1 to 8, label 80, description 100 |
| One reply | the same block, component and character limits as a message |
| Button label | 80 |
| Button address / picture address | 512 / 2048, `http://` or `https://` |
| Picture description | 1024 |

`InvalidMessage` carries `code` (`url`, `emoji`, `button_empty`, `text_empty`,
`text_too_long`, `value_too_long`, `section_accessory`, `too_many_components`,
`block_count`, `item_count`, `shape`, `button_action`, `reply_interactive`,
`option_empty`, `too_many_replies`, `title_empty`, `nested_container`,
`effect_incomplete`, `effect_twice`, `sender_name`) and `field`, a path such as
`blocks.2.buttons.0.url`.

## Tables

| Table | Written by | Holds |
|---|---|---|
| `custom_messages` | **bot only** | `message_id` (PK), `guild_id`, `channel_id`, `payload`, `author_id`, `source`, `webhook_id` (null: posted by Moddy itself), `created_at`, `updated_by`, `updated_at`, `deleted_at` |
| `custom_message_templates` | **backend only** | `id` (UUID), `guild_id`, `name` (unique per server), `payload`, `created_by`, `created_at`, `updated_at` |

The bot creates both (`db/base.py`). The backend validates a template
against the same format and limits before storing it.

Privacy: `custom_messages` is part of a user's data export (`author_id`); the
server's messages and templates are server data.

## Contract with the backend

### Task (`moddy:tasks`, signed)

| Type | Payload |
|---|---|
| `custom_message_send` | `actor_id`, `channel_id`, `message`, `locale` (optional) |
| `custom_message_edit` | the same, plus `message_id` |

`actor_id` is the signed-in dashboard user. The bot checks **their** rights in
the channel, exactly as in Discord: the backend's own guild check is not enough.
Ids are strings.

### Result (`moddy:dashboard`)

```json
{"type": "custom_message_send_result", "request_id": "…", "guild_id": 123,
 "ok": true, "data": {"message_id": "…", "channel_id": "…", "url": "https://discord.com/channels/…"}}
```

```json
{"type": "custom_message_send_result", "request_id": "…", "guild_id": 123,
 "ok": false, "error": "bot_perms", "error_info": {}}
```

| `error` | Meaning |
|---|---|
| `guild_not_found`, `actor_not_found`, `channel_unknown` | Moddy cannot find it |
| `member_perms` | The author lacks Manage Server, or cannot write in the channel |
| `bot_perms` | Moddy lacks a permission in the channel |
| `custom_message_invalid_message` | `error_info.problem`, `error_info.field` |
| `custom_message_not_custom` | Not a custom message of that channel |
| `custom_message_message_gone` | Deleted on Discord |
| `custom_message_rejected` | Discord refused the content (`error_info.detail`): picture address, unknown emoji |
| `custom_message_role_unknown`, `_role_sensitive`, `_role_author`, `_role_bot` | A role a button may not give (`error_info.role`, `role_id`, `field`) |
| `custom_message_effect_channel`, `_effect_ticket` | A channel or ticket category a button cannot use (`error_info.field`) |
| `custom_message_webhook_author`, `_webhook_bot`, `_webhook_limit`, `_webhook_gone` | Manage Webhooks missing (author, Moddy), 15 webhooks already, webhook deleted |
| `custom_message_channel_type` | A forum, a category… |
| `custom_message_unavailable` | No database |
| `discord_forbidden`, `discord_not_found`, `discord_error` | Discord refused the call |
| `unavailable`, `unknown_task`, `bot_error` | The bot could not process the task |

## Logs

Module *Server logs*, category *Messages*: `custom_message_send` and
`custom_message_edit` (channel, message id, author, link, text). Every run,
refusals included, is also in `action_runs`, without the message content.

## Tests

`tests/test_custom_messages.py`, and the buttons' templates in
`tests/test_persistent_views.py`.
