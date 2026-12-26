# Staff System

> For how to **build** staff commands (file structure, `StaffCommand`, `SlashOption`,
> design helpers, etc.) see **[STAFF_COMMANDS_FRAMEWORK.md](STAFF_COMMANDS_FRAMEWORK.md)**.
> This document covers the **permission model**, roles, database schema, and
> operational reference.

---

## Command syntax

### Slash commands
Available only on **OFFICIAL** Moddy servers:

```
/dev reload
/team server 1234567890
/manage staff @Jules
/mod case create @user reason
```

### Message commands
Available everywhere Moddy is present (bot mention prefix):

```
@Moddy d.reload all
@Moddy t.server 1234567890
@Moddy m.staff @Jules
@Moddy mod.case create @user reason
```

| Slash group | Message prefix | Who can use |
|-------------|----------------|-------------|
| `/dev` | `d.` | Dev |
| `/team` | `t.` | All staff |
| `/manage` | `m.` | Manager |
| `/mod` | `mod.` | Manager, Team_Manager, Moderator |
| `/support` | `sup.` | Manager, Team_Manager, Support |
| `/com` | `com.` | Manager, Community_Manager, Communication |

---

## Staff roles

### Hierarchy (highest → lowest)

| Role | Notes |
|------|-------|
| **Super Admin** | Hard-coded ID `1164597199594852395`. Bypasses all permission checks. |
| **Dev** | Auto-assigned to Discord Developer Portal team members, who can also give it by hand with `/manage`. Opens `/dev` (code execution, database) and `/team`; add `Manager` for `/manage`. |
| **Admin** | A Manager who also manages Managers. Only the developer team gives or takes it. |
| **Manager** | Full access except dev-only commands. Can assign any role but Dev and Admin. |
| **Team Manager** | Runs moderation and support: both sets of permissions, may give `Moderator` and `Support`. |
| **Community Manager** | Runs communication, may give `Communication`. |
| **Moderator / Communication / Support** | Standard staff in their department. |
| **Product Manager / Tester / Docs / Compliance / Recruit / Team** | **Badge only** (`BADGE_ONLY_ROLES`): shown on moddy.app/team and in staff panels, grants nothing: no command, no dashboard access, no `TEAM` attribute. |

`get_user_roles()` returns only roles that grant something (and `Manager` along
with `Admin`); read `staff_permissions` to show everything someone holds. The
backend keeps the same badge-only list (`website-backend/app/database/models.py`).

The former `Supervisor_Mod` and `Supervisor_Sup` roles are now `Team_Manager`,
`Supervisor_Com` is `Community_Manager`. The bot renames the stored rows, with
their permissions, when it connects (`migrate_staff_roles`): deploy it before
or with the backend, which only knows the new names.

### TEAM attribute

Every staff member receives the `TEAM` database attribute automatically when a
role that grants something is assigned. It is removed when none is left. The attribute is used
system-wide to identify staff (e.g. for the verified badge system).

Every write to `staff_permissions` must also publish on `moddy:staff`, **after**
the write — that is what tells the backend to republish the `team` and `manager`
booleans Discord's linked roles are built on, and it is the only obligation the
bot has in that pipeline. Both come out of this same table, so one message
covers them. See [LINKED_ROLES.md](../features/LINKED_ROLES.md).

### Role badges

`assets/emojis/staff/`, uploaded by Moddy to its own application at startup
(`utils/staff_badges.py`): no emoji id to configure.

| Role | Badge |
|------|-------|
| Admin | `Admin` |
| Manager | `Manager` |
| Moderator | `Moderator` |
| Support | `Support` |
| Dev | `Developer` |
| Communication | `Communication` |
| Tester | `Tester` |
| Docs | `Docs` |
| Compliance | `Compliance` |
| Recruit | `Recruit` |
| Team | `Team` |
| Product Manager | `Product_Manager` |
| Team Manager | `Team_Manager` |
| Community Manager | `Community_Manager` |

---

## Permission model

Permission checks happen in two layers (both in `utils/staff_permissions.py`):

1. **Role check** — the command's `command_type` maps to a minimum role.
2. **Node check** — if the command declares a `permission` node, the user must
   hold that node in `role_permissions` (configured via `/manage staff`).

Super-admin and Dev bypass both layers entirely.

### Role permissions (granular nodes)

Nodes are stored per-role in the `role_permissions` JSONB column. A role with
no nodes has no command access even if it matches the type check.

| Node | Grants access to |
|------|-----------------|
| `flex` | `t.flex` |
| `invite` | `t.invite` |
| `serverinfo` | `t.server` |
| `blacklist` | `mod.blacklist` |
| `unblacklist` | `mod.unblacklist` |
| `stripe_manage` | `/manage subrefresh`, `/manage stripecreate`, `/manage stripe cancel/resume/refund/trial` |
| `redirect_manage` | `/manage redirect *` |
| `banner_manage` | `/manage banner *` |
| `official_manage` | `/dev official` |
| `privacy_manage` | `/manage privacy` — download or delete a user's personal data at their request, see [PRIVACY.md](../features/PRIVACY.md) |
| `bot_customization_manage` | `/manage customization grant\|list` — staff-granted Bot Customization access, see [BOT_CUSTOMIZATION.md](../features/BOT_CUSTOMIZATION.md#staff-override--the-bot_customization-guild-attribute) |
| `user_lookup` | The personal-data section of `/team user` (email, Stripe customer, stored preferences). The command itself stays open to all staff — only that section is gated |
| `support_request` | Claim / reply to / close a `/bug-report` or configuration-help request ([SUPPORT_REQUESTS.md](../features/SUPPORT_REQUESTS.md)) |
| `bump_prospect` | Invite / claim / close a bump prospect card (Communication role, [BUMP_PROSPECTS.md](../features/BUMP_PROSPECTS.md)) |
| `automod_label` | Label automod decisions in the team queue (Moderator role) and `/mod automod` ([AUTOMOD.md §9](../features/AUTOMOD.md)) |
| `broadcast` | `/com send`, `/com beta` |

`"common"` key in `role_permissions` = nodes available to all of the user's roles.

---

## Staff management commands

All available via `/manage` (slash) or `m.` (message).

| Command | What it does |
|---------|-------------|
| `/manage staff @user` | Open the unified rank + setstaff panel |
| `/manage rank @user <role>` | Give one staff role directly (fast path, no panel) |
| `/manage unrank @user` | Remove all roles and the TEAM attribute |
| `/manage staffinfo @user` | Show roles, permissions, join date |
| `/manage list` | List all staff by role |
| `/manage privacy @user` | Download or delete a user's personal data at their request |
| `/manage badge @user` | Open the user's badge panel: a menu with the verifications and the Moddy badges (`USER`, `PARTNER`, `CONTRIBUTOR`, `PREMIUM` = Max, `BUGHUNTER`, `MANAGE_LEGACY`). Staff badges are automatic |

The dashboard's staff panel does the same from a browser (**Team** tab, Admins
only): see `docs/features/TEAM_PAGE.md`. The backend copies
`utils/staff_role_permissions.py` and the hierarchy rules
(`app/staff_team.py`): a change here must be mirrored there.

## Working inside somebody else's server

Three `/team` commands, all built on the Moddy Team roles and granting nothing
to any staff member's account — full contract in
[LINKED_ROLES.md](../features/LINKED_ROLES.md).

Two roles exist: **Moddy Team** (metadata `team`, everybody) and **Moddy Team
Manager** (metadata `manager`, whoever leads the team, who holds both). One role
— the base one — is the default everywhere; the manager role is an opt-in a
server can add later.

| Command | What it does |
|---------|-------------|
| `/team role [guild_id] [team\|manager\|both]` | Create (or re-report) the server's Moddy Team roles — the base one by default — and open the window in which a staffer adds the linked-role requirement themselves |
| `/team role_delete [guild_id] [team\|manager\|both]` | Delete them again, same default, and forget the stored ids |
| `/team access [role]` | Pick the permissions you need; an administrator accepts or refuses on a card; accepting adds them to the named Moddy Team role and to nothing else |
| `/team ticket [reason] [guild_id]` | Open a Moddy staff ticket in the server — a real ticket, outside the server's own ticket configuration |

---

## Audit logging

Every staff command invocation is logged automatically to channel
`1408872408827297952` (guild `1394001780148535387`) via `utils/staff_logger.py`.
Sensitive commands (`sql`, `jsk`) have arguments redacted in the log.

---

## Database schema

```sql
CREATE TABLE staff_permissions (
    user_id          BIGINT PRIMARY KEY,
    roles            JSONB DEFAULT '[]',
    denied_commands  JSONB DEFAULT '[]',
    role_permissions JSONB DEFAULT '{}',
    created_at       TIMESTAMPTZ DEFAULT NOW(),
    updated_at       TIMESTAMPTZ DEFAULT NOW(),
    created_by       BIGINT,
    updated_by       BIGINT
);
```

**`roles`** — array of role names:
```json
["Manager", "Dev"]
["Team_Manager"]
["Moderator"]
```

**`role_permissions`** — nodes per role plus `"common"`:
```json
{
  "Moderator": ["blacklist", "unblacklist"],
  "common": ["flex", "invite", "serverinfo"]
}
```

---

## Key implementation files

| File | Purpose |
|------|---------|
| `staff/framework/cog.py` | Dispatcher — routes both transports, checks permissions |
| `staff/framework/command.py` | `StaffCommand` base class + `SlashOption` |
| `staff/framework/context.py` | `StaffContext` — unified message/slash context |
| `staff/framework/registry.py` | Discovery + slash group builder |
| `staff/framework/design.py` | Components V2 panel helpers |
| `staff/commands/manage/staff.py` | `/manage staff` panel (persistent DynamicItem controls) |
| `staff/commands/manage/rank.py` | `/manage rank` — single role assignment |
| `staff/base.py` | `StaffCommandsCog` base — deleting a message command deletes **every** answer it produced, including ones that land after the deletion |
| `utils/staff_permissions.py` | `StaffPermissionManager`, `CommandType`, `StaffRole` |
| `utils/staff_role_permissions.py` | Node definitions per role |
| `utils/staff_logger.py` | Audit log writer |
