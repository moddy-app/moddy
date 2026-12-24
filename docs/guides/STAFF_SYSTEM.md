# Staff System

> How the Moddy team works with the bot: roles, commands, cards, storage. To
> **build** a staff command, read
> [STAFF_COMMANDS_FRAMEWORK.md](STAFF_COMMANDS_FRAMEWORK.md).

## The idea

Open the thing, then press the button. Nine commands, `/staff …`, each opening a
card; everything that can be done to what the card shows is a button on it. Nobody
sees a button they may not use. Developers keep precise commands, `/dev …`.

| Command | What it opens |
|---|---|
| `/staff user <user>` | everything about a person |
| `/staff server [server]` | everything about a server (name or id; this one by default) |
| `/staff find <id>` | the right card for any id: case, sanction, notification, report, AltGuard refusal, inter-server message, error, user, server |
| `/staff send` | a message to a person, a server or a group |
| `/staff site` | the banners and redirect links of moddy.app |
| `/staff automod` | labeling queue, quotas, what the automod learned |
| `/staff team` | who does what; add or change somebody |
| `/staff flex` | proves to a channel that you are in the team |
| `/staff help` | your roles and your commands |

Slash commands exist on **OFFICIAL** servers only. Everywhere else, mention the bot:
`@Moddy user @someone`, `@Moddy server 1234567890`, `@Moddy d.reload all`. The old
prefixes other than `d.` (`t.`, `m.`, `mod.`, `com.`, `sup.`) are gone.

## Roles

| Role | How | What it opens |
|---|---|---|
| **Admin** | in the bot's team on the Discord Developer Portal (or super admin). Never assigned, never stored | everything, always |
| **Manager** | assigned by a Manager or an Admin | everything except `/dev` |
| **Developer** | assigned by an Admin only | the `/dev` commands ticked for that person, nothing by default |
| **Moderator** | assigned by a Manager or an Admin | the list below |
| **Support** | same | the list below |
| **Communication** | same | the list below |

Every staff member can also open `/staff user`, `server`, `find`, `team`, `flex` and
`help`. Roles add up. To add somebody: `/staff team` → *Add somebody*. To change them:
pick them in the list; the panel saves each choice at once, and removing the last role
takes the person out of the team (and removes the `TEAM` attribute).

The former `Dev` and `Supervisor_*` roles are converted when read
(`normalize_roles`): a supervisor becomes the plain role of the department.

### What each role opens

Fixed lists, in `utils/staff_role_permissions.py`: the role is enough, nobody ticks
boxes per person except for Developer.

**Moderator**

| Node | |
|---|---|
| `case_create` | Create moderation cases |
| `case_view` | View moderation cases |
| `case_list` | List moderation cases |
| `case_edit` | Edit a case (reason) |
| `case_close` | Close / reopen moderation cases |
| `case_note` | Add comments / internal notes to cases |
| `case_sanction` | Add / revoke sanctions on a case |
| `global_sanction` | Apply / lift Moddy-team global sanctions |
| `global_enforcement` | Stop a global sanction enforcement countdown |
| `altguard_manage` | Manually (un)verify members + read AltGuard refusals |
| `interserver_info` | View inter-server message info |
| `interserver_delete` | Delete inter-server messages |
| `notif_review` | Review abuse reports filed against a notification |
| `notif_lookup` | Look a notification up by its uuid |
| `automod_label` | Label automod decisions in the team queue |

**Support**

| Node | |
|---|---|
| `user_lookup` | Personal data of an account (email, billing) |
| `subscription_view` | See a subscription |
| `subscription_manage` | Refresh a subscription |
| `stripe_manage` | Payments: customer, trial, cancel, resume, refund |
| `support_request` | Handle bug reports / configuration-help requests |

**Communication**

| Node | |
|---|---|
| `broadcast` | Send notifications |
| `notif_lookup` | Look a notification up by its uuid |
| `banner_manage` | Site / dashboard banners |
| `redirect_manage` | Redirect links (moddy.app/...) |
| `bump_prospect` | Handle bump prospect cards (invite, claim, close) |

**Manager only**

| Node | |
|---|---|
| `badge_manage` | Verification badges |
| `bot_customization_manage` | Staff access to Bot Customization |

**Developer** (picked one by one by an Admin; the sensitive ones give full control of
the bot or its data and are marked in the panel)

| Node | | Sensitive |
|---|---|---|
| `dev_announcements` | Follow the announcements in a server |  |
| `dev_bumpscan` | Look for servers that bump |  |
| `dev_cogs` | See, turn off or on a part of the bot | yes |
| `dev_emoji` | Preview or replace an emoji of the bot |  |
| `dev_error` | Read the details of an error |  |
| `dev_eval` | Run Python code inside the bot | yes |
| `dev_minibots` | Health of the mini-bots, restart them |  |
| `dev_official` | Mark a server as official |  |
| `dev_presence` | Change the bot's status |  |
| `dev_reload` | Reload the code of a part of the bot | yes |
| `dev_servers` | List every server |  |
| `dev_shutdown` | Shut the bot down | yes |
| `dev_sql` | Read and change the database | yes |
| `dev_stats` | See the technical statistics |  |
| `dev_sync` | Sync the slash commands again |  |
| `dev_vault` | Erase or block the message history | yes |

## The cards

The table lives in `staff/framework/layout.py`; this is its English rendering.

| Card (opened by) | Buttons |
|---|---|
| `user` (`staff.user`) | **Subscription**: See the subscription, Refresh, Give a trial, Create the customer, Resume, Cancel, Cancel now, Refund<br>**Moderation**: Cases, New case, Sanction, Current sanction, Approve AltGuard, Undo AltGuard<br>**Badges**: Give a badge, Remove a badge, Import a list<br>**Shared servers**: Servers<br>**Write**: Write<br>**Team**: Team |
| `server` (`staff.server`) | **Invite**: Invite<br>**Access**: Open /config, Ask for permissions, Manager permissions, Open this channel, Close this channel, Open a ticket, Create the Moddy roles, Delete the roles<br>**Moderation**: Cases, New case, Sanction, Current sanction, Approve AltGuard, Undo AltGuard<br>**Customization**: Give, Remove, Every server<br>**Write**: Write to the server, And to the owner |
| `find` (`staff.find`) | Pending Moddy sanctions |
| `site` (`staff.site`) | New banner, New redirect, Hide the banner |
| `automod` (`staff.automod`) | Forget an image, Forget a sentence, Forget a word |
| `team` (`staff.team`) | Add somebody |
| `case` (`mod.case.view`) | Comment, Internal note, Edit the reason, Add a sanction, Lift a sanction, Close the case, Reopen the case |
| `global` (`mod.global.view`) | Lift the sanction |
| `banner` (`m.banner.info`) | Show, Edit, Delete |
| `redirect` (`m.redirect.info`) | Edit, Delete |
| `member` (`m.staff`) | Remove from the team |
| `interserver` (`mod.interserver_info`) | Delete |
| `notif` (`mod.notif`) | no button of its own |
| `altguard` (`mod.altguard.refusal`) | no button of its own |
| `error` (`d.error`) | no button of its own |

### Actions and their identity

A button runs a staff command that has no slash form of its own. Its identity,
`type[.group].name` (`t.role`, `mod.case.close`, `m.banner.add`), is what the audit log,
`denied_commands` and the docs use. It is not something to type.

## Every write tells the backend

Every write to `staff_permissions` must also publish on `moddy:staff`, **after** the
write: that is what tells the backend to republish the `team` and `manager` booleans
Discord's linked roles are built on. See [LINKED_ROLES.md](../features/LINKED_ROLES.md).

---

## Audit logging

Every staff command invocation is logged automatically to channel
`1408872408827297952` (guild `1394001780148535387`) via `utils/staff_logger.py`.
Sensitive commands (`sql`, `eval`) have arguments redacted in the log.

---

## Database

`staff_permissions`: `user_id`, `roles` (JSONB array of the role names above, Admin
excluded), `denied_commands` (identities refused to that person), `role_permissions`
(JSONB; only `{"Developer": ["dev_stats", …]}` is read), `created_at/by`,
`updated_at/by`. Full schema: [DATABASE.md](../infra/DATABASE.md).

## Key files

| File | Purpose |
|------|---------|
| `utils/staff_permissions.py` | `StaffRole`, `StaffAccess` (one snapshot of somebody's rights), `has_staff_node`, `normalize_roles` |
| `utils/staff_role_permissions.py` | What each role opens |
| `staff/framework/layout.py` | Which buttons are on which card |
| `staff/framework/cards.py` | Drawing and running those buttons |
| `staff/framework/cog.py` | Dispatcher: message and slash, permissions, audit |
| `staff/commands/manage/staff.py` | The team member panel (**privilege surface: get a second reviewer**) |
| `staff/base.py` | Deleting a message command deletes every answer it produced |
| `tests/test_staff_hub.py` | Roles matrix, layout, texts, limits, clicks |
