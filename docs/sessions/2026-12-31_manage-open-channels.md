# Transfer from Manage: channels Moddy cannot write in

**Why.** The first real transfers failed (`modules_failed`): the log or welcome channel
was closed to Moddy, while Manage could write in it.

**Done**
- Before writing a module, `ManageMigrationService._open_channels` lists the channels it
  needs and that are closed to Moddy, and asks Manage to open them
  (`POST /internal/channels/{guild}/grant`: view, send, threads, history, files, embeds;
  never a management permission). Best effort, then the usual check decides.
- The team's record no longer loses Moddy's settings on a server Moddy just joined
  (`_plain` gives `None` for an empty config).

**Files**: `services/manage_client.py`, `services/manage_migration_service.py`,
`tests/manage_migration/test_open_channels.py`, `tests/manage_migration/test_record.py`.

**Limit**: a channel Manage cannot edit either stays closed; an admin has to open it.

**Message after a repair**: when a transfer succeeds after a failed one, the arrival
message starts with `arrival.recovered`. The team can add a few words with `note` (600
characters at most) on `POST /manage-migration/{guild}` and `/finish`.

**Recruitment without any position** (a panel never finished in Manage) is saved paused
with a line in the report, instead of `failed` / `not_running`.

**Social channels**: a channel closed by YouTube / Twitch no longer uses up the server's
limit; the next one of Manage's list takes its place (`spare_subscriptions`).

**Hot patch** (asked by the owner): `POST /hotpatch`, see `docs/infra/HOTPATCH.md`.
