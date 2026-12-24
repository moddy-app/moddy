# Recruitment

Staff recruitment (MDY-196): a server publishes its open positions in one
announcement, members apply on a form of the website, each application becomes a
post in the position's forum, and recruiters accept or refuse it from Discord or
from the dashboard. It works like [sanction appeals](SANCTION_APPEALS.md).

It is **not** [Member Applications](MEMBER_APPLICATIONS.md), which reviews
Discord's "Apply to Join" requests.

## Where the code lives

| File | Content |
|---|---|
| `core/recruitment/rules.py` | Pure rules: limits, config normalisation, answers, permissions |
| `modules/recruitment.py` | Module: `CONFIG_SCHEMA`, announcement kept in step with the config |
| `services/recruitment_service.py` | Announcement, submission, decision, web tasks, purge |
| `services/recruitment_actions.py` | Actions `recruitment.apply` and `recruitment.decide` |
| `db/repositories/recruitment.py` | Tables |
| `utils/recruitment_views.py` | Announcement, forum post, DMs, decision modal (persistent) |
| `modules/configs/recruitment_config.py` | `/config` screens |
| `cogs/recruitment.py` | `/recruitment` and the retention purge (every 6 h) |

The module is active as soon as it has one position.

## Roles

| Role | Set where | May |
|---|---|---|
| Members with **Manage Server** | Discord | Everything, and they alone choose the administrator roles |
| **Administrator roles** (`admin_role_ids`) | Module | All module permissions: configure (`/recruitment`, dashboard), see and decide every application |
| **Recruiter roles** (`reviewer_role_ids`) | Per position | See and decide the applications of that position |
| **Roles to mention** (`ping_role_ids`) | Per position | Pinged on each new application, nothing else |

`rules.is_admin()` and `rules.can_review()` are the only checks, called again on
every button press, modal submit and web task. Mention and recruiter roles also
need to see the forum: that is the server's own channel permissions.

## Path of an application

1. The member picks a position on the announcement (buttons or a select) and
   gets their link, `moddy.app/job/<server>/<slug>/<member>`.
2. The website asks the backend, which asks the bot (`recruitment_state`). Only
   the signed-in account named in the link is served.
3. On send (`recruitment_submit`) the bot checks again: module active, position
   open, no pending application, same form version, valid answers.
4. The application is claimed in the database (a partial unique index allows one
   `draft`/`pending` row per member and position), then posted in the forum with
   the candidate, id, avatar, position, date, status and the answers. If Discord
   refuses the post, the row is deleted and the page keeps the answers.
5. A recruiter presses **Accept** or **Refuse** (modal with a reason), or does it
   on the dashboard (`recruitment_decide`). The `pending → accepted/refused`
   update is atomic: an application is never decided twice.
6. When the position gives a role on acceptance, the role is added **first**. If
   Discord refuses, the application stays pending.
7. The post is redrawn and the candidate is told by DM and e-mail (server,
   position, decision, reason). The DM has a button to the application page. When the DM does not arrive, the post says so.

Closing or deleting a position keeps its applications. A closed position takes
no new application and the announcement updates itself.

## Questions

Sections (steps of the form) hold questions of type `short`, `long`, `number`,
`yes_no`, `single` or `multiple`, each required or not. The form `version` is a
hash of what is asked: if it changed while the member was writing, the page asks
them to start again.

## Stored config

`guilds.data.modules.recruitment`:

```
channel_id            announcement channel
panel                 {title, description, color, image_url, style "buttons"|"select",
                       button_label, placeholder}
positions[]           {id "p_xxxxxxxx", slug, name, description, conditions, places,
                       open, listed, forum_channel_id, ping_role_ids, reviewer_role_ids,
                       accepted_role_id, sections[{title, description,
                       questions[{label, type, required, choices}]}]}
admin_role_ids
retention_days        30 | 90 | 180 (default) | 365 | 0 (keep)
```

`slug` is set once, so a link keeps working after a rename. The order of
`positions` is the display order.

| Limit | Value |
|---|---|
| Positions / sections per position / questions per section / choices | 10 / 5 / 5 / 10 |
| Roles per list | 5 |
| Name / description / conditions / places | 45 / 200 / 1000 / 999 |
| Section title / description, question, choice | 45 / 200, 100, 80 |
| Short answer / long answer / decision reason | 200 / 1000 / 1000 |

`places` is information shown to members: it closes nothing by itself. There is
no delay before applying again after a decision.

## Data

| Table | Content |
|---|---|
| `recruitment_applications` | One row per application; `form` is a snapshot of the position, the questions, the answers and the member |
| `recruitment_panels` | Channel and message of each server's announcement |

The purge deletes **decided** applications older than `retention_days`. It does
not delete forum posts.

## Website and dashboard contract

Tasks on the signed stream `moddy:tasks`, answered on `moddy:dashboard` as
`<task>_result` with the same `request_id`.

| Task | Parameters |
|---|---|
| `recruitment_state` | `user_id`, `slug` |
| `recruitment_submit` | `user_id`, `slug`, `version`, `answers` (one list per step; an answer is a text or a list of texts) |
| `recruitment_decide` | `user_id`, `application_id`, `accept`, `reason` |
| `recruitment_access` | `user_id` → `{admin, manage_guild, positions, guild}` |

`state` is one of `open`, `closed`, `pending`, `accepted`, `refused`,
`not_member`, `not_found`.

Error codes: `inactive`, `closed`, `already_pending`, `form_changed`,
`invalid_answers`, `forum_unavailable`, `post_failed`, `not_member`,
`application_not_found`, `not_reviewer`, `already_decided`, `role_unavailable`,
`member_left`, `role_refused`, `unavailable`.

The bot alone knows the members' roles, so the backend asks it for
`recruitment_access` before showing any application to someone without Manage
Server.

## Bot permissions

Per channel: view and send in the announcement channel; view, create posts and
send in threads in each forum (see `channel_requirements` in the module). Nothing
server-wide is required by the module. A position that gives a role on acceptance
needs **Manage Roles** and a role below Moddy's: it is checked when accepting, and
the application stays pending if it fails.
