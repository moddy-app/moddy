# Transfer from Manage

**Done**: the Moddy side of the move (see `docs/features/MANAGE_MIGRATION.md`):
converters for the 15 exported Manage modules, writers, orchestration, internal
routes, `/config` screen, arrival message, founder badge, quick setup, recaps
and proposals. Off unless `MANAGE_MIGRATION_ENABLED=true`.

**Decisions**
- Converters are pure and separate from the writers; modules Moddy does not have
  yet stay `later` and move by themselves once it does.
- `kept` never overwrites a configuration set in Moddy.
- Cancelling restores configurations, not copied rows (levels, balances, cases).
- Tickets without a Discord category get a private one instead of a dead panel.

**Tested**: full suite; end to end against Manage's internal server and a real
PostgreSQL with a fake Discord (transfer, second run, cancel, Moddy leaving).

**Not tested**: real Discord, the feeds service, welcome pictures by URL.

**Follow-ups**
- Recheck the AutoMod, recruitment, temporary voice and ModMail converters when
  their branches are merged.
- Premium month: only the eligibility is recorded, the backend has to grant it.
- Founder badge icon: `workspace_premium` + `workspace_premium_dark` to upload.

## Follow-up: wording and buttons asked by the owner

- Arrival message: usual `###` title, "Configure it for me" is the only setup
  button (the "Quick setup" one duplicated it; that flow stays reachable from
  *See my modules* and the proposals).
- A server named in a text is a bold link to it (`server_link`).

## Follow-up: test mode and staff console on Manage

- Manage can open the transfer for a list of servers only. It answers `404 not_open`
  for the others: `ManageNotOpen`, never remembered, so an ordinary welcome is sent.
- `staff: true` on start / finish / cancel: Manage's team acts from its console,
  without Manage Server on the guild. Only Manage's secret opens these routes.
- `GET /manage-migration/<id>` returns `details` (what did not move, in French)
  and the transfer's `error`.
- Not tried on a real Discord server.
