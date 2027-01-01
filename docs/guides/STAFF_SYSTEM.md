# Staff System

> How the Moddy team works with the bot: roles, commands, cards, storage. To
> **build** a staff command, read
> [STAFF_COMMANDS_FRAMEWORK.md](STAFF_COMMANDS_FRAMEWORK.md).

## The idea

Open the thing, then press the button. Nine commands, `/team …`, each opening a
card; everything that can be done to what the card shows is a button on it. Nobody
sees a button they may not use. Developers keep precise commands, `/dev …`.

| Command | What it opens |
|---|---|
| `/team user <user>` | everything about a person |
| `/team server [server]` | everything about a server (name or id; this one by default) |
| `/team find <id>` | the right card for any id: case, sanction, notification, report, AltGuard refusal, inter-server message, error, user, server |
| `/team send` | a message to a person, a server or a group |
| `/team site` | the banners and redirect links of moddy.app |
| `/team automod` | labeling queue, quotas, what the automod learned |
| `/team members` | who does what; add or change somebody |
| `/team flex` | proves to a channel that you are in the team |
| `/team help` | your roles and your commands |

Slash commands exist on **OFFICIAL** servers only. Everywhere else, mention the bot:
`@Moddy t.user @someone`, `@Moddy t.server 1234567890`, `@Moddy d.reload all`. A staff command typed by message always has a prefix,
`t.` for the `/team` ones and `d.` for the developer ones: a bare word such as
`@Moddy help` is the text version of `/help`. The other old prefixes are gone.

## Quick typed actions

Some card actions can also be typed (`staff/framework/typed.py`, the only list),
with the same permission as their button: `@Moddy mod.case view ABC123`,
`@Moddy m.rank @someone support`, `@Moddy m.stripe cancel @someone`. No slash
form. A dot works as well as the space (`mod.case.view`). A typed action skips the button's confirmation: only those that ask one
themselves (`m.unrank`, `mod.interserver_delete`) still do.
`t.help` lists them by role. To add one, add its line to `TYPED`.

## Welcome message

Someone entering the team (`m.rank` or the member panel, not a role change) gets
a DM from Moddy (`utils/staff_welcome.py`): their roles, `t.help`, and a
button opening their page on moddy.app/team.

## Roles

| Role | Who has it | What it opens |
|---|---|---|
| **Admin** | Given (and taken back) by the developer team only | A Manager who also manages the Managers |
| **Manager** | Given from `/team` | Everything except the developer permissions |
| **Team Manager** | Given by a Manager | Moderation and support permissions picked for them; may give `Moderator` and `Support` |
| **Community Manager** | Given by a Manager | Communication permissions picked for them; may give `Communication` |
| **Developer** (`Dev`) | The bot's Discord developer team, automatically; otherwise given (and taken back) by that team only | The `dev_*` permissions picked for that person. None by default |
| **Moderator**, **Support**, **Communication** | Given by a Manager or their department lead | The permissions of their department picked for them |
| **Product Manager, Tester, Docs, Compliance, Recruit, Team** | Given by a Manager | A badge only: nothing |

Permissions are picked person by person, role by role, on the member's panel.
They say what somebody may do ("Read and change the database"), never which
command they may type. A department role starts with all of its permissions
ticked, so it works at once; a Developer starts with none.

A Developer ranks like any department member: a Manager or a department lead may
remove them from the team, but only the developer team gives the role or picks its
permissions.

**The developer team** (and the super admin) holds every right whatever its
stored roles, and nobody outside it can edit its members. At each start the bot
stores `Dev` and `Manager` for them, for the website and the linked roles. It
never stores `Admin`: that one is a choice, and it stays where it was put.

To add somebody: `/team members` → *Add somebody*. To change them: pick them in
the list; the panel saves each choice at once, and removing the last role takes
the person out of the team. Roles that grant something set the `TEAM` attribute.

Stored names of former versions are translated when read
(`utils/staff_permissions.py::LEGACY_ROLES`): `Supervisor_Mod` / `Supervisor_Sup`
→ `Team_Manager`, `Supervisor_Com` → `Community_Manager`, `Developer` → `Dev`.

### What each role opens

The lists are in `utils/staff_role_permissions.py` (`ROLE_PERMISSIONS_MAP`).
A staff command declares the permission it needs (`StaffCommand.permission`) and
every persistent staff button checks it again (`has_staff_node`). `/dev` commands
declare nothing: `DEVELOPER_COMMAND_PERMISSIONS` maps each one to a permission.

| Developer permission | `/dev` commands | |
|---|---|---|
| `dev_code` | `eval` | sensitive |
| `dev_database` | `sql` | sensitive |
| `dev_vault` | `vault` | sensitive |
| `dev_deploy` | `reload`, `cogs`, `sync` | sensitive |
| `dev_power` | `shutdown` | sensitive |
| `dev_monitoring` | `error`, `stats` | |
| `dev_servers` | `servers`, `official`, `join`, `leave`, `bumpscan` | |
| `dev_minibots` | `minibots` | |
| `dev_appearance` | `presence`, `emoji`, `announcements` | |

Manager-only permissions (nobody to pick them for): `badge_manage`,
`bot_customization_manage`, `privacy_manage`.

### Automatic user badges

On `/user`, **User** is shown to anyone in Moddy's database and **Max** to anyone
with Moddy Max (staff included). Both are read at display time, never stored, and
absent from the badges panel. Looking somebody up uses `find_user`, which does
not add them to the database.

### Role badges

`assets/emojis/staff/`, uploaded by Moddy to its own application at startup
(`utils/staff_badges.py`): no emoji id to configure. The file of the `Dev` role
is `Developer`.

## The cards

The table lives in `staff/framework/layout.py`; this is its English rendering.

| Card (opened by) | Buttons |
|---|---|
| `user` (`staff.user`) | **Subscription**: See the subscription, Refresh, Give a trial, Create the customer, Resume, Cancel, Cancel now, Refund<br>**Moderation**: Cases, New case, Sanction, Current sanction, AltGuard link with VPN, Approve AltGuard, Undo AltGuard<br>**Badges**: Give a badge, Remove a badge, Import a list<br>**Shared servers**: Servers<br>**Write**: Write<br>**Team**: Team |
| `server` (`staff.server`) | **Invite**: Invite<br>**Access**: Open /config, Ask for permissions, Manager permissions, Open this channel, Close this channel, Open a ticket, Create the Moddy roles, Delete the roles<br>**Moderation**: Cases, New case, Sanction, Current sanction, AltGuard link with VPN, Approve AltGuard, Undo AltGuard<br>**Customization**: Give, Remove, Every server<br>**Write**: Write to the server, And to the owner |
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

`staff_permissions`: `user_id`, `roles` (JSONB array of the role names above), `denied_commands` (identities refused to that person), `role_permissions`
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
