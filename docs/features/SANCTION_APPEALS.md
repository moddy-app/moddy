# Sanction appeals

Module `sanction_appeals` (MDY-216). A sanctioned member asks for their
sanction to be lifted from the private message that announced it; the server's
team decides from a forum post.

It covers sanctions given **by hand** (`/ban`, `!ban`, dashboard). Automod
sanctions keep their own appeal flow (`case_appeals`, `utils/appeal_views.py`).

## The member's side

1. The sanction DM carries an **Appeal** link when the module is active and the
   sanction type is one the server picked. It opens
   `https://moddy.app/appels/<server id>/<member id>`. A banned member shares no
   server with Moddy, so nothing on this side relies on Discord interactions.
2. The page asks them to sign in with Discord and only serves the account named
   in the link (the two ids are public).
3. The form is shown one step at a time (up to 5 steps of up to 5 questions),
   then a review where any step can be edited, then a confirmation page.
4. One open appeal per case. After a refusal, a new one is possible
   **30 days** later, announced by one reminder.
5. The same link shows where the appeal stands: pending, refused (reason and
   next date) or accepted (with the invite for a lifted ban).

### Being told of the decision

The decision and the reminder are sent as a DM **and** as an e-mail to the
address of the Discord account (`platforms=(DISCORD, EMAIL)`): a banned member
usually gets no DM. The bot writes a pending `email` delivery; the backend
sends it (`app/notifications_worker.py`), which needs `RESEND_API_KEY` and
`NOTIFICATION_EMAIL_FROM` there and an address stored for the user (kept when
they sign in on the website, which appealing requires). The page shows the
decision in every case.

## The web contract

```
site  ->  backend  GET/POST /appeals/{guild_id}/{user_id}   (session = user_id)
backend  ->  bot   moddy:tasks  sanction_appeal_state | sanction_appeal_submit
bot  ->  backend   moddy:dashboard  <task>_result, same request_id
```

The bot owns every rule (`SanctionAppealService.handle_web_task`); the backend
only proves who is asking. `submit` payload: `user_id`, `reference`, `version`,
`answers` (one list per step). `version` is a hash of the questions: answers
given to an older form are refused (`form_changed`). The server's name is only
revealed to someone with a case there.

## The staff's side

- The post opens in the configured forum with the member, case, moderator and
  reason; the answers follow. Ping roles are mentioned.
- **Accept**, **Refuse**, **Refuse with a reason**: Ban Members (or
  Administrator), or one of the reviewer roles.
- Accept: the ban or timeout is lifted on Discord **first**. If Discord refuses,
  the appeal stays pending. Then the case is revoked (a warning: only that one),
  the member is told and, for a ban, invited back (single use, 7 days). The
  invite is also kept on the appeal for the page.
- Refuse: the member is told, with the reason if one was written.
- When the decision DM cannot be delivered, the post says so and gives the
  invite to pass on.

## Sanction DM order

A banned or kicked member often shares no server with Moddy any more, so **the
DM of a ban or a kick is sent before the action** (with or without this module)
and deleted if Discord then refuses it. Mutes and warnings are still announced
after.

Bans made directly in Discord's own interface send no DM, hence no link.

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
per case. `draft` only exists while an appeal is being posted; leftovers are
purged after 7 days.

Openings and decisions are written on the case timeline (`comment` events with
`payload.kind` = `appeal_opened` / `appeal_accepted` / `appeal_refused`).

## On the case screens

Everything goes through `utils/case_appeals.py`, for these appeals and those of
automod sanctions (`case_appeals`) alike.

| Screen | What it shows |
|---|---|
| `/cases`, `!case` | "Appeal" section: status, date, who decided, link to the forum post, reason. The appeal events are not listed as comments |
| `/mycases` | Same section without the moderator nor the forum link, and a button to the appeal page (`SanctionAppealService.case_link`), also to send a first appeal |
| `/mod case view` | Same section, and named lines in the timeline |
| Case lists | Status of the latest appeal (`appeal_status`), and an "Appeal" filter |

`db.list_case_appeal_summaries(case_id)` reads both tables; a failed read hides
the section, never the case.

## Code

| File | Role |
|---|---|
| `modules/sanction_appeals.py` | Config, limits, who may decide |
| `modules/configs/sanction_appeals_config.py` | `/config` panel |
| `services/sanction_appeal_service.py` | Every rule: eligibility, submit, decide, reminders |
| `services/sanction_appeal_actions.py` | `sanction_appeals.submit` / `.decide` |
| `utils/sanction_appeal_views.py` | Forum post, staff buttons, DMs |
| `utils/case_appeals.py` | The appeals on the case screens |
| `bot.py` (`_process_appeal_task`) | The appeal page's requests |
| `db/repositories/sanction_appeals.py` | SQL |
| `cogs/sanction_appeals.py` | Reminder loop |

## Backend and dashboard

The backend validates the module config and serves the appeals read-only
(`docs/SANCTION_APPEALS.md` in `website-backend`, MDY-217). The dashboard has the
config page and the list of appeals, and shows the appeal on its case page
(MDY-218). Neither can accept or refuse an appeal: only the bot lifts a sanction.

The member's page lives in the `Website` repository (`site/site/appeals.html`,
`site/src/pages/appeal-page.ts`), served for `/appels/*` by a rewrite in both
`vercel.json`. It loads no analytics, its address holds Discord ids.

Settings: `MODDY_WEBSITE_URL` (default `https://moddy.app`) is the base of the
link. Deploy the bot, the backend and the website together: the link of a DM
opens a page that needs all three.
