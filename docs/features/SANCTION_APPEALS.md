# Sanction appeals

Module `sanction_appeals` (MDY-216). A sanctioned member asks for their
sanction to be lifted from the private message that announced it; the server's
team decides from a forum post.

It covers sanctions given **by hand** (`/ban`, `!ban`, dashboard). Automod
sanctions keep their own appeal flow (`case_appeals`, `utils/appeal_views.py`).

## The member's side

1. The sanction DM carries an **Appeal** button when the module is active and
   the sanction type is one the server picked.
2. The button opens the form: up to 5 steps of up to 5 questions, one modal per
   step, then a recap where any step can be edited before sending.
3. One open appeal per case. After a refusal, a new one is possible
   **30 days** later, announced by one reminder DM.
4. Clicking **Appeal** again after a decision answers with that decision (and a
   fresh invite for a lifted ban). A banned member may share no server with
   Moddy and never receive the decision DM.

## The staff's side

- The post opens in the configured forum with the member, case, moderator and
  reason; the answers follow. Ping roles are mentioned.
- **Accept**, **Refuse**, **Refuse with a reason**: Ban Members (or
  Administrator), or one of the reviewer roles.
- Accept: the ban or timeout is lifted on Discord **first**. If Discord refuses,
  the appeal stays pending. Then the case is revoked (a warning: only that one),
  the member is told and, for a ban, invited back (single use, 7 days).
- Refuse: the member is told, with the reason if one was written.
- When the decision DM cannot be delivered, the post says so and gives the
  invite to pass on.

## Sanction DM order

A banned or kicked member often shares no server with Moddy any more, so **the
DM of a ban or a kick is sent before the action** (with or without this module)
and deleted if Discord then refuses it. Mutes and warnings are still announced
after.

Bans made directly in Discord's own interface send no DM, hence no button.

## Configuration (`guilds.data.modules.sanction_appeals`)

```json
{
  "forum_channel_id": 123,
  "sections": [{"title": "Your sanction", "questions": ["What happened?"]}],
  "reviewer_role_ids": [],
  "ping_role_ids": [],
  "sanction_types": ["ban"]
}
```

`sanction_types`: any of `ban`, `mute`, `warn` (default `ban`). Limits: 5
sections, 5 questions each, title 45 characters, question 100, answer 1000,
10 reviewer roles, 5 ping roles.

Bot permissions: **Ban Members**; **Timeout Members** when `mute` is appealable;
view, send and send in threads in the forum.

## Data

Table `sanction_appeals`: `case_id`, `sanction_id`, `guild_id`, `user_id`,
`status` (`draft` / `pending` / `accepted` / `refused`), `form` (JSON: questions,
answers and a snapshot of the sanction), forum post ids, decision, reason,
`next_appeal_at`, `reminder_sent`. A unique partial index keeps one open appeal
per case. Drafts never sent are purged after 7 days.

Openings and decisions are written on the case timeline (`comment` events with
`payload.kind` = `appeal_opened` / `appeal_accepted` / `appeal_refused`).

## Code

| File | Role |
|---|---|
| `modules/sanction_appeals.py` | Config, limits, who may decide |
| `modules/configs/sanction_appeals_config.py` | `/config` panel |
| `services/sanction_appeal_service.py` | Every rule: eligibility, submit, decide, reminders |
| `services/sanction_appeal_actions.py` | `sanction_appeals.submit` / `.decide` |
| `utils/sanction_appeal_views.py` | Form, post, buttons, DMs |
| `db/repositories/sanction_appeals.py` | SQL |
| `cogs/sanction_appeals.py` | Reminder loop |

## Backend and dashboard

The backend validates the module config and serves the appeals read-only
(`docs/SANCTION_APPEALS.md` in `website-backend`, MDY-217). The dashboard has the
config page and the list of appeals, and shows the appeal on its case page
(MDY-218). Neither can accept or refuse an appeal: only the bot lifts a sanction.
