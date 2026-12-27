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
| `core/recruitment/requirements.py` | Pure: the conditions of a position and their evaluation |
| `services/recruitment_requirements.py` | Collects what Moddy knows about a member |
| `services/recruitment_actions.py` | Actions `recruitment.apply`, `withdraw`, `decide` |
| `db/repositories/recruitment.py` | Tables |
| `utils/recruitment_views.py` | Announcement, forum post, DMs, decision modal (persistent) |
| `modules/configs/recruitment_config.py` | `/config` screens |
| `cogs/recruitment.py` | `/recruitment`, closing by date (5 min), expiry and retention purge (6 h) |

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

Nobody decides their own application (`self`). On a position with a grade,
those who may manage that grade in the staff hierarchy also handle it. A role or
grade handed out on acceptance can only be chosen by someone above it
(`staff_role_above_you`: server owner, or Manage Roles with a higher top role),
checked by `RecruitmentModule.authorize_change` on every save.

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
6. What acceptance gives comes **first**: the grade (`staff_service.hire`) when
   the position has one, else the role. On failure the application stays pending
   (`grade_unavailable` when the grade is gone or the hierarchy is off).
7. The post is redrawn and the candidate is told by DM and e-mail (server,
   position, decision, reason). The DM has a button to the application page. When the DM does not arrive, the post says so.

A candidate may withdraw a pending application (`withdrawn`). One nobody decides
for `pending_days` is closed as `expired` and the candidate is told.

Closing or deleting a position keeps its applications. A closed position takes
no new application and the announcement updates itself.

## Conditions

Up to 10 per position, one per type except `custom`, `role`, `not_role`:
`custom` (ticked by the candidate), `level`, `balance`, `server_days`,
`account_days`, `role`, `not_role`, `no_sanction` (days, 0 = ever), `invites`,
`boosting`, `server_tag`, `altguard`, `cooldown` (days since a refusal).
`strict: false` does not block, recruiters see the result. A fact Moddy cannot
read is `unknown` and never blocks. Checked on the card shown on click, on the
page, and again at submission; the snapshot is kept in `form.requirements`.
The old `conditions` text is read as `custom` conditions (ids shared with the
backend).

## Questions

Sections (steps of the form) hold questions of type `short`, `long`, `number`,
`yes_no`, `single`, `multiple` or `scale` (1 to 5), each required or not, with an
optional help text. The form `version` is a
hash of what is asked: if it changed while the member was writing, the page asks
them to start again.

## Stored config

`guilds.data.modules.recruitment`:

```
channel_id            announcement channel
panel                 {title, description, color, image_url, style "buttons"|"select",
                       button_label, placeholder}
positions[]           {id "p_xxxxxxxx", slug, name, description, requirements, places,
                       open, listed, forum_channel_id, ping_role_ids, reviewer_role_ids,
                       accepted_role_id, grade_id,
                       closes_at, auto_close, opened_at, sections[{title, description,
                       questions[{label, type, required, choices, help}]}]}
admin_role_ids
retention_days        30 | 90 | 180 (default) | 365 | 0 (keep)
pending_days          0 | 30 | 60 | 90 (default) | 180
```

`slug` is set once, so a link keeps working after a rename. The order of
`positions` is the display order.

| Limit | Value |
|---|---|
| Positions / sections per position / questions per section / choices | 10 / 10 / 10 / 10 |
| Roles per list | 5 |
| Name / description / places | 45 / 200 / 999 |
| Conditions, text of a custom one, question help | 10, 200, 200 |
| Section title / description, question, choice | 45 / 200, 100, 80 |
| Short answer / long answer / decision reason | 200 / 1000 / 1000 |

`closes_at` closes the position at that date; `auto_close` closes it once
`places` applications were accepted since it opened. A delay after a refusal is
the `cooldown` condition.

## Data

| Table | Content |
|---|---|
| `recruitment_applications` | One row per application; `form` is a snapshot of the position, the questions, the answers and the member |
| `recruitment_panels` | Channel and message of each server's announcement |

The purge deletes **closed** (decided, expired, withdrawn) applications older than `retention_days`. It does
not delete forum posts.

## Website and dashboard contract

Tasks on the signed stream `moddy:tasks`, answered on `moddy:dashboard` as
`<task>_result` with the same `request_id`.

| Task | Parameters |
|---|---|
| `recruitment_state` | `user_id`, `slug` |
| `recruitment_submit` | `user_id`, `slug`, `version`, `answers` (one list per step; an answer is a text or a list of texts), `confirmed` (ids of ticked custom conditions) |
| `recruitment_withdraw` | `user_id`, `slug` (code `not_pending`) |
| `recruitment_decide` | `user_id`, `application_id`, `accept`, `reason` |
| `recruitment_access` | `user_id` → `{admin, manage_guild, positions, guild}` |

`recruitment_state` also returns `requirements` and `can_apply`.

`state` is one of `open`, `closed`, `pending`, `accepted`, `refused`,
`not_member`, `not_found`.

Error codes: `inactive`, `closed`, `already_pending`, `form_changed`,
`invalid_answers`, `forum_unavailable`, `post_failed`, `not_member`,
`application_not_found`, `not_reviewer`, `already_decided`, `role_unavailable`,
`member_left`, `role_refused`, `unavailable`, `requirements_unmet`,
`confirmation_missing`, `self`, `grade_unavailable`, `not_pending`.

The bot alone knows the members' roles, so the backend asks it for
`recruitment_access` before showing any application to someone without Manage
Server.

## Bot permissions

Per channel: view and send in the announcement channel; view, create posts and
send in threads in each forum (see `channel_requirements` in the module). Nothing
server-wide is required by the module. A position that gives a role on acceptance
needs **Manage Roles** and a role below Moddy's: it is checked when accepting, and
the application stays pending if it fails.

## Form questions, conditions and links (2026-12-27)

- **Form page**: `dashboard.moddy.app/job/<guild>/<slug>/<user>` (the website redirects old links).
- **Question types** (`core/recruitment/rules.py::QUESTION_TYPES`): `text` (`long` / `short`,
  `min` characters), `number` (`min` / `max`), `choice` (`single` / `multiple`, `min` / `max`
  picks), `yes_no`, `date` (`date` / `time` / `datetime`), `scale` (`max` 3–10, `low` / `high`
  labels), `link`. The old `short`, `long`, `single`, `multiple` are converted when read.
- **`/config`**: a question starts by picking its type; its modal only shows that type's settings.
  Conditions are split in two: checked by Moddy, ticked by the candidate (`custom`).
- **Messages**: labelled lines, buttons outside the container, icons from `utils/staff_icons.py`.
