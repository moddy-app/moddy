# Modmail answered from another server

## What was done
- `modmail.staff_guild_id`: members write from one server, the staff answer on another
  (channel, staff roles, pings, `/ticket` commands). `tickets.channel_guild_id` stores it.
- `/config`: "Staff server" on the modmail screen; category and role pickers that list
  the other server; locked screens for somebody without rights over there.
- Participants: somebody of the members' server is added by DM, by username or id.
- Generic hooks: `ModuleBase.authorize_change` and `ModuleBase.command_hosts`.

## Decisions
- Transcripts, ratings, numbering and logs stay with the members' server: it owns the config.
- Manage Server is asked on both servers, and only for what gives something over there.
- Changing server is refused while conversations are open: their channels would keep
  the roles of the wrong server.
- Icons added on 2026-12-26 (`docs/guides/EMOJIS.md`, "Tickets icons"): panels, permissions,
  who can open, appearance, options, escalate, staff server.

## Follow-ups
- Not tried on real Discord servers yet.
- `/ticket stats <member>` cannot pick a staffer who is only on the staff server.
- Deploy order: bot, backend, dashboard.
