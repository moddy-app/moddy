# Custom messages

Moddy posts a message written by a server's staff, and can edit it afterwards
(MDY-231 bot, MDY-232 backend, MDY-233 dashboard). Two entry points, one path:

- `/message send` and `/message edit` (`cogs/custom_messages.py`);
- the dashboard Messages page, through `moddy:tasks`.

Like every command, `/message` also works as `!message send|edit`: the answer is
behind an *Open* button, a message is given by its link and a template by its name.

Both end in the actions `custom_messages.send` / `custom_messages.edit`
(`services/custom_message_actions.py`), then `bot.custom_messages`
(`services/custom_message_service.py`). The message is rendered by
`utils/custom_message_views.py::layout`.

It is not a module: there is nothing to enable or configure.

## Who may do what

| | Needs |
|---|---|
| The author | **Manage Server**, plus View Channel and Send Messages in the target channel |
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

It is posted as **one Components V2 container**.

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
The menu and each of its actions count in the 30 components; the parts do not.

## Buttons and menus that answer

A button has **either** a `url` (a link) **or** a `reply`; every option of a
`select` block has a `reply`. A reply is a container of its own
(`accent_color`, `spoiler`, `blocks`), sent **ephemeral** to whoever clicked,
with no ping. It holds any block except a `select`, and only link buttons: one
level, no chain. `style` (`primary`, `secondary` by default, `success`,
`danger`) colours a reply button.

The components are `DynamicItem`s (`moddy:msg:btn:<block>:<item>`,
`moddy:msg:sel:<block>`, `moddy:msg:act:<block>:<item>:<action>`; the preview
of `/message` adds the draft id; inside a collapsible `<block>` is
`<block>.<part>.<inner>`). Nothing
is kept in memory: each click reads `custom_messages` by the clicked message's
id, so it survives a restart and always answers with the **edited** content. A
message that has lost its row, or that place, answers "no longer a reply here".

| Limit | Value |
|---|---|
| Blocks | 1 to 25 |
| Components in total (container content, buttons and accessories included) | 30 |
| Characters, all texts together | 3800 |
| Texts in a section | 1 to 3 |
| Section accessory | a thumbnail **or** a button, exactly one |
| Pictures in a gallery | 1 to 10 |
| Buttons in a row | 1 to 5 |
| Options of a menu | 1 to 25, label 100, description 100, placeholder 150 |
| Replies in a message (buttons + options + menu actions) | 25 |
| Parts of a collapsible | 1 to 10, title 100, description 100 |
| Actions of a "…" menu | 1 to 8, label 80, description 100 |
| One reply | the same block, component and character limits as a message |
| Button label | 80 |
| Button address / picture address | 512 / 2048, `http://` or `https://` |
| Picture description | 1024 |

`InvalidMessage` carries `code` (`url`, `emoji`, `button_empty`, `text_empty`,
`text_too_long`, `value_too_long`, `section_accessory`, `too_many_components`,
`block_count`, `item_count`, `shape`, `button_action`, `reply_interactive`,
`option_empty`, `too_many_replies`, `title_empty`) and `field`, a path such as
`blocks.2.buttons.0.url`.

## `/message`

- `/message send [channel] [template]`: without a template, a Modal V2 (text,
  picture link, button label and link, colour) then an ephemeral preview. With a
  template, the preview directly. The channel defaults to the current one.
- `/message edit message [template]`: `message` is picked from the list or
  pasted (link or id). The preview shows the stored content, or the template.

Nothing is posted before **Send** / **Save** is pressed. A message the modal can
hold entirely has an **Edit** button; a richer one (several texts, sections…)
offers its texts one by one, the rest being edited on the dashboard.

The preview is persistent: the draft is in `custom_message_drafts`, the buttons
are `DynamicItem`s (`moddy:msg:{send,edit,drop,text}:<draft id>`) registered by
`CustomMessagePersistence`. Only its author can use them, and Manage Server is
checked again at each click. Drafts older than a day are deleted.

## Tables

| Table | Written by | Holds |
|---|---|---|
| `custom_messages` | **bot only** | `message_id` (PK), `guild_id`, `channel_id`, `payload`, `author_id`, `source` (`command` / `dashboard`), `created_at`, `updated_by`, `updated_at`, `deleted_at` |
| `custom_message_templates` | **backend only** (the bot reads) | `id` (UUID), `guild_id`, `name` (unique per server), `payload`, `created_by`, `created_at`, `updated_at` |
| `custom_message_drafts` | bot only | `/message` composer, deleted within a day |

The bot creates all three (`db/base.py`). The backend validates a template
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
| `custom_message_channel_type` | A forum, a category… |
| `custom_message_unavailable` | No database |
| `discord_forbidden`, `discord_not_found`, `discord_error` | Discord refused the call |
| `unavailable`, `unknown_task`, `bot_error` | The bot could not process the task |

## Logs

Module *Server logs*, category *Messages*: `custom_message_send` and
`custom_message_edit` (channel, message id, author, link, text). Every run,
refusals included, is also in `action_runs`, without the message content.

## Tests

`tests/test_custom_messages.py`, and the composer's items in
`tests/test_persistent_views.py`.
